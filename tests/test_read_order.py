"""The same events give the same record, in whatever order they were read — #104.

A directory is read by file name, a bucket by key and Marquez by its own paging, so the
order events arrive in says nothing about what happened. A record that depended on it
would change with a renamed file, and reopen an approval nobody had a reason to touch.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from qedro import config, deployer, erasure, provenance, quality, render, ropa, vocabulary
from qedro.events import parse_event
from qedro.sources import in_order, read_dir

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
        facets["processing"] = {"purpose": purpose, "legalBasis": "contract"}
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
