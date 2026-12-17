"""A sign-off entry signed with the approver's own SSH key, and checked (#72).

`qedro sign --as` records a typed name, and four eyes compares typed names, so it
catches a preparer approving their own version out of habit and not someone typing a
colleague's name. Signing makes an entry carry a signature only the holder of a key
could make, checkable without Git or a forge.

**The key never reaches qedro.** `ssh-keygen -Y sign` makes the signature, with a
private key file the user names or, given the public half, the key in the user's
ssh-agent, so key material stays with ssh-keygen and the agent. qedro hands it the
entry's own fields and keeps what it returns.

**What is signed:** the entry's `record_sha256`, `state`, `by`, `at`, `note` and
`coverage`, and the hash of its snapshot's manifest when it froze one (#53), as
canonical JSON, so an entry whose state or name was edited afterwards no longer
verifies. The record itself is covered through `record_sha256`, under the
`COVERED` list the entry was made with; signing changes neither.

**Checked against an allowed-signers file** in OpenSSH's format, which maps each
signer's identity to the public keys that may sign for it and, per key, when it was
valid. An entry is checked at its own `at`, so an approval made before a key was
retired still verifies afterwards; a key on the revocation list fails for every entry
it signed, before and after. Trusting `at` means a retired key that is still held
could sign a backdated entry; the signed Git commit that added the entry is the check
on when it was added.

A signature that does not verify is reported, never raised on: a sign-off is a
person's acceptance, not evidence, and reading it must not stop a record being shown.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .errors import UsageError

#: The namespace every signature is made in, so a signature made for something else
#: with the same key, such as a Git commit, cannot pass for a sign-off.
NAMESPACE = "qedro-signoff"
FORMAT = "ssh"
#: Seconds to wait for ssh-keygen. Signing through an agent may ask for a touch or a
#: passphrase, so it waits longer than checking does.
SIGN_TIMEOUT = 120
VERIFY_TIMEOUT = 20

VERIFIED = "verified"
DOES_NOT_VERIFY = "does not verify"
UNSIGNED = "unsigned"
#: ssh-keygen is not installed, or no allowed-signers file is set: nothing was checked.
NOT_CHECKED = "not checked"


@dataclass(frozen=True)
class Signature:
    """What an entry carries: how it was signed, by which key, and the signature."""

    fingerprint: str
    value: str
    format: str = FORMAT
    namespace: str = NAMESPACE

    def to_json(self) -> dict[str, str]:
        return {
            "format": self.format,
            "namespace": self.namespace,
            "fingerprint": self.fingerprint,
            "value": self.value,
        }

    @classmethod
    def from_json(cls, raw: object) -> Signature:
        if not isinstance(raw, dict) or not all(
            isinstance(raw.get(k), str) for k in ("format", "namespace", "fingerprint", "value")
        ):
            raise ValueError("a signature needs format, namespace, fingerprint and value")
        return cls(
            fingerprint=raw["fingerprint"],
            value=raw["value"],
            format=raw["format"],
            namespace=raw["namespace"],
        )


@dataclass(frozen=True)
class Verification:
    """What checking one entry's signature found."""

    state: str
    #: The identity the allowed-signers file gives the key, when it verified.
    signer: str = ""
    #: Why it does not verify, or why it was not checked, in a sentence.
    reason: str = ""

    def describe(self) -> str:
        if self.state == VERIFIED:
            return f"signature verified for {self.signer}"
        if self.state == UNSIGNED:
            return "not signed with a key"
        return f"signature {self.state}: {self.reason}"


def message(
    *,
    record_sha256: str,
    state: str,
    by: str,
    at: datetime,
    note: str,
    coverage: int,
    snapshot: str | None = None,
    review_by: str | None = None,
) -> bytes:
    """The bytes an entry's signature is made over: its own fields, canonical JSON.

    *snapshot*, the SHA-256 of the manifest of a snapshot frozen with the entry (#53),
    and *review_by*, the date an approval is to be reviewed by (#52), are fields only
    when there is one, so an entry signed before either existed still verifies."""
    fields = {
        "record_sha256": record_sha256,
        "state": state,
        "by": by,
        "at": at.isoformat(),
        "note": note,
        "coverage": coverage,
        **({"snapshot": snapshot} if snapshot else {}),
        **({"review_by": review_by} if review_by else {}),
    }
    return json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _ssh_keygen() -> str | None:
    return shutil.which("ssh-keygen")


def _run(args: list[str], *, data: bytes = b"", timeout: int) -> subprocess.CompletedProcess:
    program = _ssh_keygen()
    assert program is not None
    return subprocess.run(
        [program, *args], input=data, capture_output=True, timeout=timeout, check=False
    )


def _said(result: subprocess.CompletedProcess) -> str:
    """ssh-keygen's own first line on stderr, for a reason."""
    lines = result.stderr.decode(errors="replace").strip().splitlines()
    return lines[0] if lines else f"ssh-keygen exited with {result.returncode}"


def sign(data: bytes, key: str | Path) -> Signature:
    """Sign *data* with *key*: a private key file, or a public one whose private half
    is in the ssh-agent. Refused in a sentence when it cannot be done."""
    if _ssh_keygen() is None:
        raise UsageError(
            "signing needs ssh-keygen, from OpenSSH, and it is not installed; sign without "
            "--key, or install OpenSSH"
        )
    key = Path(key).expanduser()
    if not key.exists():
        raise UsageError(f"no key at {key}")
    try:
        signed = _run(["-Y", "sign", "-q", "-f", str(key), "-n", NAMESPACE], data=data,
                      timeout=SIGN_TIMEOUT)  # fmt: skip
        if signed.returncode != 0:
            raise UsageError(f"ssh-keygen could not sign with {key}: {_said(signed)}")
        listed = _run(["-l", "-E", "sha256", "-f", str(key)], timeout=VERIFY_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise UsageError(f"ssh-keygen did not finish signing with {key}") from None
    if listed.returncode != 0:
        raise UsageError(f"ssh-keygen could not read the key {key}: {_said(listed)}")
    fingerprint = listed.stdout.decode().split()[1]
    return Signature(fingerprint=fingerprint, value=signed.stdout.decode().strip())


def _at(when: datetime) -> str:
    """*when* as ssh-keygen's `verify-time`: UTC, to the second."""
    utc = when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)
    return utc.strftime("%Y%m%d%H%M%SZ")


def verify(
    data: bytes,
    signature: Signature | None,
    *,
    at: datetime,
    allowed_signers: str | Path | None,
    revoked: str | Path | None = None,
) -> Verification:
    """Check *signature* over *data* as of *at*, against the allowed-signers file and,
    when given, the revocation list. Never raises on a bad signature."""
    if signature is None:
        return Verification(UNSIGNED)
    if not allowed_signers:
        return Verification(
            NOT_CHECKED, reason="no allowed-signers file is set (`signoff: allowed_signers`)"
        )
    if _ssh_keygen() is None:
        return Verification(NOT_CHECKED, reason="ssh-keygen, from OpenSSH, is not installed")
    allowed = Path(allowed_signers).expanduser()
    if not allowed.is_file():
        return Verification(NOT_CHECKED, reason=f"the allowed-signers file {allowed} is missing")
    if signature.format != FORMAT or signature.namespace != NAMESPACE:
        return Verification(
            DOES_NOT_VERIFY,
            reason=f"made as {signature.format} in namespace {signature.namespace!r}, not "
            f"{FORMAT} in {NAMESPACE!r}",
        )
    when = f"verify-time={_at(at)}"
    with tempfile.TemporaryDirectory(prefix="qedro-signoff-") as scratch:
        sig = Path(scratch) / "entry.sig"
        sig.write_text(signature.value + "\n", encoding="ascii")
        try:
            found = _run(["-Y", "find-principals", "-s", str(sig), "-f", str(allowed), "-O", when],
                         timeout=VERIFY_TIMEOUT)  # fmt: skip
            principals = found.stdout.decode().split() if found.returncode == 0 else []
            if not principals:
                return Verification(
                    DOES_NOT_VERIFY,
                    reason=f"no signer in {allowed.name} holds key {signature.fingerprint} "
                    f"as of {at.isoformat()}",
                )
            said = ""
            for principal in principals:
                args = ["-Y", "verify", "-f", str(allowed), "-I", principal, "-n", NAMESPACE,
                        "-s", str(sig), "-O", when]  # fmt: skip
                if revoked:
                    args += ["-r", str(Path(revoked).expanduser())]
                checked = _run(args, data=data, timeout=VERIFY_TIMEOUT)
                if checked.returncode == 0:
                    return Verification(VERIFIED, signer=principal)
                said = _said(checked)
        except subprocess.TimeoutExpired:
            return Verification(NOT_CHECKED, reason="ssh-keygen did not finish checking")
    return Verification(DOES_NOT_VERIFY, reason=said)
