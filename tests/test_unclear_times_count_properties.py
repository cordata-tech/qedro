"""`qedro sign --freeze` holds the events the record counts — #115.

What a sign-off covers has no number of events, so the freeze compares the number itself.
Here the events, their copies, the window, the broker's timestamps and what the source
loses or receives are generated, over a directory, a bucket, a lineage API that applies the
window and one that does not, and a Kafka topic: an unchanged source is frozen from the
events the record was built from, a source that only lost some of them is refused, and the
numbers a refusal gives are those of the source and the record.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from qedro import sources
from qedro.events import parse_event
from qedro.sources import in_window, read, utc

from .lineage_api import Backend, handler
from .test_kafka import ADDRESS, Broker
from .test_times_properties import raw_events
from .test_unclear_times import manifest_path
from .test_unclear_times_freeze_properties import (
    ONE_UNCLEAR,
    RECORDS,
    TWO_RUNS,
    TYPED,
    Flow,
    as_an_earlier_qedro_wrote,
    quietly,
    run,
    same,
    temporary,
)

FIXTURES = Path(__file__).parent / "fixtures"

KINDS = ["directory", "bucket", "api", "api-plain", "kafka"]

#: Times every qedro has read alike: readable, and with a time zone.
CLEAR = st.sampled_from(
    [
        "2026-03-07T11:00:00Z",
        "2026-03-08T00:00:00Z",
        "2026-03-08T10:00:00Z",
        "2026-03-08T11:00:00+02:00",
        "2026-03-08T12:00:00Z",
        "2026-03-09T01:00:00Z",
    ]
)

#: How far the broker's clock is from the event's time, in hours, record by record.
SKEW = st.lists(st.sampled_from([0, 0, -2, -30, 1, 30]), min_size=1, max_size=4)

NUMBERS = re.compile(r"The source gives (\d+) events? and the record counts (\d+)\.")


@st.composite
def with_copies(draw, records=RECORDS):
    """Records, some of them a second time, as a client that retries leaves them."""
    drawn = draw(records)
    return [*drawn, *draw(st.lists(st.sampled_from(drawn), max_size=2))]


def lines(records):
    return "".join(json.dumps(r) + "\n" for r in records)


@contextlib.contextmanager
def source(kind, records, root, patch, skew=(0,)):
    """The address of a source of *kind* that holds *records*, and a function that puts
    others in their place."""
    if kind == "directory":
        directory = root / "lineage"
        directory.mkdir()

        def put(others):
            (directory / "events.ndjson").write_text(lines(others), encoding="utf-8")

        put(records)
        yield str(directory), put
    elif kind == "bucket":
        memory = pytest.importorskip("fsspec").filesystem("memory")
        name, reader = f"/{root.name}", sources.read_bucket

        def put(others):
            memory.pipe(f"{name}/events.ndjson", lines(others).encode())

        put(records)
        patch.setattr(sources, "read_bucket", lambda a: reader(a, filesystem=memory))
        try:
            yield f"gs:/{name}/", put
        finally:
            memory.rm(name, recursive=True)
    elif kind.startswith("api"):
        backend = Backend(list(records), windowed=kind == "api")
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(backend))
        # A short poll, so that shutting the server down costs each example little.
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        try:
            yield (
                f"http://127.0.0.1:{server.server_port}",
                lambda others: backend.events.__setitem__(slice(None), others),
            )
        finally:
            server.shutdown()
            server.server_close()
    else:
        # A record keeps the stamp the broker gave it, whatever else the topic loses.
        stamps = {}
        for i, record in enumerate(records):
            when = parse_event(record).event_time
            when = utc(when) if when else datetime(2026, 3, 8, 9, tzinfo=UTC)
            when += timedelta(hours=skew[i % len(skew)])
            stamps.setdefault(same(record), int(when.timestamp() * 1000))
        held = list(records)
        reader = sources.read_kafka

        def put(others):
            latest = max(stamps.values())
            for record in others:
                stamps.setdefault(same(record), latest + 3_600_000)
            held[:] = others

        def open_(address, **kwargs):
            topic = sorted(
                ((stamps[same(r)], json.dumps(r).encode()) for r in held), key=lambda m: m[0]
            )
            return reader(address, consumer=Broker({0: topic}), **kwargs)

        patch.setattr(sources, "read_kafka", open_)
        yield ADDRESS, put


def counted(flow):
    return flow.record()["scope"]["read"]["events"]


def distinct(records):
    return len({same(r) for r in records})


@contextlib.contextmanager
def built(kind, records, since=None, until=None, skew=(0,)):
    """A record of *records* in a source of *kind*, or None where the read failed."""
    with temporary() as (root, patch), source(kind, records, root, patch, skew) as (address, put):
        flow = Flow(root, address, since, until)
        yield (None if flow.built else flow), put


# -- an unchanged source ------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(records=with_copies(), since=TYPED, until=TYPED, skew=SKEW)
@example(records=[*ONE_UNCLEAR, ONE_UNCLEAR[1]], since=None, until=None, skew=[0])
@example(records=[*ONE_UNCLEAR, TWO_RUNS[0]], since="2026-03-08T10:00:00Z", until=None, skew=[0])
@example(records=TWO_RUNS, since=None, until=None, skew=[-30, 0])
def test_an_unchanged_source_is_never_refused_for_the_number_of_its_events(
    kind, records, since, until, skew
):
    with built(kind, records, since, until, skew) as (flow, _):
        if flow is None:
            return
        of_the_record = flow.events()
        status, said = flow.freeze()
        assert status == 0, said
        assert flow.held() == of_the_record
        assert len(of_the_record) == counted(flow)


# -- a source that lost events -------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(records=with_copies(), since=TYPED, until=TYPED, skew=SKEW, data=st.data())
def test_a_source_that_lost_events_of_the_record_is_refused_and_says_true_numbers(
    kind, records, since, until, skew, data
):
    with built(kind, records, since, until, skew) as (flow, put):
        if flow is None:
            return
        of_the_record = flow.events()
        assume(of_the_record)
        gone = data.draw(st.sets(st.sampled_from(of_the_record), min_size=1), label="lost")
        left = [r for r in records if same(r) not in gone]
        put(left)
        status, said = flow.freeze()
        assert status == 2, said
        flow.wrote_nothing()
        assert "what it states differs" not in said, said
        numbers = NUMBERS.search(said)
        if numbers is None:
            assert "differ" in said or "missing: " in said or "changed: " in said, said
        else:
            given_, of = map(int, numbers.groups())
            assert of == counted(flow), said
            assert given_ < of, said
            assert given_ <= distinct(left), said


def certainly_outside(record, since, until):
    """Whether no time zone could put *record* inside the window somebody typed."""
    event = parse_event(record)
    bounds = [None if b is None else datetime.fromisoformat(b) for b in (since, until)]
    return event.event_time is not None and not event.zone_assumed and not in_window(event, *bounds)


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(records=with_copies(), since=TYPED, until=TYPED, skew=SKEW)
@example(
    records=[*TWO_RUNS, TWO_RUNS[0], run("old", "2026-03-01T00:00:00Z")],
    since="2026-03-08",
    until=None,
    skew=[0],
)
def test_losing_copies_and_events_outside_the_window_does_not_stop_a_freeze(
    kind, records, since, until, skew
):
    with built(kind, records, since, until, skew) as (flow, put):
        if flow is None:
            return
        of_the_record = flow.events()
        once = {same(r): r for r in records if not certainly_outside(r, since, until)}
        put(list(once.values()))
        status, said = flow.freeze()
        assert status == 0, said
        assert flow.held() == of_the_record


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(
    records=with_copies(),
    late=RECORDS,
    lost=st.integers(0, 3),
    since=TYPED,
    until=TYPED,
    skew=SKEW,
)
def test_a_freeze_never_holds_fewer_events_than_the_record_counts(
    kind, records, late, lost, since, until, skew
):
    with built(kind, records, since, until, skew) as (flow, put):
        if flow is None:
            return
        put([*records[lost:], *late])
        status, said = flow.freeze()
        if status:
            assert status == 2, said
            flow.wrote_nothing()
            numbers = NUMBERS.search(said)
            if numbers:
                given_, of = map(int, numbers.groups())
                assert given_ < of == counted(flow), said
        else:
            assert len(flow.held()) >= counted(flow)
            manifest = json.loads(manifest_path(flow.out).read_text(encoding="utf-8"))
            assert manifest["events"] == len(flow.held())


# -- a record from before 0.26.0 ------------------------------------------------


def as_before_0_26(path):
    """*path* as a qedro before 0.26.0 wrote it: nothing on the read, and each copy of an
    event among the events it counts."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    found = payload["scope"].pop("read")
    payload["scope"]["events"] = found["events"] + found["duplicates"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return payload["scope"]["events"]


# A topic could not be read before 0.26.0.
@pytest.mark.parametrize("kind", ["directory", "bucket", "api", "api-plain"])
@settings(deadline=None, max_examples=30)
@given(records=with_copies(st.lists(raw_events(CLEAR), min_size=1, max_size=4)), data=st.data())
def test_an_older_record_counts_its_copies_and_is_held_to_that_number(kind, records, data):
    for lose in (False, True):
        with built(kind, records) as (flow, put):
            assert flow is not None
            of_the_record = flow.events()
            of = as_before_0_26(flow.out)
            assert of == len(records)
            if not lose:
                status, said = flow.freeze()
                assert status == 0, said
                assert flow.held() == of_the_record
                continue
            gone = data.draw(st.sampled_from(of_the_record), label="lost")
            left = [r for r in records if same(r) != gone]
            put(left)
            status, said = flow.freeze()
            assert status == 2, said
            flow.wrote_nothing()
            numbers = NUMBERS.search(said)
            if numbers:
                assert tuple(map(int, numbers.groups())) == (len(left), of), said


# -- a record from an earlier qedro, from a bucket ------------------------------


@pytest.mark.parametrize("window", [None, "2026-03-08"], ids=["kept", "left out"])
def test_an_earlier_qedros_record_from_a_bucket_is_refused(window):
    with built("bucket", ONE_UNCLEAR, since=window) as (flow, _):
        as_an_earlier_qedro_wrote(flow.out)
        status, said = flow.freeze()
        assert status == 2, said
        assert "build it again with `qedro ropa` and have it approved again" in said
        assert "may also hold other events" in said
        flow.wrote_nothing()


# -- what a refusal for a short source says -------------------------------------


def test_a_refusal_for_the_number_alone_says_both_numbers_and_what_to_do():
    with built("directory", TWO_RUNS) as (flow, put):
        put(TWO_RUNS[1:])
        status, said = flow.freeze()
        assert status == 2
        assert (
            f"{flow.address} does not give record.json as it stands, so it cannot be frozen. "
            "The source gives 1 event and the record counts 2. "
            "It may have lost events the record was built from: freeze from a source that still "
            "holds them, or build the record again with `qedro ropa` and have that one approved"
        ) in said


# -- the real captures ----------------------------------------------------------


CAPTURES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())


@pytest.mark.parametrize("view", ["art30", "deployer"])
@pytest.mark.parametrize("window", ["none", "since", "until"])
@pytest.mark.parametrize("capture", CAPTURES)
def test_an_unchanged_real_capture_is_frozen(capture, window, view):
    address = str(FIXTURES / capture)
    with contextlib.redirect_stderr(None):
        events, _ = read(address)
    times = sorted(utc(e.event_time) for e in events if e.event_time)
    if not times:
        pytest.skip("no events here")
    middle = times[len(times) // 2].isoformat()
    bounds = {"none": [], "since": ["--since", middle], "until": ["--until", middle]}[window]
    with temporary() as (root, _):
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        using = ["--config", str(config)]
        out = root / "record.json"
        made, said = quietly(["ropa", address, *bounds, "--view", view, *using, "--out", str(out)])
        assert made == 0, said
        sign = ["sign", str(out), *using, "--state"]
        assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
        status, said = quietly([*sign, "approved", "--as", "Erika", "--freeze", address])
        assert status == 0, said
        found = json.loads(out.read_text(encoding="utf-8"))["scope"]["read"]["events"]
        frozen = json.loads(manifest_path(out).read_text(encoding="utf-8"))["events"]
        assert frozen == found
