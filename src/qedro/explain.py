"""Every value in a record, explained in a sentence a reviewer can follow (#48).

An explanation says where a value came from, built only from facts the record
already holds — the job, the run whose event carried it, the mapping rule and
the line it is on, the declaration — and which requirement the field answers.
It names what it rests on, so a reader, or the console, can follow it there.

What it never does is judge. No *therefore lawful*, no *valid*, no *correct*:
whether a legal basis is the right one is a person's call (#41), and a sentence
that sounded like an answer would be the green shield in prose.
`tests/test_explain.py` holds every explanation to that, and to never saying
more than the provenance it is built from.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .config import DOMAIN, SYSTEM, Stated
from .references import Reference, References
from .ropa import Provenance, Sourced

if TYPE_CHECKING:
    from .config import Controller
    from .declared import Declared
    from .ropa import Activity, Classification, Record

#: The words a field is called by in a sentence.
LABELS = {
    "purpose": "purpose",
    "legal_basis": "legal basis",
    "recipients": "recipients",
    "security_measures": "security measures",
}


@dataclass(frozen=True)
class Link:
    """Something an explanation rests on, for a reader to follow."""

    #: `run`, `rule`, `declaration`, `dataset`, `job` or `file`.
    kind: str
    #: The run id, the rule's pattern, the declared activity's name, the
    #: dataset or job key, or for a `file` the key in it the value is under.
    id: str
    file: str = ""
    line: int | None = None


@dataclass(frozen=True)
class Explanation:
    text: str
    answers: Reference | None
    rests_on: tuple[Link, ...] = ()


def _at(file: str, line: int | None) -> str:
    return f"{file} (line {line})" if line else file


def _vocabulary(sourced: Sourced, label: str, vocabulary: str) -> str:
    if not sourced.unrecognised:
        return ""
    return f" `{sourced.value}` is not a {label} the `{vocabulary}` vocabulary defines."


def _clauses(parts: Sequence[str]) -> str:
    """Clauses joined in a sentence: *a*, *a and b*, *a, b, and c*."""
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def _series(parts: Sequence[str]) -> str:
    """Clauses that follow a first one in the sentence: *and a*, *a, and b*."""
    return ", ".join(parts[:-1]) + f", and {parts[-1]}" if len(parts) > 1 else f"and {parts[0]}"


def _link(where: Stated, file: str) -> Link:
    """A rule is a `rule` link by its pattern; a default is the key it is under."""
    if where.level == SYSTEM:
        return Link("rule", where.name, file, where.line)
    key = f"domains.{where.name}" if where.level == DOMAIN else "defaults"
    return Link("file", key, file, where.line)


def _below(activity: Activity, where: Stated, subject: str) -> str:
    """Why a default supplied a value: every level below it that applies to the
    job, and that it sets none, or that no rule matches *subject* at all (#50)."""
    parts = [] if activity.rule is not None else [f"no rule matches {subject}"]
    for level in activity.levels:
        if level == where:
            break
        parts.append(f"{level} sets none")
    return _clauses(parts)


def _defaults_silent(activity: Activity) -> tuple[list[str], list[Link]]:
    """The defaults that apply to a job, each said to set none, for a value that
    nothing states."""
    levels = [level for level in activity.levels if level.level != SYSTEM]
    return [f"{level} sets none" for level in levels], [
        _link(level, activity.mapping) for level in levels
    ]


def _window(activity: Activity) -> str:
    n = activity.runs
    times = "once" if n == 1 else f"{n} times"
    if activity.first_seen and activity.last_seen:
        first, last = activity.first_seen.date(), activity.last_seen.date()
        when = f" on {first}" if first == last else f" between {first} and {last}"
    else:
        when = ""
    return f" The job ran {times} in the window{when}."


def activity_value(
    activity: Activity,
    field_name: str,
    sourced: Sourced,
    *,
    references: References,
    vocabulary: str,
) -> Explanation:
    """The purpose or the legal basis of a job that emitted lineage."""
    label = LABELS[field_name]
    job = activity.key
    answers = references.answers(field_name)
    tail = _vocabulary(sourced, label, vocabulary)

    if sourced.provenance is Provenance.FACET:
        run = f", on run `{sourced.run}`" if sourced.run else ""
        return Explanation(
            f"Emitted by `{job}` in its `processing` facet{run}.{_window(activity)}{tail}",
            answers,
            (Link("run", sourced.run),) if sourced.run else (),
        )

    # A job that emitted one earlier in the window and has stopped (#66).
    none = (
        f"stopped emitting a {label} in a `processing` facet after run `{sourced.last_emitted}`"
        if sourced.last_emitted
        else f"emitted no {label} in a `processing` facet"
    )
    stated = sourced.stated
    if sourced.provenance is Provenance.MAPPING and stated and stated.level != SYSTEM:
        # A domain's or the organisation's default (#50): which one, and why it
        # applied, so a reviewer sees how general the assertion was.
        return Explanation(
            f"Asserted in {_at(sourced.file, sourced.line)}, {stated}, because `{job}` "
            f"{none}, and {_below(activity, stated, 'it')}.{tail}",
            answers,
            (_link(stated, sourced.file),),
        )
    if sourced.provenance is Provenance.MAPPING:
        return Explanation(
            f"Asserted in {_at(sourced.file, sourced.line)}, rule `{sourced.rule}`, because "
            f"`{job}` {none}.{tail}",
            answers,
            (Link("rule", sourced.rule, sourced.file, sourced.line),),
        )

    # Absent. Say which sources were looked at and found silent, and nothing else.
    links: list[Link] = []
    if activity.rule is not None:
        rule = activity.rule
        at = _at(activity.mapping, rule.line)
        parts = [f"the rule that matches it in {at}, `{rule.pattern}`, sets none"]
        links.append(Link("rule", rule.pattern, activity.mapping, rule.line))
    elif activity.mapping:
        parts = [f"no rule in {activity.mapping} matches it"]
    else:
        parts = ["there is no mapping file"]
    silent, silent_links = _defaults_silent(activity)
    emitted = none if sourced.last_emitted else "emitted none in a `processing` facet"
    return Explanation(
        f"Nothing states a {label}: `{job}` {emitted}, {_series([*parts, *silent])}.",
        answers,
        (*links, *silent_links),
    )


def activity_list(
    activity: Activity, field_name: str, values: tuple[str, ...], *, references: References
) -> Explanation:
    """Recipients or security measures of a job: only ever from the mapping file,
    by a rule or a domain's or the organisation's default."""
    label = LABELS[field_name]
    job = activity.key
    answers = references.answers(field_name)
    rule = activity.rule
    stated = activity.stated.get(field_name)
    if values and stated is not None and stated.level != SYSTEM:
        return Explanation(
            f"Asserted in {_at(activity.mapping, stated.line)}, {stated}, since "
            f"{_below(activity, stated, f'`{job}`')}. Lineage carries no {label}, so they "
            "can only be asserted.",
            answers,
            (_link(stated, activity.mapping),),
        )
    if values and rule is not None:
        return Explanation(
            f"Asserted in {_at(activity.mapping, rule.line)}, rule `{rule.pattern}`. Lineage "
            f"carries no {label}, so they can only be asserted.",
            answers,
            (Link("rule", rule.pattern, activity.mapping, rule.line),),
        )
    silent, silent_links = _defaults_silent(activity)
    also = f", {_series(silent)}" if silent else ""
    if rule is not None:
        return Explanation(
            f"The rule that matches `{job}` in {_at(activity.mapping, rule.line)}, "
            f"`{rule.pattern}`, names no {label}{also}.",
            answers,
            (Link("rule", rule.pattern, activity.mapping, rule.line), *silent_links),
        )
    where = (
        f"no rule in {activity.mapping} matches it"
        if activity.mapping
        else "there is no mapping file"
    )
    return Explanation(
        f"Nothing names {label} for `{job}`: lineage carries none, {_series([where, *silent])}.",
        answers,
        tuple(silent_links),
    )


#: What each classification key is called in a sentence.
CLASSIFICATION_LABELS = {
    "data_category": "data category",
    "special_category": "special category",
    "subject_type": "category of data subject",
    "residency": "residency",
    "retention": "retention period",
}


def _names(keys: Sequence[str], conjunction: str = "and") -> str:
    named = [f"`{k}`" for k in keys]
    if len(named) <= 2:
        return f" {conjunction} ".join(named)
    return ", ".join(named[:-1]) + f" {conjunction} {named[-1]}"


def classification(
    activity: Activity,
    c: Classification,
    *,
    references: References,
    vocabulary: str,
) -> Explanation:
    """A classification value: always a `tags` dataset facet, and on which datasets."""
    label = CLASSIFICATION_LABELS.get(c.key, c.key)
    job = f"`{activity.key}`"
    sides = []
    if c.reads:
        sides.append(f"{_names(c.reads)}, which {job} reads")
    if c.writes:
        sides.append(f"{_names(c.writes)}, which {'it' if c.reads else job} writes")
    on = ", and on ".join(sides)
    if c.source:
        # A catalog's tag export, not an event (#71): said as what it is.
        tail = (
            f" `{c.value}` is not a {label} the `{vocabulary}` vocabulary defines."
            if c.unrecognised
            else ""
        )
        return Explanation(
            f"The tag export {c.source} gives `{c.key}: {c.value}` for {on}. No event in the "
            f"window tagged {'it' if len({*c.reads, *c.writes}) == 1 else 'them'} with "
            f"`{c.key}`; the export says what the catalog held when it "
            f"was exported, not what a run carried.{tail}",
            references.answers(c.key),
            tuple(Link("dataset", d) for d in (*c.reads, *c.writes)),
        )
    if c.declared_by:
        whose = (
            f" It came in events from {_names(c.declared_by)}; none of {job}'s own events "
            "carried it."
        )
    else:
        whose = f" It came in {job}'s own events."
    tail = (
        f" `{c.value}` is not a {label} the `{vocabulary}` vocabulary defines."
        if c.unrecognised
        else ""
    )
    return Explanation(
        f"The `tags` facet on {on}, gives `{c.key}: {c.value}`.{whose}{tail}",
        references.answers(c.key),
        tuple(Link("dataset", d) for d in (*c.reads, *c.writes))
        + tuple(Link("job", j) for j in c.declared_by),
    )


def unclassified(dataset: str, touched_by: Sequence[str], *, references: References) -> Explanation:
    """A dataset no event classified in a way the record can use."""
    keys = _names(tuple(CLASSIFICATION_LABELS), "or")
    jobs = f" {_names(touched_by)} read or wrote it." if touched_by else ""
    return Explanation(
        f"No event in the window puts a `tags` facet on `{dataset}` with any of {keys}.{jobs}",
        references.answers("data_category"),
        (Link("dataset", dataset),) + tuple(Link("job", j) for j in touched_by),
    )


def controller(who: Controller, *, references: References) -> Explanation:
    """The controller: written by the controller, never in lineage."""
    answers = references.answers("controller")
    where = _at(who.file, who.line)
    if who.name:
        return Explanation(
            f"Stated in {where} under `controller`. Lineage carries no controller, so it "
            "can only be stated.",
            answers,
            (Link("file", "controller", who.file, who.line),) if who.file else (),
        )
    if who.file:
        return Explanation(f"Nothing names a controller: {who.file} states none.", answers)
    return Explanation("Nothing names a controller: there is no qedro.yaml.", answers)


def declared_value(
    entry: Declared,
    field_name: str,
    sourced: Sourced,
    *,
    references: References,
    vocabulary: str,
) -> Explanation:
    """A field of processing that emits no lineage, as somebody declared it."""
    label = LABELS[field_name]
    answers = references.answers(field_name)
    link = (Link("declaration", entry.name, sourced.file, sourced.line),)
    where = _at(sourced.file, sourced.line) or "the activities file"
    if sourced.provenance is Provenance.DECLARED:
        return Explanation(
            f"Declared in {where} for `{entry.name}`, processing that emits no lineage; "
            f"nothing in the events shows it.{_vocabulary(sourced, label, vocabulary)}",
            answers,
            link,
        )
    return Explanation(f"{where} declares `{entry.name}` without a {label}.", answers, link)


def declared_list(
    entry: Declared, field_name: str, values: tuple[str, ...], *, references: References
) -> Explanation:
    label = LABELS[field_name]
    answers = references.answers(field_name)
    where = _at(entry.purpose.file, entry.purpose.line) or "the activities file"
    link = (Link("declaration", entry.name, entry.purpose.file, entry.purpose.line),)
    if values:
        return Explanation(f"Declared in {where} for `{entry.name}`.", answers, link)
    return Explanation(f"{where} declares `{entry.name}` without {label}.", answers, link)


@dataclass(frozen=True)
class Explained:
    """One value of a record with its explanation: a row of the workbook's
    Explanations sheet, a line of `--explain` text."""

    #: The activity, declared activity or dataset it belongs to; the
    #: controller's name for the controller.
    subject: str
    field: str
    value: str
    explanation: Explanation


def every(record: Record) -> list[Explained]:
    """Every explained value in an Art. 30 record, in the record's order."""
    refs, vocab = record.references, record.vocabulary
    out = [
        Explained(
            "the record",
            "Controller",
            record.controller.name,
            controller(record.controller, references=refs),
        )
    ]
    for a in record.activities:
        for name in ("purpose", "legal_basis"):
            s = getattr(a, name)
            e = activity_value(a, name, s, references=refs, vocabulary=vocab)
            out.append(Explained(a.key, LABELS[name].capitalize(), s.value, e))
        for c in a.classification:
            e = classification(a, c, references=refs, vocabulary=vocab)
            label = CLASSIFICATION_LABELS.get(c.key, c.key).capitalize()
            out.append(Explained(a.key, label, c.value, e))
        for name in ("recipients", "security_measures"):
            values = getattr(a, name)
            e = activity_list(a, name, values, references=refs)
            out.append(Explained(a.key, LABELS[name].capitalize(), "; ".join(values), e))
    for d in record.declared:
        for name in ("purpose", "legal_basis"):
            s = getattr(d, name)
            e = declared_value(d, name, s, references=refs, vocabulary=vocab)
            out.append(Explained(d.name, LABELS[name].capitalize(), s.value, e))
        for name in ("recipients", "security_measures"):
            values = getattr(d, name)
            e = declared_list(d, name, values, references=refs)
            out.append(Explained(d.name, LABELS[name].capitalize(), "; ".join(values), e))
    for dataset in record.scope.unclassified:
        touched = [a.key for a in record.activities if dataset in a.unclassified]
        e = unclassified(dataset, touched, references=refs)
        out.append(Explained(dataset, "Classification", "", e))
    return out
