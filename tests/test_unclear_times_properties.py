"""What an event time qedro cannot place may and may not do, for any events — #115.

`test_unclear_times.py` shows it on chosen times. Here the events, their times and the
window are generated: every usable record is either kept, counted as left out for one of
the two reasons, or certainly outside the window; either count withholds the mark; neither
an event certainly outside the window, a copy of one left out, nor the order the events
arrive in changes a byte of any projection; the four sources count alike; and a record
frozen from an unchanged source is frozen from the events it was built from.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from qedro import deployer, erasure, provenance, quality, render, ropa, signoff, sources
from qedro.__main__ import main
from qedro.events import parse_event
from qedro.sources import read

from .lineage_api import Backend, handler
from .test_kafka import ADDRESS, Broker
from .test_times_properties import ANY_TIME, CONFIG, TABLES, WORDS, every_format, raw_events
from .test_unclear_times import (
    from_api,
    from_bucket,
    from_directory,
    from_kafka,
    manifest_path,
)

# -- windows and times --------------------------------------------------------

BASE = datetime(2026, 3, 8, tzinfo=UTC)

#: Distances from a bound, in minutes: the two edges of what a time zone can do, the
#: minutes beside them, and anything else within a few days.
DISTANCE = st.one_of(
    st.sampled_from([sign * m + d for m in (0, 720, 840) for sign in (-1, 1) for d in (-1, 0, 1)]),
    st.integers(-3000, 3000),
)


@st.composite
def windows(draw):
    """A window of which at least one end was asked for."""
    since = BASE + timedelta(minutes=draw(st.integers(-1500, 1500)))
    until = since + timedelta(
        minutes=draw(st.one_of(st.sampled_from([0, 1, 1440]), st.integers(0, 3000)))
    )
    which = draw(st.sampled_from(["since", "until", "both"]))
    return (None if which == "until" else since, None if which == "since" else until)


@st.composite
def edge_cases(draw):
    """A window, and a time with no zone at a chosen distance from one of its ends."""
    since, until = draw(windows())
    bound = draw(st.sampled_from([b for b in (since, until) if b is not None]))
    at = bound + timedelta(minutes=draw(DISTANCE))
    return since, until, at.replace(tzinfo=None)


def inside(when, since, until):
    return (since is None or when >= since) and (until is None or when <= until)


def some_zone_puts_inside(naive, since, until):
    """Every offset from UTC-12:00 to UTC+14:00, to the minute, tried one by one."""
    read_as_utc = naive.replace(tzinfo=UTC)
    return any(
        inside(read_as_utc - timedelta(minutes=offset), since, until)
        for offset in range(-12 * 60, 14 * 60 + 1)
    )


# -- events -------------------------------------------------------------------

#: Times near the window, unreadable ones, a missing one, and anything at all.
NEAR = st.integers(-3000, 4500).map(lambda m: BASE + timedelta(minutes=m))
TIMES = st.one_of(
    NEAR.map(lambda t: t.replace(tzinfo=None).isoformat()),
    NEAR.map(datetime.isoformat),
    st.sampled_from(["yesterday", ""]),
    st.none(),
    ANY_TIME,
)


def with_copies(raws):
    """*raws* with some of them repeated."""
    return raws.flatmap(
        lambda given_: st.lists(st.sampled_from(given_), max_size=3).map(
            lambda again: [*given_, *again]
        )
    )


EVENTS = with_copies(st.lists(raw_events(TIMES), min_size=1, max_size=5))


def lines(directory, records):
    directory.mkdir(exist_ok=True)
    text = "".join(json.dumps(r) + "\n" for r in records)
    (directory / "events.ndjson").write_text(text, encoding="utf-8")
    return str(directory)


def build_all(source, since=None, until=None):
    """Every projection of *source*, read and built as the commands do it."""
    events, report = read(source, since=since, until=until)
    window = {"since": since, "until": until}
    art30 = ropa.build(events, config=CONFIG, vocabulary=WORDS, report=report, **window)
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


def built(records, since, until):
    # Read by a relative name, because every format prints the source's name.
    with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
        lines(Path("lineage"), records)
        return build_all("lineage", since, until)


def same(raw):
    return json.dumps(raw, sort_keys=True)


def left_out_reasons(record):
    return (
        [r for r in record.completeness.reasons if "missing or cannot be read" in r],
        [r for r in record.completeness.reasons if "could put" in r],
    )


# -- the edge of the window ---------------------------------------------------


@settings(deadline=None, max_examples=300)
@given(edge_cases())
@example((BASE, BASE, datetime(2026, 3, 8, 1, 0)))
def test_a_time_without_a_zone_is_counted_exactly_where_some_zone_puts_it_inside(case):
    since, until, naive = case
    raw = {
        "eventType": "COMPLETE",
        "eventTime": naive.isoformat(),
        "run": {"runId": "r1"},
        "job": {"namespace": "acme.crm", "name": "load"},
    }
    with tempfile.TemporaryDirectory() as directory:
        events, report = read(lines(Path(directory) / "l", [raw]), since=since, until=until)

    kept = inside(naive.replace(tzinfo=UTC), since, until)
    counted = not kept and some_zone_puts_inside(naive, since, until)
    assert len(events) == kept
    assert report.times_without_zone_left_out == counted
    assert report.times_unreadable == 0
    assert report.whole == (not counted)


# -- every record is accounted for --------------------------------------------


@settings(deadline=None, max_examples=200)
@given(EVENTS, st.one_of(st.just((None, None)), windows()), st.integers(0, 2))
def test_every_usable_record_is_kept_counted_or_certainly_outside_and_copies_count_once(
    records, window, junk
):
    since, until = window
    windowed = window != (None, None)
    bad = [{"nonsense": i} for i in range(junk)]
    made, events, report = built([*records, *bad], since, until)

    kept, untimed, unzoned, copies = [], 0, 0, 0
    for text in {same(r): None for r in records}:
        event = parse_event(json.loads(text))
        n = sum(same(r) == text for r in records)
        if event.event_time is None:
            untimed += 1
            if not windowed:
                kept.append(text)
                copies += n - 1
        elif inside(event.event_time, since, until):
            kept.append(text)
            copies += n - 1
        elif event.zone_assumed:
            # Subtracted, so that year 1 and year 9999 stay in range.
            unzoned += (since is None or since - event.event_time <= timedelta(hours=12)) and (
                until is None or event.event_time - until <= timedelta(hours=14)
            )

    assert sorted(same(e.raw) for e in events) == sorted(kept)
    assert report.events == len(kept)
    assert report.duplicates == copies
    assert report.skipped_records == junk
    assert (report.times_unreadable, report.times_without_zone_left_out) == (untimed, unzoned)
    assert report.whole or windowed or junk or report.conflicting

    for name, record in made.items():
        payload = json.loads(render.json(record))
        said = payload["scope"]["read"]
        assert (said["times_unreadable"], said["times_without_zone_left_out"]) == (
            untimed,
            unzoned,
        ), name
        rows = dict(record.scope.statement())
        assert rows, name
        unread_reasons, edge_reasons = left_out_reasons(record)
        assert bool(unread_reasons) == ("event times" in rows) == bool(untimed), name
        assert bool(edge_reasons) == ("window edge" in rows) == bool(unzoned), name
        if untimed:
            done = "left out of the window" if windowed else "kept"
            assert done in unread_reasons[0] and rows["event times"].endswith(done), name
        if untimed or unzoned:
            assert not record.completeness.complete, name


# -- what may not change a byte -----------------------------------------------


@settings(deadline=None, max_examples=25)
@given(EVENTS, st.one_of(st.just((None, None)), windows()), st.randoms(use_true_random=False))
def test_any_order_gives_every_projection_the_same_bytes_with_unclear_times(
    records, window, random
):
    other = list(records)
    random.shuffle(other)
    one = every_format(built(records, *window)[0])
    assert every_format(built(other, *window)[0]) == one


@st.composite
def certainly_outside(draw, since, until):
    """An event that no time zone puts inside the window."""
    raw = draw(raw_events(st.none()))
    zone = draw(st.sampled_from(["", "Z"]))
    more = timedelta(minutes=draw(st.integers(1, 5000)))
    early = None if since is None else since - timedelta(hours=0 if zone else 12) - more
    late = None if until is None else until + timedelta(hours=0 if zone else 14) + more
    at = draw(st.sampled_from([t for t in (early, late) if t is not None]))
    return {**raw, "eventTime": at.replace(tzinfo=None).isoformat() + zone}


@settings(deadline=None, max_examples=25)
@given(EVENTS, windows(), st.data())
def test_an_event_no_zone_puts_inside_changes_no_byte_of_any_projection(records, window, data):
    outside = data.draw(st.lists(certainly_outside(*window), min_size=1, max_size=3))
    one = every_format(built(records, *window)[0])
    assert every_format(built([*records, *outside], *window)[0]) == one


@settings(deadline=None, max_examples=25)
@given(EVENTS, windows())
def test_a_copy_of_an_event_left_out_changes_no_byte_of_any_projection(records, window):
    made, events, _ = built(records, *window)
    kept = {same(e.raw) for e in events}
    again = [r for r in records if same(r) not in kept]
    assert every_format(built([*records, *again, *again], *window)[0]) == every_format(made)


# -- the four sources ---------------------------------------------------------


@settings(deadline=None, max_examples=30)
@given(EVENTS, st.one_of(st.just((None, None)), windows()), st.integers(0, 2))
def test_every_source_counts_the_same_events_alike(records, window, junk):
    pytest.importorskip("fsspec")
    since, until = window
    records = [*records, *({"nonsense": i} for i in range(junk))]
    found = {}
    for source in (from_directory, from_bucket, from_api, from_kafka):
        with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
            events, report = source(records, Path(directory), patch, since=since, until=until)
        found[source.__name__] = (
            sorted(same(e.raw) for e in events),
            report.events,
            report.duplicates,
            report.times_unreadable,
            report.untimed_left_out,
            report.times_without_zone,
            report.times_without_zone_left_out,
            report.reasons(),
            report.whole,
            report.clean,
        )
    for name, other in found.items():
        assert other == found["from_directory"], name


# -- snapshots ----------------------------------------------------------------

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


def quietly(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as e:
        return main(argv), e.getvalue()


def counted(payload):
    """The counts a rebuild gives again. Not `duplicates`: a snapshot keeps each event
    once, so the copies the source held are not in it."""
    said = payload["scope"]["read"]
    return {
        key: said[key]
        for key in (
            "events",
            "earliest",
            "latest",
            "times_without_zone",
            "times_unreadable",
            "times_without_zone_left_out",
        )
    }


#: One run with no readable time between two that have one, over no window and over one.
UNREADABLE_AMONG = [
    {
        "eventType": "COMPLETE",
        "run": {"runId": run},
        "job": {"namespace": "acme.crm", "name": "load"},
        "outputs": [{"namespace": "wh", "name": "orders"}],
        **({"eventTime": at} if at else {}),
    }
    for run, at in (
        ("r1", "2026-03-08T10:00:00Z"),
        ("r2", "2026-03-08T12:00:00Z"),
        ("r3", None),
    )
]


#: A run whose time names no zone, after the `--until` the record was asked for.
UNZONED_AFTER = [
    {**UNREADABLE_AMONG[0]},
    {**UNREADABLE_AMONG[1], "eventTime": "2026-03-08T23:00:00"},
]


#: A run whose time names no zone, before a `--since` that is the other run's own time,
#: and no event without a readable time beside it.
UNZONED_BEFORE = [
    {**UNREADABLE_AMONG[0]},
    {**UNREADABLE_AMONG[1], "eventTime": "2026-03-08T09:00:00"},
]


@pytest.mark.parametrize("view", ["art30", "deployer"])
@settings(deadline=None, max_examples=60)
@given(records=st.lists(raw_events(POOL), min_size=1, max_size=5), since=TYPED, until=TYPED)
@example(records=UNREADABLE_AMONG, since=None, until=None)
@example(records=UNZONED_AFTER, since=None, until="2026-03-08T12:00:00Z")
@example(records=UNZONED_BEFORE, since="2026-03-08T10:00:00Z", until=None)
@example(records=UNREADABLE_AMONG, since="2026-03-08T10:00:00Z", until="2026-03-08T12:00:00Z")
def test_a_record_of_an_unchanged_source_is_frozen_from_the_events_it_was_built_from(
    view, records, since, until
):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = lines(root / "lineage", records)
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        using = ["--config", str(config)]
        out = root / "record.json"
        window = [
            a for flag, at in (("--since", since), ("--until", until)) if at for a in (flag, at)
        ]
        status, _ = quietly(["ropa", source, *window, "--view", view, *using, "--out", str(out)])
        if status:
            return  # nothing was listed and something was lost, so there is no record
        record = json.loads(out.read_text(encoding="utf-8"))
        bounds = [
            None if at is None else datetime.fromisoformat(at).replace(tzinfo=UTC)
            for at in (since, until)
        ]
        read_then, _ = read(source, since=bounds[0], until=bounds[1])

        sign = ["sign", str(out), *using, "--state"]
        assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
        status, said = quietly([*sign, "approved", "--as", "Erika", "--freeze", source])
        assert status == 0, said

        path = manifest_path(out)
        held = (path.parent / "events.ndjson").read_text(encoding="utf-8").splitlines()
        assert sorted(same(json.loads(line)) for line in held) == sorted(
            same(e.raw) for e in read_then
        )
        again = root / "again.json"
        assert quietly(["reproduce", str(out), "--out", str(again)])[0] == 0
        again = json.loads(again.read_text(encoding="utf-8"))
        assert signoff.digest(again) == signoff.digest(record)
        assert counted(again) == counted(record)
        assert again["scope"]["window"] == record["scope"]["window"]


#: The hours at which the broker may have stamped the message with no readable time: the
#: two runs beside it are stamped when they happened, at 10:00 and at 12:00.
STAMPED = st.integers(0, 23)


@settings(deadline=None, max_examples=25)
@given(stamped=STAMPED)
@example(stamped=9)
def test_a_record_of_an_unchanged_topic_is_frozen_wherever_an_unclear_message_is_stamped(stamped):
    """A Kafka read with a window starts at the broker's timestamp for `--since`. A record
    built without one was read from the start of the topic, and so must its freeze be."""

    def ms(hour):
        return int(datetime(2026, 3, 8, hour, tzinfo=UTC).timestamp() * 1000)

    first, second, unclear = UNREADABLE_AMONG
    messages = sorted(
        [(ms(10), first), (ms(12), second), (ms(stamped), unclear)], key=lambda m: m[0]
    )
    topic = {0: [(stamp, json.dumps(raw).encode()) for stamp, raw in messages]}
    reader = sources.read_kafka
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            sources, "read_kafka", lambda a, **kw: reader(a, consumer=Broker(topic), **kw)
        )
        root = Path(directory)
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        using = ["--config", str(config)]
        out = root / "record.json"
        assert quietly(["ropa", ADDRESS, *using, "--out", str(out)])[0] == 0
        sign = ["sign", str(out), *using, "--state"]
        assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
        status, said = quietly([*sign, "approved", "--as", "Erika", "--freeze", ADDRESS])
        assert status == 0, said


def test_several_events_left_out_at_the_edge_are_said_in_the_plural():
    records = [
        {**UNREADABLE_AMONG[0], "eventTime": at, "run": {"runId": run}}
        for at, run in (
            ("2026-03-08T10:00:00Z", "r1"),
            ("2026-03-07T23:00:00", "r2"),
            ("2026-03-07T23:30:00", "r3"),
        )
    ]
    made, _, _ = built(records, BASE, None)
    for name, record in made.items():
        assert (
            "2 events without a time zone were left out of the window because qedro assumed "
            "UTC, and another time zone could put them inside"
        ) in record.completeness.reasons, name
        assert dict(record.scope.statement())["window edge"] == (
            "2 events without a time zone were left out when read as UTC, and another time "
            "zone could put them inside the window"
        ), name


def test_a_bound_that_was_asked_for_stays_asked_for_in_the_freeze():
    """`--since` a week before the first event: a freeze must not treat it as that event's
    time, and take a source that has gained an unclear time just before it."""
    records = UNREADABLE_AMONG[:2]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = lines(root / "lineage", records)
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        using = ["--config", str(config)]
        out = root / "record.json"
        asked = ["--since", "2026-03-01T00:00:00Z"]
        assert quietly(["ropa", source, *asked, *using, "--out", str(out)])[0] == 0
        late = {**records[0], "eventTime": "2026-02-28T23:00:00", "run": {"runId": "late"}}
        lines(root / "lineage", [*records, late])
        sign = ["sign", str(out), *using, "--state"]
        assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
        status, said = quietly([*sign, "approved", "--as", "Erika", "--freeze", source])
        assert status == 2
        assert "the reasons the mark is withheld differ" in said


@contextlib.contextmanager
def served(kind, records, root, patch):
    """The address `qedro` reads *records* from, as a source of *kind* holding them."""
    if kind == "api":
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(Backend(records)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            server.server_close()
    elif kind == "kafka":
        stamp = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp() * 1000)
        topic = {0: [(stamp, json.dumps(r).encode()) for r in records]}
        reader = sources.read_kafka
        patch.setattr(
            sources, "read_kafka", lambda a, **kw: reader(a, consumer=Broker(topic), **kw)
        )
        yield ADDRESS
    else:
        fsspec = pytest.importorskip("fsspec")
        memory, prefix = fsspec.filesystem("memory"), f"/{root.name}"
        memory.pipe(f"{prefix}/events.ndjson", "\n".join(map(json.dumps, records)).encode())
        reader = sources.read_bucket
        patch.setattr(sources, "read_bucket", lambda a: reader(a, filesystem=memory))
        try:
            yield f"gs:/{prefix}/"
        finally:
            memory.rm(prefix, recursive=True)


@pytest.mark.parametrize("kind", ["api", "kafka", "bucket"])
def test_a_record_built_without_a_window_is_frozen_with_its_unclear_events_from(kind):
    """The record states its first and last event time as its window; the freeze has to
    read every source as open again, not only a directory."""
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        root = Path(directory)
        config = root / "qedro.yaml"
        config.write_text("controller: ACME GmbH\n", encoding="utf-8")
        using = ["--config", str(config)]
        out = root / "record.json"
        with served(kind, UNREADABLE_AMONG, root, patch) as address:
            assert quietly(["ropa", address, *using, "--out", str(out)])[0] == 0
            sign = ["sign", str(out), *using, "--state"]
            assert quietly([*sign, "for sign-off", "--as", "Max"])[0] == 0
            status, said = quietly([*sign, "approved", "--as", "Erika", "--freeze", address])
        assert status == 0, said
        held = (manifest_path(out).parent / "events.ndjson").read_text(encoding="utf-8")
        assert len(held.splitlines()) == 3
