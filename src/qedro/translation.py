"""The German of an Art. 30 record's texts, in a file beside the record (#107).

`qedro ropa --lang de --out record.json` writes the record as it always does, and
`record.de.json` beside it:

    {
      "qedro_translation": 1,
      "language": "de",
      "record": {"file": "record.json", "sha256": "…"},
      "texts": {"/record/title": "Verzeichnis von Verarbeitungstätigkeiten — …", …},
      "untranslated": ["/checks/caveat", …]
    }

A place is a JSON Pointer (RFC 6901) into `record.json`: a reader shows the text under
`texts` in place of the one the record holds there. `untranslated` names the texts qedro
wrote that have no German yet, so a reader can mark them as English. Anything in neither
list is not qedro's wording: a job, a dataset, a purpose, or a text from a document an
organisation wrote itself. Codes for programs, such as `provenance: mapping`, are not
texts either and are in neither list.

The record stays in one language on purpose. An approval covers what `record.json` says,
and a second full record in German would be a second document somebody could approve or
compare. So this file has no `qedro` block, no command reads it as a record, and the
SHA-256 of the record's bytes says which record it belongs to.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from . import render, stack
from .errors import UsageError
from .german import DE, German
from .ropa import Record

#: The shape of the file. It changes when a reader of the old shape would be wrong.
SCHEMA = 1

SUFFIX = ".de.json"

#: Where the record holds a text qedro wrote. `*` stands for one key or one position. A
#: test walks every string of a record, so a new text fails it until it is added here.
TEXTS: tuple[str, ...] = (
    "/record/title",
    "/activities/*/gaps/*",
    "/activities/*/stated/*/level",
    "/activities/*/ran_on_kind",
    "/activities/*/stored_in",
    "/activities/*/stored_in_kind",
    "/datasets/*/stored_in",
    "/datasets/*/stored_in_kind",
    "/scope/read/unreadable/*",
    "/scope/statement/*/label",
    "/scope/statement/*/text",
    "/scope/out_of_view",
    "/earned",
    "/reasons/*",
    "/explain/record/cite",
    "/explain/controller/text",
    "/explain/controller/cite",
    "/explain/activities/*/*/text",
    "/explain/activities/*/*/cite",
    "/explain/declared/*/*/text",
    "/explain/declared/*/*/cite",
    "/explain/classification/*/*/text",
    "/explain/classification/*/*/cite",
    "/explain/unclassified/*/text",
    "/explain/unclassified/*/cite",
    "/references/regulation",
    "/references/requirements/*/cite",
    "/references/requirements/*/text",
    "/checks/set",
    "/checks/caveat",
    "/checks/activities/*/results/*/says",
    "/checks/activities/*/results/*/requirement/cite",
    "/checks/activities/*/results/*/result",
    "/checks/activities/*/results/*/found",
    "/signoff/state",
    "/signoff/signature/state",
    "/signoff/signature/reason",
    "/signoff/approved_signature/state",
    "/signoff/approved_signature/reason",
    "/signoff/prepared_signature/state",
    "/signoff/prepared_signature/reason",
    "/signoff/describe",
    "/signoff/caveat",
    "/field_review/fields/*/value",
    "/field_review/fields/*/state",
    "/field_review/fields/*/signature/state",
    "/field_review/fields/*/signature/reason",
    "/field_review/fields/*/describe",
    "/field_review/describe",
    "/field_review/caveat",
)

#: Places that hold a name or a value, except where they hold this phrase of qedro's.
ONLY: Mapping[str, str] = {
    "/activities/*/stored_in": stack.LABELS["file"],
    "/datasets/*/stored_in": stack.LABELS["file"],
    "/field_review/fields/*/value": "none stated",
}

#: Texts taken from the references document and from the checks document. They are
#: qedro's only while the document is the one qedro ships.
FROM_REFERENCES = tuple(p for p in TEXTS if p.endswith("/cite") or p.startswith("/references/"))
FROM_CHECKS = ("/checks/set", "/checks/activities/*/results/*/says")

_PATTERNS = {pattern: tuple(pattern.split("/")[1:]) for pattern in TEXTS}


def leaves(value: Any, place: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    """Every string in a document with its place, in the document's order."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            yield from leaves(inner, (*place, str(key)))
    elif isinstance(value, (list, tuple)):
        for i, inner in enumerate(value):
            yield from leaves(inner, (*place, str(i)))
    elif isinstance(value, str):
        yield place, value


def pointer(place: tuple[str, ...]) -> str:
    """A place as a JSON Pointer: `~` and `/` inside a key, as in a job's name, escaped."""
    return "".join("/" + key.replace("~", "~0").replace("/", "~1") for key in place)


def pattern_of(place: tuple[str, ...], text: str) -> str | None:
    """The entry of :data:`TEXTS` that *place* falls under, or None for a name, a value
    or a code."""
    for pattern, keys in _PATTERNS.items():
        if len(keys) == len(place) and all(k in ("*", p) for k, p in zip(keys, place, strict=True)):
            return pattern if ONLY.get(pattern, text) == text else None
    return None


def texts(record: Record) -> tuple[dict[str, str], list[str]]:
    """The German texts of a record built in German by their place, and the places of the
    texts that have none."""
    # The organisation's own wording, which stays as it wrote it.
    theirs: tuple[str, ...] = () if record.references.shipped else FROM_REFERENCES
    if record.checks is not None and not record.checks.checklist.shipped:
        theirs += FROM_CHECKS

    german: dict[str, str] = {}
    untranslated: list[str] = []
    for place, text in leaves(render.art30_payload(record)):
        if isinstance(text, German):
            german[pointer(place)] = str(text)
        elif text and (pattern := pattern_of(place, text)) and pattern not in theirs:
            untranslated.append(pointer(place))
    return german, untranslated


def path_for(out: str | Path) -> Path:
    """`record.de.json` for `record.json`."""
    out = Path(out)
    if out.suffix != ".json":
        raise UsageError(
            "--lang de writes the German texts beside a JSON record, so it needs --out "
            "with a file name that ends in .json"
        )
    path = out.with_name(out.stem + SUFFIX)
    if path.exists() and not is_translation(path):
        raise UsageError(
            f"--lang de would write {path}, which exists and is not a file of German texts "
            "qedro wrote — move it, or choose another name for --out"
        )
    return path


def is_translation(path: Path) -> bool:
    """Whether *path* is a file this module wrote, by its name and by what it says it is.

    By both, because `acme.de.json` is also a name somebody can give a record, and a
    command that lists records must not leave that one out without a word.
    """
    if not path.name.endswith(SUFFIX):
        return False
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(document, dict) and "qedro_translation" in document


def document(record: Record, written: Path) -> dict[str, Any]:
    """The German file for the record at *written*, from the same record built in German."""
    german, untranslated = texts(record)
    return {
        "qedro_translation": SCHEMA,
        "language": DE,
        "record": {
            "file": written.name,
            # Of the file and not of the document, so a reader needs only its bytes.
            "sha256": hashlib.sha256(written.read_bytes()).hexdigest(),
        },
        "texts": german,
        "untranslated": untranslated,
    }


def dumps(german: Mapping[str, Any]) -> str:
    return json.dumps(german, indent=2, ensure_ascii=False) + "\n"
