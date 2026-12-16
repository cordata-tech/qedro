"""One activity's events, for the auditor who asks to see the runs behind it (#53).

An Art. 30 record names each activity by its job, `namespace/name`, and says it rests
on what that job's runs emitted. `qedro events SOURCE --for JOB` picks those events
out of a source, a lineage backend or a snapshot's `events.ndjson` alike, and lists
the runs, or writes the events as the source held them, or as a workbook.

Only the job's own events. An orchestrator's run, such as the Airflow DAG run that
started a task, is not an activity and covers other jobs too, so it is named in each
event's parent run and not exported with it; asking for that job by its own name
exports its events.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from . import words
from .events import Event

#: The event types that end a run.
TERMINAL = ("COMPLETE", "FAIL", "ABORT")


def resolve(events: Iterable[Event], wanted: str) -> list[str]:
    """The job keys matching what the user typed: an exact `namespace/name` outright,
    else every job with that name, so an ambiguous name is a question rather than a
    silently wrong answer, as `provenance.resolve` treats a dataset's."""
    keys = {e.job.key for e in events}
    if wanted in keys:
        return [wanted]
    return sorted({e.job.key for e in events if e.job.name == wanted})


def of(events: Iterable[Event], job: str) -> list[Event]:
    """*job*'s events, earliest first; an event with no usable time keeps its place
    after those with one, in the order it was read."""
    own = [e for e in events if e.job.key == job]
    return sorted(own, key=lambda e: (e.event_time is None, e.event_time or datetime.min))


@dataclass(frozen=True)
class Run:
    """One run of the job, as its events tell it."""

    run_id: str
    first: datetime | None
    last: datetime | None
    #: The type of the run's last terminal event, or "" when none was read.
    ended: str
    events: int
    #: The run that started it, as the `parent` run facet names it: `job (run id)`.
    parent: str

    def describe(self) -> str:
        span = _span(self.first, self.last)
        ended = self.ended.lower() if self.ended else "no end event read"
        return f"{self.run_id}  {span}  {ended}, {words.count(self.events, 'event')}"


def runs(events: Sequence[Event]) -> list[Run]:
    """The runs among *events*, in the order of their first event."""
    by_run: dict[str, list[Event]] = {}
    for event in events:
        by_run.setdefault(event.run.run_id, []).append(event)
    out = []
    for run_id, own in by_run.items():
        times = [e.event_time for e in own if e.event_time is not None]
        ends = [e.event_type for e in own if e.event_type in TERMINAL]
        out.append(
            Run(
                run_id=run_id,
                first=min(times) if times else None,
                last=max(times) if times else None,
                ended=ends[-1] if ends else "",
                events=len(own),
                parent=next((p for e in own if (p := parent(e))), ""),
            )
        )
    return out


def parent(event: Event) -> str:
    """The run that started *event*'s run, from the standard `parent` run facet."""
    facet = event.run.facets.get("parent")
    if not isinstance(facet, Mapping):
        return ""
    job, run = facet.get("job") or {}, facet.get("run") or {}
    if not isinstance(job, Mapping) or not isinstance(run, Mapping):
        return ""
    name = "/".join(str(job[k]) for k in ("namespace", "name") if job.get(k))
    run_id = run.get("runId")
    if name and run_id:
        return f"{name} ({run_id})"
    return name or str(run_id or "")


def ndjson(events: Iterable[Event]) -> str:
    """The events as the source held them, one JSON document a line."""
    return "".join(
        json.dumps(e.raw, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events
    )


def _span(first: datetime | None, last: datetime | None) -> str:
    if first is None:
        return "no event time"
    if last is None or last == first:
        return first.isoformat()
    return f"{first.isoformat()} to {last.isoformat()}"
