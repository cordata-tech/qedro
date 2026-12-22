"""Every PDF qedro writes is tagged, so a screen reader reads its structure (#92).

Read back with pypdf: the structure tree, the text inside each tagged piece, and
what the catalog says. veraPDF checks the same files against PDF/UA-1 where it is
installed, and CI installs it, because the tree below can look right to these
tests and still break a rule only the checker knows.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader
from pypdf.generic import IndirectObject

from qedro import __version__, config, erasure, render
from qedro.__main__ import main

from .test_erasure import ERASED, at
from .test_erasure import event as erasure_event
from .test_render import (
    deployer_earned,
    deployer_record,
    erasure_earned,
    erasure_record,
    provenance_record,
    provenance_signed,
    quality_failing,
    quality_record,
    ropa_record,
)

DEMO = ["demo/lineage-declared", "--config", "demo/qedro.yaml"]


@dataclass
class Node:
    kind: str
    text: str = ""
    page: int | None = None
    alt: str | None = None
    scope: str | None = None
    children: list[Node] = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def of(self, kind: str) -> list[Node]:
        return [n for n in self.walk() if n.kind == kind]


UNTAGGED = -1


def _marked_text(reader: PdfReader, index: int, *, runs: bool = False) -> dict[int, Any]:
    """The text drawn inside each MCID on one page, and under -1 what is drawn outside
    one: joined, or with *runs* as the separate runs of text the page draws."""
    out: dict[int, list[str]] = {}
    current: list[int] = [UNTAGGED]

    def before(op, args, cm, tm):
        if op == b"BDC" and len(args) > 1 and "/MCID" in args[1]:
            current[0] = int(args[1]["/MCID"])
        elif op == b"EMC":
            current[0] = UNTAGGED

    def text(t, cm, tm, font, size):
        if t.strip():
            out.setdefault(current[0], []).append(t.strip())

    reader.pages[index].extract_text(visitor_operand_before=before, visitor_text=text)
    return out if runs else {k: " ".join(v) for k, v in out.items()}


def structure(pdf: bytes) -> Node:
    reader = PdfReader(BytesIO(pdf))
    pages = {p.indirect_reference.idnum: i for i, p in enumerate(reader.pages)}
    texts: dict[int, dict[int, str]] = {}

    def read(obj) -> Node:
        if isinstance(obj, IndirectObject):
            obj = obj.get_object()
        attributes = obj.get("/A")
        node = Node(
            str(obj["/S"])[1:],
            alt=obj.get("/Alt"),
            scope=str(attributes["/Scope"])[1:] if attributes else None,
        )
        k = obj.get("/K")
        if isinstance(k, int):
            node.page = pages[obj.raw_get("/Pg").idnum]
            if node.page not in texts:
                texts[node.page] = _marked_text(reader, node.page)
            node.text = texts[node.page].get(k, "")
        else:
            node.children = [read(c) for c in (k if isinstance(k, list) else [k])]
        return node

    return read(reader.trailer["/Root"]["/StructTreeRoot"]["/K"])


def long_erasure():
    """Seventy descendants: a table that runs over several pages."""
    events = [
        erasure_event(f"job{i}", reads=[ERASED], writes=[f"wh/derived.table_{i:03}"], day=10)
        for i in range(70)
    ]
    return erasure.build(
        events, dataset=ERASED, config=config.parse("controller: ACME\n"), since=at(1)
    )


def reviewed(tmp_path: Path) -> bytes:
    """The demo record signed field by field, so its PDF has the field review table."""
    record = str(tmp_path / "ropa.json")
    main(["ropa", *DEMO, "--out", record])
    main(["sign", record, "--as", "Max Mustermann", "--field", "acme.fraud/transactions-scored-daily:recipients"])  # fmt: skip
    out = tmp_path / "reviewed.pdf"
    main(["ropa", *DEMO, "--signoff", str(tmp_path / "ropa.signoff.json"), "--out", str(out)])
    return out.read_bytes()


def pack(tmp_path: Path) -> bytes:
    records = tmp_path / "records"
    records.mkdir()
    main(["ropa", *DEMO, "--out", str(records / "ropa.json")])
    archive = tmp_path / "pack.zip"
    main(["pack", str(records), "--domain", "fraud", "--config", "demo/qedro.yaml", "--out", str(archive)])  # fmt: skip
    with zipfile.ZipFile(archive) as z:
        return z.read("README.pdf")


#: One of each PDF qedro writes, and the shapes that stress the tagging: a split
#: table, the mark earned, a signed record's field review, a pack's summary page.
SAMPLES = {
    "ropa": lambda _: render.pdf(ropa_record()),
    "provenance": lambda _: render.pdf(provenance_record()),
    "provenance signed": lambda _: render.pdf(provenance_signed()),
    "erasure": lambda _: render.pdf(erasure_record()),
    "erasure earned": lambda _: render.pdf(erasure_earned()),
    "erasure over several pages": lambda _: render.pdf(long_erasure()),
    "deployer view": lambda _: render.pdf(deployer_record()),
    "deployer view earned": lambda _: render.pdf(deployer_earned()),
    "quality": lambda _: render.pdf(quality_record()),
    "quality earned with a failed expectation": lambda _: render.pdf(quality_failing()),
    "demo ropa with its field review": reviewed,
    "evidence pack": pack,
}


def _verapdf() -> list[str] | None:
    command = os.environ.get("QEDRO_VERAPDF") or shutil.which("verapdf")
    return [command] if command else None


#: The two standards every PDF claims, as veraPDF names them: PDF/UA-1 for a screen
#: reader (#92) and PDF/A-2a for an archive (#102).
@pytest.mark.parametrize("flavour", ["ua1", "2a"])
@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_every_pdf_passes_the_checker(name, flavour, tmp_path, capsys):
    verapdf = _verapdf()
    if verapdf is None:
        if os.environ.get("QEDRO_VERAPDF_REQUIRED"):
            pytest.fail("veraPDF is required here (QEDRO_VERAPDF_REQUIRED) and was not found")
        pytest.skip("veraPDF is not installed; CI runs this")
    path = tmp_path / "sample.pdf"
    path.write_bytes(SAMPLES[name](tmp_path))
    capsys.readouterr()
    result = subprocess.run(
        [*verapdf, "--flavour", flavour, "--format", "text", "--verbose", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.startswith("PASS "), result.stdout + result.stderr


class TestWhatAnArchiveAsksFor:
    """PDF/A-2a (#102), as far as pypdf can read it where veraPDF is not installed."""

    def test_the_metadata_claims_both_standards_and_declares_the_one_pdf_a_does_not_know(self):
        root = PdfReader(BytesIO(render.pdf(ropa_record()))).trailer["/Root"]
        xmp = root["/Metadata"].get_data().decode()
        assert "<pdfaid:part>2</pdfaid:part>" in xmp
        assert "<pdfaid:conformance>A</pdfaid:conformance>" in xmp
        assert "<pdfuaid:part>1</pdfuaid:part>" in xmp
        assert "<pdfaSchema:prefix>pdfuaid</pdfaSchema:prefix>" in xmp

    def test_the_colours_name_the_profile_they_are_meant_in(self):
        root = PdfReader(BytesIO(render.pdf(ropa_record()))).trailer["/Root"]
        (intent,) = root["/OutputIntents"]
        intent = intent.get_object()
        assert intent["/S"] == "/GTS_PDFA1"
        profile = intent["/DestOutputProfile"].get_object()
        assert profile["/N"] == 3
        data = profile.get_data()
        assert int.from_bytes(data[:4], "big") == len(data)
        assert data[36:40] == b"acsp"

    def test_the_line_ending_an_archive_needs_stays_out_of_other_reportlab_documents(self):
        # qedro changes its own document's streams, never reportlab's class: another
        # program in the same process still writes what reportlab writes.
        from reportlab.pdfbase.pdfdoc import PDFDocument, PDFStream

        before = PDFStream.format, PDFDocument.Reference
        pdf = render.pdf(ropa_record())
        assert (PDFStream.format, PDFDocument.Reference) == before
        assert pdf.count(b"endstream") == pdf.count(b"\nendstream")


class TestWhatAScreenReaderReads:
    def test_the_title_is_the_one_first_level_heading_and_each_section_a_second(self):
        tree = structure(render.pdf(erasure_record()))
        assert [n.text for n in tree.of("H1")] == [f"Erasure of {ERASED}"]
        assert [n.text for n in tree.of("H2")] == [
            "What descends from it, and whether the erasure reached it",
            "Descendants",
            "Scope of this record",
        ]

    def test_the_reasons_a_record_is_not_a_proof_are_one_list(self):
        record = provenance_record()
        assert len(record.completeness.reasons) == 2
        lists = structure(render.pdf(record)).of("L")
        assert len(lists) == 1
        items = [li.children[0] for li in lists[0].children]
        assert [i.kind for i in items] == ["LBody", "LBody"]
        assert [i.text.startswith("• ") for i in items] == [True, True]

    def test_the_verdict_is_read_before_the_mark_that_finishes_it(self):
        tree = structure(render.pdf(erasure_earned()))
        kinds = [(n.kind, n.text or n.alt) for n in tree.children[:3]]
        assert kinds[1] == ("P", "Every descendant was written after the emitted drop.")
        assert kinds[2] == ("Figure", "∎, the end-of-proof mark")

    def test_a_table_says_which_cells_head_its_columns_and_which_head_its_rows(self):
        tables = structure(render.pdf(erasure_record())).of("Table")
        descendants, scope = tables
        header, row = descendants.children[:2]
        assert [(c.kind, c.scope, c.text) for c in header.children] == [
            ("TH", "Column", "Descendant, and the job that derived it"),
            ("TH", "Column", "Depth"),
            ("TH", "Column", "State"),
        ]
        assert [c.kind for c in row.children] == ["TD", "TD", "TD"]
        assert [(c.kind, c.scope) for c in scope.children[0].children] == [
            ("TH", "Row"),
            ("TD", None),
        ]
        assert scope.children[0].children[0].text == "Source"

    def test_a_table_over_several_pages_is_one_table_whose_header_is_read_once(self):
        tree = structure(render.pdf(long_erasure()))
        descendants = tree.of("Table")[0]
        rows = descendants.children
        assert len(rows) == 71  # the header, then all seventy
        assert {c.page for r in rows for c in r.children} == {0, 1, 2, 3}
        assert [c.kind for r in rows for c in r.children].count("TH") == 3
        # The header the later pages repeat for the eye is not read again.
        assert [n.text for n in tree.walk()].count("Depth") == 1

    def test_each_diagram_is_a_figure_whose_text_says_what_it_shows_and_where_to_read_it(self):
        figures = structure(render.pdf(erasure_record())).of("Figure")
        assert [f.alt for f in figures] == [
            (
                f"Diagram of {ERASED} and the 1 dataset derived from it, each box giving its "
                "state. The Descendants table lists the same datasets."
            )
        ]
        steps = structure(render.pdf(provenance_record())).of("Figure")
        assert "The Steps table lists the same steps" in (steps[-1].alt or "")

    def test_the_footer_and_the_page_one_wordmark_are_left_for_the_reader_to_skip(self):
        tree = structure(render.pdf(erasure_record()))
        texts = " ".join(n.text for n in tree.walk())
        assert "page 1" not in texts
        assert "QEDR" not in texts
        # …but still on the page for the eye.
        assert "page 1" in PdfReader(BytesIO(render.pdf(erasure_record()))).pages[0].extract_text()

    @pytest.mark.parametrize("name", sorted(SAMPLES))
    def test_no_text_is_hidden_from_a_screen_reader_but_the_footer_wordmark_and_repeated_headers(
        self, name, tmp_path, capsys
    ):
        # Whatever is drawn outside a tagged piece is an artifact, which a screen
        # reader skips and veraPDF accepts. A paragraph added later without a tag
        # would vanish for that reader and pass the checker, so this catches it.
        pdf = SAMPLES[name](tmp_path)
        capsys.readouterr()
        reader = PdfReader(BytesIO(pdf))
        # A header a later page repeats for the eye, which the reader already had.
        headers = " | ".join(n.text for n in structure(pdf).of("TH") if n.scope == "Column")
        for index in range(len(reader.pages)):
            hidden = [
                run
                for run in _marked_text(reader, index, runs=True).get(UNTAGGED, [])
                if run != "QEDR"
                and run != f"page {index + 1}"
                and not run.startswith(f"{__version__} — ")
                and (index == 0 or run not in headers)
            ]
            assert hidden == [], (name, index + 1)


class TestTheCatalog:
    def test_it_says_the_pdf_is_tagged_shows_its_title_and_claims_pdf_ua_1(self):
        reader = PdfReader(BytesIO(render.pdf(erasure_record())))
        catalog = reader.trailer["/Root"]
        assert bool(catalog["/MarkInfo"]["/Marked"])
        assert bool(catalog["/ViewerPreferences"]["/DisplayDocTitle"])
        xmp = catalog["/Metadata"].get_object().get_data().decode()
        assert "<pdfuaid:part>1</pdfuaid:part>" in xmp
        assert f"Erasure of {ERASED}</rdf:li>" in xmp
        assert all("/StructParents" in page for page in reader.pages)

    def test_the_same_record_still_gives_the_same_bytes(self):
        # The structure is numbered in drawing order and reads no clock.
        assert render.pdf(long_erasure()) == render.pdf(long_erasure())
