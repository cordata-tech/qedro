"""Text in a workbook is text, whatever it starts with.

openpyxl takes a string that starts with `=` for a formula, and one that spells an
Excel error, such as `#N/A`, for that error. A name in a lineage event can be either,
and a formula shows the reader its result instead of what the event said.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ERROR_CODES

from qedro import signoff, xlsx
from qedro.__main__ import main

AT = datetime(2026, 12, 19, 9, 30, tzinfo=UTC)

#: What a cell holds when it is text: openpyxl reads an inline string back as this.
TEXT = "s"


def _event(lead: str, day: int, purpose: str) -> dict:
    """One run whose every free text starts with *lead*."""
    return {
        "eventType": "COMPLETE",
        "eventTime": f"2026-03-{day:02d}T03:00:00Z",
        "producer": f"{lead}producer",
        "run": {
            "runId": f"{lead}run-{day}",
            "facets": {
                "parent": {
                    "run": {"runId": f"{lead}parent"},
                    "job": {"namespace": f"{lead}dags", "name": "nightly"},
                },
                "tags": {"tags": [{"key": "model_version", "value": f"{lead}model-1"}]},
            },
        },
        "job": {
            "namespace": f"{lead}acme",
            "name": "scored",
            "facets": {
                "processing": {"purpose": f"{lead}{purpose}", "legal_basis": f"{lead}basis"},
                "sourceCodeLocation": {
                    "type": "git",
                    "url": f"{lead}repo",
                    "version": f"{lead}abc123",
                    "branch": f"{lead}main",
                    "path": f"{lead}jobs/scored.py",
                },
            },
        },
        "inputs": [
            {
                "namespace": f"{lead}wh",
                "name": "raw",
                "facets": {
                    "tags": {"tags": [{"key": "data_category", "value": f"{lead}financial"}]}
                },
                "inputFacets": {
                    "dataQualityAssertions": {
                        "assertions": [
                            {
                                "assertion": f"{lead}not_null",
                                "success": False,
                                "column": f"{lead}iban",
                            }
                        ]
                    }
                },
            }
        ],
        "outputs": [{"namespace": f"{lead}wh", "name": f"db.{day}.scores"}],
    }


def _documents(lead: str) -> dict[str, dict]:
    """The documents a user writes, with every free text in them starting with *lead*."""
    return {
        "qedro.json": {
            "controller": {"name": f"{lead}ACME", "contact": f"{lead}dpo@acme.example"},
            "domains": [f"{lead}silent"],
            "references": f"{lead}references.json",
            "checks": f"{lead}checks.json",
            "jobs": {
                f"{lead}acme/*": {
                    "domain": f"{lead}fraud",
                    "recipients": [f"{lead}bureau"],
                    "security_measures": [f"{lead}encrypted"],
                }
            },
        },
        "vocabulary.json": {
            "name": f"{lead}words",
            "terms": {"legal_basis": {"closed": True, "values": {f"{lead}other": "a value"}}},
        },
        "references.json": {
            "name": f"{lead}law",
            "regulation": f"{lead}Regulation",
            "source": f"{lead}Journal",
            "references": {"one": {"cite": f"{lead}Art. 1", "text": f"{lead}The wording."}},
            "fields": {"purpose": "one"},
        },
        "checks.json": {
            "name": f"{lead}list",
            "checks": {
                "one": {
                    "says": f"{lead}a retention period is stated",
                    "requirement": "one",
                    "rule": "stated",
                    "fields": ["retention"],
                }
            },
        },
        "activities.json": {
            "activities": {
                f"{lead}payroll": {
                    "purpose": f"{lead}pay",
                    "legal_basis": f"{lead}law",
                    "domain": f"{lead}hr",
                    "model": f"{lead}assistant",
                    "inputs": [f"{lead}staff"],
                    "recipients": [f"{lead}tax office"],
                    "security_measures": [f"{lead}locked"],
                    "note": f"{lead}a note",
                }
            }
        },
        "tags.json": {
            "catalog_name": "db",
            "schema_name": "8",
            "table_name": "scores",
            "tag_name": "retention",
            "tag_value": f"{lead}7y",
        },
        "register.json": {
            "register": {
                f"{lead}acme/scored": {
                    "owner": f"{lead}Erika",
                    "purpose": f"{lead}another purpose",
                    "inputs": [f"{lead}wh/other"],
                }
            }
        },
    }


def _written(where: Path, lead: str, monkeypatch) -> dict[str, Workbook]:
    """Every workbook qedro writes, from inputs where each text starts with *lead*: the
    events, the user's documents, the sign-offs and the names of the files themselves."""
    where.mkdir()
    # Relative names, so that a file's own name is what a cell starts with.
    monkeypatch.chdir(where)
    for name, purpose in (("before", "score"), ("after", "rate")):
        source = Path(f"{lead}{name}")
        source.mkdir()
        events = [_event(lead, 8, purpose), _event(lead, 9, purpose)]
        (source / "e.ndjson").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    for name, content in _documents(lead).items():
        Path(f"{lead}{name}").write_text(json.dumps(content), encoding="utf-8")

    source, config = f"{lead}after", ["--config", f"{lead}qedro.json"]
    dataset = f"{lead}wh/db.8.scores"
    ropa = ["ropa", source, *config, "--vocabulary", f"{lead}vocabulary.json"]
    ropa += ["--activities", f"{lead}activities.json", "--tags", f"{lead}tags.json"]
    projections = {
        "ropa": ropa,
        "deployer": [*ropa, "--view", "deployer"],
        "quality": ["quality", source, *config],
        "provenance": ["provenance", source, "--dataset", dataset, *config],
        "erasure": ["erasure", source, "--dataset", f"{lead}wh/raw", "--since", "2026-03-01"],
    }
    by, note = f"{lead}Erika", f"{lead}read"
    signed = {}
    for name, command in projections.items():
        record = Path(f"{lead}{name}.json")
        assert main([*command, "--out", str(record)]) == 0
        signoff.sign(record, state="for sign-off", by=by, at=AT, note=note)
        if name == "ropa":
            signoff.approve_fields(record, ["all"], by=f"{lead}Max", at=AT, note=note)
        signed[name] = [*command, "--signoff", str(signoff.sidecar(record))]
    earlier = f"{lead}earlier.json"
    assert main(["ropa", f"{lead}before", "--out", earlier]) == 0
    commands = {
        **signed,
        "comparison": ["diff", earlier, f"{lead}ropa.json"],
        "changes": ["diff", earlier, f"{lead}ropa.json", "--as", "changes"],
        "register": ["diff", f"{lead}register.json", f"{lead}ropa.json"],
        "events": ["events", source, "--for", f"{lead}acme/scored"],
    }
    books = {}
    for name, command in commands.items():
        assert main([*command, "--out", f"{name}.xlsx"]) == 0
        books[name] = load_workbook(f"{name}.xlsx")
    return books


def _cells(book: Workbook) -> dict[tuple[str, str], object]:
    return {
        (sheet.title, cell.coordinate): cell
        for sheet in book.worksheets
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    }


def _saved_and_read(*texts: str) -> list:
    """*texts* down the first column of a sheet no projection has, as a reader gets them."""
    book = Workbook()
    sheet = book.create_sheet("Added later")
    for row, text in enumerate(texts, start=1):
        sheet.cell(row=row, column=1, value=text)
    read = load_workbook(BytesIO(xlsx._saved(book)))["Added later"]
    return [read.cell(row=row, column=1) for row in range(1, len(texts) + 1)]


@pytest.fixture
def equals_and_plain(tmp_path, monkeypatch):
    """The same workbooks twice: from texts that start with `=`, and with `>`, the
    character that sorts next to it and that no spreadsheet program gives a meaning."""
    return (
        _written(tmp_path / "equals", "=", monkeypatch),
        _written(tmp_path / "plain", ">", monkeypatch),
    )


def test_no_workbook_holds_a_formula_when_every_text_it_is_given_starts_with_equals(
    equals_and_plain,
):
    equals, _ = equals_and_plain
    for name, book in equals.items():
        cells = _cells(book)
        assert {k for k, c in cells.items() if c.data_type in ("f", "e")} == set(), name
        # The inputs did reach the cells, so the line above had something to find.
        assert any(str(c.value).startswith("=") for c in cells.values()), name


def test_each_text_that_starts_with_equals_reads_back_as_it_went_in(equals_and_plain):
    equals, plain = equals_and_plain
    assert sorted(equals) == sorted(plain) and len(equals) == 9
    for name in equals:
        # `>` texts were never at risk, so apart from that character they say what each
        # cell should hold, on every sheet.
        ours = {k: str(c.value).replace(">", "=") for k, c in _cells(equals[name]).items()}
        theirs = {k: str(c.value).replace(">", "=") for k, c in _cells(plain[name]).items()}
        assert ours == theirs, name


def test_the_users_documents_and_the_sign_off_reach_the_art_30_workbook_as_text(
    equals_and_plain,
):
    # Each is a way in of its own; a set of inputs that lost one would prove less.
    equals, _ = equals_and_plain
    starts = {str(c.value) for c in _cells(equals["ropa"]).values()}
    for said in (
        "=ACME",  # qedro.yaml
        "=words",  # the vocabulary
        "=Art. 1",  # the references document
        "=a retention period is stated",  # the checks document
        "=payroll",  # a declared activity
        "=7y (tag export)",  # a catalog's tag export
        "=Max",  # a sign-off entry
        "=after",  # a file's name
    ):
        assert any(s.startswith(said) for s in starts), said


def test_a_sheet_added_later_holds_text_without_its_author_doing_anything():
    texts = ["=1+1", "=", "==", '=HYPERLINK("x")', "=a\nb", " =1+1", "+1", "-1", "@a", "'=1", "1"]
    cells = _saved_and_read(*texts)
    assert [c.value for c in cells] == texts
    assert {c.data_type for c in cells} == {TEXT}


@pytest.mark.parametrize("text", ERROR_CODES)
def test_a_name_that_spells_an_excel_error_is_stored_as_text(text):
    (cell,) = _saved_and_read(text)
    assert (cell.value, cell.data_type) == (text, TEXT)


def test_editing_a_text_that_starts_with_equals_is_asked_to_keep_it_text():
    # `quotePrefix` is Excel's own mark for it. Only on the cells that need one: the
    # mark is part of a cell's style, and every other cell keeps the style it had.
    equals, plain = _saved_and_read("=1+1", "plain")
    assert equals.quotePrefix and not plain.quotePrefix


def test_numbers_and_empty_cells_are_left_as_they_were():
    book = Workbook()
    book.active["A1"] = 7
    book.active["C1"] = "=1+1"
    sheet = load_workbook(BytesIO(xlsx._saved(book))).active
    assert (sheet["A1"].value, sheet["A1"].data_type) == (7, "n")
    assert sheet["B1"].value is None


#: The namespace of a worksheet's XML.
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def test_the_file_itself_holds_each_such_text_as_an_inline_string():
    # openpyxl reads a cell typed `str`, which is what a formula's result is, as text
    # too, so the XML is what says how a spreadsheet program will take the cell.
    texts = ["=1+1", '=HYPERLINK("x")', "#N/A", "plain"]
    book = Workbook()
    for row, text in enumerate(texts, start=1):
        book.active.cell(row=row, column=1, value=text)
    with ZipFile(BytesIO(xlsx._saved(book))) as parts:
        sheet = fromstring(parts.read("xl/worksheets/sheet1.xml"))
    cells = [
        (c.get("t"), c.findtext(f"{MAIN}is/{MAIN}t"), c.find(f"{MAIN}f"))
        for c in sheet.iter(f"{MAIN}c")
    ]
    assert cells == [("inlineStr", text, None) for text in texts]


def test_a_workbook_with_no_such_text_is_the_file_it_was(monkeypatch):
    def written() -> bytes:
        book = Workbook()
        # With empty cells between and before these, which are not to be written.
        book.active["B2"], book.active["D5"] = "plain", 7
        return xlsx._saved(book)

    now = written()
    monkeypatch.setattr(xlsx, "_text_as_text", lambda book: None)
    assert now == written()


#: Run in a process of its own: openpyxl decides how to write XML when it is imported.
SAVE_AND_HASH = """
import hashlib
import openpyxl
from qedro import xlsx
book = openpyxl.Workbook()
book.active["A1"], book.active["A2"], book.active["A3"] = "=1+1", "#N/A", "plain"
print(openpyxl.LXML, hashlib.sha256(xlsx._saved(book)).hexdigest())
"""


def test_a_workbook_with_such_a_text_is_the_same_bytes_with_and_without_lxml():
    def run(lxml: bool) -> list[str]:
        env = {**os.environ, "OPENPYXL_LXML": str(lxml)}
        command = [sys.executable, "-c", SAVE_AND_HASH]
        done = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        return done.stdout.split()

    with_lxml, without = run(True), run(False)
    # Without lxml installed, both runs would be the same one and prove nothing.
    assert (with_lxml[0], without[0]) == ("True", "False")
    assert with_lxml[1] == without[1]


def test_every_workbook_is_saved_in_the_one_place_that_makes_its_text_text():
    # A new workbook that called openpyxl's own `save` would be left out, and nothing
    # in its cells would show it until an event started with `=`.
    package = Path(xlsx.__file__).parent
    trees = {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in package.rglob("*.py")}
    importing = {
        name
        for name, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom | ast.Import)
        and "openpyxl" in (getattr(node, "module", None) or node.names[0].name)
    }
    assert importing == {"xlsx.py"}
    saving = {
        # mutmut keeps every variant of a function in the file, each under a name such as
        # `x__saved__mutmut_3`. They stand for the function they were made from.
        re.sub(r"^x_(.+)__mutmut_(?:orig|\d+)$", r"\1", function.name)
        for function in ast.walk(trees["xlsx.py"])
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute) and node.attr == "save"
    }
    assert saving == {"_saved"}
