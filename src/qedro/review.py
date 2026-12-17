"""Review items: when a signed record is due for review, and what cannot wait (#52).

`qedro status --against` says whether a signed record still describes what runs
(#42). A controller also reviews records on a cycle, and some changes are worth a
review before the cycle comes round: a dataset holding personal data that the
record never mentions, or a new job reading data the record classifies as personal.
This module turns both into review items:

- **overdue** — the approval's review date has passed;
- **upcoming** — it falls within the horizon, 30 days unless qedro.yaml sets one;
- **open** — a change in what runs opened the item, and it has no date.

A review date is the one the approver set with `qedro sign --review-by`, signed with
the approval, or else `signoff: {review_every: …}` in qedro.yaml counted from the day
of the approval. The cycle is read when `qedro status` runs, so changing it moves
every date that was not set by hand.

**The triggers are data**, like the field checks: `triggers/review.yaml` is the set
qedro ships, and `signoff: {review_triggers: …}` names another. Each names a rule
from `RULES`; the rules are the code, and what they say is the document's.

**A trigger opens an item and does nothing else.** It never changes a record's
verdict, its mark, or whether a sign-off covers it, and nothing is scheduled or sent:
everything is worked out from the files and the events when `qedro status` runs, and
a reminder is for whatever runs it, such as CI or cron, to deliver. Keeping items
between runs would need a store, which is #15's decision.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from . import document, staleness, words
from .config import Period
from .errors import ConfigError
from .signoff import Entry
from .vocabulary import Vocabulary

DEFAULT = "review.yaml"

OVERDUE, UPCOMING, OPEN = "overdue", "upcoming", "open"
#: In the order items are listed and counted.
STATUSES: tuple[str, ...] = (OVERDUE, UPCOMING, OPEN)

REVIEW_DATE, UNMENTIONED, NEW_READER, CHANGED = (
    "review-date",
    "unmentioned",
    "new-reader",
    "changed",
)
RULES = frozenset({REVIEW_DATE, UNMENTIONED, NEW_READER, CHANGED})
#: The rules that compare a signed record with a fresh run, so need `--against`.
COMPARING = frozenset({UNMENTIONED, NEW_READER, CHANGED})


@dataclass(frozen=True)
class Trigger:
    id: str
    says: str
    rule: str


@dataclass(frozen=True)
class Triggers:
    name: str
    triggers: tuple[Trigger, ...]
    origin: str

    def using(self, rule: str) -> tuple[Trigger, ...]:
        return tuple(t for t in self.triggers if t.rule == rule)

    @property
    def comparing(self) -> tuple[Trigger, ...]:
        """The triggers that need a fresh run to be decided."""
        return tuple(t for t in self.triggers if t.rule in COMPARING)


def load(path: str | Path | None = None) -> Triggers:
    """A trigger document, or the set qedro ships. What the user wrote raises."""
    if path is None:
        source = resources.files(f"{__package__}.triggers").joinpath(DEFAULT)
        return _build(
            document.parse(source.read_text(encoding="utf-8"), origin=DEFAULT),
            origin=f"{DEFAULT} (shipped)",
        )
    file = Path(path)
    return _build(document.read(file), origin=str(file))


def _build(raw: Mapping[str, Any] | None, *, origin: str) -> Triggers:
    if raw is None or not isinstance(raw.get("triggers"), Mapping) or not raw["triggers"]:
        raise ConfigError(f"{origin} has no `triggers:` mapping")
    out = []
    for trigger_id, spec in raw["triggers"].items():
        if not isinstance(spec, Mapping):
            raise ConfigError(f"`triggers: {trigger_id}` in {origin} should be a mapping")
        rule = str(spec.get("rule", ""))
        if rule not in RULES:
            raise ConfigError(
                f"`triggers: {trigger_id}` in {origin} has rule {rule!r}; "
                f"use one of {', '.join(sorted(RULES))}"
            )
        if not str(spec.get("says", "")).strip():
            raise ConfigError(f"`triggers: {trigger_id}` in {origin} has no `says`")
        out.append(Trigger(id=str(trigger_id), says=str(spec["says"]).strip(), rule=rule))
    name = str(raw.get("name") or Path(origin.removesuffix(" (shipped)")).stem)
    return Triggers(name=name, triggers=tuple(out), origin=origin)


@dataclass(frozen=True)
class Due:
    """The day an approval is due for review, and where that day came from."""

    day: date
    #: In a phrase: "set when it was approved", or the cycle it was counted by.
    source: str
    #: Whether the approver set the day, rather than the cycle in qedro.yaml.
    set_by_approver: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "from": "approval" if self.set_by_approver else "cycle",
            "says": self.source,
        }


def due(approval: Entry | None, every: Period | None) -> Due | None:
    """When *approval* is due for review: the day it set, else *every* after it."""
    if approval is None:
        return None
    if approval.review_by is not None:
        return Due(approval.review_by, "set when it was approved", True)
    if every is not None:
        return Due(
            every.after(approval.at.date()),
            f"{every} after the approval, as `signoff: review_every` sets",
            False,
        )
    return None


@dataclass(frozen=True)
class Item:
    """One thing to review, for one record."""

    record: str
    trigger: Trigger
    status: str
    #: What opened it, in a phrase: the date and where it came from, or what changed.
    found: str
    due: date | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "record": self.record,
            "trigger": self.trigger.id,
            "rule": self.trigger.rule,
            "status": self.status,
            "says": self.trigger.says,
            "found": self.found,
            "due": self.due.isoformat() if self.due else None,
        }


def dated(
    record: str,
    when: Due | None,
    *,
    triggers: Triggers,
    today: date,
    horizon: Period,
) -> list[Item]:
    """An item for a review date that has passed, or falls within *horizon*."""
    if when is None:
        return []
    if when.day < today:
        status = OVERDUE
    elif when.day <= horizon.after(today):
        status = UPCOMING
    else:
        return []
    found = f"due on {when.day.isoformat()}, {when.source}"
    return [Item(record, t, status, found, when.day) for t in triggers.using(REVIEW_DATE)]


def compared(
    record: str,
    signed: Mapping[str, Any],
    fresh: Mapping[str, Any],
    result: staleness.RecordCheck,
    *,
    triggers: Triggers,
    vocabulary: Vocabulary,
) -> list[Item]:
    """The items a fresh run opens for one signed Art. 30 record.

    None for a comparison that could not be made: `qedro status` prints why it was
    blocked, and an item would claim a change nobody could see."""
    if result.blocked:
        return []
    found: dict[str, str] = {}

    personal_now = _personal(fresh, vocabulary)
    unmentioned = sorted(personal_now - _mentioned(signed))
    if unmentioned:
        users = _users(fresh)
        found[UNMENTIONED] = "; ".join(
            f"{d}, read or written by {', '.join(users[d])}" if users.get(d) else d
            for d in unmentioned
        )

    personal_then = _personal(signed, vocabulary)
    known = {str(a.get("job", "")) for a in signed.get("activities") or ()}
    readers = [
        f"{a.get('job')} reads {', '.join(sorted(hits))}"
        for a in fresh.get("activities") or ()
        if str(a.get("job", "")) not in known
        and (hits := set(a.get("reads") or ()) & personal_then)
    ]
    if readers:
        found[NEW_READER] = "; ".join(readers)

    parts = []
    for state in (staleness.STALE, staleness.NEW):
        keys = [a.key for a in result.activities if a.state == state]
        if keys:
            parts.append(f"{state}: {', '.join(keys)}")
    if result.covered is False and result.reapproval is not None:
        parts += [f"outside the activities: {o}" for o in result.reapproval.others]
    if parts:
        found[CHANGED] = "; ".join(parts)

    return [Item(record, t, OPEN, found[t.rule]) for t in triggers.comparing if t.rule in found]


def _personal(payload: Mapping[str, Any], vocabulary: Vocabulary) -> set[str]:
    """The datasets a record classifies as personal data: a classification answering
    Art. 30(1)(c) that the vocabulary does not flag `personal: false`, as `qedro ropa`
    decides it."""
    out: set[str] = set()
    for activity in payload.get("activities") or ():
        for c in activity.get("classification") or ():
            if c.get("art30_item") == "c" and vocabulary.personal(
                str(c.get("key", "")), str(c.get("value", ""))
            ):
                out.update(c.get("reads") or ())
                out.update(c.get("writes") or ())
    return out


def _mentioned(payload: Mapping[str, Any]) -> set[str]:
    """Every dataset a record names, as read, written or classified."""
    out: set[str] = set()
    for activity in payload.get("activities") or ():
        out.update(activity.get("reads") or ())
        out.update(activity.get("writes") or ())
        for c in activity.get("classification") or ():
            out.update(c.get("reads") or ())
            out.update(c.get("writes") or ())
    return out


def _users(payload: Mapping[str, Any]) -> dict[str, list[str]]:
    """Which jobs read or write each dataset, in the record's order."""
    out: dict[str, list[str]] = {}
    for activity in payload.get("activities") or ():
        job = str(activity.get("job", ""))
        for dataset in (*(activity.get("reads") or ()), *(activity.get("writes") or ())):
            if job not in out.setdefault(dataset, []):
                out[dataset].append(job)
    return out


def ordered(items: Iterable[Item]) -> list[Item]:
    """Overdue first, then upcoming, each by date; then open, in the order found."""
    return sorted(items, key=lambda i: (STATUSES.index(i.status), i.due or date.max))


def counts(items: Sequence[Item]) -> dict[str, int]:
    out = dict.fromkeys(STATUSES, 0)
    for item in items:
        out[item.status] += 1
    return out


def summary(items: Sequence[Item]) -> str:
    """`1 overdue, 0 upcoming, 2 open`."""
    n = counts(items)
    return ", ".join(f"{n[s]} {s}" for s in STATUSES)


def not_compared(triggers: Triggers, *, asked: bool = False) -> str:
    """Said when no fresh run was built, so silence is not read as nothing changed:
    either none was asked for, or the one *asked* for could not be built."""
    names = ", ".join(t.id for t in triggers.comparing)
    n = len(triggers.comparing)
    lead = (
        f"{words.plural(n, 'the trigger', 'the triggers')} {names} "
        f"{words.plural(n, 'compares', 'compare')} with what runs, so "
    )
    if asked:
        return (
            lead + f"{words.plural(n, 'was', 'were')} not applied: the fresh run could not be built"
        )
    return lead + f"{words.plural(n, 'needs', 'need')} --against SOURCE"
