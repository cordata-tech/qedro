"""What an event time without a time zone may and may not do, for any events — #111.

`test_times_without_zone.py` shows it on two runs. Here the events, their times and the
window are generated: whatever a source sends as `eventTime`, nothing raises, the times
read as UTC are counted and withhold the mark, and neither the order the events arrive in
nor the computer's own time zone changes a byte of any projection.
"""

from __future__ import annotations

import json
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from qedro import (
    checks,
    compare,
    config,
    deployer,
    erasure,
    provenance,
    quality,
    render,
    ropa,
    staleness,
    vocabulary,
)
from qedro.__main__ import main
from qedro.attribution import Attributor
from qedro.events import parse_event
from qedro.sources import ReadReport, count_once, in_window

CONFIG = config.parse("controller: ACME GmbH\n")
WORDS = vocabulary.load()
CHECKS = checks.load(None)
TABLES = ("wh/orders", "wh/customers")

# -- times ------------------------------------------------------------------

#: Around the nights New York and Berlin change their clocks, where a time read in the
#: computer's own zone is furthest from the same time read as UTC.
NIGHTS = [datetime(2026, 3, 8, 2, 30), datetime(2026, 3, 29, 2, 30), datetime(2026, 11, 1, 1, 30)]
AROUND = st.sampled_from(NIGHTS).flatmap(
    lambda night: st.integers(-6, 6).map(lambda half: night + timedelta(minutes=30 * half))
)
#: No zone, or a zone other than the `+00:00` that `spelled_in_utc` appends, so that
#: appending it never makes two records that differed identical.
ZONES = st.sampled_from(["", "", "Z", "+02:00", "-05:00"])


@st.composite
def stated_times(draw):
    """An `eventTime` qedro can read, with or without a zone, in the spellings seen."""
    at = draw(AROUND)
    text = at.isoformat(
        sep=draw(st.sampled_from(["T", " "])),
        timespec=draw(st.sampled_from(["minutes", "seconds", "milliseconds"])),
    )
    return text + draw(ZONES)


def names_no_zone(value):
    """Whether *value* is a time qedro can read that names no zone, worked out here."""
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is None
    except ValueError:
        return False


#: Anything at all a source might put in `eventTime`.
ANY_TIME = st.one_of(
    stated_times(),
    st.datetimes().map(datetime.isoformat),
    st.datetimes(
        timezones=st.integers(-23 * 60, 23 * 60).map(lambda m: timezone(timedelta(minutes=m)))
    ).map(datetime.isoformat),
    st.dates().map(lambda d: d.isoformat()),
    st.text(max_size=12),
    st.none(),
    st.integers(),
    st.lists(st.integers(), max_size=2),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
)

# -- events -----------------------------------------------------------------


@st.composite
def raw_events(draw, times):
    """One event, with each facet there or missing."""

    def maybe(name, facet):
        return {name: facet} if draw(st.booleans()) else {}

    def tables(extra):
        names = draw(st.lists(st.sampled_from(["orders", "customers"]), unique=True))
        return [{"namespace": "wh", "name": n, **extra()} for n in names]

    def read_side():
        assertion = {"assertion": "not_null", "column": "id", "success": draw(st.booleans())}
        return {
            "facets": maybe("tags", {"tags": [{"key": "data_category", "value": "contact"}]}),
            "inputFacets": maybe("dataQualityAssertions", {"assertions": [assertion]}),
        }

    def written_side():
        state = draw(st.sampled_from(["TRUNCATE", "OVERWRITE", "DROP"]))
        return {"facets": maybe("lifecycleStateChange", {"lifecycleStateChange": state})}

    purpose = draw(st.sampled_from(["invoicing", "fraud-detection"]))
    raw = {
        "eventType": draw(st.sampled_from(["START", "RUNNING", "COMPLETE", "FAIL"])),
        "run": {
            "runId": draw(st.sampled_from(["r1", "r2", "r3"])),
            "facets": {
                **maybe("airflow", {"dag": {"dag_id": "load", "timetable_summary": "@daily"}}),
                **maybe("tags", {"tags": [{"key": "model_version", "value": "v1"}]}),
            },
        },
        "job": {
            "namespace": "acme.crm",
            "name": draw(st.sampled_from(["load", "score"])),
            "facets": maybe("processing", {"purpose": purpose, "legal_basis": "contract"}),
        },
        "inputs": tables(read_side),
        "outputs": tables(written_side),
    }
    at = draw(times)
    return raw if at is None else {**raw, "eventTime": at}


def sources(times=None, *, min_size=1):
    return st.lists(
        raw_events(stated_times() if times is None else times), min_size=min_size, max_size=5
    )


#: A `--since` or `--until` typed without a zone, or left out.
TYPED = st.none() | AROUND

# -- building ---------------------------------------------------------------


def build_all(raws, since=None, until=None):
    """Every projection of *raws*, read and built as the commands do it, by name."""
    parsed = [event for event in map(parse_event, raws) if event is not None]
    events, report = count_once(
        [e for e in parsed if in_window(e, since, until)], ReadReport(origin="lineage")
    )
    window = {"since": since, "until": until}
    art30 = ropa.build(events, config=CONFIG, vocabulary=WORDS, report=report, **window)
    art30.checks = checks.run(art30, CHECKS, events)
    made = {
        "ropa": art30,
        "deployer": deployer.build(art30, events, report=report, **window),
        "quality": quality.build(events, config=CONFIG, report=report, **window),
    }
    present = {d.key for e in events for d in e.datasets}
    for key in (table for table in TABLES if table in present):
        for name, module in (("provenance", provenance), ("erasure", erasure)):
            made[f"{name} of {key}"] = module.build(
                events, dataset=key, config=CONFIG, report=report, **window
            )
    return made, events, report


def every_format(made):
    return {
        (name, fmt): write(record)
        for name, record in made.items()
        for fmt, write in render.FORMATS.items()
        if render.supports(fmt, type(record))
    }


def payloads(made):
    return {name: json.loads(render.json(record)) for name, record in made.items()}


@contextmanager
def computer_in(zone):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", zone)
        time.tzset()
        try:
            yield
        finally:
            patch.undo()
            time.tzset()


def spelled_in_utc(raws):
    """*raws* with `+00:00` written on every time that named no zone."""
    return [
        {**r, "eventTime": r["eventTime"] + "+00:00"} if names_no_zone(r.get("eventTime")) else r
        for r in raws
    ]


def reason(n):
    times, them = ("1 event time", "it") if n == 1 else (f"{n} event times", "them")
    return f"the source gave no time zone for {times}, so qedro assumed UTC for {them}"


# -- properties -------------------------------------------------------------


@settings(deadline=None, max_examples=60)
@given(sources(), TYPED, TYPED)
def test_a_time_without_a_zone_records_what_the_same_time_in_utc_records(raws, since, until):
    """Apart from the count, the reason and the verdict it withholds, nothing differs."""
    naive, _, report = build_all(raws, since, until)
    zoned, _, _ = build_all(spelled_in_utc(raws), since, until)
    naive, zoned = payloads(naive), payloads(zoned)
    assert naive.keys() == zoned.keys()
    n = report.times_without_zone
    for name in naive:
        one, other = naive[name], zoned[name]
        assert one["scope"]["read"].pop("times_without_zone") == n, name
        assert other["scope"]["read"].pop("times_without_zone") == 0, name
        said = [r for r in one["reasons"] if "time zone" in r]
        assert said == ([reason(n)] if n else []), name
        assert [r for r in one["reasons"] if r not in said] == other["reasons"], name
        assert one["complete"] == (other["complete"] and not n), name
        times, were = ("1 event time", "was") if n == 1 else (f"{n} event times", "were")
        row = {"label": "time zone", "text": f"{times} had no time zone and {were} read as UTC"}
        rows = one["scope"]["statement"]
        assert [r for r in rows if r["label"] == "time zone"] == ([row] if n else []), name
        one["scope"]["statement"] = [r for r in rows if r != row]
        for verdict in ("reasons", "complete"):
            del one[verdict], other[verdict]
        assert one == other, name


@settings(deadline=None, max_examples=150)
@given(sources(ANY_TIME), TYPED, TYPED)
def test_whatever_is_sent_as_a_time_is_read_counted_and_never_raises(raws, since, until):
    for raw in raws:
        event = parse_event(raw)
        assert event.raw == raw
        assert event.event_time is None or event.event_time.utcoffset() is not None
        assert event.zone_assumed == names_no_zone(raw.get("eventTime"))
        if event.zone_assumed:
            said = datetime.fromisoformat(raw["eventTime"])
            assert event.event_time == said.replace(tzinfo=UTC)

    made, events, report = build_all(raws, since, until)
    n = sum(names_no_zone(e.raw.get("eventTime")) for e in events)
    assert report.times_without_zone == n
    assert report.clean == (not report.reasons())
    for name, record in made.items():
        render.json(record)
        assert (dict(record.scope.statement()).get("time zone") is not None) == bool(n), name
        assert (reason(n) in record.completeness.reasons) == bool(n), name
        if n:
            assert not record.completeness.complete, name


@settings(deadline=None, max_examples=15)
@given(sources(min_size=2), TYPED, TYPED, st.randoms(use_true_random=False))
def test_any_order_gives_every_projection_the_same_bytes(raws, since, until, random):
    other = list(raws)
    random.shuffle(other)
    one = every_format(build_all(raws, since, until)[0])
    assert every_format(build_all(other, since, until)[0]) == one


@settings(deadline=None, max_examples=15)
@given(sources(), TYPED, TYPED)
def test_two_time_zones_give_every_projection_the_same_bytes(raws, since, until):
    built = []
    for zone in ("UTC", "America/New_York", "Europe/Berlin"):
        with computer_in(zone):
            built.append(every_format(build_all(raws, since, until)[0]))
    assert built[1] == built[0]
    assert built[2] == built[0]


@settings(deadline=None, max_examples=60)
@given(sources(), TYPED, TYPED, sources(), TYPED, TYPED)
def test_a_record_over_a_window_typed_without_a_zone_is_compared_with_any_other(
    raws, since, until, later, later_since, later_until
):
    """`qedro diff` and `qedro status --against`, on a signed record and a fresh run whose
    windows may or may not state a zone."""

    def utc(at):
        return None if at is None else at.replace(tzinfo=UTC)

    typed = payloads(build_all(raws, since, until)[0])
    zoned = payloads(build_all(raws, utc(since), utc(until))[0])
    made, events, _ = build_all(later, utc(later_since), utc(later_until))
    fresh = payloads(made)
    attributor = Attributor(made["ropa"], events)

    # The same window in both spellings is one window.
    same = compare.compare(
        compare.side(typed["ropa"], origin="typed"), compare.side(zoned["ropa"], origin="zoned")
    )
    assert not same.changes
    stated = typed["ropa"]["scope"]["window"]
    if stated["since"] and stated["until"]:
        assert same.comparability.overlap == "identical"
        assert same.comparability.same_length

    for name in ("ropa", "deployer"):
        for signed in (typed[name], zoned[name]):
            sides = (
                compare.side(signed, origin="signed"),
                compare.side(fresh[name], origin="fresh"),
            )
            render.text(compare.compare(*sides))
            render.text(compare.compare(*sides[::-1]))

    one = staleness.check(typed["ropa"], fresh["ropa"], origin="signed", attributor=attributor)
    other = staleness.check(zoned["ropa"], fresh["ropa"], origin="signed", attributor=attributor)
    assert one.activities == other.activities


#: One event with no dataset and no facet, so that a record built from it lists nothing.
NOTHING_TO_LIST = {
    "eventType": "COMPLETE",
    "eventTime": "2026-03-08T02:30:00",
    "run": {"runId": "r1"},
    "job": {"namespace": "acme.crm", "name": "load"},
}


@pytest.mark.parametrize("command", ["ropa", "quality", "rules"])
@settings(deadline=None, max_examples=10)
@given(raws=sources())
@example(raws=[NOTHING_TO_LIST])
def test_a_time_without_a_zone_never_makes_a_command_take_the_read_as_failed(command, raws):
    """A command that lists nothing fails where records were lost on reading, and a time
    read as UTC loses none, so it ends as it does for the same time written in UTC."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings_file = root / "qedro.yaml"
        settings_file.write_text("controller: ACME GmbH\n", encoding="utf-8")
        statuses = []
        for name, events in (("naive", raws), ("zoned", spelled_in_utc(raws))):
            lineage = root / name
            lineage.mkdir()
            lines = "".join(json.dumps(r) + "\n" for r in events)
            (lineage / "events.ndjson").write_text(lines, encoding="utf-8")
            argv = [command, str(lineage), "--config", str(settings_file)]
            statuses.append(main([*argv, "--out", str(root / f"{name}.out")]))
    assert statuses == [0, 0]


def test_one_instant_written_two_ways_gives_the_same_record_in_either_order():
    """The field check of a schedule names the run's start, which two events of one run
    can spell differently: the order the files are read in must not choose the spelling."""
    daily = {"airflow": {"dag": {"dag_id": "load", "timetable_summary": "@daily"}}}
    events = [
        {
            "eventType": "RUNNING",
            "eventTime": at,
            "run": {"runId": run, "facets": daily},
            "job": {"namespace": "acme.crm", "name": "load"},
            "outputs": [{"namespace": "wh", "name": "orders"}],
        }
        for at, run in (
            ("2026-03-08T03:30:00", "r1"),
            ("2026-03-08T05:30:00+02:00", "r1"),
            ("2026-03-29T02:30:00Z", "r2"),
        )
    ]
    one, other = (every_format(build_all(order)[0]) for order in (events, events[::-1]))
    assert one == other
