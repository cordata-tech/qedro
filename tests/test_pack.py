"""`qedro pack`: the records a directory holds for one scope, in one archive (#44).

Run over the demo: an approved Art. 30 record with its PDF, a deployer view, an
assertion history, a provenance chain, a comparison, and a JSON file qedro did not
write, in one records directory as `qedro status` reads it.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from qedro.__main__ import main

from .as_text import as_text

CONFIG = "demo/qedro.yaml"
LINEAGE = "demo/lineage-declared"


@pytest.fixture
def records(tmp_path: Path, capsys) -> Path:
    out = tmp_path / "records"
    out.mkdir()
    ropa = str(out / "ropa.json")
    main(["ropa", LINEAGE, "--config", CONFIG, "--out", ropa])
    main(["ropa", LINEAGE, "--config", CONFIG, "--out", str(out / "ropa.pdf")])
    main(["sign", ropa, "--as", "Max Mustermann", "--state", "for sign-off"])
    main(["sign", ropa, "--as", "Erika Mustermann", "--state", "approved"])
    main(["ropa", LINEAGE, "--config", CONFIG, "--view", "deployer", "--out", str(out / "ai.json")])
    main(["quality", LINEAGE, "--config", CONFIG, "--out", str(out / "quality.json")])
    main(
        ["provenance", LINEAGE, "--config", CONFIG, "--out", str(out / "dunning.json"),
         "--dataset", "warehouse/billing_curated.dunning_cases"]
    )  # fmt: skip
    before = tmp_path / "before.json"
    main(["ropa", "demo/lineage", "--config", CONFIG, "--out", str(before)])
    main(["diff", str(before), ropa, "--format", "json", "--out", str(out / "ropa.diff.json")])
    (out / "notes.json").write_text('{"written": "by hand"}')
    capsys.readouterr()
    return out


def pack(capsys, records: Path, *scope: str) -> tuple[int, str, dict, dict[str, bytes]]:
    archive = records.parent / "pack.zip"
    code = main(["pack", str(records), *scope, "--config", CONFIG, "--out", str(archive)])
    printed = capsys.readouterr().out
    with zipfile.ZipFile(archive) as z:
        files = {name: z.read(name) for name in z.namelist()}
    return code, printed, json.loads(files["MANIFEST.json"]), files


class TestWhatAScopeHolds:
    def test_a_domain_takes_the_art30_record_whole_and_names_its_activities_within_it(
        self, records, capsys
    ):
        _, _, manifest, files = pack(capsys, records, "--domain", "crm")
        part = {p["file"]: p for p in manifest["parts"]}["ropa.json"]
        assert part["covers"] == [
            "acme.crm/consent-sync",
            "acme.crm/customers-curated",
            "acme.crm/subject-erasure",
        ]
        # Whole, byte for byte: the record that was signed, not a narrowed copy.
        assert files["ropa.json"] == (records / "ropa.json").read_bytes()
        assert {"ropa.pdf", "ropa.signoff.json"} <= set(files)
        assert part["signoff"].startswith("approved by Erika Mustermann")

    def test_a_chain_goes_in_only_when_the_scope_publishes_its_dataset(self, records, capsys):
        _, _, crm, _ = pack(capsys, records, "--domain", "crm")
        assert "dunning.json" in crm["scope"]["left_out"]
        _, _, billing, _ = pack(capsys, records, "--jobs", "acme.billing/*")
        assert "dunning.json" in [p["file"] for p in billing["parts"]]

    def test_an_ai_use_case_takes_its_deployer_view_and_the_record_holding_its_job(
        self, records, capsys
    ):
        _, _, manifest, _ = pack(
            capsys, records, "--use-case", "acme.fraud/transactions-scored-daily"
        )
        parts = {p["file"]: p for p in manifest["parts"]}
        assert parts["ai.json"]["covers"] == ["acme.fraud/transactions-scored-daily"]
        assert parts["ropa.json"]["covers"] == ["acme.fraud/transactions-scored-daily"]

    def test_a_use_case_no_deployer_view_lists_is_refused_with_the_ones_there(
        self, records, capsys
    ):
        code = main(["pack", str(records), "--use-case", "acme.crm/consent-sync",
                     "--out", str(records.parent / "x.zip")])  # fmt: skip
        assert code != 0
        assert "acme.fraud/transactions-scored-daily" in capsys.readouterr().err

    def test_a_comparison_goes_with_the_record_it_compares(self, records, capsys):
        _, _, manifest, _ = pack(capsys, records, "--domain", "crm")
        parts = {p["file"]: p for p in manifest["parts"]}
        assert parts["ropa.diff.json"]["covers"] == ["ropa.json"]

    def test_a_json_file_qedro_did_not_write_is_counted_not_packed(self, records, capsys):
        _, _, manifest, files = pack(capsys, records)
        assert "notes.json" not in files
        assert manifest["scope"]["passed_over"] == 1
        assert "1 JSON file passed over" in manifest["scope"]["statement"]


class TestTheManifest:
    def test_every_hash_matches_its_file(self, records, capsys):
        _, _, manifest, files = pack(capsys, records)
        assert {f["path"] for f in manifest["files"]} == set(files) - {"MANIFEST.json"}
        for entry in manifest["files"]:
            data = files[entry["path"]]
            assert entry["sha256"] == hashlib.sha256(data).hexdigest()
            assert entry["bytes"] == len(data)

    def test_the_same_directory_gives_the_same_archive_bytes(self, records, capsys):
        pack(capsys, records, "--domain", "billing")
        first = (records.parent / "pack.zip").read_bytes()
        pack(capsys, records, "--domain", "billing")
        assert (records.parent / "pack.zip").read_bytes() == first
        with zipfile.ZipFile(io.BytesIO(first)) as z:
            assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}

    def test_it_states_its_own_scope(self, records, capsys):
        _, printed, manifest, _ = pack(capsys, records, "--domain", "crm")
        statement = manifest["scope"]["statement"]
        # The record and its comparison; the demo checks no crm dataset, so the
        # assertion history, the chain and the deployer view stay out and are counted.
        assert statement == (
            f"2 records from {records}, for the crm domain; 3 other records there left "
            "out; 1 JSON file passed over as not records qedro wrote."
        )
        assert statement in printed


class TestNoMarkOfItsOwn:
    def test_the_manifest_has_no_verdict_of_its_own(self, records, capsys):
        _, _, manifest, _ = pack(capsys, records)
        assert "complete" not in manifest
        assert "has no mark of its own" in manifest["caveat"]
        assert {p["complete"] for p in manifest["parts"]} == {True, False}

    def test_the_summary_page_lists_each_parts_verdict_rather_than_one(self, records, capsys):
        _, _, manifest, files = pack(capsys, records)
        text = as_text(files["README.pdf"])
        assert "has no mark of its own" in text
        for part in manifest["parts"]:
            assert part["file"] in text
        verdicts = text.count("mark earned") + text.count("mark withheld")
        assert verdicts == len(manifest["parts"])


def test_an_archive_not_named_zip_is_refused(records, capsys):
    code = main(["pack", str(records), "--out", str(records.parent / "pack.tar")])
    assert code != 0
    assert "ZIP" in capsys.readouterr().err


def test_without_the_pdf_extra_the_summary_is_markdown_and_still_lists_each_verdict(
    records, capsys, monkeypatch
):
    from qedro import render
    from qedro.errors import UsageError

    def missing():
        raise UsageError("PDF output needs an optional dependency")

    monkeypatch.setattr(render, "_pdf_module", missing)
    _, _, manifest, files = pack(capsys, records)
    assert manifest["summary"] == "README.md"
    assert "README.pdf" not in files
    text = files["README.md"].decode()
    assert "has no mark of its own" in text
    assert text.count("mark earned") + text.count("mark withheld") == len(manifest["parts"])
