"""A tagged PDF from reportlab, which writes none: the structure a screen reader reads (#92).

reportlab draws a page as one stream of operators and records nothing about
what they mean, so a screen reader is left to read the page as one run of text
in whatever order it was drawn. A tagged PDF adds two things, and this module
writes both:

- **Marked content in the page stream.** Every piece a reader needs is wrapped in
  `/P <</MCID n>> BDC … EMC`, numbered per page, and everything else — the footer,
  the rules between rows, a row's tint, the wordmark — in `/Artifact BMC … EMC`,
  so it is skipped rather than read. A page opens an artifact sequence before its
  footer and keeps one open whenever no tagged piece is being drawn, so anything
  drawn without a tag is an artifact by default rather than untagged.
- **A structure tree** of headings, paragraphs, lists, tables and figures, each
  pointing at the marked content it is made of, and a parent tree pointing back
  from each piece of marked content to its element.

PDF/UA-1 (ISO 14289-1, the accessibility standard for PDF) asks for the rest,
which `TaggedCanvas.save` adds to the catalog: `/MarkInfo`, `/ViewerPreferences`
showing the title rather than the file name, and an XMP metadata packet with the
title and the PDF/UA identification. `pdfa` adds what an archive asks for beyond
that. veraPDF checks the result against both in CI.

Nothing here reads a clock or a random source, so the same flowables give the
same bytes, as `invariant` mode already ensures for the rest of the file.
"""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape

from reportlab.pdfbase.pdfdoc import (
    PDFArray,
    PDFDictionary,
    PDFName,
    PDFObjectReference,
    PDFPage,
    PDFStream,
    PDFString,
    PDFtrue,
)
from reportlab.pdfgen.canvas import Canvas

from . import pdfa


class Element:
    """One node of the structure tree: a kind such as `P` or `TH`, and its contents.

    A leaf holds marked content as `(page, mcid)` pairs; a container holds
    other elements.
    """

    def __init__(
        self,
        kind: str,
        parent: Element | None,
        *,
        alt: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> None:
        self.kind = kind
        self.parent = parent
        self.alt = alt
        self.attributes = attributes or {}
        self.children: list[Element] = []
        self.marked: list[tuple[int, int]] = []
        if parent is not None:
            parent.children.append(self)


class Tags:
    """The structure tree as a document is drawn, and the page stream's marking.

    A tagged piece of content is never nested in another: a paragraph inside a
    table cell is drawn while the cell is open and becomes part of it, so the
    cell is what a reader reaches.
    """

    def __init__(self) -> None:
        self.root = Element("Document", None)
        #: Per page, the element each MCID belongs to, in MCID order.
        self.pages: list[list[Element]] = []
        self.open: Element | None = None
        #: Set while something is drawn only for the eye, so nothing inside it is tagged.
        self.held = False

    def page_begin(self, canvas: Canvas) -> None:
        self.pages.append([])
        canvas.addLiteral("/Artifact BMC")

    def page_end(self, canvas: Canvas) -> None:
        if self.open is not None:  # a flowable never spans pages, but say so if one did
            raise RuntimeError(f"a tagged {self.open.kind} was still open at the end of a page")
        canvas.addLiteral("EMC")

    def container(self, kind: str, parent: Element | None = None, **kw: Any) -> Element:
        return Element(kind, parent or self.root, **kw)

    def begin(
        self,
        canvas: Canvas,
        kind: str,
        *,
        parent: Element | None = None,
        alt: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> bool:
        """Start a tagged piece of content; False when one is already open."""
        if self.open is not None or self.held or not self.pages:
            return False
        if kind == "LI":
            # Consecutive items share one list: L > LI > LBody, the text in LBody.
            last = self.root.children[-1] if self.root.children else None
            lst = last if last is not None and last.kind == "L" else self.container("L")
            parent, kind = self.container("LI", lst), "LBody"
        element = Element(kind, parent or self.root, alt=alt, attributes=attributes)
        page = len(self.pages) - 1
        mcid = len(self.pages[page])
        self.pages[page].append(element)
        element.marked.append((page, mcid))
        canvas.addLiteral(f"EMC /{kind} <</MCID {mcid}>> BDC")
        self.open = element
        return True

    def end(self, canvas: Canvas) -> None:
        canvas.addLiteral("EMC /Artifact BMC")
        self.open = None


class Tagged:
    """Mixed into a flowable: drawn as one tagged piece of content of kind `tag`."""

    tag = "P"
    alt: str | None = None

    def drawOn(self, canvas: Canvas, x: float, y: float, _sW: float = 0) -> None:
        tags: Tags | None = getattr(canvas, "tags", None)
        opened = tags is not None and tags.begin(canvas, self.tag, alt=self.alt)
        super().drawOn(canvas, x, y, _sW)  # type: ignore[misc]
        if opened and tags is not None:
            tags.end(canvas)


class TableTags:
    """A table's rows and cells as `Table` > `TR` > `TH`/`TD`, given to reportlab as
    the table's render callback, which every piece of a split table inherits.

    The header cells are the rows the table repeats on each page. A table split
    across pages stays one `Table` element, so a screen reader announces one
    table of all its rows; the header a later page repeats for the eye is an
    artifact there, since the reader has had it already. With *row_headers*,
    the first cell of every other row heads that row.
    """

    def __init__(self, *, row_headers: bool = False) -> None:
        self.row_headers = row_headers
        self.table: Element | None = None
        self.row: Element | None = None
        self.continued = False
        self.open = False

    def __call__(self, table: Any, event: str, *args: Any) -> None:
        canvas = table.canv
        tags: Tags | None = getattr(canvas, "tags", None)
        if tags is None:
            return
        repeated = table.repeatRows
        headers = set(range(repeated)) if isinstance(repeated, int) else set(repeated)
        if event == "startTable":
            # Each piece of a split table calls back here; only the first makes the table.
            self.continued = self.table is not None
            if self.table is None:
                self.table = tags.container("Table")
        elif event == "startRow":
            if not (self.continued and args[0] in headers):
                self.row = tags.container("TR", self.table)
        elif event == "startCell":
            row, col = args[0], args[1]
            if self.continued and row in headers:
                tags.held = True  # the cell's paragraphs stay artifacts too
                return
            if row in headers:
                kind, scope = "TH", "Column"
            elif self.row_headers and col == 0:
                kind, scope = "TH", "Row"
            else:
                kind, scope = "TD", ""
            attributes = {"O": "Table", "Scope": scope} if scope else None
            self.open = tags.begin(canvas, kind, parent=self.row, attributes=attributes)
        elif event == "endCell":
            tags.held = False
            if self.open:
                tags.end(canvas)
                self.open = False


class LayoutTags:
    """A table used only to place things side by side, tagged as what each column
    holds rather than as a table: `("P", None)` for a sentence, `("Figure", alt)`
    for a drawing."""

    def __init__(self, *columns: tuple[str, str | None]) -> None:
        self.columns = columns

    def __call__(self, table: Any, event: str, *args: Any) -> None:
        canvas = table.canv
        tags: Tags | None = getattr(canvas, "tags", None)
        if tags is None:
            return
        if event == "startCell":
            kind, alt = self.columns[args[1]]
            tags.begin(canvas, kind, alt=alt)
        elif event == "endCell":
            tags.end(canvas)


def _xmp(title: str, lang: str, creator: str) -> bytes:
    """The XMP packet: the title, and that the file claims PDF/UA-1 and PDF/A-2a."""
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '<rdf:Description rdf:about=""'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
        ' xmlns:xmp="http://ns.adobe.com/xap/1.0/"'
        ' xmlns:pdfuaid="http://www.aiim.org/pdfua/ns/id/"'
        f"{pdfa.NAMESPACES}>\n"
        f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{escape(title)}</rdf:li></rdf:Alt></dc:title>\n'
        f"<dc:language><rdf:Bag><rdf:li>{escape(lang)}</rdf:li></rdf:Bag></dc:language>\n"
        f"<xmp:CreatorTool>{escape(creator)}</xmp:CreatorTool>\n"
        "<pdfuaid:part>1</pdfuaid:part>\n"
        f"{pdfa.CLAIM}"
        "</rdf:Description>\n"
        "</rdf:RDF>\n"
        "</x:xmpmeta>\n"
        '<?xpacket end="w"?>'
    ).encode()


class TaggedCanvas(Canvas):
    """A canvas that collects the structure as flowables draw, and writes it on save.

    Pass it to `build(canvasmaker=…)`; the page template's callbacks call
    `tags.page_begin` and `tags.page_end`.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        pdfa.adopt(self._doc)  # type: ignore[attr-defined]
        self.tags = Tags()
        self.lang = kwargs.get("lang") or ""

    def save(self) -> None:
        self._write_structure()
        super().save()

    def _write_structure(self) -> None:
        doc = self._doc  # type: ignore[attr-defined]
        pages = doc.Pages.pages
        if len(pages) != len(self.tags.pages):
            raise RuntimeError(f"{len(pages)} pages drawn, {len(self.tags.pages)} tagged")
        page_refs = [PDFObjectReference(f"Page{i + 1}") for i in range(len(pages))]
        for i, page in enumerate(pages):
            page.__NoDefault__ = [*PDFPage.__NoDefault__, "StructParents", "Tabs"]
            page.StructParents = i
            page.Tabs = PDFName("S")

        refs: dict[int, PDFObjectReference] = {}
        dicts: dict[int, PDFDictionary] = {}

        def register(element: Element) -> None:
            entry = PDFDictionary({"Type": PDFName("StructElem"), "S": PDFName(element.kind)})
            dicts[id(element)] = entry
            refs[id(element)] = doc.Reference(entry)
            for child in element.children:
                register(child)

        register(self.tags.root)
        tree = PDFDictionary({"Type": PDFName("StructTreeRoot")})
        tree_ref = doc.Reference(tree)

        def fill(element: Element) -> None:
            entry = dicts[id(element)]
            entry["P"] = refs[id(element.parent)] if element.parent is not None else tree_ref
            if element.marked:
                (page, mcid), *more = element.marked
                if more:
                    raise RuntimeError("a tagged piece of content spans more than one page")
                entry["Pg"] = page_refs[page]
                entry["K"] = mcid
            else:
                entry["K"] = PDFArray([refs[id(c)] for c in element.children])
            if element.alt is not None:
                entry["Alt"] = PDFString(element.alt)
            if element.attributes:
                entry["A"] = PDFDictionary({k: PDFName(v) for k, v in element.attributes.items()})
            for child in element.children:
                fill(child)

        fill(self.tags.root)
        nums: list[Any] = []
        for i, marked in enumerate(self.tags.pages):
            nums += [i, PDFArray([refs[id(e)] for e in marked])]
        tree["K"] = refs[id(self.tags.root)]
        tree["ParentTree"] = PDFDictionary({"Nums": PDFArray(nums)})
        tree["ParentTreeNextKey"] = len(pages)

        catalog = doc.Catalog
        catalog.StructTreeRoot = tree_ref
        catalog.MarkInfo = PDFDictionary({"Marked": PDFtrue})
        catalog.ViewerPreferences = PDFDictionary({"DisplayDocTitle": PDFtrue})
        info = doc.info
        metadata = PDFStream(
            PDFDictionary({"Type": PDFName("Metadata"), "Subtype": PDFName("XML")}),
            _xmp(info.title, self.lang, info.creator),
            filters=[],
        )
        catalog.Metadata = doc.Reference(metadata)
        pdfa.add_output_intent(doc)
