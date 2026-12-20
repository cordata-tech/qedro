"""A record says what it is in words, and a regenerated version says which record it
would replace (#99), so a reader such as the console need not work either out from a
file name."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from io import BytesIO

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from qedro import render, signoff
from qedro.__main__ import main

from .as_text import as_text
from .test_render import PROJECTIONS, formats_for

RECORD = ["ropa", "demo/lineage-declared", "--config", "demo/qedro.yaml"]


def written(path) -> dict:
    assert main([*RECORD, "--out", str(path)]) == 0
    return json.loads(path.read_text())


class TestTheTitle:
    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_every_projection_names_itself_with_its_heading_and_period(self, projection):
        record = PROJECTIONS[projection]()
        title = json.loads(render.json(record))["record"]["title"]
        heading = render.text(record).splitlines()[0]
        since, until = record.scope.since, record.scope.until
        period = ""
        if since and until and since.date() == until.date():
            period = f", {since:%Y-%m-%d}"
        elif since and until:
            period = f", {since:%Y-%m-%d} to {until:%Y-%m-%d}"
        elif since or until:
            period = f", from {since:%Y-%m-%d}" if since else f", until {until:%Y-%m-%d}"
        assert title == heading + period

    def test_the_art30_record_is_named_by_its_controller(self, tmp_path):
        title = written(tmp_path / "ropa.json")["record"]["title"]
        assert title.startswith("Record of processing activities — ACME Finanz GmbH, ")

    @pytest.mark.parametrize(
        ("since", "until", "period"),
        [
            (datetime(2026, 7, 6, 1, 30, tzinfo=UTC), None, ", from 2026-07-06"),
            (None, datetime(2026, 7, 26, tzinfo=UTC), ", until 2026-07-26"),
            (None, None, ""),
            (
                datetime(2026, 11, 21, 4, tzinfo=UTC),
                datetime(2026, 11, 21, 6, tzinfo=UTC),
                ", 2026-11-21",
            ),
        ],
    )
    def test_an_open_window_is_said_as_open(self, since, until, period):
        record = PROJECTIONS["ropa"]()
        record.scope = dataclasses.replace(record.scope, since=since, until=until)
        title = json.loads(render.json(record))["record"]["title"]
        assert title == render.text(record).splitlines()[0] + period

    def test_a_comparison_carries_no_record_title(self, tmp_path):
        before, after = tmp_path / "a.json", tmp_path / "b.json"
        written(before)
        written(after)
        out = tmp_path / "diff.json"
        main(["diff", str(before), str(after), "--format", "json", "--out", str(out)])
        assert "record" not in json.loads(out.read_text())


#: Every projection with each document format it has, so a projection that gains a
#: PDF is covered here the day its renderer is registered (#37).
DOCUMENTS = [
    (projection, fmt)
    for projection, make in sorted(PROJECTIONS.items())
    for fmt in ("pdf", "xlsx")
    if fmt in formats_for(type(make()))
]


class TestEveryDocumentPrintsTheTitle:
    """#101: the PDF and the workbook name the record as its JSON does, so a reader
    handed either can match it with the record the console shows."""

    @pytest.mark.parametrize(("projection", "fmt"), DOCUMENTS)
    def test_the_document_opens_with_the_title_and_files_under_it(self, projection, fmt):
        record = PROJECTIONS[projection]()
        title = json.loads(render.json(record))["record"]["title"]
        rendered = render.FORMATS[fmt](record)
        if fmt == "xlsx":
            book = load_workbook(BytesIO(rendered))
            assert book.worksheets[0]["A1"].value == title
            assert book.properties.title == title
        else:
            assert title in as_text(rendered)
            assert PdfReader(BytesIO(rendered)).metadata.title == title


class TestWhichVersion:
    def test_a_record_in_its_own_file_replaces_nothing(self, tmp_path):
        assert written(tmp_path / "fraud.json")["record"]["replaces"] is None

    def test_a_next_version_names_the_record_it_would_replace(self, tmp_path):
        assert written(tmp_path / "fraud.next.json")["record"]["replaces"] == "fraud.json"

    def test_a_record_printed_rather_than_written_says_nothing_about_a_file(self, capsys):
        capsys.readouterr()
        assert main([*RECORD, "--format", "json"]) in (0, 1)
        out = capsys.readouterr().out
        assert "replaces" not in json.loads(out[out.index("{") :])["record"]

    def test_regenerate_writes_a_next_version_naming_the_record_it_replaces(self, tmp_path):
        signed = tmp_path / "fraud.json"
        written(signed)
        signoff.sign(signed, by="A Person", state="for sign-off", at=datetime.now(UTC))
        signoff.sign(signed, by="Another Person", state="approved", at=datetime.now(UTC))
        args = ["status", str(tmp_path), "--against", "demo/lineage", "--config"]
        assert main([*args, "demo/qedro.yaml", "--regenerate", "--as", "Laszlo"]) == 0
        target = signoff.next_version(signed)
        assert json.loads(target.read_text())["record"]["replaces"] == "fraud.json"
        [*_, entry] = signoff.load(signoff.sidecar(target)).entries
        assert entry.state == "for sign-off"


class TestNothingReopens:
    def test_an_approval_holds_for_the_record_rebuilt_with_its_name(self, tmp_path):
        path = tmp_path / "fraud.json"
        written(path)
        signoff.sign(path, by="A Person", state="for sign-off", at=datetime.now(UTC))
        signoff.sign(path, by="Another Person", state="approved", at=datetime.now(UTC))
        sidecar = signoff.sidecar(path)
        rebuilt = tmp_path / "rebuilt.json"
        main([*RECORD, "--signoff", str(sidecar), "--out", str(rebuilt)])
        assert json.loads(rebuilt.read_text())["signoff"]["state"] == "approved"

    def test_the_same_events_name_a_next_version_the_same_as_the_record(self, tmp_path):
        path = tmp_path / "fraud.json"
        written(path)
        signoff.sign(path, by="A Person", state="for sign-off", at=datetime.now(UTC))
        signoff.sign(path, by="Another Person", state="approved", at=datetime.now(UTC))
        upcoming = written(tmp_path / "fraud.next.json")
        assert signoff.standing_of(upcoming, signoff.sidecar(path)).state == "approved"

    def test_the_same_events_give_the_same_bytes(self, tmp_path):
        first, second = tmp_path / "one" / "fraud.json", tmp_path / "two" / "fraud.json"
        for path in (first, second):
            path.parent.mkdir()
            written(path)
        assert first.read_bytes() == second.read_bytes()
