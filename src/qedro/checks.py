"""Field checks: smaller answers than the mark, one per field and activity (#51).

The mark answers one question for a whole record: does every entry stand on emitted
evidence? A reviewer also asks smaller ones, field by field: is a legal basis
stated, is a retention period, do the runs cover the period the record is for.
Each check here answers one of those for one activity, naming the requirement it
serves, and says what it looked at.

**A check is not evidence.** Passing every check does not earn the mark, and failing
one does not withhold it: nothing here reads or changes `complete` or the reasons,
and every renderer prints the checks apart from the verdict. `tests/test_checks.py`
asserts it.

**Three outcomes**: a check passes, fails, or cannot tell, and *cannot tell* is never
counted as a pass. It is what a check says when the lineage cannot answer, such as
whether an activity's data leaves the platform, or how often a job is meant to run.

**The checks are data**, like the vocabulary: `checklists/art30.yaml` is the set qedro
ships, and `checks:` in `qedro.yaml` names another. The record names the set it ran.
Each check states that something is there, never that it is right: *a retention
period is stated* is checkable, *the retention period is appropriate* is not, and is
not offered.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Any

from . import document, words
from .errors import ConfigError
from .events import Event
from .sources import in_order, utc

DEFAULT = "art30.yaml"

PASS, FAIL, CANNOT_TELL = "pass", "fail", "cannot tell"
#: In the order the counts are printed.
OUTCOMES = (PASS, FAIL, CANNOT_TELL)

RULES = frozenset({"stated", "recognised", "window"})
#: Fields of an activity a `stated` check can name; any other name is a
#: classification key, from the vocabulary.
ACTIVITY_FIELDS = frozenset({"purpose", "legal_basis", "recipients", "security_measures"})

#: Airflow's preset schedules, as its run facets name a DAG's timetable. The only
#: schedules read so far: a cron expression or an interval is "cannot tell".
PRESETS = {
    "@hourly": timedelta(hours=1),
    "@daily": timedelta(days=1),
    "@weekly": timedelta(days=7),
    "@monthly": timedelta(days=31),
    "@yearly": timedelta(days=366),
    "@annually": timedelta(days=366),
}
#: How late a run may start before the gap counts as a missed run: half its schedule
#: again, so a job that starts a few minutes late is not reported.
SLACK = 1.5


@dataclass(frozen=True)
class Check:
    id: str
    says: str
    requirement: str
    rule: str
    fields: tuple[str, ...] = ()
    #: What a `stated` check says when a field has no value: fail, or cannot tell.
    absent: str = FAIL


@dataclass(frozen=True)
class Checklist:
    name: str
    checks: tuple[Check, ...]
    origin: str

    @property
    def shipped(self) -> bool:
        """Whether this is qedro's own set, and not one an organisation wrote."""
        return self.origin == f"{DEFAULT} (shipped)"


def load(path: str | Path | None = None) -> Checklist:
    """A check document, or the set qedro ships. What the user wrote raises."""
    if path is None:
        source = resources.files(f"{__package__}.checklists").joinpath(DEFAULT)
        return _build(
            document.parse(source.read_text(encoding="utf-8"), origin=DEFAULT),
            origin=f"{DEFAULT} (shipped)",
        )
    file = Path(path)
    return _build(document.read(file), origin=str(file))


def _build(raw: Mapping[str, Any] | None, *, origin: str) -> Checklist:
    if raw is None or not isinstance(raw.get("checks"), Mapping) or not raw["checks"]:
        raise ConfigError(f"{origin} has no `checks:` mapping")
    out = []
    for check_id, spec in raw["checks"].items():
        if not isinstance(spec, Mapping):
            raise ConfigError(f"`checks: {check_id}` in {origin} should be a mapping")
        rule = str(spec.get("rule", ""))
        if rule not in RULES:
            raise ConfigError(
                f"`checks: {check_id}` in {origin} has rule {rule!r}; "
                f"use one of {', '.join(sorted(RULES))}"
            )
        fields = spec.get("fields") or ()
        if isinstance(fields, str):
            fields = (fields,)
        if rule == "stated" and not fields:
            raise ConfigError(f"`checks: {check_id}` in {origin} is `stated` and names no fields")
        absent = str(spec.get("absent", FAIL))
        if absent not in (FAIL, CANNOT_TELL):
            raise ConfigError(
                f"`checks: {check_id}` in {origin} has absent {absent!r}; use fail or cannot tell"
            )
        for key in ("says", "requirement"):
            if not str(spec.get(key, "")).strip():
                raise ConfigError(f"`checks: {check_id}` in {origin} has no `{key}`")
        out.append(
            Check(
                id=str(check_id),
                says=str(spec["says"]).strip(),
                requirement=str(spec["requirement"]).strip(),
                rule=rule,
                fields=tuple(str(f) for f in fields),
                absent=absent,
            )
        )
    name = str(raw.get("name") or Path(origin.removesuffix(" (shipped)")).stem)
    return Checklist(name=name, checks=tuple(out), origin=origin)


@dataclass(frozen=True)
class Result:
    check: Check
    outcome: str
    #: What the check looked at, in a phrase: what it found, or why it cannot tell.
    found: str


@dataclass(frozen=True)
class Checked:
    """A checklist run over every activity of a record."""

    checklist: Checklist
    #: Each activity's job, with its results in the checklist's order.
    activities: tuple[tuple[str, tuple[Result, ...]], ...]
    #: The requirement each check cites, by check id, as the references document says it.
    cites: Mapping[str, str]

    #: Said wherever the checks are printed, so a passed check is never read as evidence.
    CAVEAT = (
        "Field checks are not evidence: passing them all does not earn the mark, and "
        "failing one does not withhold it."
    )

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = dict.fromkeys(OUTCOMES, 0)
        for _, results in self.activities:
            for result in results:
                out[result.outcome] += 1
        return out

    def summary(self) -> str:
        """`41 pass, 3 fail, 7 cannot tell, over 7 activities`."""
        counts = self.counts()
        n = len(self.activities)
        return (
            ", ".join(f"{counts[o]} {o}" for o in OUTCOMES)
            + f", over {n} {words.plural(n, 'activity', 'activities')}"
        )


def run(record: Any, checklist: Checklist, events: Iterable[Event]) -> Checked:
    """Every check of *checklist* on every activity of an Art. 30 *record*."""
    references = record.references
    cites = {}
    for check in checklist.checks:
        reference = references.by_id.get(check.requirement)
        if reference is None:
            raise ConfigError(
                f"`checks: {check.id}` in {checklist.origin} names requirement "
                f"{check.requirement!r}, which {references.origin or 'the references document'} "
                "does not have"
            )
        cites[check.id] = reference.cite
    # In one order, so that two spellings of one instant print the same one (#111).
    runs = _runs(in_order(events))
    window = (record.scope.since, record.scope.until)
    activities = tuple(
        (
            activity.key,
            tuple(
                _one(check, activity, runs.get(activity.key, ()), window, record)
                for check in checklist.checks
            ),
        )
        for activity in record.activities
    )
    return Checked(checklist=checklist, activities=activities, cites=cites)


def _one(check: Check, activity: Any, runs: Sequence[_Run], window: Any, record: Any) -> Result:
    if check.rule == "stated":
        return _stated(check, activity)
    if check.rule == "recognised":
        return _recognised(check, activity, record.vocabulary)
    return _window(check, runs, window)


def _values(activity: Any, field: str) -> list[str]:
    if field in ("purpose", "legal_basis"):
        value = getattr(activity, field).value
        return [value] if value else []
    if field in ("recipients", "security_measures"):
        return list(getattr(activity, field))
    return [c.value for c in activity.classification if c.key == field and c.value]


def _said(field: str) -> str:
    """A field or classification key as a sentence names it: `legal basis`."""
    return field.replace("_", " ")


def _stated(check: Check, activity: Any) -> Result:
    missing = [f for f in check.fields if not _values(activity, f)]
    if not missing:
        found = "; ".join(f"{_said(f)}: {', '.join(_values(activity, f))}" for f in check.fields)
        return Result(check, PASS, found)
    said = f"no {' and no '.join(_said(f) for f in missing)}"
    if check.absent == CANNOT_TELL:
        return Result(
            check, CANNOT_TELL, f"{said}, and the lineage does not say whether one is needed"
        )
    return Result(check, FAIL, said)


def _recognised(check: Check, activity: Any, vocabulary: str) -> Result:
    unknown = [
        f"{name} {sourced.value}"
        for name, sourced in (("purpose", activity.purpose), ("legal_basis", activity.legal_basis))
        if sourced.value and sourced.unrecognised
    ]
    unknown += [f"{c.key} {c.value}" for c in activity.classification if c.unrecognised]
    if unknown:
        return Result(
            check, FAIL, f"not terms of {vocabulary or 'the vocabulary'}: {', '.join(unknown)}"
        )
    return Result(check, PASS, f"every value is a term of {vocabulary or 'the vocabulary'}")


@dataclass(frozen=True)
class _Run:
    start: datetime
    schedule: str


def _runs(events: Iterable[Event]) -> dict[str, list[_Run]]:
    """Each job's runs, by when each started, with the schedule its events name."""
    started: dict[tuple[str, str], datetime] = {}
    schedules: dict[str, str] = {}
    for event in events:
        if event.event_time is None:
            continue
        key = (event.job.key, event.run.run_id)
        if key not in started or event.event_time < started[key]:
            started[key] = event.event_time
        schedule = _schedule(event)
        if schedule:
            schedules[event.job.key] = schedule
    out: dict[str, list[_Run]] = {}
    for (job, _), start in started.items():
        out.setdefault(job, []).append(_Run(start, schedules.get(job, "")))
    for runs in out.values():
        runs.sort(key=lambda r: r.start)
    return out


def _schedule(event: Event) -> str:
    """The DAG's timetable an Airflow run facet names, as its summary says it."""
    for facet in event.run.facets.values():
        dag = facet.get("dag") if isinstance(facet, Mapping) else None
        if isinstance(dag, Mapping):
            summary = dag.get("timetable_summary") or dag.get("schedule_interval")
            if isinstance(summary, str) and summary.strip() and summary != "None":
                return summary.strip()
    return ""


def _window(check: Check, runs: Sequence[_Run], window: tuple[Any, Any]) -> Result:
    if not runs:
        return Result(check, CANNOT_TELL, "the events hold no run of it with a time")
    schedule = next((r.schedule for r in runs if r.schedule), "")
    every = PRESETS.get(schedule)
    if every is None:
        said = (
            f"its schedule, {schedule}, is not one qedro reads"
            if schedule
            else ("the events name no schedule for it")
        )
        return Result(check, CANNOT_TELL, said)
    allowed = every * SLACK
    # A window can be typed without a zone, and the runs always have one (#111).
    since, until = (utc(at) if at else None for at in window)
    points = ([since] if since else []) + [r.start for r in runs] + ([until] if until else [])
    gaps = [(a, b) for a, b in pairwise(points) if b - a > allowed]
    if gaps:
        a, b = max(gaps, key=lambda g: g[1] - g[0])
        return Result(
            check,
            FAIL,
            f"runs {schedule}, and none ran between {a.isoformat()} and {b.isoformat()}",
        )
    return Result(check, PASS, f"runs {schedule}, with no gap longer than that in the window")
