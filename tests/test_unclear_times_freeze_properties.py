"""What `qedro sign --freeze` may keep from a source that applies the window itself — #115.

A lineage API may apply `after` and `before`, and a Kafka topic is read from the broker's
offset for `--since`, so what such a source gives depends on what it is asked for. Here the
events, their times, the broker's timestamps, the window and what happens to the source
after the record was built are generated: an unchanged source is frozen from the events the
record was built from; a freeze that goes ahead holds all of them, and nothing outside the
record's window; a refused one writes nothing and only reads; and a record that an earlier
qedro wrote from events with an unclear time is refused.
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import shutil
import tempfile
import threading
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from qedro import signoff, snapshot, sources
from qedro.__main__ import main
from qedro.events import parse_event
from qedro.sources import in_window, read, utc

from .lineage_api import Backend, handler
from .test_kafka import ADDRESS, Broker
from .test_times_properties import raw_events
from .test_unclear_times import manifest_path

#: Few enough that a window typed here often falls on the first or last event's time.
POOL = st.sampled_from(
    [
        "2026-03-07T11:00:00",
        "2026-03-07T23:30:00",
        "2026-03-08T00:00:00Z",
        "2026-03-08T10:00:00Z",
        "2026-03-08T10:00:00",
        "2026-03-08T11:00:00+02:00",
        "2026-03-08T12:00:00Z",
        "2026-03-09T01:00:00",
        "yesterday",
        None,
    ]
)
TYPED = st.sampled_from(
    [
        None,
        "2026-03-08",
        "2026-03-08T00:00:00Z",
        "2026-03-08T09:00:00Z",
        "2026-03-08T10:00:00Z",
        "2026-03-08T12:00:00Z",
        "2026-03-09T00:00:00Z",
    ]
)
RECORDS = st.lists(raw_events(POOL), min_size=1, max_size=4)
#: Records of which at least one has no time qedro can read.
WITH_AN_UNCLEAR_ONE = st.tuples(
    st.lists(raw_events(POOL), max_size=3),
    raw_events(st.sampled_from(["yesterday", None])),
).map(lambda drawn: [*drawn[0], drawn[1]])

#: The hour at which the broker stamped a message whose own time it cannot be read from.
HOUR = st.sampled_from([0, 9, 11, 23])


def run(run_id, at, job="load"):
    return {
        "eventType": "COMPLETE",
        "run": {"runId": run_id},
        "job": {"namespace": "acme.crm", "name": job},
        "outputs": [{"namespace": "wh", "name": "orders"}],
        **({"eventTime": at} if at else {}),
    }


#: Two runs of one job: without either, the record states the same activity.
TWO_RUNS = [run("r1", "2026-03-08T10:00:00Z"), run("r2", "2026-03-08T12:00:00Z")]
#: The same, with a run whose time nobody can read.
ONE_UNCLEAR = [*TWO_RUNS, run("r3", None)]


def same(raw):
    return json.dumps(raw, sort_keys=True)


def stamp(raw, hour):
    """A broker stamps a message when it is sent: here the event's own time, and *hour* of
    the day of the window where qedro cannot read one."""
    when = parse_event(raw).event_time
    when = utc(when) if when else datetime(2026, 3, 8, hour, tzinfo=UTC)
    return int(when.timestamp() * 1000)


class Held:
    """What a source holds, which a test can add to, expire from or take away."""

    def __init__(self, records, add, expire, stop, requests):
        self.records, self.add, self.expire, self.stop = records, add, expire, stop
        self.requests = requests


@contextlib.contextmanager
def holding(kind, records, root, patch, hour=9):
    """The address of a source of *kind* that holds *records*, and the means to change it."""
    if kind == "api":
        backend = Backend(list(records), windowed=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(backend))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stopped = []

        def stop():
            if not stopped:
                server.shutdown()
                server.server_close()
                stopped.append(True)

        def expire(n):
            del backend.events[:n]

        try:
            yield (
                f"http://127.0.0.1:{server.server_port}",
                Held(backend.events, backend.events.extend, expire, stop, backend.requests),
            )
        finally:
            stop()
    elif kind == "kafka":
        topic = sorted(
            ((stamp(r, hour), json.dumps(r).encode()) for r in records), key=lambda m: m[0]
        )
        low, down = {0: 0}, []
        reader = sources.read_kafka

        class Down(Broker):
            def list_topics(self, topic, timeout):
                raise OSError("broker transport failure")

        def open_(address, **kwargs):
            broker = (Down if down else Broker)({0: topic}, low=dict(low))
            return reader(address, consumer=broker, **kwargs)

        patch.setattr(sources, "read_kafka", open_)

        def add(more):
            sent = max(stamped for stamped, _ in topic) + 3_600_000
            topic.extend((sent, json.dumps(r).encode()) for r in more)

        def expire(n):
            del topic[:n]
            low[0] += n

        yield ADDRESS, Held(topic, add, expire, lambda: down.append(True), [])
    else:
        directory = root / "lineage"
        directory.mkdir()

        def write(all_):
            text = "".join(json.dumps(r) + "\n" for r in all_)
            (directory / "events.ndjson").write_text(text, encoding="utf-8")

        held = list(records)
        write(held)

        def add(more):
            held.extend(more)
            write(held)

        def expire(n):
            del held[:n]
            write(held)

        yield str(directory), Held(held, add, expire, lambda: shutil.rmtree(directory), [])


def quietly(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as e:
        return main(argv), e.getvalue()


class Flow:
    """`qedro ropa`, and later `qedro sign --freeze`, on one source in one directory."""

    def __init__(self, root, address, since=None, until=None):
        self.root, self.address = root, address
        self.since, self.until = since, until
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        self.using = ["--config", str(config)]
        self.out = root / "record.json"
        window = [
            a for flag, at in (("--since", since), ("--until", until)) if at for a in (flag, at)
        ]
        self.built, _ = quietly(
            ["ropa", address, *window, *self.using, "--out", str(self.out)],
        )

    def record(self):
        return json.loads(self.out.read_text(encoding="utf-8"))

    def events(self):
        """The events the record is built from, when called right after building it."""
        bounds = [
            None if at is None else utc(datetime.fromisoformat(at))
            for at in (self.since, self.until)
        ]
        events, _ = read(self.address, since=bounds[0], until=bounds[1])
        return sorted(same(e.raw) for e in events)

    def freeze(self):
        sign = ["sign", str(self.out), *self.using, "--state"]
        assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
        self.before = (self.out.read_bytes(), signoff.sidecar(self.out).read_bytes())
        return quietly([*sign, "approved", "--as", "Erika", "--freeze", self.address])

    def held(self):
        text = (manifest_path(self.out).parent / "events.ndjson").read_text(encoding="utf-8")
        return sorted(same(json.loads(line)) for line in text.splitlines())

    def wrote_nothing(self):
        assert (self.out.read_bytes(), signoff.sidecar(self.out).read_bytes()) == self.before
        assert not self.out.with_name("record.snapshots").exists()


@contextlib.contextmanager
def temporary():
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        yield Path(directory), patch


# -- an unchanged source ------------------------------------------------------


@pytest.mark.parametrize("kind", ["api", "kafka"])
@settings(deadline=None, max_examples=40)
@given(records=RECORDS, since=TYPED, until=TYPED, hour=HOUR)
@example(records=ONE_UNCLEAR, since=None, until=None, hour=9)
@example(records=ONE_UNCLEAR, since="2026-03-08T10:00:00Z", until=None, hour=9)
@example(records=ONE_UNCLEAR, since=None, until="2026-03-08T12:00:00Z", hour=23)
def test_an_unchanged_source_that_applies_the_window_is_frozen_from_the_records_events(
    kind, records, since, until, hour
):
    with temporary() as (root, patch), holding(kind, records, root, patch, hour) as (address, _):
        flow = Flow(root, address, since, until)
        if flow.built:
            return  # nothing was listed and something was lost, so there is no record
        built = flow.events()
        status, said = flow.freeze()
        assert status == 0, said
        assert flow.held() == built
        again = root / "again.json"
        assert quietly(["reproduce", str(flow.out), "--out", str(again)])[0] == 0
        again = json.loads(again.read_text(encoding="utf-8"))
        assert signoff.digest(again) == signoff.digest(flow.record())
        for key in ("events", "times_unreadable", "times_without_zone_left_out"):
            assert again["scope"]["read"][key] == flow.record()["scope"]["read"][key], key


# -- a source that changed ----------------------------------------------------


@pytest.mark.parametrize("kind", ["api", "kafka", "directory"])
@settings(deadline=None, max_examples=40)
@given(records=RECORDS, late=RECORDS, since=TYPED, until=TYPED, hour=HOUR)
@example(
    records=ONE_UNCLEAR, late=[run("late", "2026-03-08T13:00:00Z")], since=None, until=None, hour=9
)
@example(
    records=ONE_UNCLEAR, late=[run("late", "2026-03-08T13:00:00")], since=None, until=None, hour=9
)
@example(records=ONE_UNCLEAR, late=[run("late", "yesterday")], since=None, until=None, hour=9)
def test_what_arrived_after_the_record_was_built_outside_its_window_is_not_frozen(
    kind, records, late, since, until, hour
):
    with temporary() as (root, patch), holding(kind, records, root, patch, hour) as (address, held):
        flow = Flow(root, address, since, until)
        if flow.built:
            return
        built = flow.events()
        window = flow.record()["scope"]["window"]
        bounds = [datetime.fromisoformat(v) if v else None for v in window.values()]
        # A record with no dated event states no window, so nothing is outside it.
        assume(any(bounds))
        held.add(late)
        status, said = flow.freeze()
        if status:
            assert status == 2, said
            flow.wrote_nothing()
        else:
            frozen = flow.held()
            assert set(built) <= set(frozen)
            for text in set(frozen) - set(built):
                event = parse_event(json.loads(text))
                assert event.event_time is not None and in_window(event, *bounds), text
        assert {method for method, _, _ in held.requests} <= {"GET"}


@settings(deadline=None, max_examples=40)
@given(records=st.lists(raw_events(POOL), min_size=2, max_size=4), expired=st.integers(1, 3))
@example(records=TWO_RUNS, expired=1)
def test_a_freeze_from_a_topic_that_expired_events_holds_every_event_of_the_record(
    records, expired
):
    """Kafka retention deletes the oldest messages. A freeze made after that either holds
    what the record was built from or is refused."""
    assume(expired < len(records))
    with temporary() as (root, patch), holding("kafka", records, root, patch) as (address, held):
        flow = Flow(root, address)
        if flow.built:
            return
        built = flow.events()
        held.expire(expired)
        status, _ = flow.freeze()
        if status:
            flow.wrote_nothing()
        else:
            assert set(built) <= set(flow.held()), "frozen without events of the record"


@pytest.mark.parametrize("kind", ["api", "kafka", "directory"])
def test_a_freeze_from_a_source_that_cannot_be_reached_says_so_and_writes_nothing(kind):
    with temporary() as (root, patch), holding(kind, ONE_UNCLEAR, root, patch) as (address, held):
        flow = Flow(root, address)
        assert flow.built == 0
        held.stop()
        status, said = flow.freeze()
        assert status == 2, said
        assert "does not give record.json as it stands" in said
        assert "Read now, the source gives a reason the record does not: could not read" in said
        assert "may hold other events" in said
        flow.wrote_nothing()


@pytest.mark.parametrize("kind", ["api", "kafka"])
def test_a_source_grown_past_the_event_limit_is_refused_and_writes_nothing(kind):
    with temporary() as (root, patch), holding(kind, ONE_UNCLEAR, root, patch) as (address, held):
        flow = Flow(root, address)
        held.add([run(f"late{i}", "2026-03-08T13:00:00Z") for i in range(3)])

        patch.setattr(snapshot, "read", functools.partial(read, max_events=4, page_size=2))
        status, said = flow.freeze()
        assert status == 2, said
        assert "stopped after" in said
        flow.wrote_nothing()


def test_a_refusal_gives_the_reasons_of_the_read_closest_to_the_record():
    """The record was asked for its first and last event time. A read that left those
    bounds open keeps the event with no time, which is not how the record was built, so
    its reason is not the one to show when the source has lost a job."""
    other = run("r2", "2026-03-08T11:00:00Z", job="other")
    records = [*TWO_RUNS, other, run("r3", None)]
    with temporary() as (root, patch), holding("directory", records, root, patch) as (address, _):
        flow = Flow(root, address, "2026-03-08T10:00:00Z", "2026-03-08T12:00:00Z")
        assert flow.built == 0
        kept_on = [r for r in records if r is not other]
        text = "".join(json.dumps(r) + "\n" for r in kept_on)
        (root / "lineage" / "events.ndjson").write_text(text, encoding="utf-8")
        status, said = flow.freeze()
        assert status == 2, said
        assert "missing: acme.crm/other" in said
        assert "was kept" not in said
        flow.wrote_nothing()


def test_a_refusal_states_what_differs_and_every_new_reason_and_no_certain_cause():
    with temporary() as (root, patch), holding("directory", TWO_RUNS, root, patch) as (address, _):
        flow = Flow(root, address)
        text = "".join(
            json.dumps(r) + "\n"
            for r in [
                *TWO_RUNS,
                run("late", "2026-03-08T11:00:00", job="other"),
                {"nonsense": 1},
            ]
        )
        (root / "lineage" / "events.ndjson").write_text(text, encoding="utf-8")
        status, said = flow.freeze()
        assert status == 2
        assert (
            f"{address} does not give record.json as it stands, so it cannot be frozen: "
            "new: acme.crm/other; the reasons the mark is withheld differ. "
            "Read now, the source gives reasons the record does not: "
            "1 records were not usable OpenLineage events; the source gave no time zone for "
            "1 event time, so qedro assumed UTC for it. "
            "The source may hold other events than when the record was built, or the record may "
            "have been built with other inputs or by another version of qedro; "
            "`qedro status --against` says which activities moved"
        ) in said
        flow.wrote_nothing()


def test_a_freeze_asks_the_api_no_further_than_the_record_was_asked_to_go():
    """What arrived after `--until` is not fetched, so it cannot count towards the limit."""
    with temporary() as (root, patch), holding("api", ONE_UNCLEAR, root, patch) as (address, held):
        flow = Flow(root, address, until="2026-03-08T12:00:00Z")
        held.add([run(f"late{i}", "2026-03-08T13:00:00Z") for i in range(3)])
        patch.setattr(snapshot, "read", functools.partial(read, max_events=4, page_size=2))
        status, said = flow.freeze()
        assert status == 0, said
        assert len(flow.held()) == 2


# -- a record from an earlier qedro --------------------------------------------


def test_the_refusal_of_an_earlier_qedros_record_says_what_to_do():
    with temporary() as (root, patch), holding("directory", ONE_UNCLEAR, root, patch) as held:
        flow = Flow(root, held[0])
        as_an_earlier_qedro_wrote(flow.out)
        status, said = flow.freeze()
        assert status == 2
        assert (
            "the reasons the mark is withheld differ. The record was written by a qedro that "
            "did not count events with an unclear time, and the source gives some, which this "
            "qedro counts: build it again with `qedro ropa` and have it approved again"
        ) in said
        flow.wrote_nothing()


def as_an_earlier_qedro_wrote(path):
    """*path* without the counts of #115 and the reasons they give."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["reasons"] = [
        r
        for r in payload["reasons"]
        if "missing or cannot be read" not in r and "could put" not in r
    ]
    payload["complete"] = not payload["reasons"]
    del payload["scope"]["read"]["times_unreadable"]
    del payload["scope"]["read"]["times_without_zone_left_out"]
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("kind", ["api", "kafka", "directory"])
@settings(deadline=None, max_examples=40)
@given(records=WITH_AN_UNCLEAR_ONE, hour=HOUR)
@example(records=ONE_UNCLEAR, hour=9)
def test_an_earlier_qedros_record_of_events_with_an_unclear_time_is_refused(kind, records, hour):
    """A record built without a window holds the events whose time cannot be read, and an
    earlier qedro wrote it without counting them."""
    with temporary() as (root, patch), holding(kind, records, root, patch, hour) as (address, _):
        flow = Flow(root, address)
        assert flow.built == 0
        assert flow.record()["scope"]["read"]["times_unreadable"]
        as_an_earlier_qedro_wrote(flow.out)
        status, said = flow.freeze()
        assert status == 2, "frozen: a record that lacks the reason its events give"
        assert "build it again with `qedro ropa` and have it approved again" in said
        flow.wrote_nothing()
