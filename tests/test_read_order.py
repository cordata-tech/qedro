"""The same events give the same record, in whatever order they were read — #104.

A directory is read by file name, a bucket by key and Marquez by its own paging, so the
order events arrive in says nothing about what happened. A record that depended on it
would change with a renamed file, and reopen an approval nobody had a reason to touch.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qedro import config, deployer, erasure, provenance, quality, render, ropa, vocabulary
from qedro.events import parse_event
from qedro.sources import ReadReport, count_once, in_order, read_dir

FIXTURES = Path(__file__).parent / "fixtures"
DEMO = Path(__file__).parent.parent / "demo" / "lineage"
CONFIG = config.parse("controller: ACME GmbH\n")

#: Real captures: each source where the erasure record's job used to depend on the
#: order, the demo, and one more emitter.
CAPTURES = [
    DEMO,
    FIXTURES / "airflow-3.3.1",
    FIXTURES / "bigquery-sql-warehouse",
    FIXTURES / "databricks-sql-warehouse",
    FIXTURES / "dbt-1.53",
    FIXTURES / "qedro-lab-spark-4.1",
    FIXTURES / "snowflake-sql-warehouse",
    FIXTURES / "spark-delta-erasure",
]


def event(
    job,
    *,
    reads=(),
    writes=(),
    at="2026-03-01T10:00:00Z",
    run="",
    purpose="",
    state=None,
    namespace="acme",
    model="",
):
    def side(keys):
        return [dict(zip(("namespace", "name"), k.split("/", 1), strict=True)) for k in keys]

    facets = {}
    if purpose:
        facets["processing"] = {"purpose": purpose, "legal_basis": "contract"}
    raw = {
        "eventType": state or "COMPLETE",
        "run": {"runId": run or f"run-{job}"},
        "job": {"namespace": namespace, "name": job, "facets": facets},
        "inputs": side(reads),
        "outputs": side(writes),
    }
    if at:
        raw["eventTime"] = at
    if model:
        raw["run"]["facets"] = {
            "tags": {"tags": [{"key": "model_version", "value": model, "source": "USER"}]}
        }
    parsed = parse_event(raw)
    assert parsed is not None
    return parsed


def records(events, datasets=None):
    """Every projection of *events*, by name; the two chains for each dataset."""
    words = vocabulary.load()
    record = ropa.build(events, config=CONFIG, vocabulary=words)
    made = {
        "ropa": record,
        "deployer": deployer.build(record, events),
        "quality": quality.build(events, config=CONFIG),
    }
    for key in datasets or sorted({d.key for e in events for d in e.datasets})[:12]:
        made[f"provenance of {key}"] = provenance.build(events, dataset=key, config=CONFIG)
        made[f"erasure of {key}"] = erasure.build(events, dataset=key, config=CONFIG)
    return made


def shuffled(events, seed):
    out = list(events)
    random.Random(seed).shuffle(out)
    return out


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda p: p.name)
def test_a_real_capture_gives_the_same_records_in_any_order(capture):
    events, _ = read_dir(capture)
    assert len(events) > 1
    expected = {name: render.json(r) for name, r in records(events).items()}
    for order in (events[::-1], shuffled(events, 1), shuffled(events, 2)):
        for name, record in records(order).items():
            assert render.json(record) == expected[name], name


def test_the_job_a_descendant_is_derived_by_is_the_first_to_have_written_it():
    first = event("a", reads=["wh/x"], writes=["wh/y"], at="2026-03-01T10:00:00Z")
    later = event("b", reads=["wh/x"], writes=["wh/y"], at="2026-03-02T10:00:00Z")
    for events in ([first, later], [later, first]):
        record = erasure.build(events, dataset="wh/x", config=CONFIG)
        assert [d.through for d in record.descendants] == ["acme/a"]


def test_a_descendant_with_two_parents_keeps_the_same_one():
    events = [
        event("one", reads=["wh/x"], writes=["wh/p"], at="2026-03-01T10:00:00Z"),
        event("two", reads=["wh/x"], writes=["wh/q"], at="2026-03-01T11:00:00Z"),
        event("both", reads=["wh/p", "wh/q"], writes=["wh/z"], at="2026-03-01T12:00:00Z"),
    ]
    for seed in range(6):
        record = erasure.build(shuffled(events, seed), dataset="wh/x", config=CONFIG)
        assert {d.dataset: d.parent for d in record.descendants}["wh/z"] == "wh/p"


@pytest.mark.parametrize("at", ["2026-03-01T10:00:00Z", ""], ids=["same time", "no time"])
def test_two_runs_nothing_puts_in_order_still_give_one_purpose(at):
    events = [
        event("job", writes=["wh/y"], run="r1", purpose="invoicing", at=at),
        event("job", writes=["wh/y"], run="r2", purpose="fraud-detection", at=at),
    ]
    one, other = (records(e, ["wh/y"]) for e in (events, events[::-1]))
    for fmt, write in render.FORMATS.items():
        if render.supports(fmt, type(one["ropa"])):
            assert write(one["ropa"]) == write(other["ropa"]), fmt


def test_events_alike_in_all_but_a_facet_have_one_order():
    a = event("job", writes=["wh/y"], run="r1", purpose="invoicing")
    b = event("job", writes=["wh/y"], run="r1", purpose="fraud-detection")
    assert in_order([a, b]) == in_order([b, a])


def test_one_instant_written_two_ways_gives_one_first_seen():
    events = [
        event("job", writes=["wh/y"], at="2026-03-01T10:00:00Z"),
        event("job", writes=["wh/y"], at="2026-03-01T12:00:00+02:00"),
    ]
    one, other = (records(e, ["wh/y"])["ropa"] for e in (events, events[::-1]))
    assert render.json(one) == render.json(other)


def test_a_run_starts_before_it_ends_when_both_have_one_time():
    start = event("job", run="r1", state="START")
    end = event("job", run="r1", state="COMPLETE")
    assert [e.event_type for e in in_order([end, start])] == ["START", "COMPLETE"]


def test_a_time_with_no_zone_is_ordered_as_utc():
    naive = event("a", at="2026-03-01T10:00:00")
    later = event("b", at="2026-03-01T13:00:00+02:00")
    assert [e.job.name for e in in_order([later, naive])] == ["a", "b"]


def test_an_event_with_no_time_comes_after_every_one_that_has_one():
    # Before 1970 as well, where a time counts below the nothing an untimed event has.
    old = event("old", at="1969-07-20T20:17:00Z")
    new = event("new")
    assert [e.job.name for e in in_order([event("a", at=""), new, old])] == ["old", "new", "a"]


def test_a_table_two_domains_write_belongs_to_the_first_to_have_written_it():
    first = event("a", namespace="acme.crm", writes=["wh/y"], at="2026-03-01T10:00:00Z")
    later = event("b", namespace="acme.billing", writes=["wh/y"], at="2026-03-02T10:00:00Z")
    for events in ([first, later], [later, first]):
        assert quality.build(events, config=CONFIG, domains=["crm"]).scope.datasets == 1


def test_two_jobs_writing_a_table_at_one_instant_leave_one_provenance():
    events = [event("a", writes=["wh/y"]), event("b", writes=["wh/y"])]
    one, other = (
        provenance.build(e, dataset="wh/y", config=CONFIG) for e in (events, events[::-1])
    )
    assert render.json(one) == render.json(other)


def test_two_models_run_at_one_instant_leave_one_latest_run():
    events = [
        event("score", writes=["wh/y"], run="r1", model="v1"),
        event("score", writes=["wh/y"], run="r2", model="v2"),
    ]
    one, other = (records(e, ["wh/y"])["deployer"] for e in (events, events[::-1]))
    assert len(one.use_cases) == 1
    assert render.json(one) == render.json(other)


#: Few enough times that events often share one. In each set the first two are one
#: instant, and the last two place an event nowhere: one missing, one unreadable.
#: The sets are kept apart because `ropa.build` raises a TypeError on a read that mixes
#: times with and without an offset, whatever order it is read in.
WITH_OFFSET = (
    "2026-03-01T10:00:00Z",
    "2026-03-01T12:00:00+02:00",
    "2026-03-01T10:30:00Z",
    "2026-03-01T13:00:00+02:00",
    None,
    "yesterday",
)
NAIVE = (
    "2026-03-01T10:00:00",
    "2026-03-01T10:00:00.000",
    "2026-03-01T10:30:00",
    "2026-03-01T11:00:00",
    None,
    "yesterday",
)


@st.composite
def raw_events(draw, times):
    """One event as an emitter sends it, from values few enough that events disagree."""

    def maybe(name, facet):
        return {name: facet} if draw(st.booleans()) else {}

    def tags():
        value = draw(st.sampled_from(["contact", "financial"]))
        return {"tags": [{"key": "data_category", "value": value, "source": "USER"}]}

    def datasets():
        names = draw(st.lists(st.sampled_from(["orders", "customers"]), unique=True))
        return [{"namespace": "wh", "name": n, "facets": maybe("tags", tags())} for n in names]

    declared = {
        "purpose": draw(st.sampled_from(["invoicing", "fraud-detection"])),
        "legal_basis": draw(st.sampled_from(["contract", "legitimate-interest"])),
    }
    raw = {
        "eventType": draw(st.sampled_from(["START", "RUNNING", "COMPLETE", "FAIL"])),
        "run": draw(st.sampled_from([{"runId": "r1"}, {"runId": "r2"}, {}])),
        "job": {
            "namespace": "acme.crm",
            "name": draw(st.sampled_from(["load", "score"])),
            "facets": maybe("processing", declared),
        },
        "inputs": datasets(),
        "outputs": datasets(),
    }
    at = draw(st.sampled_from(times))
    return raw if at is None else {**raw, "eventTime": at}


@st.composite
def in_two_orders(draw, events):
    """*events* as they are and in another order, unless they are all the same event."""
    order = list(draw(st.permutations(events)))
    if order == events:
        other = next((i for i, e in enumerate(events) if e != events[0]), 0)
        order[0], order[other] = order[other], order[0]
    return events, order


@st.composite
def reads(draw):
    """The same raw events in two orders."""
    times = draw(st.sampled_from([WITH_OFFSET, NAIVE]))
    return draw(in_two_orders(draw(st.lists(raw_events(times), min_size=2, max_size=6))))


#: Every purpose with every legal basis, so that two of them differ in one or in both.
DECLARATIONS = [
    {"purpose": purpose, "legal_basis": basis}
    for purpose in ("invoicing", "fraud-detection")
    for basis in ("contract", "legitimate-interest")
]


@st.composite
def disagreeing_runs(draw):
    """One job's events in two orders, where at least two runs declare different things."""
    # At most two times and two stages, so that events of one run are often tied.
    times = st.sampled_from(draw(st.sampled_from([WITH_OFFSET, NAIVE])))
    times = st.sampled_from(draw(st.lists(times, min_size=1, max_size=2)))
    declared = st.sampled_from(DECLARATIONS)
    one, other = draw(st.lists(declared, min_size=2, max_size=2, unique_by=str))
    more = st.tuples(st.sampled_from(["r1", "r2", "r3"]), st.none() | declared)
    events = []
    for run, facet in [("r1", one), ("r2", other), *draw(st.lists(more, max_size=3))]:
        at = draw(times)
        raw = {
            "eventType": draw(st.sampled_from(["COMPLETE", "FAIL"])),
            "run": {"runId": run},
            "job": {
                "namespace": "acme.crm",
                "name": "load",
                "facets": {"processing": facet} if facet else {},
            },
            "outputs": [{"namespace": "wh", "name": "orders"}],
        }
        events.append(raw if at is None else {**raw, "eventTime": at})
    return draw(in_two_orders(events))


def art_30_record(raws, *, binary=False):
    """The Art. 30 record of *raws* read in the order given, in every text or binary format."""
    events, report = count_once([parse_event(raw) for raw in raws], ReadReport(origin="lineage"))
    record = ropa.build(events, config=CONFIG, vocabulary=vocabulary.load(), report=report)
    return {
        fmt: write(record)
        for fmt, write in render.FORMATS.items()
        if render.supports(fmt, type(record)) and render.is_binary(fmt) == binary
    }


# No deadline here either, because `--hypothesis-profile=default` sets one of 200 ms and
# building two records can take longer.
@settings(deadline=None)
@given(reads())
def test_any_events_give_the_same_art_30_record_in_any_order(read):
    one, other = (art_30_record(order) for order in read)
    assert one == other


@settings(deadline=None, max_examples=25)
@given(reads())
def test_any_events_give_the_same_workbook_and_pdf_in_any_order(read):
    one, other = (art_30_record(order, binary=True) for order in read)
    assert one == other


@settings(deadline=None)
@given(disagreeing_runs())
def test_runs_of_one_job_that_disagree_give_the_same_record_in_any_order(read):
    one, other = (art_30_record(order) for order in read)
    assert one == other
