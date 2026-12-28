"""Where events come from.

Two sources, and the order they arrived in was deliberate. A **directory on
disk** came first because it is the lowest bar to trying this thing: anyone can
export from a lineage backend into a folder, and a reader that needs a running
Marquez before it can do anything has a much smaller set of people who will ever
run it. A **Marquez-compatible HTTP API** came second because that is where the
events already are once somebody is past trying.

Both produce the same :class:`~qedro.events.Event` objects and the same
:class:`ReadReport`, so nothing downstream knows or cares which was used. That
is the property worth protecting: a projection that behaves differently against
a directory than against an API is a projection with two implementations.

The HTTP source is **read-only by construction**, not by policy. The only verb
this module can issue is GET — there is no code path here that builds any other
request, and nothing in the process holds a credential that could acquire a
write scope. See :func:`_get`.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from pathlib import Path, PurePosixPath
from typing import Any, Self

from . import german, words
from .errors import ConfigError
from .events import Event, parse_event
from .german import EN, say

#: Read both. `.ndjson` and `.jsonl` name the same format, and which one an
#: emitter picks is a coin flip.
SUFFIXES = (".json", ".ndjson", ".jsonl")

#: Marquez's raw-event endpoint. It returns OpenLineage RunEvents as emitted,
#: rather than Marquez's own job and dataset projection of them, which is why
#: this is the endpoint to read: `parse_event` needs no special case for it.
LINEAGE_PATH = "/api/v1/events/lineage"

#: How many events one request asks for. Some deployments cap `limit`
#: server-side, so the pager trusts what came back rather than what it asked
#: for.
PAGE_SIZE = 100

#: Stop here rather than paging through a decade of history when no window was
#: given. Counted on events *fetched*, not events kept, so the bound holds even
#: when a backend ignores the window parameters and most of what arrives is
#: discarded. Hitting it is a reported condition, never a silent truncation: a
#: projection built on the first 10,000 of 400,000 events is not complete and
#: must not be able to claim that it is.
MAX_EVENTS = 10_000

TIMEOUT = 30.0

#: What a URL looks like before it is a URL. Used only to tell a mistyped
#: address apart from a directory — `//` is required, so a directory named
#: `s3:` is still a directory.
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


class Unreadable(str):
    """A file, an object or an address the read got nothing from, and why in parentheses.

    A plain string wherever it is printed, frozen or compared. It keeps its German beside
    it (#107), because the reason is known here and a finished phrase cannot be translated.
    """

    german: str
    _parts: tuple[str, str, str | None]

    def __new__(cls, name: str, why: str, warum: str | None = None) -> Self:
        """*why* names what went wrong and *warum* says it in German; an error's type or
        an HTTP status is the same in both."""
        entry = super().__new__(cls, f"{name} ({why})")
        entry.german = f"{name} ({why if warum is None else warum})"
        entry._parts = (name, why, warum)
        return entry

    def __getnewargs__(self) -> tuple[str, str, str | None]:
        """What a copy is made from. `str` would hand over the finished text alone, and
        copying a report, or `dataclasses.asdict` of one, would fail on it."""
        return self._parts


def unreadable_in(entry: str, lang: str) -> str:
    """An entry of :attr:`ReadReport.unreadable` in *lang*."""
    return say(lang, entry, getattr(entry, "german", None))


@dataclass
class ReadReport:
    """What the read found, including what it could not use.

    Counted rather than logged and forgotten. A projection built on 900 of
    1,000 events is not wrong, but it is not complete either, and the summary
    has to be able to say so — see :mod:`qedro.mark`.

    ``files`` and ``pages`` are the same fact in the two source shapes, and
    exactly one of them is ever non-zero. They are kept apart rather than
    merged into a units counter because the summary line has to name the noun,
    and *"14 files"* against a URL reads as a bug in the tool.
    """

    origin: str = ""
    files: int = 0
    pages: int = 0
    events: int = 0
    skipped_records: int = 0
    #: Rendered as `could not read {entry}`, so each entry names a thing
    #: and puts its reason in parentheses — `events.ndjson (JSONDecodeError)`.
    #: Two of these were sentences and read as `could not read /x does not
    #: exist`.
    unreadable: tuple[str, ...] = ()
    truncated: bool = False
    #: Files in the directory that were not read because nothing about them
    #: says they hold events, as paths relative to the directory. Counted so
    #: the summary can say so, and kept out of `clean`: a README or a
    #: compressed archive beside the events is what a directory looks like,
    #: and withholding the mark for it would teach people to ignore the reason.
    #: See cordata-tech/qedro#28.
    passed_over: tuple[str, ...] = ()
    #: Records identical to one already read, which a backend stores when it keeps a
    #: retried POST again. Counted once and stated, without withholding the mark:
    #: after the copy is set aside the record says exactly what was emitted (#58).
    duplicates: int = 0
    #: Records that share a job, a run, an event type and a time with another but
    #: differ in content. Both are kept, and the read is not clean: which one the emitter meant
    #: is not something qedro can know (#58).
    conflicting: int = 0
    #: Kafka partitions read, the topic's counterpart of files and pages (#59).
    partitions: int = 0
    #: When a Kafka topic's retention had already deleted the start of the window:
    #: the time of the oldest event it still held. The window is then not fully
    #: covered, which is a reason, as a truncated read is (#59).
    retained_from: datetime | None = None
    #: Events whose time named no time zone and was read as UTC, among those counted in
    #: `events`. The zone is qedro's assumption and not something the source emitted, so
    #: one of them is a reason (#111).
    times_without_zone: int = 0
    #: Events whose `eventTime` is missing or cannot be read, copies counted once (#115).
    #: A window leaves all of them out, and a read without one keeps them all;
    #: `untimed_left_out` says which. Either is a reason. None only for a snapshot frozen
    #: before they were counted, where nobody knows.
    times_unreadable: int | None = 0
    untimed_left_out: bool = False
    #: Events without a time zone that the window left out as UTC, although a time zone
    #: could put them inside it, copies counted once (#115). They are not in `events`, nor
    #: in `times_without_zone`. None as for `times_unreadable`.
    times_without_zone_left_out: int | None = 0

    @property
    def clean(self) -> bool:
        """Whether the read gives no reason to withhold the mark."""
        return self.whole and not self.times_without_zone and not self.times_unreadable

    @property
    def whole(self) -> bool:
        """Whether the read got everything, each event in one version.

        What a command asks before it takes an empty record for a failed read. A time
        read as UTC, or an event kept although its time cannot be read, withholds the
        mark, and nothing is missing because of it. An event left out because its time is
        unclear is missing.
        """
        return (
            not self.skipped_records
            and not self.unreadable
            and not self.truncated
            and not self.conflicting
            and self.retained_from is None
            and not self.untimed_left_out
            and not self.times_without_zone_left_out
        )

    def reasons(self, lang: str = EN) -> list[str]:
        """Phrasings fit for a CLI summary line, empty when the read was clean."""
        out = []
        if self.skipped_records:
            n = self.skipped_records
            out.append(
                say(
                    lang,
                    f"{n} records were not usable OpenLineage events",
                    f"{german.count(n, 'Eintrag war kein', 'Einträge waren keine')} "
                    f"{words.plural(n, 'verwendbares', 'verwendbaren')} "
                    f"{words.plural(n, 'OpenLineage-Ereignis', 'OpenLineage-Ereignisse')}",
                )
            )
        if self.unreadable:
            shown = ", ".join(_unreadable(u) for u in self.unreadable[:3])
            more = f" and {len(self.unreadable) - 3} more" if len(self.unreadable) > 3 else ""
            gezeigt = ", ".join(
                _unreadable(unreadable_in(u, german.DE)) for u in self.unreadable[:3]
            )
            weitere = (
                " und "
                + german.count(len(self.unreadable) - 3, "weiterer Eintrag", "weitere Einträge")
                if len(self.unreadable) > 3
                else ""
            )
            out.append(
                say(lang, f"could not read {shown}{more}", f"nicht lesbar: {gezeigt}{weitere}")
            )
        if self.truncated:
            out.append(
                say(
                    lang,
                    f"stopped after {MAX_EVENTS} events and the backend holds more, "
                    "so the window is not fully covered",
                    f"das Lesen endete nach {german.number(MAX_EVENTS)} Ereignissen, und die Quelle "
                    "enthält weitere, daher ist der Zeitraum nicht vollständig abgedeckt",
                )
            )
        if self.retained_from is not None:
            at = self.retained_from.isoformat()
            out.append(
                say(
                    lang,
                    f"the topic holds events only from {at}, after the "
                    "window's start, because its retention deleted the rest, so the window is not "
                    "fully covered",
                    f"das Topic enthält Ereignisse erst ab {at}, also nach Beginn des Zeitraums, "
                    "weil die übrigen nach Ablauf seiner Aufbewahrungsfrist gelöscht wurden, daher "
                    "ist der Zeitraum nicht vollständig abgedeckt",
                )
            )
        if self.conflicting:
            n = self.conflicting
            out.append(
                say(
                    lang,
                    f"{n} records share a job, a run, an event type and a time "
                    "with another record but differ in content, so the source holds two "
                    "versions of one event and both were kept",
                    f"{german.count(n, 'Eintrag stimmt', 'Einträge stimmen')} in Job, Lauf, "
                    "Ereignistyp und Zeit mit einem anderen Eintrag überein, "
                    f"{words.plural(n, 'unterscheidet', 'unterscheiden')} sich aber im Inhalt, die "
                    "Quelle enthält also zwei Fassungen eines Ereignisses, und beide wurden "
                    "behalten",
                )
            )
        if self.times_without_zone:
            n = self.times_without_zone
            out.append(
                say(
                    lang,
                    f"the source gave no time zone for {words.count(n, 'event time')}, "
                    f"so qedro assumed UTC for {words.plural(n, 'it', 'them')}",
                    "die Quelle nennt für "
                    f"{german.count(n, 'Ereigniszeit', 'Ereigniszeiten')} keine Zeitzone, daher "
                    "hat qedro für sie UTC angenommen",
                )
            )
        if self.times_unreadable:
            n = self.times_unreadable
            were = words.plural(n, "it was", "they were")
            wurden = words.plural(n, "wurde es", "wurden sie")
            out.append(
                say(
                    lang,
                    f"the event time of {words.count(n, 'event')} is missing or cannot be read, "
                    + (
                        f"so {were} left out of the window"
                        if self.untimed_left_out
                        else f"and {were} kept, so when {words.plural(n, 'it', 'they')} "
                        "happened is unknown"
                    ),
                    f"die Ereigniszeit von {german.count(n, 'Ereignis', 'Ereignissen')} fehlt oder "
                    "ist nicht lesbar, "
                    + (
                        f"daher {wurden} nicht in den Zeitraum aufgenommen"
                        if self.untimed_left_out
                        else f"und {words.plural(n, 'es wurde', 'sie wurden')} behalten, daher ist nicht "
                        "feststellbar, wann "
                        f"{words.plural(n, 'es stattfand', 'sie stattfanden')}"
                    ),
                )
            )
        if self.times_without_zone_left_out:
            n = self.times_without_zone_left_out
            out.append(
                say(
                    lang,
                    f"{words.count(n, 'event')} without a time zone "
                    f"{words.plural(n, 'was', 'were')} "
                    "left out of the window because qedro assumed UTC, and another time zone could "
                    f"put {words.plural(n, 'it', 'them')} inside",
                    f"{german.count(n, 'Ereignis', 'Ereignisse')} ohne Zeitzone "
                    f"{words.plural(n, 'wurde', 'wurden')} nicht in den Zeitraum aufgenommen, weil "
                    "qedro UTC angenommen hat, und mit einer anderen Zeitzone "
                    f"{words.plural(n, 'könnte es', 'könnten sie')} darin liegen",
                )
            )
        return out


@dataclass(frozen=True)
class ReadFacts:
    """What a read found, as the JSON's `scope.read` carries it (#57).

    Everything a reader asks first in a pilot — is my lineage arriving, from where,
    since when, and what was set aside — in one place, from :class:`ReadReport` and
    the events themselves. Facts, not a verdict: whether any of it withholds the mark
    is decided by the report's reasons, as before.
    """

    source: str
    #: As :func:`kind_of` names it.
    kind: str
    files: int
    pages: int
    partitions: int
    events: int
    skipped_records: int
    unreadable: tuple[str, ...]
    passed_over: tuple[str, ...]
    duplicates: int
    conflicting: int
    truncated: bool
    #: The earliest and latest `eventTime` among the events read, so a reader can see
    #: that lineage stopped arriving on the 3rd. From the events, never the clock.
    earliest: datetime | None
    latest: datetime | None
    #: For a Kafka topic whose retention deleted the start of the window, the time of
    #: the oldest event it still held (#59); otherwise None.
    retained_from: datetime | None
    #: Events whose time named no time zone and was read as UTC (#111).
    times_without_zone: int
    #: Events whose time is missing or cannot be read, and whether they were left out (#115).
    times_unreadable: int | None
    untimed_left_out: bool
    #: Events the window left out as UTC that a time zone could put inside it (#115).
    times_without_zone_left_out: int | None
    #: Each domain in scope with the events its activities produced, a declared domain
    #: that produced none included at zero. An orchestration parent's events are not
    #: counted, as it is not an activity (#8). Only the Art. 30 record fills it.
    domains: tuple[tuple[str, int], ...] = ()


def kind_of(address: str) -> str:
    """`directory`, `bucket`, `api` or `kafka`, decided by the address as :func:`read` does."""
    scheme = address.split("://", 1)[0].lower() if _SCHEME.match(address) else ""
    if scheme in ("http", "https"):
        return "api"
    if scheme == "kafka":
        return "kafka"
    return "bucket" if scheme in BUCKETS else "directory"


def read_facts(
    report: ReadReport | None,
    events: Iterable[Event],
    *,
    domains: Mapping[str, int] | None = None,
) -> ReadFacts | None:
    """The facts of one read, or None when the events did not come from :func:`read`."""
    if report is None:
        return None
    times = [e.event_time for e in events if e.event_time is not None]
    return ReadFacts(
        source=report.origin,
        kind=kind_of(report.origin),
        files=report.files,
        pages=report.pages,
        partitions=report.partitions,
        events=report.events,
        skipped_records=report.skipped_records,
        unreadable=report.unreadable,
        passed_over=report.passed_over,
        duplicates=report.duplicates,
        conflicting=report.conflicting,
        truncated=report.truncated,
        earliest=min(times) if times else None,
        latest=max(times) if times else None,
        retained_from=report.retained_from,
        times_without_zone=report.times_without_zone,
        times_unreadable=report.times_unreadable,
        untimed_left_out=report.untimed_left_out,
        times_without_zone_left_out=report.times_without_zone_left_out,
        domains=tuple(sorted((domains or {}).items())),
    )


def passed_over_text(paths: tuple[str, ...], lang: str = EN) -> str:
    """Files a directory read passed over, as one phrase, or "" when none were.

    One copy for the `qedro events` summary and every projection's scope
    statement, which say the same thing about the same read.
    """
    if not paths:
        return ""
    n = len(paths)
    shown = words.codes(paths[:3])
    more = f" and {n - 3} more" if n > 3 else ""
    neither = words.plural(
        n,
        "its name nor its start says it holds",
        "their names nor their starts say they hold",
    )
    weder = words.plural(n, "ihr Name noch ihr Anfang", "ihre Namen noch ihre Anfänge")
    weitere = f" und {german.number(n - 3)} weitere" if n > 3 else ""
    return say(
        lang,
        f"{words.count(n, 'file')} not read, because neither {neither} events: {shown}{more}",
        f"{german.count(n, 'Datei', 'Dateien')} nicht gelesen, weil weder {weder} auf Ereignisse "
        f"{words.plural(n, 'hinweist', 'hinweisen')}: {shown}{weitere}",
    )


def _unreadable(entry: str) -> str:
    """`events.ndjson (JSONDecodeError)` with its file marked as a name (#74)."""
    name, sep, why = entry.partition(" (")
    return f"{words.code(name)}{sep}{why}"


def utc(value: datetime) -> datetime:
    """Naive timestamps are read as UTC.

    For a time a person typed, such as `--since 2026-03-01`, and for one stated in a
    record written before #111: refusing to compare is worse than making the one
    assumption every lineage backend already makes. An event's own time has its zone
    from :func:`~qedro.events.parse_event`.
    """
    return value if value.tzinfo else value.replace(tzinfo=UTC)


#: Which of two events with one time comes first: a run starts before it ends.
_STAGE = {"START": 0, "RUNNING": 1}


def in_order(events: Iterable[Event]) -> list[Event]:
    """*events* in the one order every record is built from (#104).

    By time, then by where in its run each stands, its job and its run, and where all
    of those are equal by what the event says. An event with no time comes last. The
    order they were read in decides nothing: that is a file's name or a server's paging,
    and the same events have to give the same record.
    """

    def standing(event: Event) -> tuple[Any, ...]:
        when = event.event_time
        return (
            when is None,
            utc(when).timestamp() if when else 0.0,
            _STAGE.get(event.event_type, 2),
            event.job.key,
            event.run.run_id or "",
        )

    ordered: list[Event] = []
    for _, alike in groupby(sorted(events, key=standing), key=standing):
        tied = list(alike)
        if len(tied) > 1:
            tied.sort(key=lambda e: json.dumps(e.raw, sort_keys=True, default=str))
        ordered += tied
    return ordered


def in_window(event: Event, since: datetime | None, until: datetime | None) -> bool:
    """Whether an event falls inside the requested window.

    An event whose ``eventTime`` did not parse has no place in a window and is
    dropped when one is asked for — but kept when none is, because then there
    is nothing to place it against.
    """
    if since is None and until is None:
        return True
    when = event.event_time
    if when is None:
        return False
    when = utc(when)
    if since is not None and when < utc(since):
        return False
    return until is None or when <= utc(until)


#: A `since` and an `until`, either of them open.
Bounds = tuple[datetime | None, datetime | None]

#: The furthest a time read as UTC can be from the instant the source meant: 12 hours too
#: early where it meant UTC-12:00, 14 hours too late where it meant UTC+14:00.
EARLY, LATE = timedelta(hours=12), timedelta(hours=14)


def _a_zone_puts_inside(event: Event, since: datetime | None, until: datetime | None) -> bool:
    """Whether some time zone would put an event that named none inside the window (#115)."""
    if not event.zone_assumed or event.event_time is None:
        return False
    if since is not None and until is not None and utc(since) > utc(until):
        return False  # nothing is inside this window
    # The bound and the time are subtracted, because adding hours to a time in year 1 or
    # 9999 raises.
    if since is not None and utc(since) - event.event_time > EARLY:
        return False
    return until is None or event.event_time - utc(until) <= LATE


def _within(
    events: list[Event],
    report: ReadReport,
    since: datetime | None,
    until: datetime | None,
    asked: Bounds | None = None,
) -> list[Event]:
    """The events the window keeps, counting into *report* those it leaves out only
    because their time is unclear (#115).

    Every reader ends here, so all of them count alike. *asked* is for a caller whose
    *since* and *until* are where a record's events began and ended and not what somebody
    asked for, as :func:`read` says.
    """
    if since is None and until is None:
        return events
    asked = (since, until) if asked is None else asked
    kept: list[Event] = []
    untimed: list[Event] = []
    unzoned: list[Event] = []
    for event in events:
        if in_window(event, since, until):
            kept.append(event)
        elif event.event_time is None:
            (kept if asked == (None, None) else untimed).append(event)
        elif not in_window(event, *asked) and _a_zone_puts_inside(event, *asked):
            unzoned.append(event)
    report.events = len(kept)
    report.times_unreadable = _distinct(untimed)
    report.untimed_left_out = bool(untimed)
    report.times_without_zone_left_out = _distinct(unzoned)
    return kept


# --------------------------------------------------------------------------
# A directory of JSON
# --------------------------------------------------------------------------


def _records(text: str, suffix: str) -> Iterator[Any]:
    """Yield JSON records from one file's text, whatever shape it is in.

    Three shapes turn up in practice and none is worth making the user
    identify: newline-delimited events, a single event, and an array of them.
    Sniffing is cheaper than a flag, and a flag would be got wrong. Takes the
    text rather than a path, so a file on disk and an object in a bucket are
    parsed by the same code.
    """
    stripped = text.lstrip()
    if not stripped:
        return

    if stripped[0] == "[":
        parsed = json.loads(text)
        if isinstance(parsed, list):
            yield from parsed
        return

    if suffix in (".ndjson", ".jsonl") or "\n" in stripped.strip():
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                yield None  # counted as skipped by the caller
        return

    yield json.loads(text)


#: How much of a file with no extension is read to decide whether it holds events.
HEAD = 512


def _holds_events(suffix: str, head: Callable[[], bytes]) -> bool:
    """Whether a file is one to read, from its name or, failing that, its start.

    A recognised suffix decides it. A file with no suffix at all is read when
    its first non-blank byte opens JSON, because that is what an appending
    OpenLineage file transport writes: the Python client's to exactly the path
    configured and the Java client's to its `location`, neither adding an
    extension. Anything else — `.md`, `.gz`, `.log` — is passed over and
    counted, since sniffing a README that opens with `[` would read it as a
    broken array and withhold the mark over a file nobody meant as events.

    `head` returns the first :data:`HEAD` bytes and is called only when the
    name does not decide it, so neither a directory nor a bucket opens every
    file to choose. Shared by both readers: one rule, so the same files give
    the same answer wherever they are kept.
    """
    if suffix in SUFFIXES:
        return True
    if suffix:
        return False
    try:
        start = head().lstrip()
    except OSError:
        return False
    return start[:1] in (b"{", b"[")


def _hidden(relative: PurePosixPath) -> bool:
    """A dotfile, or anything inside a dot-directory such as `.git`.

    Neither sniffed nor counted as passed over, which would otherwise be
    thousands of `.git` objects or one `.DS_Store` reported on every run.
    """
    return any(part.startswith(".") for part in relative.parts)


def _select(relative: PurePosixPath, head: Callable[[], bytes]) -> bool | None:
    """Read it (True), name it as passed over (False), or leave it out (None).

    A recognised suffix is read wherever it sits, as it always was. Hidden
    paths are otherwise skipped before sniffing, so a `.git` directory costs a
    walk and not an open per object.
    """
    if relative.suffix not in SUFFIXES and _hidden(relative):
        return None
    return _holds_events(relative.suffix, head)


def _take(name: str, suffix: str, text: str, report: ReadReport, events: list[Event]) -> None:
    """Parse one file's text into *events*, counting into *report* what it cannot use."""
    report.files += 1
    try:
        records = list(_records(text, suffix))
    except json.JSONDecodeError as exc:
        report.unreadable += (Unreadable(name, type(exc).__name__),)
        return
    for record in records:
        event = parse_event(record) if record is not None else None
        if event is None:
            report.skipped_records += 1
            continue
        events.append(event)


def _head(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read(HEAD)


def read_dir(path: str | Path, *, recursive: bool = True) -> tuple[list[Event], ReadReport]:
    """Read every event under ``path``.

    Returns the events *and* a report, rather than logging problems and
    returning only what worked. The caller needs both: the events to project
    from, and the report to decide whether the result may claim to be
    complete.
    """
    root = Path(path)
    report = ReadReport(origin=str(root))
    events: list[Event] = []

    if not root.exists():
        return events, ReadReport(
            origin=str(root),
            unreadable=(Unreadable(str(root), "does not exist", "existiert nicht"),),
        )

    if root.is_file():
        # Pointing at the file is what anyone does first, and `rglob` on a file
        # yields nothing — so this used to report a clean zero and exit 0, with
        # a reason that blamed the estate for what was really a path the reader
        # would not read. Found by running it against a real dbt export.
        if not _holds_events(root.suffix, lambda: _head(root)):
            return events, ReadReport(
                origin=str(root),
                unreadable=(
                    Unreadable(
                        str(root),
                        f"not one of {', '.join(SUFFIXES)}, "
                        "nor a file with no extension that starts with JSON",
                        f"keine der Endungen {', '.join(SUFFIXES)} und auch keine Datei ohne "
                        "Endung, die mit JSON beginnt",
                    ),
                ),
            )
        files = [root]
    else:
        files, passed_over = [], []
        for p in sorted(root.rglob("*") if recursive else root.glob("*")):
            if not p.is_file():
                continue
            relative = PurePosixPath(p.relative_to(root).as_posix())
            chosen = _select(relative, lambda p=p: _head(p))
            if chosen:
                files.append(p)
            elif chosen is False:
                passed_over.append(relative.as_posix())
        report.passed_over = tuple(passed_over)

    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            report.files += 1
            report.unreadable += (Unreadable(f.name, type(exc).__name__),)
            continue
        _take(f.name, f.suffix, text, report, events)

    report.events = len(events)
    return events, report


# --------------------------------------------------------------------------
# A Marquez-compatible HTTP API
# --------------------------------------------------------------------------


def lineage_url(
    base: str,
    *,
    limit: int,
    offset: int,
    since: datetime | None = None,
    until: datetime | None = None,
) -> str:
    """Build one page request.

    ``base`` is forgiving on purpose — people paste whatever their browser had.
    A bare host, a host with ``/api/v1``, or the full endpoint all resolve to
    the same URL, because getting that wrong produces a 404 the user has to
    guess at rather than a message they can act on.
    """
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ("http", "https"):
        # `file://` through urlopen would read local paths, and no other scheme
        # is a lineage backend. Refuse rather than reinterpret.
        raise ConfigError(f"{base!r}: only http:// and https:// addresses can be read")
    if not parsed.netloc:
        raise ConfigError(f"{base!r}: no host in the address")

    path = parsed.path.rstrip("/")
    if not path.endswith(LINEAGE_PATH):
        path = path.removesuffix("/api/v1") + LINEAGE_PATH

    query = {"limit": str(limit), "offset": str(offset), "sortDirection": "asc"}
    # Marquez names these `after` and `before`. They are an optimisation, never
    # the guarantee: the window is applied again to what comes back, so a
    # backend that ignores them, or spells them differently, still yields a
    # correct result rather than a silently wider one.
    if since is not None:
        query["after"] = utc(since).isoformat()
    if until is not None:
        query["before"] = utc(until).isoformat()

    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, urllib.parse.urlencode(query), "")
    )


def _get(url: str, *, timeout: float) -> Any:
    """Fetch and decode one page.

    The single place this module touches the network, and it issues GET. There
    is no branch here that takes a method, a body or a verb from a caller, so
    *read-only* is a property of the code rather than a rule somebody has to
    keep following.

    A token, when there is one, comes from the environment and never from argv:
    a secret on a command line lands in shell history and in `ps`. It is a read
    credential for a lineage backend, and nothing here can use it to write,
    because nothing here can write.
    """
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/json")
    token = os.environ.get("QEDRO_API_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _page(payload: Any) -> list[Any] | None:
    """The events out of one response body, or None if it is not a page at all.

    Marquez returns ``{"events": [...], "totalCount": n}``; other services
    speaking the same endpoint return a bare array. Both are cheap to accept. A
    body that is neither is a fact to report rather than one to guess at.
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        events = payload.get("events")
        if isinstance(events, list):
            return events
    return None


def read_api(
    base: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    page_size: int = PAGE_SIZE,
    max_events: int = MAX_EVENTS,
    timeout: float = TIMEOUT,
    asked: Bounds | None = None,
) -> tuple[list[Event], ReadReport]:
    """Read events from a Marquez-compatible lineage API.

    Pages until the backend runs out or ``max_events`` have been fetched. In
    the second case it asks for one more event before reporting truncation,
    because a budget that happens to equal the size of the history is not a
    hole and should not cost the artefact its mark.

    A transport failure is recorded and ends the read rather than propagating.
    Half a window is still worth projecting from, as long as the artefact says
    that is what it is — which is the whole argument of :mod:`qedro.mark`.

    The backend is sent the bounds in *asked* where they are given, and *since* and
    *until* are applied to what comes back, as :func:`read` says.
    """
    after, before = (since, until) if asked is None else asked
    report = ReadReport(origin=base)
    events: list[Event] = []
    offset = 0
    exhausted_budget = False

    def fetch(limit: int, at: int) -> list[Any] | None:
        """One page, or None with the reason already recorded on the report."""
        url = lineage_url(base, limit=limit, offset=at, since=after, until=before)
        try:
            payload = _get(url, timeout=timeout)
        except urllib.error.HTTPError as exc:
            report.unreadable += (Unreadable(base, f"HTTP {exc.code}"),)
            return None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            report.unreadable += (Unreadable(base, type(exc).__name__),)
            return None
        except (json.JSONDecodeError, UnicodeDecodeError):
            report.unreadable += (
                Unreadable(base, "response was not JSON", "die Antwort war kein JSON"),
            )
            return None

        page = _page(payload)
        if page is None:
            report.unreadable += (
                Unreadable(
                    base, "no events in the response body", "keine Ereignisse in der Antwort"
                ),
            )
        return page

    while True:
        if offset >= max_events:
            exhausted_budget = True
            break

        page = fetch(min(page_size, max_events - offset), offset)
        if page is not None:
            report.pages += 1
        if not page:
            break

        for record in page:
            event = parse_event(record)
            if event is None:
                report.skipped_records += 1
                continue
            events.append(event)

        # Trust the page rather than the request: a backend that caps `limit`
        # below what was asked would otherwise look like the end of the data.
        offset += len(page)
        if len(page) < page_size:
            break

    if exhausted_budget:
        # Truncation is only a claim once there is evidence for it. A failed
        # probe leaves it True: not being able to show the history ended is not
        # the same as showing that it did, and the artefact must not round the
        # difference in its own favour.
        probe = fetch(1, offset)
        report.truncated = probe is None or bool(probe)

    report.events = len(events)
    return _within(events, report, since, until, asked), report


# --------------------------------------------------------------------------
# An object-store prefix
# --------------------------------------------------------------------------

#: The address schemes read as a bucket, and the extra that installs each one's
#: backend. Where a composite OpenLineage transport puts the raw copy for every
#: catalog that cannot give events back, and the reason this reader exists —
#: see cordata-tech/qedro#30 and `docs/pilot.md`.
BUCKETS = {
    "s3": "s3",
    "gs": "gcs",
    "gcs": "gcs",
    "az": "azure",
    "abfs": "azure",
    "abfss": "azure",
}


class _ReadOnly:
    """The three calls this module makes on a filesystem, and no others.

    fsspec filesystems can write, delete and move. This wrapper is the only
    thing the bucket reader holds, so no code here can reach those methods —
    the same property the HTTP source has by being unable to build anything but
    a GET, and asserted the same way, by a test that hands it a filesystem
    failing on any other call. The credentials the backend found in the
    environment may well allow writing; nothing here can use them to.
    """

    def __init__(self, filesystem: Any) -> None:
        self._fs = filesystem

    def list(self, prefix: str) -> list[str]:
        return sorted(self._fs.find(prefix))

    def head(self, key: str) -> bytes:
        return self._fs.cat_file(key, start=0, end=HEAD)

    def read(self, keys: list[str]) -> dict[str, Any]:
        """Every object at once, so an async backend fetches them concurrently.

        The Java client's S3 and GCS transports write one object per event, so a
        pilot's window can be thousands of small objects, and one request at a
        time would make the first run the slow one. A failure comes back as the
        exception in place of the bytes rather than stopping the others.
        """
        return self._fs.cat(keys, on_error="return") if keys else {}


def _filesystem(address: str) -> tuple[Any, str]:
    """The backend for *address*, or a sentence saying which extra installs it."""
    scheme = address.split("://", 1)[0].lower()
    missing = ConfigError(
        f"reading {scheme}:// needs an optional dependency — "
        f"pip install 'qedro[{BUCKETS.get(scheme, scheme)}]'"
    )
    # Either import can be the missing one: fsspec itself, or the backend it
    # loads for this scheme, which fsspec reports as an ImportError of its own.
    try:
        from fsspec.core import url_to_fs

        return url_to_fs(address)
    except ImportError:
        raise missing from None


def read_bucket(address: str, *, filesystem: Any = None) -> tuple[list[Event], ReadReport]:
    """Read every event under an `s3://`, `gs://` or `az://` prefix.

    The same selection and the same parsing as :func:`read_dir`, so a prefix
    copied to disk and the same prefix read in place give the same events and
    the same report; `tests/test_sources.py` reads one set of files both ways
    to hold that. Credentials come from the environment through the backend's
    own chain — an AWS profile or role, Google's application default
    credentials, Azure's — and never from a flag.

    *filesystem* is for tests, which use fsspec's in-memory one rather than a
    cloud; the address's path is then read from it as given.
    """
    report = ReadReport(origin=address)
    events: list[Event] = []

    try:
        if filesystem is None:
            filesystem, prefix = _filesystem(address)
        else:
            prefix = address.split("://", 1)[-1].rstrip("/")
        store = _ReadOnly(filesystem)
        keys = store.list(prefix)
    except ConfigError:
        raise
    except Exception as exc:  # noqa: BLE001 — every backend raises its own types
        # The edge of the network, where each backend raises its own types — a
        # missing bucket, a role that cannot list, no credentials at all. All of
        # them are a read that did not happen, which the report carries and the
        # mark is withheld for, exactly as for an unreachable Marquez.
        reason = grund = type(exc).__name__
        if isinstance(exc, PermissionError) and address.lower().startswith("s3://"):
            # Measured on #30: a role with s3:ListBucket and s3:GetObject is
            # refused when no region is set, because s3fs first asks the bucket
            # where it is. A bare "PermissionError" sends the reader to the
            # object permissions, which were fine.
            reason += (
                " — the role needs s3:ListBucket on the bucket, and s3:GetBucketLocation "
                "unless AWS_REGION is set"
            )
            grund += (
                " — die Rolle braucht s3:ListBucket für den Bucket und s3:GetBucketLocation, "
                "sofern AWS_REGION nicht gesetzt ist"
            )
        report.unreadable += (Unreadable(address, reason, grund),)
        return events, report

    if not keys:
        # Unlike an empty directory, an empty prefix does not exist in an object
        # store, so this is almost always a mistyped address. Reporting it as a
        # clean read of nothing would blame the lineage for a typo.
        report.unreadable += (
            Unreadable(
                address, "no objects under this prefix", "keine Objekte unter diesem Präfix"
            ),
        )
        return events, report

    chosen, passed_over = [], []
    for key in keys:
        # A single object addressed directly lists as itself, and is named by
        # its own name rather than by an empty path relative to itself.
        # Backends differ on a leading slash — the in-memory one adds it, s3fs
        # does not — so both sides are compared without one.
        if key.strip("/") == prefix.strip("/"):
            relative = PurePosixPath(PurePosixPath(key).name)
        else:
            relative = PurePosixPath(key.lstrip("/")).relative_to(prefix.strip("/"))
        selected = _select(relative, lambda key=key: store.head(key))
        if selected:
            chosen.append((key, relative))
        elif selected is False:
            passed_over.append(relative.as_posix())
    report.passed_over = tuple(passed_over)

    fetched = store.read([key for key, _ in chosen])
    for key, relative in chosen:
        body = fetched.get(key, FileNotFoundError(key))
        if not isinstance(body, bytes):
            # An exception in place of the bytes: one object that failed, of
            # whatever type the backend raises, and the others still read.
            report.files += 1
            report.unreadable += (Unreadable(relative.name, type(body).__name__),)
            continue
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            report.files += 1
            report.unreadable += (Unreadable(relative.name, type(exc).__name__),)
            continue
        _take(relative.name, relative.suffix, text, report, events)

    report.events = len(events)
    return events, report


# --------------------------------------------------------------------------
# One entry point
# --------------------------------------------------------------------------


def read(
    source: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    recursive: bool = True,
    page_size: int = PAGE_SIZE,
    max_events: int = MAX_EVENTS,
    timeout: float = TIMEOUT,
    asked: Bounds | None = None,
) -> tuple[list[Event], ReadReport]:
    """Read from whichever source ``source`` names.

    Everything above this line wants events and does not care where they came
    from. An ``http://`` or ``https://`` prefix is the only signal used — a
    path can contain a colon, and sniffing anything looser would eventually
    read a directory as a URL.

    A scheme in :data:`BUCKETS` is read as an object-store prefix. Anything
    else carrying a ``scheme://`` is refused rather than tried as a path: nobody
    means a directory by ``ftp://host``, and *"ftp:/host does not exist"* sends
    them looking for a typo instead of at the sentence that says which
    addresses this reads.

    Whatever the source, a record identical to one already read is counted once
    and the copies are counted in :attr:`ReadReport.duplicates` (#58).

    *asked* is for reading a source again over the window a record states. A record built
    without `--since` or `--until` states its first or last event time in its place, and
    an event is not left out by a bound nobody asked for: *asked* has None there. A lineage
    API and a Kafka topic are asked for *asked*, because they leave out themselves what a
    bound excludes, and *since* and *until* are applied to what comes back. The events are
    then those of the stated window, and the ones with no readable time where nobody asked
    for either bound, as they were for the record (#115).
    """
    events, report = _read(
        source,
        since=since,
        until=until,
        recursive=recursive,
        page_size=page_size,
        max_events=max_events,
        timeout=timeout,
        asked=asked,
    )
    return count_once(events, report)


#: Event types a run may send any number of, so two at one time are two events.
REPEATABLE = frozenset({"RUNNING", "OTHER"})


def count_once(events: list[Event], report: ReadReport) -> tuple[list[Event], ReadReport]:
    """Keep one of each identical record, and count what was set aside.

    Identical means the whole parsed record is equal, not only the fields qedro
    uses: an HTTP client that retries after its timeout makes a backend such as
    Marquez store the same event again, and qedro-lab found exactly that (#58).
    Two records with the same job, run, event type and time but different content
    are not copies; both are kept and counted in :attr:`ReadReport.conflicting`. The
    job is part of that key because a run id names a run of one job.

    Only for the event types a run sends once each, START and the terminal ones: a
    run sends as many RUNNING and OTHER events as it likes, each reporting a part of
    it, and two can share a millisecond. openlineage-spark on Databricks sent two,
    one from the Spark job starting and one from the SQL execution (#69).

    The times read as UTC are counted here too, over the events kept, so that the
    count and :attr:`ReadReport.events` are about the same events (#111), and so are the
    events kept without a readable time (#115).
    """
    versions: dict[_Key, list[Mapping[str, Any]]] = {}
    kept: list[Event] = []
    for event in events:
        seen = versions.setdefault(_key(event), [])
        if any(raw == event.raw for raw in seen):
            report.duplicates += 1
            continue
        if seen and event.event_type not in REPEATABLE:
            report.conflicting += 1
        seen.append(event.raw)
        kept.append(event)
    report.events = len(kept)
    report.times_without_zone = sum(e.zone_assumed for e in kept)
    untimed = sum(e.event_time is None for e in kept)
    if untimed:  # only where no window left them out, so nothing is overwritten
        report.times_unreadable = untimed
    return kept, report


#: What two versions of one event share.
_Key = tuple[str, str, str, datetime | None]


def _key(event: Event) -> _Key:
    return (event.job.key, event.run.run_id, event.event_type, event.event_time)


def _distinct(events: Iterable[Event]) -> int:
    """How many events these are when copies count once, by the same comparison as
    :func:`count_once`. For the events a window left out, whose copies are not in
    :attr:`ReadReport.duplicates`: that counts copies of events the record is built from."""
    versions: dict[_Key, list[Mapping[str, Any]]] = {}
    for event in events:
        seen = versions.setdefault(_key(event), [])
        if event.raw not in seen:
            seen.append(event.raw)
    return sum(map(len, versions.values()))


def _read(
    source: str,
    *,
    since: datetime | None,
    until: datetime | None,
    recursive: bool,
    page_size: int,
    max_events: int,
    timeout: float,
    asked: Bounds | None,
) -> tuple[list[Event], ReadReport]:
    scheme = source.split("://", 1)[0].lower() if _SCHEME.match(source) else ""
    if scheme in BUCKETS:
        events, report = read_bucket(source)
        return _within(events, report, since, until, asked), report

    if scheme and scheme not in ("http", "https", "kafka"):
        schemes = ", ".join(f"{s}://" for s in BUCKETS)
        raise ConfigError(
            f"{source!r}: only a directory, an http:// address, a bucket ({schemes}) "
            "or a kafka:// topic can be read"
        )

    if scheme == "kafka":
        start = since if asked is None else asked[0]
        events, report = read_kafka(source, since=start, max_events=max_events, timeout=timeout)
        return _within(events, report, since, until, asked), report

    if source.startswith(("http://", "https://")):
        return read_api(
            source,
            since=since,
            until=until,
            page_size=page_size,
            max_events=max_events,
            timeout=timeout,
            asked=asked,
        )

    events, report = read_dir(source, recursive=recursive)
    return _within(events, report, since, until, asked), report


#: Settings that would make a Kafka read change something: a consumer group whose
#: offsets move, or commits. Refused from the environment, because reading must not
#: move anyone's position on the topic (#59).
_KAFKA_FIXED = {
    "group.id",
    "enable.auto.commit",
    "enable.auto.offset.store",
    "auto.commit.interval.ms",
}


#: librdkafka's few property names that keep an underscore, which the dotted
#: spelling of a variable name would otherwise get wrong.
_KAFKA_UNDERSCORED = {"log.level": "log_level"}


def kafka_settings(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """librdkafka settings from `QEDRO_KAFKA_*`, for authentication and TLS.

    `QEDRO_KAFKA_SECURITY_PROTOCOL=SASL_SSL` becomes `security.protocol`. qedro adds
    no credential handling of its own: the names are librdkafka's, read from the
    environment the way the cloud readers take their credentials.
    """
    environ = os.environ if environ is None else environ
    out: dict[str, str] = {}
    for name, value in environ.items():
        if not name.startswith("QEDRO_KAFKA_"):
            continue
        key = name.removeprefix("QEDRO_KAFKA_").lower().replace("_", ".")
        key = _KAFKA_UNDERSCORED.get(key, key)
        if key in _KAFKA_FIXED:
            raise ConfigError(
                f"{name} is not settable: a qedro read never joins a consumer group or commits "
                "an offset, so it moves nobody's position on the topic"
            )
        out[key] = value
    return out


def _kafka_address(address: str) -> tuple[str, str]:
    """`kafka://broker:9092[,broker2:9092]/topic` as bootstrap servers and topic."""
    rest = address.split("://", 1)[1]
    servers, _, topic = rest.partition("/")
    topic = topic.strip("/")
    if not servers or not topic or "/" in topic:
        raise ConfigError(f"{address!r}: a topic is read as kafka://broker:9092/topic")
    return servers, topic


def read_kafka(
    address: str,
    *,
    since: datetime | None = None,
    max_events: int = MAX_EVENTS,
    timeout: float = TIMEOUT,
    consumer: Any = None,
) -> tuple[list[Event], ReadReport]:
    """Read every event on a topic from *since*, without moving anyone's offsets (#59).

    Partitions are assigned rather than subscribed, so the read joins no consumer
    group, and nothing is ever committed. Each partition is read from the offset
    the broker's timestamp index gives for *since*, or from its start, up to the end
    it had when the read began, so a busy topic does not keep the read going.

    When a partition's oldest retained event is later than *since*, retention has
    deleted part of the window, and the report says from when the topic holds events.

    *consumer* is for tests, in place of a `confluent_kafka.Consumer`.
    """
    servers, topic = _kafka_address(address)
    report = ReadReport(origin=address)
    if consumer is None:
        try:
            from confluent_kafka import Consumer
        except ImportError:
            raise ConfigError(
                "reading kafka:// needs an optional dependency — pip install 'qedro[kafka]'"
            ) from None
        consumer = Consumer(
            {
                # librdkafka logs every reconnect to stderr, 549 lines in 30 seconds
                # against a broker that is down, burying the one sentence qedro prints
                # about it. Silent unless QEDRO_KAFKA_LOG_LEVEL asks, which overrides this.
                "log_level": 0,
                **kafka_settings(),
                "bootstrap.servers": servers,
                # A group id librdkafka requires; with assign() and no commits it
                # never joins the group or stores an offset in it.
                "group.id": f"qedro-read-{uuid.uuid4()}",
                "enable.auto.commit": False,
                "enable.auto.offset.store": False,
                "auto.offset.reset": "earliest",
            }
        )
    events: list[Event] = []
    try:
        metadata = consumer.list_topics(topic, timeout=timeout)
        found = metadata.topics.get(topic)
        if found is None or found.error is not None or not found.partitions:
            report.unreadable += (
                Unreadable(
                    topic, f"no such topic on {servers}", f"kein solches Topic auf {servers}"
                ),
            )
            return events, report
        assignments, ends = _kafka_starts(consumer, topic, sorted(found.partitions), since, timeout)
        report.partitions = len(found.partitions)
        if not assignments:
            return events, report
        consumer.assign(assignments)
        remaining = {a.partition for a in assignments}
        oldest: datetime | None = None
        starts = {a.partition: a.offset for a in assignments}
        while remaining:
            message = consumer.poll(timeout)
            if message is None:
                report.unreadable += (
                    Unreadable(
                        topic,
                        f"no message within {timeout:g}s before the end",
                        f"keine Nachricht innerhalb von {timeout:g} s vor dem Ende",
                    ),
                )
                break
            if message.error() is not None:
                continue
            partition, offset = message.partition(), message.offset()
            low = ends[partition][0]
            if since is not None and offset == starts.get(partition) == low and low > 0:
                # The read starts at the oldest message the partition still holds, and
                # older ones were deleted: if it is newer than the window's start, the
                # window is cut. A read starting later, at the offset for --since, is not.
                at = _kafka_time(message)
                if at is not None and at > utc(since):
                    oldest = at if oldest is None else min(oldest, at)
            _take_kafka(message.value(), report, events)
            if offset + 1 >= ends[partition][1]:
                remaining.discard(partition)
            if len(events) >= max_events and remaining:
                report.truncated = True
                break
        report.retained_from = oldest
    except Exception as exc:  # noqa: BLE001 — a broker that cannot be reached is counted, not raised
        why, warum = _kafka_error(exc)
        report.unreadable += (Unreadable(servers, why, warum),)
    finally:
        consumer.close()
    report.events = len(events)
    return events, report


def _kafka_starts(
    consumer: Any, topic: str, partitions: list[int], since: datetime | None, timeout: float
) -> tuple[list[Any], dict[int, tuple[int, int]]]:
    """Where to start each partition, and its (low, high) watermarks."""
    from_time = None
    if since is not None:
        stamp = int(utc(since).timestamp() * 1000)
        from_time = {
            tp.partition: tp.offset
            for tp in consumer.offsets_for_times(
                [_partition(topic, p, stamp) for p in partitions], timeout=timeout
            )
        }
    ends: dict[int, tuple[int, int]] = {}
    assignments = []
    for p in partitions:
        low, high = consumer.get_watermark_offsets(_partition(topic, p), timeout=timeout)
        ends[p] = (low, high)
        start = low if from_time is None else from_time[p]
        if start < 0 or start >= high:
            continue  # nothing at or after the window's start in this partition
        assignments.append(_partition(topic, p, max(start, low)))
    return assignments, ends


def _partition(topic: str, partition: int, offset: int = -1001) -> Any:
    """A `confluent_kafka.TopicPartition`, imported only when Kafka is read."""
    try:
        from confluent_kafka import TopicPartition
    except ImportError:  # a test's consumer, which takes plain tuples
        return _TopicPartition(topic, partition, offset)
    return TopicPartition(topic, partition, offset)


@dataclass
class _TopicPartition:
    topic: str
    partition: int
    offset: int = -1001


def _kafka_error(exc: Exception) -> tuple[str, str | None]:
    """The client's own description of a failure, as the summary line shows it, and the
    German around it, which quotes the client's English rather than translating it.

    confluent-kafka raises a `KafkaException` whose first argument is a `KafkaError`
    with a sentence of its own, such as *Failed to get metadata: Local: Broker
    transport failure*; anything else is named by its type, as the HTTP reader does.
    """
    detail = exc.args[0] if exc.args else None
    if hasattr(detail, "str"):
        message = str(detail.str())
        return message, f"Meldung des Kafka-Clients: „{message}“"
    return type(exc).__name__, None


def _kafka_time(message: Any) -> datetime | None:
    kind, millis = message.timestamp()
    if kind == 0 or millis < 0:  # TIMESTAMP_NOT_AVAILABLE
        return None
    return datetime.fromtimestamp(millis / 1000, tz=UTC)


def _take_kafka(value: bytes | None, report: ReadReport, events: list[Event]) -> None:
    """One message as one event, counting into *report* what is not one."""
    try:
        record = json.loads(value) if value else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        record = None
    event = parse_event(record) if record is not None else None
    if event is None:
        report.skipped_records += 1
        return
    events.append(event)
