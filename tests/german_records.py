"""Art. 30 records that between them hold every sentence qedro writes in German (#107).

No capture in `tests/fixtures/` has two million events, a topic whose retention ran out
or a job left out although it touches personal data, so the sentences about them need
records built for the purpose. Each scenario builds the same record in either language.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime

from qedro import checks, config, declared, ropa, vocabulary
from qedro.events import Event, parse_event
from qedro.ropa import Record
from qedro.sources import ReadReport, Unreadable
from qedro.tagexport import ExportedTag, TagExport

WORDS = vocabulary.load()
SINCE = datetime(2026, 3, 1, tzinfo=UTC)
UNTIL = datetime(2026, 3, 31, tzinfo=UTC)
EVIDENCED = {"purpose": "fraud-detection", "legal_basis": "legitimate-interest"}
PERSONAL = {"data_category": "financial"}


def event(
    name: str,
    *,
    namespace: str = "acme.fraud",
    reads: tuple[str, ...] = (),
    writes: tuple[str, ...] = (),
    tags: dict[str, str] | None = None,
    facet: dict[str, str] | None = None,
    parent: str = "",
) -> Event:
    """A finished run of a job, whose datasets carry *tags* and whose parent is *parent*."""

    def side(names):
        carried = {"tags": {"tags": [{"key": k, "value": v} for k, v in (tags or {}).items()]}}
        return [{"namespace": "wh", "name": n, "facets": carried if tags else {}} for n in names]

    run = {"runId": f"run-{name}"}
    if parent:
        job = {"namespace": namespace, "name": parent}
        run["facets"] = {"parent": {"run": {"runId": f"run-{parent}"}, "job": job}}
    parsed = parse_event(
        {
            "eventType": "COMPLETE",
            "eventTime": "2026-03-10T10:00:00Z",
            "run": run,
            "job": {
                "namespace": namespace,
                "name": name,
                "facets": {"processing": facet} if facet else {},
            },
            "inputs": side(reads),
            "outputs": side(writes),
        }
    )
    assert parsed is not None
    return parsed


def build(events, *, cfg="controller: ACME GmbH\n", lang, **kwargs) -> Record:
    """A record with qedro's own field checks, as `qedro ropa` builds one."""
    record = ropa.build(events, config=config.parse(cfg), vocabulary=WORDS, lang=lang, **kwargs)
    record.checks = checks.run(record, checks.load(), events)
    return record


def evidenced(lang: str) -> Record:
    """Nothing withheld, nothing left out, and the days it covers in the title."""
    events = [event("score", reads=("raw",), writes=("scores",), tags=PERSONAL, facet=EVIDENCED)]
    return build(
        events,
        report=ReadReport(origin="./lineage", files=1, events=1),
        since=SINCE,
        until=UNTIL,
        lang=lang,
    )


def nothing(lang: str) -> Record:
    """No controller, no events, and no address the events came from."""
    return build([], cfg="{}", report=ReadReport(), lang=lang)


def one_day(lang: str) -> Record:
    return build([], since=SINCE, until=SINCE, lang=lang)


def since_only(lang: str) -> Record:
    return build([], since=SINCE, lang=lang)


def until_only(lang: str) -> Record:
    """A window with one end, and events whose time cannot be read, kept."""
    return build([], until=UNTIL, report=ReadReport(times_unreadable=1), lang=lang)


def _numbered(name: str, n: int) -> list[str]:
    return [f"{name}{i}" for i in range(1, n + 1)]


#: Mapping rules the busy records rely on.
CONFIG = """
controller: ACME GmbH
domains: [{domains}]
jobs:
  "acme.fraud/mapped*": {{purpose: no-such-purpose, legal_basis: no-such-basis}}
  "acme.fraud/left*": {{out_of_scope: "fund prices, no personal data"}}
{mapped_domains}
"""


def busy(lang: str, *, n: int, count: int, since=None, until=None, kept: bool = False) -> Record:
    """*n* of everything a record can name, and *count* of what the read counts."""
    events = []
    for name in _numbered("mapped", n):
        events.append(event(name, reads=("raw",), writes=(f"{name}_out",)))
    for name in _numbered("bare", n):
        events.append(event(name, reads=(f"{name}_in",), tags={"data_category": "no-such"}))
    for name in _numbered("left", n):
        events.append(event(name, writes=(f"{name}_out",), tags=PERSONAL))
    for name in _numbered("parent", n):
        events.append(event(name))
        events.append(event(f"{name}_step", writes=(f"{name}_out",), parent=name))
    events += [event(name) for name in _numbered("idle", n)]
    for name in _numbered("domain", n):
        events.append(event("load", namespace=f"acme.{name}", writes=(f"{name}_out",)))
    for name in _numbered("ruled", n):
        events.append(event("load", namespace=f"acme.{name}", writes=(f"{name}_out",)))

    exported = [ExportedTag(f"{name}_out", "retention", "p10y") for name in _numbered("domain", n)]
    exported += [ExportedTag(f"elsewhere{i}", "retention", "p10y") for i in range(n)]
    entries = {f"manual{i}": {"purpose": "payroll"} for i in range(n)}
    rules = "".join(f'  "acme.ruled{i}/*": {{domain: mapped{i}}}\n' for i in range(1, n + 1))
    return build(
        events,
        cfg=CONFIG.format(domains=", ".join(_numbered("silent", n)), mapped_domains=rules),
        report=ReadReport(
            origin="s3://bucket/lineage",
            events=len(events),
            skipped_records=count,
            unreadable=tuple(
                Unreadable(f"part-{i}.ndjson", "does not exist", "existiert nicht")
                for i in range(1 if n == 1 else n + 2)
            ),
            passed_over=tuple(f"notes-{i}.txt" for i in range(1 if n == 1 else count)),
            truncated=True,
            retained_from=datetime(2026, 3, 5, tzinfo=UTC),
            duplicates=count,
            conflicting=count,
            times_without_zone=count,
            times_unreadable=count,
            untimed_left_out=not kept,
            times_without_zone_left_out=count,
        ),
        since=since,
        until=until,
        declared=declared.parse(
            {"activities": entries}, origin="activities.yaml", vocabulary=WORDS
        ),
        tags=TagExport("tags.json", tuple(exported), no_value=n, repeated=n, gone=n),
        lang=lang,
    )


#: A vocabulary that lists every purpose there is, which the shipped one leaves open.
CLOSED = """
name: closed
terms:
  purpose: {closed: true, values: {fraud-detection: }}
  legal_basis: {closed: true, values: {consent: }}
  special_category: {closed: true, values: {health: }}
  residency: {values: {eu: }}
"""


def undefined(lang: str, *, n: int) -> Record:
    """Values the vocabulary does not define, from a facet and from a tag, and two items
    of Art. 30(1) the shipped demo reports nothing for."""
    tags = {"special_category": "no-such-category", "residency": "eu"}
    facet = {"purpose": "no-such-purpose", "legal_basis": "no-such-basis"}
    return ropa.build(
        [event(name, writes=(name,), tags=tags, facet=facet) for name in _numbered("job", n)],
        config=config.parse(
            'controller: ACME GmbH\ndomains: [fraud, hr]\njobs:\n  "*":\n'
            "    recipients: [the tax office]\n    security_measures: [encryption at rest]\n"
        ),
        vocabulary=vocabulary.parse(CLOSED, origin="closed.yaml"),
        lang=lang,
    )


SCENARIOS: dict[str, Callable[[str], Record]] = {
    "everything evidenced": evidenced,
    "nothing found and no controller": nothing,
    "a window of one day": one_day,
    "a window with a start only": since_only,
    "a window with an end only": until_only,
    "one of everything": lambda lang: busy(lang, n=1, count=1, since=SINCE, until=UNTIL),
    "several of everything": lambda lang: busy(lang, n=2, count=1284, since=SINCE),
    "events kept without a time": lambda lang: busy(lang, n=2, count=1284, kept=True),
    "one value the vocabulary does not define": lambda lang: undefined(lang, n=1),
    "values the vocabulary does not define": lambda lang: undefined(lang, n=2),
}


def events_file(path, *raws) -> str:
    """Write raw events to a file in a directory of its own, and return the directory."""
    path.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r) + "\n" for r in raws)
    (path / "events.ndjson").write_text(text, encoding="utf-8")
    return str(path)
