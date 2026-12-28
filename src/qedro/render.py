"""Turning a :class:`~qedro.ropa.Record` into something a person receives.

Text for a terminal, markdown for a repository or a document, json for whatever
consumes this next, jsonld for another privacy tool (`linked.py`), pdf, and xlsx for the auditor, who asks for a
spreadsheet and will not be talked out of it. The pdf and the workbook are bytes and
each live in a module of their own, because they are layout as well as content and
mixing that in here would bury the two rules below.

**Each format is one function that dispatches on the artefact it is given.**
`ropa` and `quality` are different records and want different tables, but they
share a scope statement, a mark and a set of reasons — and the rules below are
about exactly those. A second registry per projection would have let every
format times every projection drift into slightly different summaries; `singledispatch` keeps the shared parts shared and the tests
parametrised over both axes.

**Every format prints the scope statement**, and none of them may make it
conditional. A renderer that skips it on a clean run has quietly taught the
reader that its absence means full coverage. See cordata-tech/qedro#3.

The other rule: **provenance survives rendering.** Every format has to make it
possible to tell an evidenced entry from an asserted one. A format that flattens
the two has thrown away the only thing that makes this record different from one
a person typed.
"""

from __future__ import annotations

import json as _json
from collections.abc import Iterable
from datetime import datetime
from functools import singledispatch
from pathlib import Path
from typing import Any

from . import TOMBSTONE, __version__, explain, linked, signoff, words
from . import changes as changes_module
from . import compare as compare_module
from . import deployer as deployer_module
from . import erasure as erasure_module
from . import provenance as provenance_module
from . import quality as quality_module
from .config import DEFAULT_KEYS
from .errors import UsageError
from .german import EN, German, say
from .ropa import ART30_ASSERTED_ONLY, ART30_COVERED, ART30_ITEMS, Activity, Record
from .scope import Scope
from .sources import ReadFacts, unreadable_in
from .vocabulary import Vocabulary

#: The shape of the JSON documents, which `qedro diff` needs before it can
#: compare two of them (#14). It changes only when a consumer that read the old
#: shape would now be **wrong** — adding a key is not that, which is why this can
#: stay at 1 across several releases. A document with no `qedro` block at all was
#: written by 0.1 to 0.3 and is schema 0.
SCHEMA = 1

#: What each provenance looks like in a rendered table. The evidenced case gets
#: no decoration: it is the normal case, and marking it would make the record
#: look like it was arguing with itself.
BADGE = {
    "facet": "",
    "catalog": " (tag export)",
    "mapping": " (mapping)",
    "declared": " (declared)",
    "absent": "",
}


#: The sentence the mark finishes, per projection. In the text output beside the
#: mark, and in the JSON as `earned`, so a consumer such as the console shows the
#: same words rather than composing its own. The erasure record's depends on what
#: the tombstone reported, so it comes from `Tombstone.earned()`.
EARNED_ART30 = "every activity stands on emitted evidence"
EARNED_ART30_DE = "jede Verarbeitungstätigkeit beruht auf gesendeten Belegen"
EARNED_QUALITY = "this history accounts for every dataset in view"
EARNED_PROVENANCE = "every step ran under a signed commit"
EARNED_DEPLOYER = "every AI use case in view stands on emitted evidence"


def _document(projection: str, view: str = "") -> dict[str, object]:
    """What this document is, for whoever reads it back.

    The projection is stated rather than left to be inferred from which keys are
    present: a consumer can tell a `ropa` document from a `quality` one that way,
    but a comparison handed one of each has to refuse instead of guessing, and it
    can only refuse what it can name. `view` distinguishes the two documents the
    Art. 30 projection produces, which are not comparable with each other.

    **No generation timestamp**, deliberately. Two runs over the same events must
    produce the same bytes or every diff reports a change that is not one; when
    the evidence is from is already in `scope.window`, and that is the date a
    reader needs.
    """
    document: dict[str, object] = {"schema": SCHEMA, "projection": projection}
    if view:
        document["view"] = view
    document["version"] = __version__
    return document


@singledispatch
def heading(record: object) -> str:
    """The line a record's text starts with: what it is and whose, or which dataset.

    One function rather than a string in each renderer, so the JSON's title (#99)
    and the text's first line cannot drift apart. Empty for a document that is not
    a record, such as a comparison of two.
    """
    return ""


@heading.register
def _(record: Record) -> str:
    who = record.controller.name
    return say(
        record.lang,
        f"Record of processing activities — {who or 'no controller declared'}",
        f"Verzeichnis von Verarbeitungstätigkeiten — {who or 'kein Verantwortlicher benannt'}",
    )


@heading.register
def _(record: quality_module.Record) -> str:
    return f"Data quality assertion history — {record.controller.name or 'no controller declared'}"


@heading.register
def _(record: provenance_module.Record) -> str:
    return f"Provenance of {record.dataset}"


@heading.register
def _(record: erasure_module.Record) -> str:
    return f"Erasure of {record.dataset}"


@heading.register
def _(record: deployer_module.DeployerRecord) -> str:
    controller = record.controller.name or "no controller declared"
    return f"AI use cases, deployer view of the Art. 30 record — {controller}"


def _period(scope: Scope) -> str:
    """The days the evidence is from, for a title: both ends, one day, one end, or none."""
    since, until = scope.since, scope.until
    if since and until:
        if since.date() == until.date():
            return f", {since:%Y-%m-%d}"
        to = say(scope.lang, "to", "bis")
        return f", {since:%Y-%m-%d} {to} {until:%Y-%m-%d}"
    if since:
        return f", {say(scope.lang, 'from', 'ab')} {since:%Y-%m-%d}"
    if until:
        return f", {say(scope.lang, 'until', 'bis')} {until:%Y-%m-%d}"
    return ""


def title(record: object) -> str:
    """The record's name in words: its heading and the days its evidence is from.

    The JSON's `record.title` (#99), and the title the PDF and the workbook open with
    and file under (#101), so a reader handed any of them can match it with the
    others. Empty for a document that is not a record.
    """
    head = heading(record)
    if not head:
        return ""
    named = head + _period(record.scope)  # type: ignore[attr-defined]
    return German(named) if isinstance(head, German) else named


def _record_json(record: object) -> dict[str, object] | None:
    """What the record is, in words, and which record a regenerated version would
    replace (#99), so a reader such as the console need not work either out from a
    file name.

    `replaces` is there only when the record was written to a file, since only the
    file says whether it is a regenerated version; a record printed to stdout leaves
    it out rather than claim to replace nothing. Outside the hash a sign-off names,
    as `signoff` is, so stating it reopens no approval.
    """
    named_as = title(record)
    if not named_as:
        return None
    named: dict[str, object] = {"title": named_as}
    file = getattr(record, "file", None)
    if file is not None:
        named["replaces"] = signoff.replaces(file)
    return named


def _when(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _field(sourced) -> str:
    if not sourced.value:
        return "— not declared"
    flag = " ⚠ not in vocabulary" if sourced.unrecognised else ""
    return f"{sourced.value}{BADGE.get(str(sourced.provenance), '')}{flag}"


@singledispatch
def text(record: object, *, symbol: bool = True, width: int = 88) -> str:
    """The terminal rendering. Dense, and readable without scrolling."""
    raise TypeError(f"no text rendering for {type(record).__name__}")


@text.register
def _(record: Record, *, symbol: bool = True, width: int = 88) -> str:
    out: list[str] = [heading(record)]
    if record.controller.contact:
        out.append(f"  contact: {record.controller.contact}")
    out.append("")

    for activity in record.activities:
        out.append(f"  {activity.key}")
        out += _detail("purpose", _field(activity.purpose), width=width)
        out += _detail("legal basis", _field(activity.legal_basis), width=width)
        out.extend(_classification_text(activity, width=width))
        if activity.inputs:
            out += _detail("reads", ", ".join(activity.inputs), width=width)
        if activity.outputs:
            out += _detail("writes", ", ".join(activity.outputs), width=width)
        out += _detail(
            "runs", f"{activity.runs} in window, last {_when(activity.last_seen)}", width=width
        )
        out.append("")

    for entry in record.declared:
        domain = f"  ({entry.domain})" if entry.domain else ""
        out.append(f"  {entry.name}{domain}  — declared, no lineage")
        out.append(f"    purpose       {_field(entry.purpose)}")
        out.append(f"    legal basis   {_field(entry.legal_basis)}")
        # "no lineage" rather than a blank or 0: a blank reads as *touches no
        # data* and 0 as *ran zero times*, and neither is known.
        reads = (
            f"no lineage — declared: {', '.join(entry.inputs)}" if entry.inputs else "no lineage"
        )
        out.append(f"    reads         {reads}")
        out.append("    writes        no lineage")
        out.append("    runs          no lineage")
        if entry.recipients:
            out += _detail("recipients", f"{'; '.join(entry.recipients)} (declared)", width=width)
        if entry.security_measures:
            out += _detail(
                "security", f"{'; '.join(entry.security_measures)} (declared)", width=width
            )
        if entry.note:
            out.append(f"    note          {entry.note}")
        out.append("")

    out.extend(_scope_text(record.scope, width=width))
    out.append("")
    out.extend(_verdict_text(record, EARNED_ART30, symbol=symbol))
    out.extend(_field_checks_text(record.checks, width=width))

    return "\n".join(out) + "\n"


def _not_passed(checked) -> list[tuple[str, list]]:
    """Each activity with the checks it did not pass, in the record's order."""
    out = []
    for job, results in checked.activities:
        missed = [r for r in results if r.outcome != "pass"]
        if missed:
            out.append((job, missed))
    return out


def _field_checks_text(checked, *, width: int) -> list[str]:
    """The field checks (#51), after the verdict and apart from it."""
    if checked is None:
        return []
    out = ["", f"  Field checks — {checked.checklist.name}"]
    out += [
        f"  {line}"
        for line in _wrap(checked.summary() + "; each pass is counted, not listed", width - 2)
    ]
    out += [f"  {line}" for line in _wrap(checked.CAVEAT, width - 2)]
    for job, missed in _not_passed(checked):
        out.append(f"    {job}")
        for r in missed:
            said = f"{r.check.says} ({checked.cites[r.check.id]}): {r.found}"
            out += _detail(r.outcome, said, width=width)
    return out


def _field_checks_markdown(checked) -> list[str]:
    if checked is None:
        return []
    out = ["", f"## Field checks — {checked.checklist.name}", ""]
    out += [
        checked.summary()[0].upper()
        + checked.summary()[1:]
        + "; each pass is counted, not listed.",
        "",
    ]
    out += [f"_{checked.CAVEAT}_", ""]
    rows = _not_passed(checked)
    if rows:
        out += ["| Activity | Check | Result | What it found |", "|---|---|---|---|"]
        for job, missed in rows:
            for r in missed:
                check = f"{r.check.says} ({checked.cites[r.check.id]})"
                out.append(f"| `{job}` | {check} | {r.outcome} | {r.found} |")
        out.append("")
    return out


def _field_checks_json(checked) -> dict[str, object] | None:
    """Every check's result on every activity, passes included."""
    if checked is None:
        return None
    return {
        "set": checked.checklist.name,
        "origin": checked.checklist.origin,
        "counts": checked.counts(),
        "caveat": checked.CAVEAT,
        "activities": [
            {
                "job": job,
                "results": [
                    {
                        "check": r.check.id,
                        "says": r.check.says,
                        "requirement": {
                            "id": r.check.requirement,
                            "cite": checked.cites[r.check.id],
                        },
                        "result": r.outcome,
                        "found": r.found,
                    }
                    for r in results
                ],
            }
            for job, results in checked.activities
        ],
    }


#: What each classification key is called in the output, in Art. 30(1) order.
#: The label says what the value answers rather than repeating the tag key: a
#: reader of the record has not read the vocabulary.
CLASSIFICATION_LABELS = (
    ("data_category", "categories"),
    ("special_category", "special"),
    ("subject_type", "subjects"),
    ("residency", "residency"),
    ("retention", "retention"),
)


def _declared_by(classification) -> str:
    """Who declared a value this activity's own events did not carry, or "".

    The value is evidence — an emitted facet on the dataset — but evidence
    another job's event produced, and a reader checking the activity should be
    able to tell that from one its own run reported (#32).
    """
    if classification.source:
        # Read from a catalog's tag export rather than any event (#71). The
        # scope's `tag export` line names the file, once.
        return " (tag export)"
    if not classification.declared_by:
        return ""
    return f" (declared by {', '.join(classification.declared_by)})"


def _classification_text(activity: Activity, *, width: int) -> list[str]:
    """The classification lines for one activity, and what was not classified."""
    out: list[str] = []
    for key, label in CLASSIFICATION_LABELS:
        found = [c for c in activity.classification if c.key == key]
        if not found:
            continue
        values = ", ".join(
            f"{c.value}{' ⚠ not in vocabulary' if c.unrecognised else ''}{_declared_by(c)}"
            for c in found
        )
        out += _detail(label, values, width=width)
    for values, label in (
        (activity.recipients, "recipients"),
        (activity.security_measures, "security"),
    ):
        if values:
            # Semicolons, because a recipient is a phrase and phrases contain
            # commas: *the card scheme, for disputed transactions* is one
            # recipient, and a comma-joined list would read as two.
            #
            # `(declared)` on every one: nothing emits these, so an unmarked
            # value would read as evidence the record does not have.
            out += _detail(label, f"{'; '.join(values)} (declared)", width=width)
    if activity.unclassified:
        total = len(set(activity.inputs) | set(activity.outputs))
        n = len(activity.unclassified)
        out += _detail(
            "unclassified",
            f"{n} of {total} {words.plural(total, 'dataset', 'datasets')} "
            f"{words.plural(n, 'carries', 'carry')} "
            f"no classification: {', '.join(activity.unclassified)}",
            width=width,
        )
    return out


#: Where a label ends and its value begins, in the activity block and the scope
#: statement alike.
LABEL = 13
INDENT = " " * (4 + LABEL + 1)


def _detail(label: str, value: str, *, width: int) -> list[str]:
    """One labelled line of an activity, wrapped under the value.

    A dataset list or a set of recipients runs past a terminal otherwise, and
    the reader who most needs these lines is reading them in a terminal.
    """
    wrapped = _wrap(value, width - len(INDENT)) or [""]
    return [f"    {label:<{LABEL}} {wrapped[0]}"] + [f"{INDENT}{line}" for line in wrapped[1:]]


def _scope_rows(scope: Scope) -> list[tuple[str, str]]:
    """Every labelled row the text format prints in a record's scope, in its order.

    One list for the text format and for the JSON's `scope.statement` (#61), so a
    reader of the JSON — the console — shows the scope a terminal shows, worded by
    qedro, without rebuilding a sentence of its own.
    """
    # A source is one name, marked here; a comparison's is a phrase naming two,
    # marked where it is built, and left as it is (#74).
    source = scope.source if "`" in scope.source else words.code(scope.source)
    lang = scope.lang
    rows = [
        (
            say(lang, "source", "Quelle"),
            say(lang, source, source) if scope.source else say(lang, "unknown", "nicht bekannt"),
        ),
        (say(lang, "window", "Zeitraum"), scope.window()),
    ]
    rows += scope.statement()
    if scope.domains_source():
        rows.append((say(lang, "domains", "Domänen"), scope.domains_source()))
    if scope.domains_silent:
        silent = ", ".join(scope.domains_silent)
        rows.append(
            (
                say(lang, "silent", "ohne Lineage"),
                say(
                    lang,
                    f"{silent} (in scope, no lineage)",
                    f"{silent} (im Geltungsbereich, keine Lineage)",
                ),
            )
        )
    return rows


def _scope_text(scope: Scope, *, width: int, title: str = "Scope of this record") -> list[str]:
    """Shared by every projection. The labels come from the scope itself."""
    # The names the rows mark with backticks read as themselves in a terminal (#74).
    rows = [(label, words.plain(value)) for label, value in _scope_rows(scope)]
    out = [f"  {title}", f"    source        {rows[0][1]}", f"    window        {rows[1][1]}"]
    # Wrapped under the value, not the label: the parents and Art. 30(1) lines
    # run far past a terminal's width otherwise.
    for label, value in rows[2:]:
        out += _detail(label, value, width=width)
    for line in _wrap(scope.OUT_OF_VIEW, width - 4):
        out.append(f"    {line}")
    return out


def _verdict_text(record, earned: str, *, symbol: bool, withheld: str = "record") -> list[str]:
    """The mark, or the reasons it was withheld. Never a bare boolean."""
    if record.complete:
        out = [f"  {earned}   {TOMBSTONE if symbol else '[complete]'}"]
    else:
        out = [f"  this {withheld} does not claim to be a proof:"] + [
            f"    ! {words.plain(reason)}" for reason in record.completeness.reasons
        ]
    return out + _signoff_text(record)


def _signoff_text(record) -> list[str]:
    """The sign-off under the verdict, when `--signoff` attached one (#40).

    After the verdict and apart from it, with the caveat every time: a reader
    who sees *approved* beside a withheld mark must not take one for the other.
    """
    standing = getattr(record, "signoff", None)
    if standing is None:
        return []
    return [f"  sign-off: {standing.describe()}", f"    {standing.CAVEAT}"] + _field_review_text(
        record
    )


def _field_review_text(record) -> list[str]:
    """Each flagged field and who approved it, when `--signoff` attached a review (#41).

    The evidenced fields are counted rather than listed: each already says in the
    record that it came from a facet, and nobody reviewed it."""
    review = getattr(record, "field_review", None)
    if review is None:
        return []
    out = [f"  field review: {review.describe()}", f"    {review.CAVEAT}"]
    for r in review.flagged:
        out.append(f"    {r.field.name}  {r.field.value} ({_from(r.field)})")
        out.append(f"      {r.describe()}")
    return out


def _from(field) -> str:
    """Where a field's value came from, in the words the record uses."""
    said = field.provenance
    return f"{said}, not in the vocabulary" if field.unrecognised else said


def _cell(text: str) -> str:
    """Text safe inside a Markdown table cell: no pipe ends the cell early."""
    return " ".join(text.split()).replace("|", "\\|")


def _wrap(paragraph: str, width: int) -> list[str]:
    words, lines, current = _citations(paragraph.split()), [], ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines


def _citations(words: list[str]) -> list[str]:
    """Keep `Art.` with the article it cites, so a wrap cannot separate them.

    A line ending in `Art.` with `30(1)(a)` beginning the next reads as two
    different things, and a reader checking a legal reference is exactly the
    reader who cannot afford that.
    """
    out: list[str] = []
    for word in words:
        if out and out[-1].endswith("Art."):
            out[-1] = f"{out[-1]} {word}"
        else:
            out.append(word)
    return out


@singledispatch
def markdown(record: object) -> str:
    """For a repository, a wiki, or a document somebody prints."""
    raise TypeError(f"no markdown rendering for {type(record).__name__}")


@markdown.register
def _(record: Record) -> str:
    controller = record.controller.name or "_no controller declared_"
    out = [f"# Record of processing activities — {controller}", ""]
    if record.controller.contact:
        out += [f"**Contact:** {record.controller.contact}", ""]

    out += [
        (
            "| Activity | Purpose | Legal basis | Source | Recipients | Security measures "
            "| Reads | Writes | Runs |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for a in record.activities:
        out.append(
            f"| `{a.key}` | {a.purpose.value or '—'} | {a.legal_basis.value or '—'} "
            f"| {_provenance_cell(a)} | {_asserted(a.recipients)} "
            f"| {_asserted(a.security_measures)} "
            f"| {len(a.inputs)} | {len(a.outputs)} | {a.runs} |"
        )
    for d in record.declared:
        out.append(
            f"| `{d.name}` | {d.purpose.value or '—'} | {d.legal_basis.value or '—'} "
            f"| **declared, no lineage** | {_asserted(d.recipients)} "
            f"| {_asserted(d.security_measures)} "
            "| no lineage | no lineage | no lineage |"
        )

    out += _classification_markdown(record)
    out += _scope_markdown(record.scope)
    out += _verdict_markdown(record, "Every activity in this record stands on emitted evidence.")
    out += _field_checks_markdown(record.checks)

    return "\n".join(out)


def _classification_markdown(record: Record) -> list[str]:
    """Classification in a table of its own.

    Six more columns on the record table would make it unreadable, and this
    answers a different question: the record table says what an activity does,
    this says what the data it touched is.
    """
    if not any(a.classification or a.unclassified for a in record.activities):
        return []

    out = [
        "",
        "## What the data is",
        "",
        "| Activity | Categories | Special category | Subjects | Residency | Retention | Unclassified |",
        "|---|---|---|---|---|---|---|",
    ]
    for a in record.activities:
        cells = [
            ", ".join(
                f"{c.value}{' ⚠' if c.unrecognised else ''}{_declared_by(c)}"
                for c in a.classification
                if c.key == key
            )
            or "—"
            for key, _ in CLASSIFICATION_LABELS
        ]
        unclassified = f"{len(a.unclassified)} datasets" if a.unclassified else "—"
        out.append(f"| `{a.key}` | {' | '.join(cells)} | {unclassified} |")
    return out


def _scope_markdown(scope: Scope, *, title: str = "Scope of this record") -> list[str]:
    out = ["", f"## {title}", ""]
    out += [
        f"- **Source** — {scope.source or 'unknown'}",
        f"- **Window** — {scope.window()}",
    ]
    out += [f"- **{label[0].upper()}{label[1:]}** — {value}" for label, value in scope.statement()]
    if scope.domains_source():
        out.append(f"- **Domains** — {scope.domains_source()}")
    if scope.domains_silent:
        out.append(f"- **Declared in scope but silent** — {', '.join(scope.domains_silent)}")
    return out + ["", scope.OUT_OF_VIEW, ""]


def _verdict_markdown(record, earned: str, *, withheld: str = "record") -> list[str]:
    if record.complete:
        out = [f"{earned} {TOMBSTONE}", ""]
    else:
        out = (
            [f"**This {withheld} does not claim to be a proof.**", ""]
            + [f"- {reason}" for reason in record.completeness.reasons]
            + [""]
        )
    if (standing := getattr(record, "signoff", None)) is not None:
        out += [f"**Sign-off:** {standing.describe()} _({standing.CAVEAT})_", ""]
    if (review := getattr(record, "field_review", None)) is not None:
        out += [f"**Field review:** {review.describe()} _({review.CAVEAT})_", ""]
        if review.flagged:
            out += ["| Field | Value | From | Review |", "|---|---|---|---|"]
            out += [
                f"| `{r.field.name}` | {_cell(r.field.value)} | {_from(r.field)} | "
                f"{_cell(r.describe())} |"
                for r in review.flagged
            ]
            out.append("")
    return out


def _asserted(values: tuple[str, ...]) -> str:
    """Art. 30(1)(d) or (g) in a table cell, always marked as an assertion.

    Nothing emits either, so there is no evidenced case to distinguish this
    from — which is exactly why it has to say so rather than look like the
    columns beside it.
    """
    return f"{', '.join(values)} _(declared)_" if values else "—"


def _provenance_cell(activity: Activity) -> str:
    sources = {str(activity.purpose.provenance), str(activity.legal_basis.provenance)}
    if sources == {"facet"}:
        return "emitted facet"
    if "mapping" in sources:
        return "mapping file"
    return "not declared"


def _dumps(payload: dict[str, object], record: object, indent: int) -> str:
    """The JSON of a record, whole."""
    return _json.dumps(_whole(payload, record), indent=indent, ensure_ascii=False) + "\n"


def _whole(payload: dict[str, object], record: object) -> dict[str, object]:
    """The document, with the sign-off added when `--signoff` attached one (#40).

    Added only then, so a record nobody signed is byte-identical to before, and
    left out of the hash a sign-off names, so adding it changes nothing it covers.
    """
    named = _record_json(record)
    if named is not None:
        # Beside `qedro`, where a reader looks first for what the document is.
        ordered = {k: payload.pop(k) for k in ("qedro",) if k in payload}
        ordered["record"] = named
        ordered.update(payload)
        payload = ordered
    standing = getattr(record, "signoff", None)
    if standing is not None:
        payload["signoff"] = {
            "state": standing.state,
            "by": standing.latest.by if standing.latest else None,
            "at": standing.latest.at.isoformat() if standing.latest else None,
            "note": (standing.latest.note or None) if standing.latest else None,
            "approved_by": standing.approved.by if standing.approved else None,
            # Who sent this version for sign-off, and whether its approver was
            # someone else: `null` until approved, `false` when one person did
            # both (#47). Names as typed with `--as`; the signatures below say
            # whether a key stands behind them (#72).
            "prepared_by": standing.prepared.by if standing.prepared else None,
            "second_person": standing.second_person,
            # What checking each entry's signature found: verified with its signer,
            # does not verify with a reason, unsigned, or not checked (#72).
            "signature": signoff.checked_json(standing.latest_check),
            "approved_signature": signoff.checked_json(standing.approved_check),
            "prepared_signature": signoff.checked_json(standing.prepared_check),
            "earlier_version_signed": standing.earlier is not None,
            "describe": standing.describe(),
            "caveat": standing.CAVEAT,
        }
    review = getattr(record, "field_review", None)
    if review is not None:
        # Every field, evidenced ones included, so a reader such as the console can
        # show each one's state without working it out (#41). Outside the hash a
        # sign-off names, as `signoff` is.
        payload["field_review"] = {
            "counts": {
                "flagged": len(review.flagged),
                "approved": review.count("approved"),
                "not_yet_approved": review.count("flagged"),
                "evidenced": review.count("evidenced"),
            },
            "approvers": [{"by": by, "fields": n} for by, n in review.approvers()],
            "fields": [
                {
                    "field": r.field.name,
                    "activity": r.field.activity,
                    "item": r.field.item,
                    "art30": r.field.art30 or None,
                    "declared": r.field.declared,
                    "value": r.field.value,
                    "provenance": r.field.provenance,
                    "unrecognised": r.field.unrecognised,
                    "state": r.state,
                    "approved_by": r.approval.by if r.approval else None,
                    "approved_at": r.approval.at.isoformat() if r.approval else None,
                    "note": (r.approval.note or None) if r.approval else None,
                    "signature": signoff.checked_json(r.check),
                    "earlier_value_approved": r.earlier is not None,
                    "describe": r.describe(),
                }
                for r in review.fields
            ],
            "describe": review.describe(),
            "caveat": review.CAVEAT,
        }
    return payload


@singledispatch
def json(record: object, *, indent: int = 2) -> str:
    """For whatever consumes this next.

    Provenance is a field per value rather than a summary, so a consumer can
    make the evidenced/asserted distinction without re-deriving it.

    Deliberately *not* generated from `scope.statement()`: those labels are prose
    for a reader, and a machine consumer needs the numbers separately rather
    than a sentence to parse back apart.
    """
    raise TypeError(f"no json rendering for {type(record).__name__}")


def _read_json(facts: ReadFacts | None, lang: str = EN) -> dict[str, Any] | None:
    """What the read found (#57), with times in ISO form; None when nothing was read."""
    if facts is None:
        return None
    return {
        "source": facts.source,
        "kind": facts.kind,
        "files": facts.files,
        "pages": facts.pages,
        "partitions": facts.partitions,
        "events": facts.events,
        "skipped_records": facts.skipped_records,
        "unreadable": [unreadable_in(entry, lang) for entry in facts.unreadable],
        "passed_over": list(facts.passed_over),
        "duplicates": facts.duplicates,
        "conflicting": facts.conflicting,
        "truncated": facts.truncated,
        "earliest": facts.earliest.isoformat() if facts.earliest else None,
        "latest": facts.latest.isoformat() if facts.latest else None,
        "retained_from": facts.retained_from.isoformat() if facts.retained_from else None,
        "times_without_zone": facts.times_without_zone,
        "times_unreadable": facts.times_unreadable,
        "times_without_zone_left_out": facts.times_without_zone_left_out,
        "domains": dict(facts.domains),
    }


@json.register
def _(record: Record, *, indent: int = 2) -> str:
    return _json.dumps(art30_payload(record), indent=indent, ensure_ascii=False) + "\n"


def art30_payload(record: Record) -> dict[str, object]:
    """The Art. 30 record's document before it becomes text: what `record.json` holds,
    and what the German file (`translation.py`, #107) takes its texts and places from."""
    payload: dict[str, object] = {
        "qedro": _document("ropa", "art30"),
        "controller": {
            "name": record.controller.name,
            "contact": record.controller.contact,
            "representative": record.controller.representative,
            "dpo": record.controller.dpo,
        },
        "vocabulary": record.vocabulary,
        "activities": [_activity_json(a, record.lang) for a in record.activities],
        "declared": [_declared_json(d) for d in record.declared],
        # Every dataset the activities read or write, and where it lives (#39).
        "datasets": [
            {"key": key, "stored_in": where or None, "stored_in_kind": kind or None}
            for key, (where, kind) in record.stores.items()
        ],
        "scope": {
            "source": record.scope.source,
            "window": {
                "since": _when(record.scope.since),
                "until": _when(record.scope.until),
            },
            "events": record.scope.events,
            "jobs": record.scope.jobs,
            "parents": list(record.scope.parents),
            "read_only": list(record.scope.read_only),
            # Jobs that read and wrote nothing, named rather than listed (#70). In the
            # scope, beside the covered fields, as `parents` and `left_out` are.
            "no_datasets": list(record.scope.no_datasets),
            # The tag export `--tags` named and what of it found no dataset (#71),
            # or null when none was given.
            "tag_export": (
                None
                if record.scope.tag_export is None
                else {
                    "source": record.scope.tag_export.origin,
                    "tags": record.scope.tag_export.tags,
                    "tables": record.scope.tag_export.tables,
                    "unmatched": list(record.scope.tag_export.unmatched),
                    "no_value": record.scope.tag_export.no_value,
                    # Snowflake rows passed over (#86): `INHERITED` repetitions of a
                    # table's tag, and tags on a table that no longer exists.
                    "repeated": record.scope.tag_export.repeated,
                    "gone": record.scope.tag_export.gone,
                }
            ),
            # Jobs a rule left out as processing no personal data, with its reason
            # and anything on their datasets that contradicts it (#65). In the
            # scope, beside the fields a sign-off covers: a left-out job is
            # already missing from the covered activities.
            "left_out": [
                {
                    "job": left.job,
                    "reason": left.reason,
                    "rule": left.pattern,
                    "personal_data": [
                        {"dataset": dataset, "key": key, "value": value}
                        for dataset, key, value in left.personal_data
                    ],
                }
                for left in record.scope.left_out
            ],
            "declared": record.scope.declared,
            "datasets": record.scope.datasets,
            "namespaces": list(record.scope.namespaces),
            "domains_declared": list(record.scope.domains_declared),
            "domains_seen": list(record.scope.domains_seen),
            "domains_guessed": list(record.scope.domains_guessed),
            "domains_mapped": list(record.scope.domains_mapped),
            "domains_silent": list(record.scope.domains_silent),
            # Letters rather than the sentence, so a consumer does not parse prose.
            "art30": {
                "covered": [k for k, _ in ART30_ITEMS if k in ART30_COVERED],
                "not_covered": [k for k, _ in ART30_ITEMS if k not in ART30_COVERED],
                # How many activities report a value for each item, out of how
                # many there are. A field with no values is still a field.
                "reported": dict(sorted(record.scope.reported.items())),
                "activities": record.scope.activities,
                # Items nothing emits, so a value for one of these is always an
                # assertion. A consumer weighing the record should know which.
                "asserted_only": sorted(ART30_ASSERTED_ONLY),
            },
            "unclassified_datasets": list(record.scope.unclassified),
            "provenance": {
                "evidenced": record.scope.evidenced,
                "from_mapping": record.scope.from_mapping,
                "undeclared": record.scope.undeclared,
            },
            "passed_over": list(record.scope.passed_over),
            "duplicates": record.scope.duplicates,
            "read": _read_json(record.scope.read, record.lang),
            "statement": [
                {"label": label, "text": text} for label, text in _scope_rows(record.scope)
            ],
            "out_of_view": record.scope.out_of_view(),
        },
        "complete": record.complete,
        # The sentence the mark finishes, whether or not it was earned.
        "earned": say(record.lang, EARNED_ART30, EARNED_ART30_DE),
        "reasons": list(record.completeness.reasons),
        # Where each value came from in a sentence, which requirement it
        # answers, and what it rests on (#48). Beside the activities rather
        # than inside them: a sign-off covers what the record states, and an
        # explanation is prose built from that, so adding one reopens nothing.
        "explain": _explain_json(record),
        "references": _references_json(record.references),
        # The field checks (#51): outside what a sign-off covers, and never read
        # by the verdict above. Present only where checks ran.
        **({"checks": _field_checks_json(record.checks)} if record.checks is not None else {}),
    }
    return _whole(payload, record)


def _explanation_json(e: explain.Explanation) -> dict[str, object]:
    return {
        "text": e.text,
        "answers": e.answers.id if e.answers else None,
        "cite": e.answers.cite if e.answers else None,
        "rests_on": [
            {"kind": link.kind, "id": link.id, "file": link.file or None, "line": link.line}
            for link in e.rests_on
        ],
    }


def _explain_json(record: Record) -> dict[str, object]:
    refs, vocab = record.references, record.vocabulary
    return {
        "record": (
            {"answers": ref.id, "cite": ref.cite} if (ref := refs.answers("record")) else None
        ),
        "activities": {
            a.key: {
                name: _explanation_json(
                    explain.activity_value(
                        a, name, getattr(a, name), references=refs, vocabulary=vocab
                    )
                )
                for name in ("purpose", "legal_basis")
            }
            | {
                name: _explanation_json(
                    explain.activity_list(a, name, getattr(a, name), references=refs)
                )
                for name in ("recipients", "security_measures")
            }
            for a in record.activities
        },
        "declared": {
            d.name: {
                name: _explanation_json(
                    explain.declared_value(
                        d, name, getattr(d, name), references=refs, vocabulary=vocab
                    )
                )
                for name in ("purpose", "legal_basis")
            }
            | {
                name: _explanation_json(
                    explain.declared_list(d, name, getattr(d, name), references=refs)
                )
                for name in ("recipients", "security_measures")
            }
            for d in record.declared
        },
        # Kept apart from `activities`, whose entries map a field to one
        # explanation: an activity has a list of classification values, and a
        # consumer reading the map should not meet a list in it.
        "classification": {
            a.key: [
                {"key": c.key, "value": c.value}
                | _explanation_json(explain.classification(a, c, references=refs, vocabulary=vocab))
                for c in a.classification
            ]
            for a in record.activities
            if a.classification
        },
        "unclassified": {
            dataset: _explanation_json(
                explain.unclassified(
                    dataset,
                    [a.key for a in record.activities if dataset in a.unclassified],
                    references=refs,
                )
            )
            for dataset in record.scope.unclassified
        },
        "controller": _explanation_json(explain.controller(record.controller, references=refs)),
    }


def explanations(record: Record, *, markdown: bool = False) -> str:
    """Where each value of an Art. 30 record came from, as a section to append
    to the text or Markdown output when `--explain` asks for it (#48)."""
    rows = explain.every(record)
    if markdown:
        out = ["", "## Where each value came from", ""]
        for item in rows:
            e = item.explanation
            value = f": {item.value}" if item.value else ""
            cite = f" *{e.answers.cite}*" if e.answers else ""
            out.append(f"- **{item.subject}** · {item.field}{value} — {e.text}{cite}")
        refs = record.references
        if refs.by_id:
            out += ["", "### What each field answers, in the regulation's words", ""]
            out += [f"- **{r.cite}**: “{r.text}”" for r in refs.by_id.values()]
        return "\n".join(out) + "\n"

    out = ["", "Where each value came from", ""]
    subject = None
    for item in rows:
        if item.subject != subject:
            subject = item.subject
            out.append(f"  {subject}")
        e = item.explanation
        value = f": {item.value}" if item.value else ""
        cite = f" ({e.answers.cite})" if e.answers else ""
        out.append(f"    {item.field}{value}")
        out.append(f"      {words.plain(e.text)}{cite}")
    return "\n".join(out) + "\n"


def _references_json(refs) -> dict[str, object]:
    """The regulation's wording, once, for every requirement a field cites."""
    return {
        "name": refs.name,
        "regulation": refs.regulation,
        "source": refs.source,
        "requirements": {r.id: {"cite": r.cite, "text": r.text} for r in refs.by_id.values()},
    }


def _declared_json(entry) -> dict[str, object]:
    """A declared activity. `null` where the events would have spoken, because
    nothing did — not an empty list, which would claim nothing was read."""
    return {
        "name": entry.name,
        "domain": entry.domain,
        "evidence": "declared",
        "purpose": {
            "value": entry.purpose.value,
            "provenance": str(entry.purpose.provenance),
            "unrecognised": entry.purpose.unrecognised,
        },
        "legal_basis": {
            "value": entry.legal_basis.value,
            "provenance": str(entry.legal_basis.provenance),
            "unrecognised": entry.legal_basis.unrecognised,
        },
        "model": entry.model,
        "inputs_declared": list(entry.inputs),
        "recipients": {"values": list(entry.recipients), "provenance": "declared"},
        "security_measures": {
            "values": list(entry.security_measures),
            "provenance": "declared",
        },
        "note": entry.note,
        "reads": None,
        "writes": None,
        "runs": None,
    }


def _activity_json(activity: Activity, lang: str = EN) -> dict[str, object]:
    return {
        "job": activity.key,
        "namespace": activity.namespace,
        "name": activity.name,
        "domain": activity.domain,
        "domain_source": "namespace" if activity.domain_guessed else "mapping",
        "classification": [
            {
                "key": c.key,
                "value": c.value,
                "art30_item": c.item,
                "provenance": str(c.provenance),
                "unrecognised": c.unrecognised,
                "reads": list(c.reads),
                "writes": list(c.writes),
                # Empty when this activity's own events carried the value;
                # otherwise the jobs whose events tagged the dataset (#32).
                "declared_by": list(c.declared_by),
                # The tag export a `catalog` value was read from (#71), else null.
                "source": c.source or None,
            }
            for c in activity.classification
        ],
        # Datasets this activity touched that carry no classification the record
        # can use. Not the same as *no personal data*, and a consumer that read
        # an empty list as that would be inventing an answer.
        "unclassified": list(activity.unclassified),
        # Art. 30(1)(d) and (g). `provenance` is stated rather than implied,
        # because these can only ever be asserted.
        "recipients": {"values": list(activity.recipients), "provenance": "mapping"},
        "security_measures": {
            "values": list(activity.security_measures),
            "provenance": "mapping",
        },
        "purpose": {
            "value": activity.purpose.value,
            "provenance": str(activity.purpose.provenance),
            "unrecognised": activity.purpose.unrecognised,
        },
        "legal_basis": {
            "value": activity.legal_basis.value,
            "provenance": str(activity.legal_basis.provenance),
            "unrecognised": activity.legal_basis.unrecognised,
        },
        # Where the mapping file states each field it supplies (#50): a rule
        # (`system`, by its pattern), a domain's default or the organisation's;
        # null for a field it does not supply. Beside the fields a sign-off covers
        # rather than inside them, so a value that moves from a rule to a default
        # unchanged reopens no approval.
        "stated": {
            key: (
                {"level": s.level, "name": s.name or None, "line": s.line}
                if (s := activity.stated.get(key))
                else None
            )
            for key in DEFAULT_KEYS
        },
        "reads": list(activity.inputs),
        "writes": list(activity.outputs),
        "runs": activity.runs,
        "events": activity.events,
        "first_seen": _when(activity.first_seen),
        "last_seen": _when(activity.last_seen),
        "evidenced": activity.evidenced,
        "gaps": activity.gaps(lang),
        # What ran the job and where what it writes lives, as its events say
        # (#39); `null` where they say nothing.
        "ran_on": activity.stack.ran_on or None,
        "ran_on_kind": activity.stack.ran_on_kind or None,
        "stored_in": activity.stack.stored_in or None,
        "stored_in_kind": activity.stack.stored_in_kind or None,
    }


@singledispatch
def xlsx(record: object) -> bytes:
    """The workbook, as bytes.

    openpyxl is imported inside each implementation rather than at module
    scope so that `qedro events`, and every text rendering, pays nothing for a
    format they do not produce.
    """
    raise TypeError(f"no workbook for {type(record).__name__}")


@xlsx.register
def _(record: Record) -> bytes:
    from .xlsx import workbook

    return workbook(record)


@xlsx.register
def _(record: quality_module.Record) -> bytes:
    from .xlsx import quality_workbook

    return quality_workbook(record)


#: How many unchecked datasets to name before summarising the rest. A list that
#: simply stops looks like the whole list, so the remainder is always counted.
UNCHECKED_SHOWN = 25


@text.register
def _(record: quality_module.Record, *, symbol: bool = True, width: int = 88) -> str:
    out: list[str] = [heading(record)]
    out.append("")

    for dataset in record.datasets:
        domain = f"  ({dataset.domain})" if dataset.domain else ""
        out.append(f"  {dataset.key}{domain}")
        out.append(f"    asserted by   {', '.join(dataset.asserted_by)}")
        out.append(f"    runs          {dataset.runs} in window, last {_when(dataset.last_seen)}")
        held = len(dataset.expectations) - len(dataset.failing())
        out.append(
            f"    expectations  {len(dataset.expectations)} — "
            f"{held} held, {len(dataset.failing())} failed"
        )
        out.extend(f"      {line}" for line in _expectations_text(dataset))
        out.append("")

    out.extend(_unchecked_text(record))
    out.extend(_scope_text(record.scope, width=width, title="Scope of this history"))
    out.append("")
    out.extend(
        _verdict_text(
            record,
            EARNED_QUALITY,
            symbol=symbol,
            withheld="history",
        )
    )

    return "\n".join(out) + "\n"


def _expectations_text(dataset) -> list[str]:
    """One line per expectation.

    Words rather than tick and cross glyphs: this file already has one
    character whose font coverage is thin, and a result nobody can read is
    worse than a longer line.
    """
    out = []
    for e in dataset.expectations:
        marker = "held  " if e.holds else "FAILED"
        detail = words.count(e.runs, "run")
        if not e.holds:
            detail += f", {e.failures} failed, last {_when(e.last_failure)}"
        out.append(f"{marker}  {e.describe:<52} {detail}")
    return out


def _unchecked_text(record: quality_module.Record) -> list[str]:
    """The half of the artefact that is about absence.

    Not a footnote. A dataset with no assertions and a dataset with no
    failures read identically in any summary, and they are opposites.
    """
    if not record.unchecked:
        return []
    out = [f"  Not checked — {len(record.unchecked)} datasets carry no assertions at all"]
    for key in record.unchecked[:UNCHECKED_SHOWN]:
        out.append(f"    {key}")
    if len(record.unchecked) > UNCHECKED_SHOWN:
        out.append(f"    … and {len(record.unchecked) - UNCHECKED_SHOWN} more")
    return out + [""]


@markdown.register
def _(record: quality_module.Record) -> str:
    controller = record.controller.name or "_no controller declared_"
    out = [f"# Data quality assertion history — {controller}", ""]

    out += [
        "| Dataset | Domain | Expectations | Runs | Failed | Last asserted |",
        "|---|---|---|---|---|---|",
    ]
    for d in record.datasets:
        out.append(
            f"| `{d.key}` | {d.domain or '—'} | {len(d.expectations)} | {d.runs} "
            f"| {len(d.failing())} | {_when(d.last_seen)} |"
        )

    if record.unchecked:
        out += ["", f"## Not checked — {len(record.unchecked)} datasets", ""]
        out += [
            (
                "These appeared in lineage and carry no assertions. "
                "**Not checked is not the same as passed.**"
            ),
            "",
        ]
        out += [f"- `{key}`" for key in record.unchecked[:UNCHECKED_SHOWN]]
        if len(record.unchecked) > UNCHECKED_SHOWN:
            out.append(f"- … and {len(record.unchecked) - UNCHECKED_SHOWN} more")

    out += _scope_markdown(record.scope)
    out += _verdict_markdown(
        record, "This history accounts for every dataset in view.", withheld="history"
    )

    return "\n".join(out)


@json.register
def _(record: quality_module.Record, *, indent: int = 2) -> str:
    payload = {
        "qedro": _document("quality"),
        "controller": {
            "name": record.controller.name,
            "contact": record.controller.contact,
        },
        "datasets": [
            {
                "dataset": d.key,
                "domain": d.domain,
                "asserted_by": list(d.asserted_by),
                "runs": d.runs,
                "checks": d.checks,
                "failures": d.failures,
                "holds": d.holds,
                "first_seen": _when(d.first_seen),
                "last_seen": _when(d.last_seen),
                "expectations": [
                    {
                        "assertion": e.assertion,
                        "column": e.column,
                        "runs": e.runs,
                        "failures": e.failures,
                        "holds": e.holds,
                        "first_seen": _when(e.first_seen),
                        "last_seen": _when(e.last_seen),
                        "last_failure": _when(e.last_failure),
                    }
                    for e in d.expectations
                ],
            }
            for d in record.datasets
        ],
        # A list rather than a count. The count is what a reader reacts to and
        # the names are what they act on, and a consumer needs the names.
        "unchecked": list(record.unchecked),
        "scope": {
            "source": record.scope.source,
            "window": {"since": _when(record.scope.since), "until": _when(record.scope.until)},
            "events": record.scope.events,
            "datasets": record.scope.datasets,
            "checked": record.scope.checked,
            "unchecked": record.scope.unchecked,
            "checks": record.scope.checks,
            "failures": record.scope.failures,
            "domains_filter": list(record.scope.domains_filter),
            "left_out": [
                {"domain": domain, "datasets": n, "guessed": guessed}
                for domain, n, guessed in record.scope.left_out
            ],
            "domains_declared": list(record.scope.domains_declared),
            "domains_seen": list(record.scope.domains_seen),
            "domains_guessed": list(record.scope.domains_guessed),
            "domains_mapped": list(record.scope.domains_mapped),
            "domains_silent": list(record.scope.domains_silent),
            "passed_over": list(record.scope.passed_over),
            "duplicates": record.scope.duplicates,
            "read": _read_json(record.scope.read),
            "statement": [
                {"label": label, "text": text} for label, text in _scope_rows(record.scope)
            ],
            "out_of_view": record.scope.OUT_OF_VIEW,
        },
        "complete": record.complete,
        # The sentence the mark finishes, whether or not it was earned.
        "earned": EARNED_QUALITY,
        "reasons": list(record.completeness.reasons),
    }
    return _dumps(payload, record, indent)


# --- provenance -------------------------------------------------------------


@text.register
def _(record: provenance_module.Record, *, symbol: bool = True, width: int = 88) -> str:
    out: list[str] = [heading(record), ""]

    for step in record.steps:
        indent = "  " + "  " * step.depth
        out.append(f"{indent}{step.dataset}")
        out.extend(_step_text(step, indent + "  "))
        out.append("")

    out.extend(_scope_text(record.scope, width=width, title="Scope of this chain"))
    out.append("")
    out.extend(
        _verdict_text(
            record,
            EARNED_PROVENANCE,
            symbol=symbol,
            withheld="chain",
        )
    )
    return "\n".join(out) + "\n"


def _step_text(step, indent: str) -> list[str]:
    if not step.production:
        return [f"{indent}— {step.ended}"]

    p = step.production
    run = f"{p.run_id or 'unreported'} ({p.event_type.lower()}), {_when(p.when)}"
    out = [
        f"{indent}produced by   {p.job}",
        f"{indent}platform      {_platform(p.stack)}",
        f"{indent}run           {run}",
        f"{indent}code          {p.code.describe()}",
    ]
    if p.code.branch or p.code.path:
        where = " ".join(x for x in (p.code.branch, p.code.path) if x)
        out.append(f"{indent}              {where}")
    out.append(f"{indent}signature     {p.signature.describe()}")
    # One hop further out than the commit: the application release behind the
    # data this run read, rather than behind the pipeline. Printed even when
    # unknown, because a line that appears only when populated teaches a reader
    # that its absence means there was nothing to report. See #25.
    out.append(f"{indent}source        {p.published.describe()}")
    # What was checked on each input as this run read it (#64), one line each,
    # including an input nothing checked: an absent line would read as nothing to say.
    for i, checked in enumerate(p.checks):
        label = "checks" if i == 0 else ""
        out.append(f"{indent}{label:<14}{checked.dataset}: {checked.describe()}")
    if step.also_produced_by:
        out.append(
            f"{indent}also          {words.count(step.also_produced_by, 'other run')} "
            "wrote this in the window"
        )
    if step.ended:
        out.append(f"{indent}— {step.ended}")
    return out


@markdown.register
def _(record: provenance_module.Record) -> str:
    out = [f"# Provenance of `{record.dataset}`", ""]
    out += [
        (
            "| Depth | Dataset | Produced by | Platform | Commit | Signature "
            "| Source published by | Checks on what it read |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for step in record.steps:
        if step.production:
            p = step.production
            out.append(
                f"| {step.depth} | `{step.dataset}` | `{p.job}` | {_platform(p.stack)} "
                f"| {p.code.short or '—'} | {p.signature.describe()} "
                f"| {p.published.describe()} | {_checks_markdown(p)} |"
            )
        else:
            out.append(f"| {step.depth} | `{step.dataset}` | — | — | — | — | _{step.ended}_ | — |")

    out += _scope_markdown(record.scope)
    out += _verdict_markdown(record, "Every step ran under a signed commit.", withheld="chain")
    return "\n".join(out)


def _checks_markdown(production) -> str:
    if not production.checks:
        return "—"
    return "; ".join(f"`{c.dataset}`: {c.describe()}" for c in production.checks)


@json.register
def _(record: provenance_module.Record, *, indent: int = 2) -> str:
    payload = {
        "qedro": _document("provenance"),
        "dataset": record.dataset,
        "steps": [
            {
                "dataset": s.dataset,
                "depth": s.depth,
                "ended": s.ended,
                "also_produced_by": s.also_produced_by,
                "production": None
                if not s.production
                else {
                    "job": s.production.job,
                    "run_id": s.production.run_id,
                    "event_type": s.production.event_type,
                    "when": _when(s.production.when),
                    "reads": list(s.production.reads),
                    # What the events say ran the job and where its output
                    # lives (#39); `null` where they say nothing.
                    "ran_on": s.production.stack.ran_on or None,
                    "stored_in": s.production.stack.stored_in or None,
                    # The kind each label is, which the PDF draws as an icon.
                    "ran_on_kind": s.production.stack.ran_on_kind or None,
                    "stored_in_kind": s.production.stack.stored_in_kind or None,
                    "code": {
                        "repository": s.production.code.repository,
                        "commit": s.production.code.commit,
                        "branch": s.production.code.branch,
                        "path": s.production.code.path,
                    },
                    # Three states, never two. `null` is *nobody reported*, and
                    # a consumer that read it as false would be inventing a
                    # finding the chain does not support.
                    "signed": s.production.signature.signed,
                    "signature_reported_by": s.production.signature.reported_by,
                    "authorised": s.production.authorised,
                    # One hop further out: the application release behind what
                    # this run read. `null` throughout when nothing reported it,
                    # for the same reason `signed` is — a consumer reading an
                    # empty string as *unpublished* would invent a finding.
                    "source_published": None
                    if not s.production.published.known
                    else {
                        "by": s.production.published.by,
                        "release": s.production.published.release or None,
                        "version": s.production.published.version or None,
                        "table": s.production.published.table or None,
                    },
                    # The lines the text and PDF print for this run, so a reader
                    # of the JSON says each state as qedro does instead of
                    # working the words out from the fields above.
                    "describe": {
                        "code": s.production.code.describe(),
                        "signature": s.production.signature.describe(),
                        "source": s.production.published.describe(),
                        "platform": s.production.stack.describe() or "not reported",
                    },
                    # What was checked on each input as this run read it (#64):
                    # beside the fields a sign-off covers, so no approval reopens.
                    "checks": [
                        {
                            "dataset": c.dataset,
                            "checks": [
                                {
                                    "assertion": k.assertion,
                                    "column": k.column,
                                    "success": k.success,
                                    "job": k.job,
                                    "run_id": k.run_id,
                                    "when": _when(k.when),
                                }
                                for k in c.checks
                            ],
                            "describe": c.describe(),
                        }
                        for c in s.production.checks
                    ],
                },
            }
            for s in record.steps
        ],
        "scope": {
            "source": record.scope.source,
            "dataset": record.scope.dataset,
            "window": {"since": _when(record.scope.since), "until": _when(record.scope.until)},
            "events": record.scope.events,
            "steps": record.scope.steps,
            "with_commit": record.scope.with_commit,
            "with_signature": record.scope.with_signature,
            "with_publisher": record.scope.with_publisher,
            "ends_unproduced": record.scope.ends_unproduced,
            "ends_at_depth": record.scope.ends_at_depth,
            "depth_limit": record.scope.depth_limit,
            "inputs": record.scope.inputs,
            "inputs_checked": record.scope.inputs_checked,
            "inputs_failed": record.scope.inputs_failed,
            "passed_over": list(record.scope.passed_over),
            "duplicates": record.scope.duplicates,
            "read": _read_json(record.scope.read),
            "statement": [
                {"label": label, "text": text} for label, text in _scope_rows(record.scope)
            ],
            "out_of_view": record.scope.OUT_OF_VIEW,
        },
        "complete": record.complete,
        # The sentence the mark finishes, whether or not it was earned.
        "earned": EARNED_PROVENANCE,
        "reasons": list(record.completeness.reasons),
    }
    return _dumps(payload, record, indent)


@xlsx.register
def _(record: provenance_module.Record) -> bytes:
    from .xlsx import provenance_workbook

    return provenance_workbook(record)


# --- the deployer view -------------------------------------------------------


# --- the erasure projection, #4 -------------------------------------------
#
# The rule this projection lives under, in every format: **it reports datasets,
# not rows.** The scope statement carries the sentence, and nothing below is
# allowed to phrase a finding in a way that outruns it — a descendant is
# *written since the tombstone*, never *erased*, and *rebuilt* only where the
# event said the contents were replaced (#35). The difference is the whole
# reason the projection is safe to ship.


def _platform(stack) -> str:
    """What ran a step and where its data lives, or that the events did not say.

    Printed either way: a line that appeared only when populated would teach a
    reader that its absence means there was nothing to report (#25, #39).
    """
    return stack.describe() or "not reported"


def _reached_text(descendant) -> str:
    """What happened to one descendant since the erasure, in one line."""
    runs = words.count(descendant.runs_since, "run")
    if descendant.how == "rebuilt":
        return f"rebuilt {_when(descendant.rebuilt)} — {runs} since the tombstone"
    if descendant.how == "written":
        return f"written {_when(descendant.written)} — {runs} since the tombstone"
    if descendant.how == "appended":
        return f"only appended to — {runs} since the tombstone"
    if descendant.reached_through:
        return (
            f"a view, storing no rows — reached through {words.codes(descendant.reached_through)}"
        )
    if descendant.incomplete:
        n = descendant.incomplete
        return (
            f"not known — {n} {words.plural(n, 'run', 'runs')} started after the "
            f"tombstone and never reported completion"
        )
    return "not written since the tombstone"


def _how_text(descendant) -> str:
    """What a descendant's state does not show, where that changes what it means, or ""."""
    if descendant.how == "written":
        return "not reported, so not shown to have replaced the contents"
    if descendant.how == "appended":
        return "appends only, so what it held before the erasure is still there"
    return ""


@text.register
def _(record: erasure_module.Record, *, symbol: bool = True, width: int = 88) -> str:
    out = [heading(record), ""]
    out += _detail("tombstone", record.tombstone.describe(), width=width)
    out.append("")

    if not record.descendants:
        out.append("  nothing in the window read it — no descendants were found")
        out.append("")
    for descendant in _depth_first(record):
        indent = "  " + "  " * descendant.depth
        out.append(f"{indent}{descendant.dataset}")
        out.append(f"{indent}  derived by    {descendant.through or 'unreported'}")
        out.append(f"{indent}  platform      {_platform(descendant.stack)}")
        out.append(f"{indent}  state         {_reached_text(descendant)}")
        if how := _how_text(descendant):
            out.append(f"{indent}  how           {how}")
        if descendant.truncated:
            out.append(f"{indent}  — the walk stopped here at the depth limit")
        out.append("")

    out.extend(_scope_text(record.scope, width=width, title="Scope of this record"))
    out.append("")
    out.extend(_verdict_text(record, record.tombstone.earned(), symbol=symbol, withheld="record"))
    return "\n".join(out) + "\n"


def _depth_first(record) -> list:
    """The descendants with each one directly under the dataset it came from.

    The walk finds them breadth-first, and indenting that order by depth put a
    dataset under whichever sibling of its parent happened to come last — the
    indentation claimed a derivation the record did not.
    """
    children: dict[str, list] = {}
    for d in record.descendants:
        children.setdefault(d.parent or record.dataset, []).append(d)
    out: list = []

    def visit(key: str) -> None:
        for d in children.get(key, []):
            out.append(d)
            visit(d.dataset)

    visit(record.dataset)
    # Anything the walk could not hang on a parent still gets printed.
    return out + [d for d in record.descendants if d not in out]


@markdown.register
def _(record: erasure_module.Record) -> str:
    out = [f"# Erasure of `{record.dataset}`", ""]
    out += [f"**Tombstone:** {record.tombstone.describe()}", ""]
    if record.descendants:
        out += [
            "| Depth | Descendant | Derived by | Platform | Since the tombstone |",
            "|---|---|---|---|---|",
        ]
        for d in record.descendants:
            how = f" — {_how_text(d)}" if _how_text(d) else ""
            state = _reached_text(d) + how + (" _(depth limit)_" if d.truncated else "")
            out.append(
                f"| {d.depth} | `{d.dataset}` | `{d.through or '—'}` "
                f"| {_platform(d.stack)} | {state} |"
            )
    else:
        out.append("Nothing in the window read it — no descendants were found.")
    out += _scope_markdown(record.scope)
    earned = record.tombstone.earned()
    out += _verdict_markdown(record, f"{earned[0].upper()}{earned[1:]}.", withheld="record")
    return "\n".join(out)


@json.register
def _(record: erasure_module.Record, *, indent: int = 2) -> str:
    payload = {
        "qedro": _document("erasure"),
        "dataset": record.dataset,
        # Its table format when it keeps earlier versions (#75), else `null`.
        "history": record.history or None,
        "stored_in": record.stored_in or None,
        "stored_in_kind": record.stored_in_kind or None,
        "tombstone": {
            "at": _when(record.tombstone.at),
            "provenance": str(record.tombstone.provenance),
            # The lifecycle state that proved it, where one did. Empty on an
            # instant that came from `--since`, which the provenance also says, and
            # on a `DELETE` run (#36), which is not a lifecycle state: `run` says it.
            "lifecycle_state": "" if record.tombstone.state == "DELETE" else record.tombstone.state,
            # The `DELETE` run the instant came from, with its job and the event's
            # `producer` (#36). Beside the paths a sign-off covers.
            "run": {
                "job_type": "DELETE",
                "job": record.tombstone.job,
                "producer": record.tombstone.producer or None,
            }
            if record.tombstone.state == "DELETE"
            else None,
            "evidenced": record.tombstone.evidenced,
            "asserted_at": _when(record.tombstone.asserted_at),
            # How many completed runs could have been the erasure, and whether
            # `--since` picked among them or the latest was taken (#29).
            "candidates": record.tombstone.candidates,
            "chosen_by_since": record.tombstone.chosen_by_since,
            # The line the text and PDF print, so a consumer shows the same words.
            "describe": record.tombstone.describe(),
            # The commit the instant came from, when it came from the table's own
            # record: a Delta history's version (#82) or an Iceberg snapshot and its
            # operation (#91). Beside the paths a sign-off covers, which `provenance`
            # already is.
            "history": {
                "file": record.tombstone.history_file,
                "version": record.tombstone.version,
                "snapshot": record.tombstone.snapshot or None,
                "operation": record.tombstone.operation or None,
                "deleted_rows": record.tombstone.deleted_rows,
            }
            if record.tombstone.from_history
            else None,
        },
        "descendants": [
            {
                "dataset": d.dataset,
                "depth": d.depth,
                "derived_by": d.through,
                # The dataset it was derived from on the walk, so a consumer can
                # draw the same tree the PDF does (#37).
                "derived_from": d.parent,
                # What the events say ran the job that writes it and where it
                # lives (#39); `null` where they say nothing.
                "ran_on": d.stack.ran_on or None,
                "stored_in": d.stack.stored_in or None,
                # The kind each label is, which the PDF draws as an icon.
                "ran_on_kind": d.stack.ran_on_kind or None,
                "stored_in_kind": d.stack.stored_in_kind or None,
                # `null`, not a date and not `false`: *nothing wrote it* and
                # *we could not tell* are different answers, and the second is
                # what `incomplete` is for.
                "written": _when(d.written),
                "rebuilt": _when(d.rebuilt),
                # `rebuilt`, `written` (how not reported), `appended`, or `null`.
                "how": d.how or None,
                "runs_since": d.runs_since,
                "incomplete_runs": d.incomplete,
                "truncated": d.truncated,
                "reached": d.reached,
                # Beside what a sign-off covers (#75): the table format when it keeps
                # earlier versions, and the version of its parent its latest rewrite
                # read, from the input's `version` facet; `null` where none is said.
                "history": d.history or None,
                "read_version": d.read_version or None,
                # A view nothing rewrote, reached because everything it reads that
                # descends from the erased dataset is (#93); `null` for anything else.
                # Beside what a sign-off covers, which `reached` already is.
                "reached_through": list(d.reached_through) or None,
            }
            for d in record.descendants
        ],
        "scope": {
            "source": record.scope.source,
            "window": {
                "since": _when(record.scope.since),
                "until": _when(record.scope.until),
            },
            "events": record.scope.events,
            "descendants": record.scope.descendants,
            # Every dataset the record counts as rewritten in its current version
            # only, because its format keeps earlier ones (#75).
            # `assumed` when no event named the format and it is the catalog's
            # default (#80).
            "history": [
                {"dataset": key, "format": fmt, "assumed": key in record.scope.history_assumed}
                for key, fmt in record.scope.history
            ],
            # Each table checked against the metadata a user handed qedro (#75): the
            # file, the moment it describes, what the snapshots are measured against,
            # and every snapshot kept from before it with the refs that keep it.
            "table_metadata": [
                {
                    "dataset": c.dataset,
                    "file": c.file,
                    "updated": _when(c.updated),
                    "boundary": _when(c.boundary),
                    "boundary_from": c.boundary_from,
                    "kept_before": [
                        {"snapshot": snapshot, "committed": _when(committed), "refs": list(refs)}
                        for snapshot, committed, refs in c.kept_before
                    ],
                }
                for c in record.scope.history_checked
            ],
            "table_metadata_unmatched": list(record.scope.metadata_unmatched),
            # Each Delta table checked against the history export a user handed qedro
            # (#81), and each Snowflake table against an export of its `TABLES` view
            # (#88): `held` says why the data from before may still be there, null when
            # it is not, and `gone` by which versions or when its retention ended.
            # `format` says which of the two the entry is, so a reader labels it from
            # the record rather than from its file's shape.
            "table_history": [
                {
                    "dataset": c.dataset,
                    "format": fmt,
                    "file": c.file,
                    "updated": _when(c.updated),
                    "boundary": _when(c.boundary),
                    "boundary_from": c.boundary_from,
                    "held": c.held or None,
                    "gone": c.gone or None,
                }
                for fmt, checks in (
                    ("delta", record.scope.delta_checked),
                    ("snowflake", record.scope.retention_checked),
                )
                for c in checks
            ],
            "table_history_unmatched": list(record.scope.history_unmatched),
            # Exports whose name ends more than one Delta dataset's key, used for none (#89).
            "table_history_ambiguous": list(record.scope.history_ambiguous),
            "rebuilt": record.scope.rebuilt,
            "written": record.scope.written,
            "appended": record.scope.appended,
            "not_written": record.scope.not_written,
            "through_view": record.scope.through_view,
            "incomplete": record.scope.incomplete,
            "truncated": record.scope.truncated,
            "depth_limit": record.scope.depth_limit,
            "passed_over": list(record.scope.passed_over),
            "duplicates": record.scope.duplicates,
            "read": _read_json(record.scope.read),
            "statement": [
                {"label": label, "text": text} for label, text in _scope_rows(record.scope)
            ],
            "out_of_view": record.scope.OUT_OF_VIEW,
        },
        "complete": record.complete,
        # The sentence the mark finishes, whether or not it was earned.
        "earned": record.tombstone.earned(),
        "reasons": list(record.completeness.reasons),
    }
    return _dumps(payload, record, indent)


@xlsx.register
def _(record: erasure_module.Record) -> bytes:
    from .xlsx import erasure_workbook

    return erasure_workbook(record)


def _models_text(use_case) -> list[str]:
    """One line per version, then where the versions were read from.

    The source is named once rather than on every line, because it is almost
    always the same facet — and it is named at all because a version read from
    a documented facet is evidence only as far as that facet is.
    """
    width = max((len(m.version) for m in use_case.models), default=len("none reported"))
    width = max(width, len("none reported")) if use_case.runs_without_model else width
    out = []
    for m in use_case.models:
        first = m.first_seen.date() if m.first_seen else "?"
        last = m.last_seen.date() if m.last_seen else "?"
        out.append(f"{m.version:<{width}}  {words.count(m.runs, 'run'):>8}, {first} to {last}")
    if use_case.runs_without_model:
        runs = words.count(use_case.runs_without_model, "run")
        out.append(f"{'none reported':<{width}}  {runs:>8}")
    sources = sorted({m.reported_by for m in use_case.models})
    out.append(f"reported in the {', '.join(sources)} run facet")
    return out


def _retention_text(use_case) -> str:
    days = use_case.span_days
    first, last = use_case.activity.first_seen, use_case.activity.last_seen
    if days is None or first is None or last is None:
        return "no dated run records in view"
    enough = "at least six months" if days >= deployer_module.SIX_MONTHS else "less than six months"
    return (
        f"{words.count(use_case.activity.runs, 'run')}, {first.date()} to {last.date()} "
        f"({words.count(days, 'day')}) — {enough} in view"
    )


def _declared_label(entry) -> str:
    return "declared, no lineage"


#: Label column for the deployer view, so the values line up.
_LABEL = 25

#: What each Art. 26 reference is, printed under the value it sits beside. A
#: list of inputs is context for the Art. 26(4) judgement — whether input data
#: is relevant and sufficiently representative — and not evidence that anybody
#: made it; a span of records is context for Art. 26(6) and not a retention
#: policy. Putting the article in the label read as more than that.
_INPUTS_CONTEXT = "context for Art. 26(4), not a check of relevance or representativeness"
_RECORDS_CONTEXT = "context for Art. 26(6), not a retention policy or a compliance finding"


def _hang(label: str, value: str, *, width: int) -> list[str]:
    """A labelled value, wrapped under itself rather than under the label."""
    indent = " " * (4 + _LABEL)
    lines = _wrap(value, width - len(indent)) or [""]
    return [f"    {label:<{_LABEL}}{lines[0]}"] + [f"{indent}{line}" for line in lines[1:]]


@text.register
def _(record: deployer_module.DeployerRecord, *, symbol: bool = True, width: int = 88) -> str:
    out = [heading(record), ""]
    # One line per sentence rather than one wrapped paragraph, so the wrap
    # cannot strand "Art." from "26" or "2" from "December 2027".
    for paragraph in (
        f"{record.regulation}.",
        deployer_module.APPLIES_FROM,
        deployer_module.NOT_DECIDED,
        "Purpose and legal basis are the Art. 30 record's own entries, not restated.",
    ):
        out.extend(f"  {line}" for line in _wrap(paragraph, width - 2))
    out.append("")

    indent = " " * (4 + _LABEL)
    for use_case in record.use_cases:
        a = use_case.activity
        domain = f"  ({a.domain})" if a.domain else ""
        out.append(f"  {a.key}{domain}")
        out += _hang("purpose", _field(a.purpose), width=width)
        out += _hang("legal basis", _field(a.legal_basis), width=width)
        models = _models_text(use_case)
        out.append(f"    {'model version':<{_LABEL}}{models[0]}")
        out.extend(f"{indent}{line}" for line in models[1:])
        latest = use_case.latest
        out.append(
            f"    {'latest run':<{_LABEL}}{_when(latest.when)}, "
            f"model {latest.model_version or 'none reported'}"
        )
        out.append(f"{indent}run {latest.run_id}")
        out += _hang("inputs read", ", ".join(latest.inputs) or "none reported", width=width)
        out.extend(f"{indent}{line}" for line in _wrap(_INPUTS_CONTEXT, width - len(indent)))
        out += _hang("run records", _retention_text(use_case), width=width)
        out.extend(f"{indent}{line}" for line in _wrap(_RECORDS_CONTEXT, width - len(indent)))
        out.append("")

    for entry in record.declared:
        domain = f"  ({entry.domain})" if entry.domain else ""
        out.append(f"  {entry.name}{domain}  — {_declared_label(entry)}")
        out += _hang("purpose", _field(entry.purpose), width=width)
        out += _hang("legal basis", _field(entry.legal_basis), width=width)
        out += _hang("model", f"{entry.model or 'not declared'} (declared)", width=width)
        inputs = ", ".join(entry.inputs) or "not declared"
        out += _hang("inputs read", f"{inputs} (declared)", width=width)
        out.extend(f"{indent}{line}" for line in _wrap(_INPUTS_CONTEXT, width - len(indent)))
        out += _hang("run records", "none — nothing emits lineage for this use", width=width)
        out.extend(f"{indent}{line}" for line in _wrap(_RECORDS_CONTEXT, width - len(indent)))
        if entry.note:
            out += _hang("note", entry.note, width=width)
        out.append("")

    out.extend(_scope_text(record.scope, width=width, title="Scope of this view"))
    out.append("")
    out.extend(
        _verdict_text(
            record,
            EARNED_DEPLOYER,
            symbol=symbol,
            withheld="view",
        )
    )
    return "\n".join(out) + "\n"


@markdown.register
def _(record: deployer_module.DeployerRecord) -> str:
    controller = record.controller.name or "_no controller declared_"
    out = [
        f"# AI use cases, deployer view of the Art. 30 record — {controller}",
        "",
        f"{record.regulation}. {record.application}",
        "",
        "Purpose and legal basis are the Art. 30 record's own entries, not restated.",
        "",
        (
            "| Use case | Domain | Purpose | Legal basis | Source | Model version "
            "| Inputs read, latest run (context for Art. 26(4)) "
            "| Run records in view (context for Art. 26(6)) |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for u in record.use_cases:
        a = u.activity
        versions = "; ".join(f"{m.version} ({words.count(m.runs, 'run')})" for m in u.models)
        out.append(
            f"| `{a.key}` | {a.domain or '—'} | {a.purpose.value or '—'} "
            f"| {a.legal_basis.value or '—'} | {_provenance_cell(a)} | {versions} "
            f"| {', '.join(u.latest.inputs) or '—'} | {_retention_text(u)} |"
        )
    for d in record.declared:
        out.append(
            f"| `{d.name}` | {d.domain or '—'} | {d.purpose.value or '—'} "
            f"| {d.legal_basis.value or '—'} | **{_declared_label(d)}** "
            f"| {d.model or '—'} (declared) | {', '.join(d.inputs) or '—'} (declared) "
            f"| none — no lineage |"
        )

    out += _scope_markdown(record.scope, title="Scope of this view")
    out += _verdict_markdown(
        record, "Every AI use case in this view stands on emitted evidence.", withheld="view"
    )
    return "\n".join(out)


@json.register
def _(record: deployer_module.DeployerRecord, *, indent: int = 2) -> str:
    def sourced(s) -> dict[str, object]:
        return {
            "value": s.value,
            "provenance": str(s.provenance),
            "unrecognised": s.unrecognised,
        }

    payload = {
        # Was a top-level `"view": "deployer"` before 0.4. It moved into the
        # block rather than being kept in both places: which document this is now
        # has one spelling, and two would be the thing this project argues
        # against everywhere else.
        "qedro": _document("ropa", "deployer"),
        "controller": {
            "name": record.controller.name,
            "contact": record.controller.contact,
        },
        "references": {
            "regulation": record.regulation,
            "celex": "02024R1689-20260727",
            "article_26_applies_from": "2027-12-02",
            "article_26_applies_to": "deployers of high-risk AI systems listed in Annex III",
            "high_risk_decided": False,
        },
        "use_cases": [
            {
                "job": u.key,
                "domain": u.activity.domain,
                "evidence": "lineage",
                "purpose": sourced(u.activity.purpose),
                "legal_basis": sourced(u.activity.legal_basis),
                "model_versions": [
                    {
                        "version": m.version,
                        "reported_by": m.reported_by,
                        "runs": m.runs,
                        "first_seen": _when(m.first_seen),
                        "last_seen": _when(m.last_seen),
                    }
                    for m in u.models
                ],
                "runs_without_model_version": u.runs_without_model,
                "latest_run": {
                    "run_id": u.latest.run_id,
                    "when": _when(u.latest.when),
                    "model_version": u.latest.model_version,
                    "inputs": list(u.latest.inputs),
                },
                "run_records": {
                    "runs": u.activity.runs,
                    "first_seen": _when(u.activity.first_seen),
                    "last_seen": _when(u.activity.last_seen),
                    "span_days": u.span_days,
                    # A span, never a retention policy: the events carry none.
                    "retention_policy": None,
                },
            }
            for u in record.use_cases
        ],
        "declared": [
            {
                "name": d.name,
                "domain": d.domain,
                "evidence": "declared",
                "purpose": sourced(d.purpose),
                "legal_basis": sourced(d.legal_basis),
                "model": d.model,
                "inputs": list(d.inputs),
                "note": d.note,
                "run_records": None,
            }
            for d in record.declared
        ],
        "scope": {
            "source": record.scope.source,
            "window": {"since": _when(record.scope.since), "until": _when(record.scope.until)},
            "windowed": record.scope.windowed,
            "events": record.scope.events,
            "activities": record.scope.activities,
            "use_cases": record.scope.use_cases,
            "declared": record.scope.declared,
            "runs": record.scope.runs,
            "passed_over": list(record.scope.passed_over),
            "duplicates": record.scope.duplicates,
            "read": _read_json(record.scope.read),
            "statement": [
                {"label": label, "text": text} for label, text in _scope_rows(record.scope)
            ],
            "out_of_view": record.scope.OUT_OF_VIEW,
        },
        "complete": record.complete,
        # The sentence the mark finishes, whether or not it was earned.
        "earned": EARNED_DEPLOYER,
        "reasons": list(record.completeness.reasons),
    }
    return _dumps(payload, record, indent)


@xlsx.register
def _(record: deployer_module.DeployerRecord) -> bytes:
    from .xlsx import deployer_workbook

    return deployer_workbook(record)


@singledispatch
def pdf(record: object) -> bytes:
    """The PDF, as bytes, for every record (#37, #56).

    reportlab is imported inside each implementation, as openpyxl is for the
    workbook, and is an optional extra; a missing one is a sentence naming the
    command. What reaches this default is a comparison of two records, which is
    read beside the records it compares rather than filed, so it has none.
    """
    raise UsageError(
        "PDF output is available for every record, not for a comparison of two "
        "— --out changes.xlsx gives the workbook, and .md or .json the text"
    )


def _pdf_module():
    try:
        from . import pdf as module
    except ImportError:
        raise UsageError(
            "PDF output needs an optional dependency — pip install 'qedro[pdf]'"
        ) from None
    return module


@pdf.register
def _(record: Record) -> bytes:
    return _pdf_module().ropa_document(record)


@pdf.register
def _(record: erasure_module.Record) -> bytes:
    return _pdf_module().erasure_document(record)


@pdf.register
def _(record: provenance_module.Record) -> bytes:
    return _pdf_module().provenance_document(record)


@pdf.register
def _(record: quality_module.Record) -> bytes:
    return _pdf_module().quality_document(record)


@pdf.register
def _(record: deployer_module.DeployerRecord) -> bytes:
    return _pdf_module().deployer_document(record)


@singledispatch
def jsonld(record: object) -> str:
    """The record as linked data, for another privacy tool (#94).

    The Art. 30 record only: it is the one a shared vocabulary has concepts for.
    """
    raise UsageError(
        "JSON-LD output is available for the Art. 30 record only — --out record.json "
        "gives any other record in full"
    )


@jsonld.register
def _(record: Record) -> str:
    payload = linked.ropa(_json.loads(json(record)), record.terms or Vocabulary(name=""))
    return _json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def supports(fmt: str, kind: type) -> bool:
    """Whether *fmt* has a renderer for records of *kind*, rather than a refusal."""
    renderer = FORMATS[fmt]
    return renderer.dispatch(kind) is not renderer.dispatch(object)  # type: ignore[attr-defined]


#: Public name to renderer. The CLI's `--format` choices come from this, so a
#: new format is added in one place.
FORMATS: dict[str, object] = {
    "text": text,
    "markdown": markdown,
    "json": json,
    "jsonld": jsonld,
    "xlsx": xlsx,
    "pdf": pdf,
}

#: Formats that return bytes. A caller has to know before it decides whether
#: standard output is somewhere this can go — see `is_binary`.
BINARY = frozenset({"xlsx", "pdf"})


# --- what changed between two records, #14 ---------------------------------
#
# A comparison prints **no mark of its own**, in any format. ∎ means *this
# artefact stands on its own evidence*, and a comparison's evidence is two
# documents it cannot verify. What it prints instead is each record's own
# verdict, in words rather than as the glyph, so that nothing here can be read
# as a mark this artefact earned.


def _words_for(value) -> str:
    """A provenance as somebody who did not write this tool would say it."""
    from .xlsx import SOURCE

    return SOURCE.get(str(value.provenance), str(value.provenance))


#: How a disagreement between a register and a record reads, by what the
#: **record's** side rests on. Which side is evidence is the whole finding: a
#: register contradicting an emitted facet is a different problem from two
#: hand-maintained documents disagreeing, and the second is not even obviously
#: the register's fault. See cordata-tech/qedro#24.
DISAGREEMENT = {
    "facet": "the register contradicts the evidence",
    "catalog": "two assertions disagree — the record's side is a catalog's tag export",
    "mapping": "two assertions disagree — neither side is evidence",
    "declared": "two assertions disagree — both are hand-maintained",
    "absent": "the register claims something the record cannot see",
}


def _drift_finding(change) -> tuple[str, str]:
    """One finding where a register is being checked against a record."""
    if change.kind == compare_module.ADDED:
        return "in the record and not in the register", "nobody wrote this one down"
    if change.kind == compare_module.REMOVED:
        return "in the register and not in the record", "no pipeline emitted it in the window"
    if change.kind == compare_module.GAINED:
        return f"record: {change.after}", "the register does not list it"
    if change.kind == compare_module.LOST:
        return f"register: {change.before}", "the record does not report it"

    assert change.before is not None and change.after is not None
    said = f"register: {change.before} · record: {change.after}"
    return said, DISAGREEMENT.get(str(change.after.provenance), "")


def _finding(change, *, drift: bool = False) -> tuple[str, str]:
    """One finding as *what it says* and *what it costs*, for text and markdown.

    The second half is the part that does not exist in either document alone: the
    same value resting on something weaker is a loss of evidence, and it is
    spelled out rather than left to a reader who would have to know the ordering
    of `Provenance` to see it.
    """
    if drift:
        return _drift_finding(change)

    words_for = _words_for
    kind = change.kind
    if kind == compare_module.ADDED:
        return "added to the record", ""
    if kind == compare_module.REMOVED:
        return "no longer in the record", "every field it carried went with it"
    if kind == compare_module.GAINED:
        return f"+ {change.after}", ""
    if kind == compare_module.LOST:
        return f"− {change.before}", "no longer reported"

    assert change.before is not None and change.after is not None
    moved = f"{words_for(change.before)} → {words_for(change.after)}"
    if change.before.value == change.after.value:
        # The finding the command exists for: nothing about the value moved.
        verb = "evidence lost" if change.regression else "now evidenced"
        return f"{change.before}, unchanged", f"{verb}: {moved}"
    said = f"{change.before} → {change.after}"
    if change.before.provenance != change.after.provenance:
        return said, f"{'evidence lost' if change.regression else 'now evidenced'}: {moved}"
    return said, ""


def _said(change, *, drift: bool) -> dict[str, str | None]:
    """`_finding` as JSON: what it says, and what it costs or null."""
    says, costs = _finding(change, drift=drift)
    return {"says": says, "costs": costs or None}


def _sides(comparison) -> tuple[tuple[str, object], ...]:
    """The two documents and what to call each one.

    *Before* and *after* are symmetric; *register* and *record* are not, and a
    reader acting on a drift finding needs to know which side is a spreadsheet.
    """
    if comparison.drift:
        return (("register", comparison.register), ("record", comparison.record))
    return (("before", comparison.before), ("after", comparison.after))


def _verdicts_text(comparison, *, width: int) -> list[str]:
    """Each record's verdict, in words. Never this comparison's, which has none."""
    out = ["  The documents' own verdicts" if comparison.drift else "  The records' own verdicts"]
    for label, side in _sides(comparison):
        if side.is_register:
            # Not a blank and not a verdict: a register has none to report, and
            # printing one either way would misdescribe what it is.
            out += _detail(label, "a hand-maintained document; it makes no claim", width=width)
            continue
        if side.complete:
            out += _detail(label, "stands on its own evidence", width=width)
            continue
        out += _detail(label, "does not claim to be a proof:", width=width)
        for reason in side.reasons:
            out += [
                f"{INDENT}! {line}" for line in _wrap(words.plain(reason), width - len(INDENT) - 2)
            ]
    return out


def _attribution(comparison, key: str) -> str:
    """The register row behind these findings: what it is called, and whose it is.

    A drift report whose reader has to go and ask around for who maintains the
    row has done half the job — and the row's own name is how its owner will
    recognise it, which is not always the job key the finding is filed under.
    """
    if not comparison.drift:
        return ""
    entry = comparison.register.entries.get(key)
    if entry is None:
        return "  — not in the register"
    parts = [p for p in (entry.name if entry.name != key else "", entry.owner) if p]
    return f"  — {', '.join(parts)}" if parts else ""


def _comparison_title(comparison) -> str:
    if comparison.drift:
        return "Where the register and the record disagree"
    return "What changed between two records"


@text.register
def _(record: compare_module.Comparison, *, symbol: bool = True, width: int = 88) -> str:
    out = [_comparison_title(record), ""]

    for caution in record.comparability.cautions():
        for line in _wrap(f"! {caution}", width - 2):
            out.append(f"  {line}")
    if record.comparability.cautions():
        out.append("")

    if not record.changes:
        out.append(f"  {_nothing_found(record)}")
        out.append("")
    for entry, changes in record.by_entry():
        out.append(f"  {entry}{_attribution(record, entry)}")
        for change in changes:
            said, cost = _finding(change, drift=record.drift)
            out += _detail(change.label or change.kind, said, width=width)
            if cost:
                out.append(f"{INDENT}{cost}")
        out.append("")

    out.append(f"  {_findings_summary(record)}")
    out.append("")
    out += _scope_text(record.scope, width=width, title="Scope of this comparison")
    out.append("")
    out += _verdicts_text(record, width=width)
    return "\n".join(out) + "\n"


def _nothing_found(comparison) -> str:
    """What to print when the two documents agree on everything compared."""
    if comparison.drift:
        return "every entry in the register agrees with the record"
    return "nothing in the Art. 30 content of these two records differs"


def _findings_summary(comparison) -> str:
    """The count, and how much of it is a loss of evidence rather than a change."""
    unchanged = f"{comparison.unchanged} agree throughout"
    if not comparison.changes:
        return f"no findings; {unchanged}"
    entries = len(comparison.by_entry())
    across = (
        f"{words.count(len(comparison.changes), 'finding')} across "
        f"{entries} {words.plural(entries, 'entry', 'entries')}"
    )
    if comparison.drift:
        # A register disagreeing with a record is not a loss of evidence —
        # nothing was lost, the two were never in step. What a reader needs
        # counted is how many entries only one side knows about.
        only_register = sum(1 for c in comparison.changes if c.kind == compare_module.REMOVED)
        only_record = sum(1 for c in comparison.changes if c.kind == compare_module.ADDED)
        return (
            f"{across}; {only_register} in the register only, "
            f"{only_record} in the record only; {unchanged}"
        )
    return (
        f"{across}, "
        f"{len(comparison.regressions)} of them a loss of evidence; "
        f"{comparison.unchanged} unchanged"
    )


@markdown.register
def _(record: compare_module.Comparison) -> str:
    out = [f"# {_comparison_title(record)}", ""]
    for caution in record.comparability.cautions():
        out.append(f"> **Caution.** {caution}")
        out.append("")

    if record.changes:
        if record.drift:
            # The owner is a column rather than a footnote: it is what turns a
            # list of disagreements into a list of things somebody can go and do.
            out.append("| Activity | Owner | Field | Register vs record | What it means |")
            out.append("|---|---|---|---|---|")
        else:
            out.append("| Activity | Field | What changed | Evidence |")
            out.append("|---|---|---|---|")
        for entry, changes in record.by_entry():
            for index, change in enumerate(changes):
                said, cost = _finding(change, drift=record.drift)
                label = change.label or change.kind
                first = entry if index == 0 else ""
                if record.drift:
                    owner = change.owner if index == 0 else ""
                    out.append(f"| {first} | {owner} | {label} | {said} | {cost or '—'} |")
                else:
                    out.append(f"| {first} | {label} | {said} | {cost or '—'} |")
        out.append("")
    else:
        out.append(_nothing_found(record)[0].upper() + _nothing_found(record)[1:] + ".")
        out.append("")

    summary = _findings_summary(record)
    out.append(summary[0].upper() + summary[1:] + ".")
    out.append("")
    out += _scope_markdown(record.scope, title="Scope of this comparison")
    out.append("")
    out.append(f"## The {'documents' if record.drift else 'records'} own verdicts")
    out.append("")
    for name, side in _sides(record):
        label = name[0].upper() + name[1:]
        if side.is_register:
            out.append(f"- **{label}** is a hand-maintained document; it makes no claim.")
            continue
        if side.complete:
            out.append(f"- **{label}** stands on its own evidence.")
            continue
        out.append(f"- **{label}** does not claim to be a proof:")
        out += [f"  - {reason}" for reason in side.reasons]
    return "\n".join(out) + "\n"


@json.register
def _(record: compare_module.Comparison, *, indent: int = 2) -> str:
    payload = {
        "qedro": _document("diff"),
        "comparability": {
            "like_for_like": record.comparability.like_for_like,
            "same_source": record.comparability.same_source,
            "sources": list(record.comparability.sources),
            "windows": record.comparability.overlap,
            "same_length": record.comparability.same_length,
            "schemas": list(record.comparability.schemas),
            "versions": list(record.comparability.versions),
            "cautions": list(record.comparability.cautions()),
        },
        "drift": record.drift,
        "findings": [
            {
                "activity": change.entry,
                "entry": change.entry_kind,
                "change": change.kind,
                "field": change.label,
                # `before`/`after` are the register and the record when one side
                # is a register, and the keys say which rather than leaving a
                # consumer to infer it from `drift`.
                ("register" if record.drift else "before"): _finding_side(change.before),
                ("record" if record.drift else "after"): _finding_side(change.after),
                # Stated rather than left to a consumer that would have to know
                # the ordering of `Provenance` to work it out. Never true of a
                # drift finding: nothing was lost, the two were never in step.
                "loses_evidence": False if record.drift else change.regression,
                # The finding in the words the text and Markdown print, so a
                # console shows qedro's sentence rather than writing its own;
                # `costs` is null where the finding costs nothing. As
                # `qedro status --against` gives them.
                **_said(change, drift=record.drift),
                **({"owner": change.owner} if change.owner else {}),
            }
            for change in record.changes
        ],
        "unchanged": record.unchanged,
        "scope": {
            ("register" if record.drift else "before"): _side_json(record.before),
            ("record" if record.drift else "after"): _side_json(record.after),
            "window": {
                "since": _when(record.scope.since),
                "until": _when(record.scope.until),
            },
            "out_of_view": record.scope.OUT_OF_VIEW,
        },
    }
    return _dumps(payload, record, indent)


def _finding_side(value) -> dict[str, object] | None:
    """One side of a finding, or `null` where there was no side at all.

    `null` rather than an empty value: a dataset that was not there is not a
    dataset with an empty name, and a consumer should not have to tell them
    apart by guessing.
    """
    if value is None:
        return None
    return {"value": value.value, "provenance": str(value.provenance)}


def _side_json(side) -> dict[str, object]:
    return {
        "origin": side.origin,
        "source": side.source,
        "schema": side.schema,
        "version": side.version,
        "window": {"since": _when(side.since), "until": _when(side.until)},
        "complete": side.complete,
        "reasons": list(side.reasons),
    }


@xlsx.register
def _(record: compare_module.Comparison) -> bytes:
    from .xlsx import comparison_workbook

    return comparison_workbook(record)


# --- the change list (#43) --------------------------------------------------


def _group_line(group) -> str:
    """`legal basis changed: 2, both need re-approval`."""
    n, needing = len(group.listed), group.needing
    if needing == n:
        need = "needs re-approval" if n == 1 else f"{'both' if n == 2 else 'all'} need re-approval"
    elif needing == 0:
        need = "outside what a sign-off covers"
    else:
        need = f"{needing} {words.plural(needing, 'needs', 'need')} re-approval"
    return f"{group.kind}: {n}, {need}"


def _what(item) -> str:
    """What one change did, as `qedro diff` says it, with the field named where its
    kind does not name it: evidence lost or gained, and a classification term."""
    change = item.change
    said, cost = _finding(change)
    shows = change.kind in (compare_module.REGRESSED, compare_module.REPAIRED)
    if shows or change.field.startswith("classification."):
        said = f"{change.label}: {said}"
    return f"{said} ({cost})" if cost else said


def _listed_line(item) -> str:
    """One change under its kind: the activity, then what changed."""
    line = f"{item.change.entry}: {_what(item)}"
    if not item.reapprove:
        line += " — outside what a sign-off covers"
    return line


def _covered_line(listing) -> str:
    """Whether an approval of the earlier record covers the later one, by file name;
    the scope gives both paths in full."""
    before = Path(listing.comparison.before.origin).name
    after = Path(listing.comparison.after.origin).name
    if listing.covered:
        return f"An approval of {before} also covers {after}: nothing a sign-off covers changed."
    n, of = listing.needing, listing.count
    counted = (
        f"all {words.count(n, 'change')} need"
        if n == of and n > 1
        else f"{words.count(n, 'change')} of {of} {words.plural(n, 'needs', 'need')}"
    )
    return f"An approval of {before} does not cover {after}: {counted} a person to look again."


@text.register
def _(record: changes_module.ChangeList, *, symbol: bool = True, width: int = 88) -> str:
    comparison = record.comparison
    out = ["What changed between two records, by kind", ""]
    for caution in comparison.comparability.cautions():
        out += [f"  {line}" for line in _wrap(f"! {caution}", width - 2)]
    if comparison.comparability.cautions():
        out.append("")
    out += [f"  {line}" for line in _wrap(_covered_line(record), width - 2)]
    out.append("")
    for group in record.groups:
        out.append(f"  {_group_line(group)}")
        for item in group.listed:
            wrapped = _wrap(_listed_line(item), width - 6)
            out += [f"    {wrapped[0]}", *(f"      {line}" for line in wrapped[1:])]
        out.append("")
    if record.others:
        out.append(f"  covered, and not among what qedro diff compares: {len(record.others)}")
        out += [f"    {other}" for other in record.others]
        out.append("")
    out += [f"  {line}" for line in _wrap(changes_module.RULE, width - 2)]
    out.append("")
    out += _scope_text(comparison.scope, width=width, title="Scope of this comparison")
    out.append("")
    out += _verdicts_text(comparison, width=width)
    return "\n".join(out) + "\n"


@markdown.register
def _(record: changes_module.ChangeList) -> str:
    comparison = record.comparison
    out = ["# What changed between two records, by kind", ""]
    for caution in comparison.comparability.cautions():
        out += [f"> **Caution.** {caution}", ""]
    out += [_covered_line(record), ""]
    if record.groups:
        out += ["| Kind | Activity | What changed | Needs re-approval |", "|---|---|---|---|"]
        for group in record.groups:
            for index, item in enumerate(group.listed):
                kind = f"**{_group_line(group)}**" if index == 0 else ""
                needs = "yes" if item.reapprove else "no"
                out.append(f"| {kind} | {item.change.entry} | {_what(item)} | {needs} |")
        out.append("")
    if record.others:
        out += ["Covered, and not among what `qedro diff` compares:", ""]
        out += [f"- {other}" for other in record.others]
        out.append("")
    out += [changes_module.RULE, ""]
    out += _scope_markdown(comparison.scope, title="Scope of this comparison")
    return "\n".join(out) + "\n"


@json.register
def _(record: changes_module.ChangeList, *, indent: int = 2) -> str:
    comparison = record.comparison
    payload = {
        "qedro": _document("diff", "changes"),
        "comparability": {
            "like_for_like": comparison.comparability.like_for_like,
            "cautions": list(comparison.comparability.cautions()),
        },
        "reapproval": {
            # Whether an approval of `before` covers `after`, by the sign-off's own hash.
            "covered": record.covered,
            "needed": record.needing,
            "of": record.count,
            "rule": changes_module.RULE,
            "says": _covered_line(record),
        },
        "kinds": [
            {
                "kind": group.kind,
                "count": len(group.listed),
                "needing_reapproval": group.needing,
                "changes": [
                    {
                        "activity": item.change.entry,
                        "entry": item.change.entry_kind,
                        "change": item.change.kind,
                        "field": item.change.label,
                        "before": _finding_side(item.change.before),
                        "after": _finding_side(item.change.after),
                        "loses_evidence": item.change.regression,
                        "needs_reapproval": item.reapprove,
                        **_said(item.change, drift=False),
                    }
                    for item in group.listed
                ],
            }
            for group in record.groups
        ],
        "other_covered_changes": list(record.others),
        "unchanged": comparison.unchanged,
        "scope": {
            "before": _side_json(comparison.before),
            "after": _side_json(comparison.after),
            "out_of_view": comparison.scope.OUT_OF_VIEW,
        },
    }
    return _dumps(payload, record, indent)


@xlsx.register
def _(record: changes_module.ChangeList) -> bytes:
    from .xlsx import changes_workbook

    return changes_workbook(record)


#: File suffix to format, for inferring from `--out`. Someone writing
#: `--out ropa.md` means markdown, and silently filling that file with terminal
#: text would be a small lie in the one artefact that must not contain any.
BY_SUFFIX = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".jsonld": "jsonld",
    ".txt": "text",
    ".xlsx": "xlsx",
    ".pdf": "pdf",
}


def names() -> Iterable[str]:
    return FORMATS.keys()


def is_binary(fmt: str) -> bool:
    """Whether this format produces bytes rather than text."""
    return fmt in BINARY


def infer(out: str | None, *, default: str = "text") -> str:
    """The format implied by an output filename, or *default*.

    Only consulted when `--format` was not given, so an explicit flag always
    wins over a guess made from a file extension.
    """
    if not out:
        return default
    suffix = out[out.rfind(".") :].lower() if "." in out else ""
    return BY_SUFFIX.get(suffix, default)
