"""A record frozen with what it was built from, at its approval (#53).

The rule under test above the others: a snapshot is kept only when the events and
documents it holds give the record being approved, and a record built again from it
states what the approval covers, whatever has happened to the source since.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from qedro import signing, signoff, snapshot
from qedro.__main__ import main

DEMO, CONFIG, ACTIVITIES = "demo/lineage-declared", "demo/qedro.yaml", "demo/activities.yaml"
TAGS, TAGS_SOURCE = "tests/fixtures/databricks-15.4-tags", "tests/fixtures/databricks-15.4"


def built(tmp_path, source=DEMO, *extra, name="ropa.json"):
    """A record as `qedro ropa --out` writes it, sent for sign-off by Max."""
    out = tmp_path / name
    args = ["ropa", str(source), "--config", CONFIG, "--activities", ACTIVITIES, *extra]
    assert main([*args, "--out", str(out)]) == 0
    assert main(["sign", str(out), "--as", "Max", "--state", "for sign-off"]) == 0
    return out


def approve(record, source=DEMO, *extra, by="Erika"):
    return main(
        [
            "sign", str(record), "--as", by, "--state", "approved", "--config", CONFIG,
            "--freeze", str(source), "--activities", ACTIVITIES, *extra,
        ]
    )  # fmt: skip


def entries(record):
    return signoff.load(signoff.sidecar(record)).entries


def manifest_of(record):
    entry = entries(record)[-1]
    path = signoff.sidecar(record).parent / entry.snapshot.manifest
    return path, json.loads(path.read_text(encoding="utf-8"))


class TestFreezingAtApproval:
    def test_keeps_the_events_the_documents_and_a_manifest_of_their_hashes(self, tmp_path):
        record = built(tmp_path)
        assert approve(record) == 0
        path, manifest = manifest_of(record)
        roles = {f["role"] for f in manifest["files"]}
        assert roles == {"events", "config", "activities"}
        for f in manifest["files"]:
            held = (path.parent / f["path"]).read_bytes()
            assert hashlib.sha256(held).hexdigest() == f["sha256"]
        events = (path.parent / "events.ndjson").read_text(encoding="utf-8").splitlines()
        assert len(events) == manifest["events"] > 0
        # The configuration is kept as written, so its rules keep their lines.
        assert (path.parent / "qedro.yaml").read_text() == Path(CONFIG).read_text()

    def test_the_entry_names_the_manifest_by_its_hash(self, tmp_path):
        record = built(tmp_path)
        approve(record)
        entry = entries(record)[-1]
        path, manifest = manifest_of(record)
        assert entry.state == "approved"
        assert entry.snapshot.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert manifest["record"]["record_sha256"] == entry.record_sha256

    def test_the_hash_is_signed_with_the_entry_and_an_old_entry_signs_as_before(self):
        at = datetime(2026, 12, 16, tzinfo=UTC)
        plain = signoff.Entry(record_sha256="a" * 64, state="approved", by="E", at=at, coverage=2)
        frozen = signoff.Entry(
            record_sha256="a" * 64,
            state="approved",
            by="E",
            at=at,
            coverage=2,
            snapshot=signoff.Frozen(manifest="m.json", sha256="b" * 64),
        )
        assert plain.message() == signing.message(
            record_sha256="a" * 64, state="approved", by="E", at=at, note="", coverage=2
        )
        assert json.loads(frozen.message())["snapshot"] == "b" * 64

    def test_is_refused_with_what_differs_when_the_source_no_longer_gives_the_record(
        self, tmp_path, capsys
    ):
        record = built(tmp_path)
        # The same jobs, with no `processing` facet: what each one states changed.
        assert approve(record, "demo/lineage") == 2
        said = capsys.readouterr().err
        assert "no longer gives ropa.json as it stands" in said
        assert "changed: acme.billing/dunning-weekly, acme.billing/invoices-nightly" in said
        assert entries(record)[-1].state == "for sign-off"
        assert not (tmp_path / "ropa.snapshots").exists()

    def test_an_approval_four_eyes_refuses_leaves_no_snapshot(self, tmp_path):
        record = built(tmp_path)
        assert approve(record, by="Max") == 2
        assert not (tmp_path / "ropa.snapshots").exists()

    @pytest.mark.parametrize("state", ["for sign-off", "published", "draft"])
    def test_only_with_an_approval(self, tmp_path, state, capsys):
        record = built(tmp_path)
        args = ["sign", str(record), "--as", "Erika", "--state", state, "--freeze", DEMO]
        assert main(args) == 2
        assert "use it with --state approved" in capsys.readouterr().err

    def test_documents_to_freeze_need_freeze(self, tmp_path, capsys):
        record = built(tmp_path)
        args = ["sign", str(record), "--as", "Erika", "--state", "approved"]
        assert main([*args, "--activities", ACTIVITIES]) == 2
        assert "use them with --freeze SOURCE" in capsys.readouterr().err

    def test_only_an_art30_record_and_its_deployer_view(self, tmp_path, capsys):
        out = tmp_path / "provenance.json"
        args = ["provenance", DEMO, "--dataset", "invoices", "--out", str(out)]
        assert main([*args, "--config", CONFIG]) == 0
        main(["sign", str(out), "--as", "Max", "--state", "for sign-off"])
        args = ["sign", str(out), "--as", "Erika", "--state", "approved", "--freeze", DEMO]
        assert main(args) == 2
        assert "is not built yet" in capsys.readouterr().err
        assert not (tmp_path / "provenance.snapshots").exists()


class TestReproducing:
    def test_a_frozen_record_states_what_its_approval_covers(self, tmp_path, capsys):
        record = built(tmp_path)
        approve(record)
        capsys.readouterr()
        rebuilt = tmp_path / "rebuilt.json"
        assert main(["reproduce", str(record), "--out", str(rebuilt)]) == 0
        assert "it states what the approval by Erika on" in capsys.readouterr().out
        approved = json.loads(record.read_text(encoding="utf-8"))
        again = json.loads(rebuilt.read_text(encoding="utf-8"))
        assert signoff.digest(again) == signoff.digest(approved)
        # Not byte for byte: the rebuild names the snapshot's files as what it read.
        assert again["scope"]["source"] != approved["scope"]["source"]

    def test_after_the_source_is_gone(self, tmp_path):
        source = tmp_path / "lineage"
        shutil.copytree(DEMO, source)
        record = built(tmp_path, source)
        assert approve(record, source) == 0
        shutil.rmtree(source)
        assert main(["reproduce", str(record)]) == 0

    def test_with_the_reasons_of_a_read_that_skipped_records(self, tmp_path):
        source = tmp_path / "lineage"
        shutil.copytree(DEMO, source)
        (source / "broken.ndjson").write_text('{"eventType": "COMPLETE"}\nnot json\n')
        record = built(tmp_path, source)
        approved = json.loads(record.read_text(encoding="utf-8"))
        assert any("not usable" in r or "could not read" in r for r in approved["reasons"])
        assert approve(record, source) == 0
        _, manifest = manifest_of(record)
        assert manifest["read"] != snapshot.Read().to_json()
        assert main(["reproduce", str(record)]) == 0

    def test_a_deployer_view(self, tmp_path):
        record = built(tmp_path, DEMO, "--view", "deployer", name="deployer.json")
        assert approve(record) == 0
        assert main(["reproduce", str(record)]) == 0

    def test_with_a_tag_export(self, tmp_path):
        source = TAGS_SOURCE
        record = built(tmp_path, source, "--tags", TAGS)
        assert approve(record, source, "--tags", TAGS) == 0
        _, manifest = manifest_of(record)
        assert manifest["inputs"]["tags"] == ["tags/0-databricks-15.4-tags"]
        assert main(["reproduce", str(record)]) == 0

    def test_a_snapshot_file_changed_since_is_named(self, tmp_path, capsys):
        record = built(tmp_path)
        approve(record)
        path, _ = manifest_of(record)
        with (path.parent / "events.ndjson").open("a") as f:
            f.write("{}\n")
        assert main(["reproduce", str(record)]) == 2
        assert "has changed since it was frozen: events.ndjson" in capsys.readouterr().err

    def test_a_manifest_changed_since_is_not_the_one_the_approval_froze(self, tmp_path, capsys):
        record = built(tmp_path)
        approve(record)
        path, manifest = manifest_of(record)
        manifest["events"] += 1
        path.write_text(json.dumps(manifest), encoding="utf-8")
        assert main(["reproduce", str(record)]) == 1
        assert "is not the manifest the approval by Erika" in capsys.readouterr().out

    @pytest.mark.parametrize("fmt", [[], ["--format", "json"]])
    def test_status_lists_the_record_and_not_what_its_snapshot_holds(self, tmp_path, capsys, fmt):
        record = built(tmp_path, TAGS_SOURCE, "--tags", TAGS)
        approve(record, TAGS_SOURCE, "--tags", TAGS)
        capsys.readouterr()
        assert main(["status", str(tmp_path), *fmt]) == 0
        said = capsys.readouterr().out
        assert "passed over" not in said if not fmt else '"passed_over": []' in said
        assert "manifest.json" not in said

    def test_a_record_no_approval_froze_is_a_sentence(self, tmp_path, capsys):
        record = built(tmp_path)
        assert main(["reproduce", str(record)]) == 2
        assert "--freeze SOURCE" in capsys.readouterr().err
