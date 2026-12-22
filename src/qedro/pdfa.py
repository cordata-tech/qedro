"""What an archive asks of a PDF beyond what a screen reader does: PDF/A-2a (#102).

PDF/A (ISO 19005) is the standard an archive may require so that a file still
renders the same decades later. Part 2, level A is the one that also asks for the
tagged structure `pdftags` already writes. Three things are left, all here:

- **A colour profile.** reportlab writes colours as plain RGB numbers, which mean
  a colour only once the file says which RGB. `srgb_profile` builds the profile
  from sRGB's published constants (IEC 61966-2-1), so qedro ships no third-party
  profile file and no licence for one.
- **Metadata that names the claim**, and that declares the PDF/UA identifier,
  because PDF/A accepts only properties it knows or finds described in the file.
- **A line ending before every `endstream`**, which reportlab leaves out.

PDF/A-2 does not ask for a creation date, so nothing here reads a clock.
"""

from __future__ import annotations

import struct
from functools import cache
from typing import Any

from reportlab.pdfbase.pdfdoc import (
    PDFArray,
    PDFDictionary,
    PDFDocument,
    PDFName,
    PDFStream,
    PDFString,
)

#: sRGB's primaries adapted to D50, the white every ICC profile is stated against.
_D50 = (0.9642, 1.0, 0.8249)
_PRIMARIES = {
    b"rXYZ": (0.4360747, 0.2225045, 0.0139322),
    b"gXYZ": (0.3850649, 0.7168786, 0.0971045),
    b"bXYZ": (0.1430804, 0.0606169, 0.7141733),
}
_CURVE_POINTS = 1024


def _xyz(values: tuple[float, float, float]) -> bytes:
    return struct.pack(">3i", *(round(v * 65536) for v in values))


def _linear(v: float) -> float:
    """sRGB's transfer function: a stored value to the light it stands for."""
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


@cache
def srgb_profile() -> bytes:
    """An ICC version 2 display profile for sRGB, the same bytes every time."""
    name = b"sRGB\x00"
    description = b"desc" + bytes(4) + struct.pack(">I", len(name)) + name
    description += bytes(4 + 4 + 2 + 1 + 67)  # no Unicode or Macintosh name
    points = [round(_linear(i / (_CURVE_POINTS - 1)) * 65535) for i in range(_CURVE_POINTS)]
    curve = b"curv" + bytes(4) + struct.pack(f">I{_CURVE_POINTS}H", _CURVE_POINTS, *points)
    tags = {
        b"desc": description,
        b"cprt": b"text" + bytes(4) + b"No copyright, use freely\x00",
        b"wtpt": b"XYZ " + bytes(4) + _xyz(_D50),
        **{tag: b"XYZ " + bytes(4) + _xyz(v) for tag, v in _PRIMARIES.items()},
        b"rTRC": curve,
        b"gTRC": curve,
        b"bTRC": curve,
    }

    # The three curves are one, so they share one copy, as the format allows.
    offset = 128 + 4 + 12 * len(tags)
    table, data = b"", b""
    at: dict[bytes, int] = {}
    for tag, body in tags.items():
        if body not in at:
            at[body] = offset + len(data)
            data += body + bytes(-len(body) % 4)
        table += tag + struct.pack(">2I", at[body], len(body))

    header = struct.pack(
        ">I4sI4s4s4s6H4s4s",
        offset + len(data),
        bytes(4),
        0x02100000,
        b"mntr",
        b"RGB ",
        b"XYZ ",
        *(2000, 1, 1, 0, 0, 0),  # the format needs a date; a fixed one keeps the bytes fixed
        b"acsp",
        bytes(4),
    )
    header += bytes(24) + _xyz(_D50) + bytes(48)
    return header + struct.pack(">I", len(tags)) + table + data


#: The XMP that claims PDF/A-2a and describes `pdfuaid`, for `pdftags` to include.
NAMESPACES = (
    ' xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/"'
    ' xmlns:pdfaExtension="http://www.aiim.org/pdfa/ns/extension/"'
    ' xmlns:pdfaSchema="http://www.aiim.org/pdfa/ns/schema#"'
    ' xmlns:pdfaProperty="http://www.aiim.org/pdfa/ns/property#"'
)
CLAIM = (
    "<pdfaid:part>2</pdfaid:part>\n"
    "<pdfaid:conformance>A</pdfaid:conformance>\n"
    '<pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType="Resource">\n'
    "<pdfaSchema:schema>PDF/UA identification schema</pdfaSchema:schema>\n"
    "<pdfaSchema:namespaceURI>http://www.aiim.org/pdfua/ns/id/</pdfaSchema:namespaceURI>\n"
    "<pdfaSchema:prefix>pdfuaid</pdfaSchema:prefix>\n"
    '<pdfaSchema:property><rdf:Seq><rdf:li rdf:parseType="Resource">\n'
    "<pdfaProperty:name>part</pdfaProperty:name>\n"
    "<pdfaProperty:valueType>Integer</pdfaProperty:valueType>\n"
    "<pdfaProperty:category>internal</pdfaProperty:category>\n"
    "<pdfaProperty:description>The part of ISO 14289 the file conforms to"
    "</pdfaProperty:description>\n"
    "</rdf:li></rdf:Seq></pdfaSchema:property>\n"
    "</rdf:li></rdf:Bag></pdfaExtension:schemas>\n"
)


class _Stream(PDFStream):
    """A stream with a line ending before `endstream`, outside its stated length."""

    def format(self, document: Any) -> bytes:
        body, end, rest = super().format(document).rpartition(b"endstream")
        return body + b"\n" + end + rest


class _Document(PDFDocument):
    """reportlab's document, with each stream it registers written as `_Stream`.

    Every stream passes through `Reference`, fonts and pages included, so this
    reaches them all without changing reportlab's own classes, which another
    program in the same process may be using.
    """

    def Reference(self, obj: Any, name: str | None = None) -> Any:
        if type(obj) is PDFStream:
            obj.__class__ = _Stream
        return super().Reference(obj, name)


def adopt(document: PDFDocument) -> None:
    """Make a canvas's document, which reportlab has already built, one of ours."""
    document.__class__ = _Document


def add_output_intent(document: Any) -> None:
    """Say in the catalog that the file's RGB is sRGB."""
    profile = PDFStream(PDFDictionary({"N": 3}), srgb_profile())
    catalog = document.Catalog
    catalog.__NoDefault__ = [*catalog.__NoDefault__, "OutputIntents"]
    catalog.OutputIntents = PDFArray(
        [
            PDFDictionary(
                {
                    "Type": PDFName("OutputIntent"),
                    "S": PDFName("GTS_PDFA1"),
                    "OutputConditionIdentifier": PDFString("sRGB"),
                    "Info": PDFString("sRGB"),
                    "DestOutputProfile": document.Reference(profile),
                }
            )
        ]
    )
