"""A workbook is the same bytes whenever it is written (#100).

A workbook is a ZIP, and openpyxl stamps the time of writing into two places:
each entry's date, which the ZIP format keeps to two seconds, and the `created`
and `modified` document properties. Two renders of the same record a few seconds
apart then differ in bytes although every cell is the same, and `qedro pack`
hashes those bytes into its manifest.
"""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

from qedro import ZIP_EPOCH, render
from qedro.__main__ import main

from .as_text import as_text
from .test_render import PROJECTIONS

CONFIG, ACTIVITIES = "demo/qedro.yaml", "demo/activities.yaml"
DECLARED, LINEAGE = "demo/lineage-declared", "demo/lineage"
INVOICES = "acme.billing/invoices-nightly"


def written(where: Path) -> dict[str, bytes]:
    """Every kind of workbook qedro writes, once each, into *where*.

    The two records a comparison reads are written once, beside it: a comparison
    names the files it compared, so a second pair elsewhere would differ by path.
    """
    books = {name: render.FORMATS["xlsx"](make()) for name, make in PROJECTIONS.items()}
    where.mkdir(exist_ok=True)
    before, after = where.parent / "before.json", where.parent / "after.json"
    for out, source in ((before, DECLARED), (after, LINEAGE)):
        if not out.exists():
            args = ["ropa", source, "--config", CONFIG, "--activities", ACTIVITIES]
            assert main([*args, "--out", str(out)]) == 0
    commands = {
        "comparison": ["diff", str(before), str(after)],
        "changes": ["diff", str(before), str(after), "--as", "changes"],
        "events": ["events", DECLARED, "--for", INVOICES],
    }
    for name, command in commands.items():
        out = where / f"{name}.xlsx"
        assert main([*command, "--out", str(out)]) == 0
        books[name] = out.read_bytes()
    return books


def test_every_workbook_is_the_same_bytes_seconds_later(tmp_path):
    first = written(tmp_path / "first")
    # Past the ZIP format's two-second resolution, so the clock would show.
    time.sleep(2.1)
    second = written(tmp_path / "second")
    assert sorted(first) == sorted(second) and len(first) == 8
    differ = [name for name in first if first[name] != second[name]]
    assert differ == []


def test_no_workbook_carries_the_time_it_was_written(tmp_path):
    for name, book in written(tmp_path).items():
        with zipfile.ZipFile(io.BytesIO(book)) as archive:
            dates = {info.date_time for info in archive.infolist()}
            core = archive.read("docProps/core.xml").decode("utf-8")
        assert dates == {ZIP_EPOCH}, name
        # No date the workbook could claim to have been made on: the same record
        # gives the same file, so it has none to state.
        assert "dcterms:created" not in core and "dcterms:modified" not in core, name
        assert "<dc:creator>qedro</dc:creator>" in core, name


def test_the_cells_are_read_as_before(tmp_path):
    # Rewriting the archive keeps every part, so openpyxl and as_text read it.
    for name, book in written(tmp_path).items():
        assert as_text(book).strip(), name
