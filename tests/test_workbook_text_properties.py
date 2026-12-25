"""Properties of the text in a workbook, over generated texts.

Kept apart from `test_workbook_text.py`, whose examples hold without Hypothesis: a release
branched from 0.58.1 takes that file and not this one, since its `dev` extra has none.

Some texts are never generated, because openpyxl treats them the same with and without
the pass these properties are about: a carriage return reads back as a line feed without
lxml, a control character (and U+FFFE, U+FFFF or a lone surrogate) makes openpyxl raise,
and a text over 32,767 characters is cut.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ERROR_CODES

from qedro import ZIP_EPOCH, xlsx
from qedro.__main__ import main

#: Control characters but tab and line feed, which openpyxl refuses or does not keep.
NOT_GENERATED = "".join(chr(n) for n in range(32) if chr(n) not in "\t\n") + "\ufffe\uffff"

CHARACTERS = st.one_of(
    st.characters(exclude_categories=("Cs",), exclude_characters=NOT_GENERATED),
    # What a spreadsheet program may give a meaning, so that generated texts hold it often.
    st.sampled_from("=+-@'\"#!?/_(){}:,;. \t\n"),
)

TEXTS = st.one_of(
    st.text(CHARACTERS, max_size=20),
    st.text(CHARACTERS, max_size=20).map("={}".format),
    st.sampled_from(ERROR_CODES),
    st.sampled_from(
        [
            "=",
            "==",
            "=1+1",
            "=#N/A",
            "=\n1",
            "=\t1",
            " =1",
            "\t=1",
            "\n=1",
            "#N/A ",
            "#n/a",
            "'=1",
            "+1",
            "-1",
            "@SUM(1)",
            "{=1}",
            "_x003D_1",
            '=HYPERLINK("http://x","y")',
            "<a>&amp;",
            "=<a>&]]>",
        ]
    ),
)

#: A number, a truth value or nothing, beside the texts: these are to stay what they were.
VALUES = st.one_of(TEXTS, st.integers(-(10**6), 10**6), st.booleans(), st.none())

#: Which of three sheets, which row, which column.
PLACES = st.tuples(st.integers(0, 2), st.integers(1, 30), st.integers(1, 8))
CELLS = st.dictionaries(PLACES, VALUES, max_size=20)

SHEETS = ("Sheet", "Added", "Added later")


def _book(cells: dict) -> Workbook:
    """Three sheets no projection has, holding *cells*."""
    book = Workbook()
    sheets = [book.active, book.create_sheet(SHEETS[1]), book.create_sheet(SHEETS[2])]
    for (sheet, row, column), value in cells.items():
        sheets[sheet].cell(row=row, column=column, value=value)
    return book


def _read(data: bytes) -> dict:
    """Every cell of the workbook in *data* that holds a value, by sheet and place."""
    book = load_workbook(BytesIO(data))
    return {
        (SHEETS.index(sheet.title), cell.row, cell.column): cell
        for sheet in book.worksheets
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    }


@contextmanager
def without_the_pass():
    """Workbooks as they were saved before every text was made text."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(xlsx, "_text_as_text", lambda book: None)
        yield


@settings(deadline=None)
@given(CELLS)
def test_any_text_on_any_sheet_is_stored_as_that_text_and_nothing_else_changes(cells):
    read = _read(xlsx._saved(_book(cells)))
    # An empty string has nothing to show, and openpyxl reads it back as no value.
    expected = {place: value for place, value in cells.items() if value not in (None, "")}
    assert {place: cell.value for place, cell in read.items()} == expected
    for place, value in expected.items():
        cell = read[place]
        assert type(cell.value) is type(value)
        if isinstance(value, str):
            assert cell.data_type == "s", value
            # On the texts openpyxl would have taken for a formula, and on no other.
            assert cell.quotePrefix == (len(value) > 1 and value.startswith("=")), value


def _needs_the_pass(value: object) -> bool:
    return isinstance(value, str) and (value.startswith("=") or value in ERROR_CODES)


@settings(deadline=None)
@given(CELLS)
def test_a_workbook_with_no_such_text_is_the_same_bytes_as_before(cells):
    kept = {place: value for place, value in cells.items() if not _needs_the_pass(value)}
    now = xlsx._saved(_book(kept))
    with without_the_pass():
        before = xlsx._saved(_book(kept))
    assert now == before


@settings(deadline=None, max_examples=20)
@given(CELLS)
def test_each_part_of_the_file_is_stamped_the_same_on_any_computer(cells):
    # `zipfile` would otherwise take the date and the system from when and where the file
    # was written. 3 is Unix. The permissions stay what openpyxl gave each part.
    book = _book(cells)
    opened = BytesIO()
    save = book.save

    def keep(target):
        save(target)
        opened.write(target.getvalue())

    book.save = keep
    written = xlsx._saved(book)
    with ZipFile(opened) as before, ZipFile(BytesIO(written)) as after:
        assert [
            (part.filename, part.date_time, part.create_system, part.external_attr)
            for part in after.infolist()
        ] == [(part.filename, ZIP_EPOCH, 3, part.external_attr) for part in before.infolist()]


#: Reads books as JSON from stdin and prints a hash of each, saved. openpyxl decides how to
#: write XML when it is imported, so each way needs a process of its own.
SAVE_AND_HASH = """
import hashlib, json, sys
import openpyxl
from qedro import xlsx
print(openpyxl.LXML)
for cells in json.load(sys.stdin):
    book = openpyxl.Workbook()
    for row, column, value in cells:
        book.active.cell(row=row, column=column, value=value)
    print(hashlib.sha256(xlsx._saved(book)).hexdigest())
"""


# A text of only spaces or line breaks is written differently without lxml, before the
# pass as well.
SPOKEN = TEXTS.filter(lambda text: not text or text.strip())


@settings(deadline=None, max_examples=8)
@given(st.lists(st.lists(SPOKEN, min_size=1, max_size=12), min_size=1, max_size=25))
def test_any_texts_give_the_same_bytes_with_and_without_lxml(books):
    cells = [[(row, 1, text) for row, text in enumerate(texts, start=1)] for texts in books]

    def run(lxml: bool) -> list[str]:
        done = subprocess.run(
            [sys.executable, "-c", SAVE_AND_HASH],
            env={**os.environ, "OPENPYXL_LXML": str(lxml)},
            input=json.dumps(cells),
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.split()

    with_lxml, without = run(True), run(False)
    # Without lxml installed, both runs would be the same one and prove nothing.
    assert (with_lxml[0], without[0]) == ("True", "False")
    assert with_lxml[1:] == without[1:]


# --- from the events to each projection's workbook --------------------------------

#: The start of a text in an event. The end is a full stop, because qedro strips the space
#: around what a facet says.
STARTS = st.sampled_from(["=", "==", '=HYPERLINK("', "#", "+", "-", "@", "'", "a"])
SAID = st.builds("{}{}.".format, STARTS, st.text(CHARACTERS, max_size=10))
#: As above, or a text that is an Excel error and nothing else.
STATED = st.one_of(SAID, st.sampled_from(ERROR_CODES))
#: A part of a job's or dataset's key: no `/`, which is what joins the two parts.
NAMED = st.builds(
    "{}{}.".format,
    STARTS,
    st.text(st.characters(categories=("L", "N"), include_characters="=+-#!"), max_size=8),
)

TEXT_FIELDS = (
    "producer",
    "run",
    "parent",
    "purpose",
    "purpose_after",
    "basis",
    "model",
    "assertion",
    "column",
    "category",
    "url",
    "version",
    "branch",
    "path",
)
NAME_FIELDS = ("namespace", "job", "warehouse", "source", "target")


@st.composite
def facts(draw) -> dict[str, str]:
    said = {field: draw(STATED) for field in TEXT_FIELDS}
    said |= {field: draw(NAMED) for field in NAME_FIELDS}
    return said


def _event(said: dict, day: int, purpose: str) -> dict:
    return {
        "eventType": "COMPLETE",
        "eventTime": f"2026-03-{day:02d}T03:00:00Z",
        "producer": said["producer"],
        "run": {
            "runId": f"{said['run']}{day}",
            "facets": {
                "parent": {
                    "run": {"runId": said["parent"]},
                    "job": {"namespace": "dags", "name": "nightly"},
                },
                "tags": {"tags": [{"key": "model_version", "value": said["model"]}]},
            },
        },
        "job": {
            "namespace": said["namespace"],
            "name": said["job"],
            "facets": {
                "processing": {"purpose": purpose, "legal_basis": said["basis"]},
                "sourceCodeLocation": {
                    "type": "git",
                    "url": said["url"],
                    "version": said["version"],
                    "branch": said["branch"],
                    "path": said["path"],
                },
            },
        },
        "inputs": [
            {
                "namespace": said["warehouse"],
                "name": said["source"],
                "facets": {"tags": {"tags": [{"key": "data_category", "value": said["category"]}]}},
                "inputFacets": {
                    "dataQualityAssertions": {
                        "assertions": [
                            {
                                "assertion": said["assertion"],
                                "success": False,
                                "column": said["column"],
                            }
                        ]
                    }
                },
            }
        ],
        "outputs": [{"namespace": said["warehouse"], "name": said["target"]}],
    }


def _workbooks(said: dict, order: tuple[int, ...]) -> dict[str, bytes]:
    """Every workbook the events give, read in *order*. The names are relative, because
    a workbook states the name of the source it was read from."""
    job = f"{said['namespace']}/{said['job']}"
    source = f"{said['warehouse']}/{said['source']}"
    target = f"{said['warehouse']}/{said['target']}"
    here = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            for name, purpose in (("before", "purpose"), ("after", "purpose_after")):
                Path(name).mkdir()
                events = [_event(said, day, said[purpose]) for day in (8, 9)]
                lines = "".join(json.dumps(events[i]) + "\n" for i in order)
                Path(name, "events.ndjson").write_text(lines, encoding="utf-8")
                assert main(["ropa", name, "--out", f"{name}.json"]) == 0
            compare = ["diff", "before.json", "after.json"]
            commands = {
                "ropa": ["ropa", "after"],
                "deployer": ["ropa", "after", "--view", "deployer"],
                "quality": ["quality", "after"],
                "provenance": ["provenance", "after", f"--dataset={target}"],
                "erasure": ["erasure", "after", f"--dataset={source}", "--since", "2026-03-01"],
                "events": ["events", "after", f"--for={job}"],
                "comparison": compare,
                "changes": [*compare, "--as", "changes"],
            }
            written = {}
            for name, command in commands.items():
                assert main([*command, "--out", f"{name}.xlsx"]) == 0, name
                written[name] = Path(f"{name}.xlsx").read_bytes()
            return written
        finally:
            os.chdir(here)


def _cells_of(data: bytes) -> list:
    return [
        cell
        for sheet in load_workbook(BytesIO(data)).worksheets
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    ]


@settings(deadline=None, max_examples=40)
@given(facts())
def test_whatever_the_events_say_no_workbook_holds_a_formula_and_it_reads_back(said):
    written = _workbooks(said, (0, 1))
    cells = {name: _cells_of(data) for name, data in written.items()}
    for name, held in cells.items():
        assert [c.value for c in held if c.data_type in ("f", "e")] == [], name
    values = {name: {c.value for c in held} for name, held in cells.items()}
    # Where a workbook shows one thing an event said, alone in its cell, it is that text.
    assert said["purpose_after"] in values["ropa"]
    assert said["basis"] in values["ropa"]
    assert said["assertion"] in values["quality"]
    assert said["column"] in values["quality"]
    assert f"{said['run']}8" in values["events"]
    assert f"dags/nightly ({said['parent']})" in values["events"]
    assert said["producer"] in values["events"]


@settings(deadline=None, max_examples=25)
@given(facts())
def test_the_same_events_in_any_order_give_the_same_workbooks(said):
    assert _workbooks(said, (0, 1)) == _workbooks(said, (1, 0))
