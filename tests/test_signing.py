"""A sign-off entry signed with the approver's own SSH key, and checked (#72).

Each test makes throwaway keys in its own temporary directory with ssh-keygen, as the
Git-history tests make a repository, and writes the allowed-signers file a team would
keep. The key is handed to ssh-keygen and never read here.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
from datetime import UTC, datetime

import pytest

from qedro import signing, signoff
from qedro.errors import UsageError

from .test_signoff import written

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH")

AT = datetime(2026, 12, 5, 9, 30, tzinfo=UTC)
LATER = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


def keypair(directory, name):
    """A throwaway ed25519 key with no passphrase: `<name>` and `<name>.pub`."""
    path = directory / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)],
        check=True, stdin=subprocess.DEVNULL, capture_output=True,
    )  # fmt: skip
    return path


def allowed(directory, *lines):
    """An allowed-signers file: each line `(identity, key, options)`."""
    path = directory / "allowed_signers"
    text = ""
    for identity, key, options in lines:
        kind, blob = (key.with_suffix(".pub")).read_text().split()[:2]
        text += f'{identity} {options + "," if options else ""}namespaces="qedro-signoff" '
        text += f"{kind} {blob}\n"
    path.write_text(text)
    return path


def entries(record):
    return signoff.load(signoff.sidecar(record)).entries


@pytest.fixture
def keys(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir()
    return {"erika": keypair(folder, "erika"), "max": keypair(folder, "max"), "dir": folder}


class TestSigningAnEntry:
    def test_a_key_adds_a_signature_and_leaves_what_the_entry_covers_alone(self, tmp_path, keys):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT, key=keys["max"])
        [entry] = entries(record)
        assert entry.signature is not None
        assert entry.signature.namespace == "qedro-signoff"
        assert entry.signature.fingerprint.startswith("SHA256:")
        assert "BEGIN SSH SIGNATURE" in entry.signature.value
        # COVERED and COVERAGE are untouched: the hash is what an unsigned entry gets.
        assert entry.record_sha256 == signoff.digest(signoff.read_record(record))
        assert entry.coverage == signoff.COVERAGE

    def test_the_signature_survives_the_next_entry_being_added(self, tmp_path, keys):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT, key=keys["max"])
        first = entries(record)[0].signature
        signoff.sign(record, state="approved", by="Erika Mustermann", at=AT, key=keys["erika"])
        kept, second = entries(record)
        assert kept.signature == first
        assert second.signature is not None and second.signature != first

    def test_a_file_signed_with_no_key_reads_and_writes_exactly_as_before(self, tmp_path):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT)
        raw = json.loads(signoff.sidecar(record).read_text())
        assert "signature" not in raw["entries"][0]
        assert entries(record)[0].signature is None
        check = signoff.Signers(allowed=tmp_path / "nowhere").check(entries(record)[0])
        assert check.state == signing.UNSIGNED

    def test_without_ssh_keygen_a_key_is_refused_in_a_sentence(self, tmp_path, keys, monkeypatch):
        record = written(tmp_path)
        monkeypatch.setattr(signing.shutil, "which", lambda _: None)
        with pytest.raises(UsageError, match="signing needs ssh-keygen"):
            signoff.sign(record, state="for sign-off", by="Max", at=AT, key=keys["max"])
        assert not signoff.sidecar(record).exists()


class TestCheckingAnEntry:
    def signed(self, tmp_path, keys, *, by="Erika Mustermann", key="erika", at=AT):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by=by, at=at, key=keys[key])
        return entries(record)[0]

    def test_a_key_in_the_allowed_signers_file_verifies_and_names_its_signer(self, tmp_path, keys):
        entry = self.signed(tmp_path, keys)
        signers = signoff.Signers(allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")))
        found = signers.check(entry)
        assert (found.state, found.signer) == (signing.VERIFIED, "erika@acme.example")

    @pytest.mark.parametrize("field", ["state", "by", "note", "record_sha256"])
    def test_an_entry_edited_after_signing_does_not_verify(self, tmp_path, keys, field):
        entry = self.signed(tmp_path, keys)
        changed = {"state": "approved", "by": "Max Mustermann", "note": "edited",
                   "record_sha256": "0" * 64}[field]  # fmt: skip
        edited = dataclasses.replace(entry, **{field: changed})
        signers = signoff.Signers(allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")))
        assert signers.check(edited).state == signing.DOES_NOT_VERIFY

    def test_a_key_not_in_the_allowed_signers_file_does_not_verify_and_says_so(
        self, tmp_path, keys
    ):
        entry = self.signed(tmp_path, keys, key="max")
        signers = signoff.Signers(allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")))
        found = signers.check(entry)
        assert found.state == signing.DOES_NOT_VERIFY
        assert entry.signature is not None
        assert entry.signature.fingerprint in found.reason
        assert "no signer in allowed_signers holds key" in found.reason

    def test_an_entry_signed_before_its_key_was_retired_still_verifies(self, tmp_path, keys):
        retired = ("erika@acme.example", keys["erika"], 'valid-before="20261210"')
        signers = signoff.Signers(allowed(keys["dir"], retired))
        assert signers.check(self.signed(tmp_path, keys, at=AT)).state == signing.VERIFIED

    def test_an_entry_dated_after_its_key_was_retired_does_not_verify(self, tmp_path, keys):
        retired = ("erika@acme.example", keys["erika"], 'valid-before="20261210"')
        signers = signoff.Signers(allowed(keys["dir"], retired))
        assert signers.check(self.signed(tmp_path, keys, at=LATER)).state == signing.DOES_NOT_VERIFY

    @pytest.mark.parametrize("at", [AT, LATER])
    def test_a_revoked_key_fails_for_every_entry_whatever_its_date(self, tmp_path, keys, at):
        revoked = keys["dir"] / "revoked"
        revoked.write_text(keys["erika"].with_suffix(".pub").read_text())
        signers = signoff.Signers(
            allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")), revoked=revoked
        )
        found = signers.check(self.signed(tmp_path, keys, at=at))
        assert found.state == signing.DOES_NOT_VERIFY
        assert found.reason

    def test_with_no_allowed_signers_file_a_signature_is_not_checked(self, tmp_path, keys):
        found = signoff.Signers().check(self.signed(tmp_path, keys))
        assert found.state == signing.NOT_CHECKED
        assert "signoff: allowed_signers" in found.reason

    def test_without_ssh_keygen_a_signature_is_not_checked_rather_than_failed(
        self, tmp_path, keys, monkeypatch
    ):
        entry = self.signed(tmp_path, keys)
        signers = signoff.Signers(allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")))
        monkeypatch.setattr(signing.shutil, "which", lambda _: None)
        found = signers.check(entry)
        assert found.state == signing.NOT_CHECKED
        assert "not installed" in found.reason

    def test_a_signature_made_for_something_else_does_not_pass_for_a_sign_off(self, tmp_path, keys):
        entry = self.signed(tmp_path, keys)
        assert entry.signature is not None
        other = dataclasses.replace(
            entry, signature=dataclasses.replace(entry.signature, namespace="git")
        )
        signers = signoff.Signers(allowed(keys["dir"], ("erika@acme.example", keys["erika"], "")))
        assert signers.check(other).state == signing.DOES_NOT_VERIFY


class TestNamingTheFiles:
    def test_qedro_yaml_names_them_relative_to_itself(self, tmp_path):
        from qedro import config

        written_config = tmp_path / "team" / "qedro.yaml"
        written_config.parent.mkdir()
        written_config.write_text(
            "controller: ACME GmbH\n"
            "signoff: {allowed_signers: keys/allowed_signers, revoked: keys/revoked}\n"
        )
        settings = config.load(written_config)
        assert settings.allowed_signers == str(tmp_path / "team" / "keys" / "allowed_signers")
        assert settings.revoked_signers == str(tmp_path / "team" / "keys" / "revoked")
        assert settings.four_eyes is True

    def test_a_setting_that_is_not_a_path_is_refused(self):
        from qedro import config
        from qedro.errors import ConfigError

        with pytest.raises(ConfigError, match="`signoff: allowed_signers`"):
            config.parse("signoff: {allowed_signers: 3}\n")


def test_qedro_sign_key_signs_the_entry_and_says_with_which_key(tmp_path, keys, capsys):
    from qedro.__main__ import main

    record = written(tmp_path)
    assert main(["sign", str(record), "--as", "Max Mustermann", "--state", "for sign-off",
                 "--key", str(keys["max"])]) == 0  # fmt: skip
    [entry] = entries(record)
    assert entry.signature is not None
    assert f"signed with {entry.signature.fingerprint}" in capsys.readouterr().out
