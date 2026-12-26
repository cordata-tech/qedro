"""An event whose time qedro cannot place is counted, and withholds the mark (#115).

Three kinds. A time that is missing or cannot be read has no place in a window, so a window
leaves the event out, and a read without one keeps it. A time without a time zone is read as
UTC (#111), and near the edge of a window that assumption can leave out an event the source
meant to be inside. What qedro keeps and leaves out is as it was before; what is new is that
the record says so, because a record that is silent about it cannot stand on its own
evidence.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import threading
from datetime import UTC, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from qedro import render, signoff, snapshot, sources
from qedro.__main__ import main
from qedro.errors import UsageError
from qedro.events import parse_event
from qedro.sources import read, read_api

from .as_text import as_text
from .lineage_api import Backend, handler
from .test_kafka import ADDRESS, Broker, ms
from .test_times_without_zone import PROJECTIONS, build, formats, raw, read_block, written

SINCE = datetime(2026, 3, 8, tzinfo=UTC)
UNTIL = datetime(2026, 3, 9, tzinfo=UTC)
INSIDE = "2026-03-08T10:00:00Z"

#: What a source can put where the time belongs, or leave out.
UNREADABLE = ["yesterday", "", None, 1772964000, "missing"]


def event(at, run, **kwargs):
    out = raw(at, run, **kwargs)
    if at == "missing":
        del out["eventTime"]
    return out


def left_out(n):
    were = "1 event is missing or cannot be read, so it was"
    if n > 1:
        were = f"{n} events is missing or cannot be read, so they were"
    return f"the event time of {were} left out of the window"


def kept(n):
    if n == 1:
        return (
            "the event time of 1 event is missing or cannot be read, and it was kept, "
            "so when it happened is unknown"
        )
    return (
        f"the event time of {n} events is missing or cannot be read, and they were kept, "
        "so when they happened is unknown"
    )


def unzoned(n):
    events, them = ("1 event", "it") if n == 1 else (f"{n} events", "them")
    return (
        f"{events} without a time zone {'was' if n == 1 else 'were'} left out of the window "
        f"because qedro assumed UTC, and another time zone could put {them} inside"
    )


def counts(report):
    return report.times_unreadable, report.times_without_zone_left_out


# -- the four sources ---------------------------------------------------------------


def from_directory(raws, tmp_path, monkeypatch, **window):
    return read(written(tmp_path / "lineage", raws), **window)


def from_bucket(raws, tmp_path, monkeypatch, **window):
    fsspec = pytest.importorskip("fsspec")
    memory, root = fsspec.filesystem("memory"), f"/{tmp_path.name}"
    memory.pipe(f"{root}/events.ndjson", "\n".join(map(json.dumps, raws)).encode())
    reader = sources.read_bucket
    monkeypatch.setattr(sources, "read_bucket", lambda a: reader(a, filesystem=memory))
    try:
        return read(f"gs:/{root}/", **window)
    finally:
        memory.rm(root, recursive=True)


def from_api(raws, tmp_path, monkeypatch, **window):
    # Two to a page, so that copies and counts cross from one page into the next.
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(Backend(raws)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return read(f"http://127.0.0.1:{server.server_port}", page_size=2, **window)
    finally:
        server.shutdown()
        server.server_close()


def from_kafka(raws, tmp_path, monkeypatch, **window):
    # Stamped by the broker inside the window, whatever the events themselves say.
    broker = Broker({0: [(ms(8), json.dumps(r).encode()) for r in raws]})
    reader = sources.read_kafka
    monkeypatch.setattr(sources, "read_kafka", lambda a, **kw: reader(a, consumer=broker, **kw))
    return read(ADDRESS, **window)


every_source = pytest.mark.parametrize(
    "from_source",
    [from_directory, from_bucket, from_api, from_kafka],
    ids=["directory", "bucket", "api", "kafka"],
)


@every_source
class TestEverySourceCountsAlike:
    RAWS = (
        raw(INSIDE, "r1"),
        raw("yesterday", "r2"),
        event("missing", "r3"),
        raw("yesterday", "r2"),
        raw("2026-03-07T23:30:00", "r4"),
        raw("2026-03-07T23:30:00", "r4"),
        raw("2026-03-01T00:00:00", "r5"),
    )

    def test_a_window_leaves_them_out_and_counts_each_once(
        self, from_source, tmp_path, monkeypatch
    ):
        events, report = from_source(self.RAWS, tmp_path, monkeypatch, since=SINCE)
        assert [e.run.run_id for e in events] == ["r1"]
        assert (report.events, report.duplicates) == (1, 0)
        assert counts(report) == (2, 1)
        assert report.reasons() == [left_out(2), unzoned(1)]
        assert not report.whole and not report.clean

    def test_a_read_without_a_window_keeps_them_and_counts_each_once(
        self, from_source, tmp_path, monkeypatch
    ):
        events, report = from_source(self.RAWS, tmp_path, monkeypatch)
        assert (len(events), report.events, report.duplicates) == (5, 5, 2)
        assert counts(report) == (2, 0)
        assert kept(2) in report.reasons()
        assert report.whole and not report.clean


def test_the_api_reader_counts_them_when_it_is_called_on_its_own():
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(Backend([raw("yesterday", "r1")])))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        events, report = read_api(f"http://127.0.0.1:{server.server_port}", since=SINCE)
    finally:
        server.shutdown()
        server.server_close()
    assert (events, report.events, report.times_unreadable) == ([], 0, 1)


# -- a time that is missing or cannot be read ----------------------------------------


class TestATimeThatCannotBeRead:
    @pytest.mark.parametrize("at", UNREADABLE, ids=str)
    @pytest.mark.parametrize("window", [{"since": SINCE}, {"until": UNTIL}], ids=["since", "until"])
    def test_either_end_of_a_window_leaves_it_out_with_the_count(self, at, window, tmp_path):
        source = written(tmp_path / "lineage", [raw(INSIDE, "r1"), event(at, "r2")])
        record = build("ropa", source, **window)
        assert record.scope.events == 1
        assert read_block(record)["times_unreadable"] == 1
        assert record.completeness.reasons == (left_out(1),)
        statement = dict(record.scope.statement())
        assert statement["event times"] == (
            "1 event whose time is missing or cannot be read was left out of the window"
        )

    @pytest.mark.parametrize("projection", PROJECTIONS)
    def test_without_a_window_it_is_kept_and_every_projection_withholds_the_mark(
        self, projection, tmp_path
    ):
        timed = [raw(INSIDE, "r1"), raw(INSIDE, "r2")]
        clean = build(projection, written(tmp_path / "timed", timed))
        source = written(tmp_path / "lineage", [raw(INSIDE, "r1"), raw("yesterday", "r2")])
        record = build(projection, source)
        assert (read_block(record)["events"], read_block(record)["times_unreadable"]) == (2, 1)
        assert kept(1) in record.completeness.reasons
        assert kept(1) not in clean.completeness.reasons
        assert not record.completeness.complete

    @pytest.mark.parametrize("projection", PROJECTIONS)
    def test_every_format_gives_the_count_and_the_reason(self, projection, tmp_path):
        raws = [raw(INSIDE, "r1"), raw("yesterday", "r2"), event("missing", "r3")]
        record = build(projection, written(tmp_path / "lineage", raws))
        for fmt, out in formats(record).items():
            said = as_text(out)
            assert "2 events whose time is missing or cannot be read were kept" in said, fmt
            assert kept(2) in said, fmt

    def test_a_record_with_no_time_at_all_does_not_earn_the_mark(self, tmp_path):
        record = build("ropa", written(tmp_path / "lineage", [raw("yesterday", "r1")]))
        assert (record.scope.since, record.scope.until) == (None, None)
        assert record.completeness.reasons == (kept(1),)


# -- a time without a time zone, at the edge of the window ----------------------------


class TestATimeWithoutAZoneAtTheEdge:
    """The source meant some instant from 14 hours before the time read as UTC, if it is at
    UTC+14:00, to 12 hours after it, if it is at UTC-12:00."""

    @pytest.mark.parametrize(
        ("at", "n"),
        [
            ("2026-03-07T23:59:59", 1),
            ("2026-03-07T12:00:00", 1),  # midnight UTC exactly, from UTC-12:00
            ("2026-03-07T11:59:59", 0),
            ("2026-03-09T00:00:01", 1),
            ("2026-03-09T14:00:00", 1),  # midnight UTC exactly, from UTC+14:00
            ("2026-03-09T14:00:01", 0),
        ],
    )
    def test_it_counts_where_a_time_zone_could_put_it_inside(self, at, n, tmp_path):
        source = written(tmp_path / "lineage", [raw(INSIDE, "r1"), raw(at, "r2")])
        record = build("ropa", source, since=SINCE, until=UNTIL)
        assert record.scope.events == 1
        assert read_block(record)["times_without_zone_left_out"] == n
        assert read_block(record)["times_without_zone"] == 0
        assert record.completeness.reasons == ((unzoned(1),) if n else ())
        assert ("window edge" in dict(record.scope.statement())) == bool(n)

    @pytest.mark.parametrize("projection", PROJECTIONS)
    def test_every_format_gives_the_count_and_the_reason(self, projection, tmp_path):
        source = written(
            tmp_path / "lineage", [raw(INSIDE, "r1"), raw("2026-03-07T23:30:00", "r2")]
        )
        record = build(projection, source, since=SINCE)
        assert not record.completeness.complete
        for fmt, out in formats(record).items():
            said = as_text(out)
            assert unzoned(1) in said, fmt
            assert (
                "1 event without a time zone was left out when read as UTC, and another time "
                "zone could put it inside the window"
            ) in said, fmt

    @pytest.mark.parametrize("zone", ["Z", "+00:00", "-05:00"])
    def test_a_time_with_a_zone_is_left_out_without_a_word(self, zone, tmp_path):
        source = written(
            tmp_path / "lineage", [raw(INSIDE, "r1"), raw(f"2026-03-07T18:30:00{zone}", "r2")]
        )
        record = build("ropa", source, since=SINCE)
        assert record.completeness.complete
        assert read_block(record)["times_without_zone_left_out"] == 0

    @pytest.mark.parametrize("at", ["0001-01-01T00:00:00", "9999-12-31T23:59:59"])
    @pytest.mark.parametrize("hours", [-14, 0, 14])
    def test_a_time_at_the_end_of_the_calendar_never_raises(self, at, hours, tmp_path):
        source = written(tmp_path / "lineage", [raw(at, "r1")])
        zone = timezone(timedelta(hours=hours))
        for bound in (datetime(1, 1, 2, tzinfo=zone), datetime(9999, 12, 30, tzinfo=zone)):
            read(source, since=bound)
            read(source, until=bound)
            read(source, since=bound, until=bound)

    def test_no_time_zone_puts_an_event_into_a_window_that_ends_before_it_starts(self, tmp_path):
        source = written(tmp_path / "lineage", [raw("2026-03-08T12:00:00", "r1")])
        _, report = read(source, since=UNTIL, until=SINCE)
        assert (report.events, counts(report)) == (0, (0, 0))


# -- copies ---------------------------------------------------------------------------


class TestCopies:
    @pytest.mark.parametrize("at", ["yesterday", "missing", "2026-03-07T23:30:00"])
    def test_a_copy_left_out_counts_once_and_is_no_duplicate_of_the_record(self, at, tmp_path):
        source = written(tmp_path / "lineage", [raw(INSIDE, "r1"), *[event(at, "r2")] * 3])
        _, report = read(source, since=SINCE)
        assert sum(counts(report)) == 1
        assert report.duplicates == 0

    @pytest.mark.parametrize("at", ["yesterday", "2026-03-07T23:30:00"])
    def test_two_versions_of_one_event_are_not_copies(self, at, tmp_path):
        raws = [raw(at, "r1"), raw(at, "r1", purpose="fraud-detection")]
        _, report = read(written(tmp_path / "lineage", raws), since=SINCE)
        assert sum(counts(report)) == 2

    def test_a_copy_kept_counts_once(self, tmp_path):
        _, report = read(written(tmp_path / "lineage", [raw("yesterday", "r1")] * 2))
        assert (report.events, report.duplicates, report.times_unreadable) == (1, 1, 1)
        assert report.whole and not report.clean


# -- a read that lost every event -------------------------------------------------------


class TestEveryEventLeftOut:
    RAWS = (
        raw("yesterday", "r1"),
        raw("2026-03-07T23:30:00", "r2"),
        raw("2026-01-05T10:00:00Z", "r3"),
    )

    @pytest.mark.parametrize("command", ["ropa", "quality", "events", "rules"])
    @pytest.mark.parametrize(
        ("which", "why"),
        [([0], left_out(1)), ([1], unzoned(1)), ([0, 2], left_out(1))],
        ids=["unreadable", "no zone", "beside one certainly outside"],
    )
    def test_is_a_failed_read_with_its_reason(self, command, which, why, tmp_path, capsys):
        source = written(tmp_path / "lineage", [self.RAWS[i] for i in which])
        out = tmp_path / "record.json"
        to = [] if command == "events" else ["--out", str(out)]
        if command == "rules":  # which reads nothing without a configuration
            config = tmp_path / "qedro.yaml"
            config.write_text("controller: ACME GmbH\n", encoding="utf-8")
            to += ["--config", str(config)]
        assert main([command, source, "--since", "2026-03-08T00:00:00Z", *to]) == 1
        said = capsys.readouterr()
        assert why in said.err
        assert "∎" not in said.out
        assert not out.exists()

    @pytest.mark.parametrize("command", ["ropa", "quality"])
    def test_an_event_that_no_time_zone_puts_inside_is_no_failure(self, command, tmp_path):
        source = written(tmp_path / "lineage", [raw("2026-03-01T00:00:00", "r1")])
        out = tmp_path / "record.json"
        assert main([command, source, "--since", "2026-03-08T00:00:00Z", "--out", str(out)]) == 0
        assert out.exists()

    @pytest.mark.parametrize("command", ["ropa", "quality"])
    def test_a_record_that_lists_nothing_is_written_where_the_event_was_kept(
        self, command, tmp_path
    ):
        source = written(tmp_path / "lineage", [raw("yesterday", "r1", datasets=False)])
        out = tmp_path / "record.json"
        assert main([command, source, "--out", str(out)]) == 0
        assert kept(1) in json.loads(out.read_text(encoding="utf-8"))["reasons"]


@pytest.mark.parametrize(
    ("window", "lead", "why"),
    [
        ([], "The read used every record it found. The event time of 1 event", kept(1)),
        (["--since", "2026-03-08"], "The read was not complete: the event time", left_out(1)),
    ],
    ids=["kept", "left out"],
)
def test_the_workbook_of_a_job_says_whether_the_read_was_complete(window, lead, why, tmp_path):
    from openpyxl import load_workbook

    source = written(tmp_path / "lineage", [raw(INSIDE, "r1"), raw("yesterday", "r2")])
    out = tmp_path / "load.xlsx"
    assert main(["events", source, "--for", "acme.crm/load", *window, "--out", str(out)]) == 0
    said = load_workbook(out)["Runs"]["A3"].value
    assert said.startswith(lead)
    assert why[1:] in said


# -- approvals and snapshots -------------------------------------------------------------


def approved(tmp_path, raws, *window, later=()):
    """A record of *raws*, approved with a snapshot once *later* has arrived as well."""
    source = written(tmp_path / "lineage", raws)
    return approve(
        tmp_path,
        source,
        *window,
        between=lambda _: written(tmp_path / "lineage", [*raws, *later]),
    )


def approve(tmp_path, source, *window, between=lambda record: None):
    """A record of *source*, approved with a snapshot after *between* has happened to it or
    to its source."""
    record = tmp_path / "ropa.json"
    config = tmp_path / "qedro.yaml"
    config.write_text("controller: ACME GmbH\n", encoding="utf-8")
    using = ["--config", str(config)]
    assert main(["ropa", source, *window, *using, "--out", str(record)]) == 0
    between(record)
    assert main(["sign", str(record), "--as", "Max", "--state", "for sign-off", *using]) == 0
    sign = ["sign", str(record), "--as", "Erika", "--state", "approved", *using]
    return record, main([*sign, "--freeze", source])


def manifest_path(record):
    entry = signoff.load(signoff.sidecar(record)).entries[-1]
    return signoff.sidecar(record).parent / entry.snapshot.manifest


def reproduced(record, tmp_path):
    out = tmp_path / "again.json"
    assert main(["reproduce", str(record), "--out", str(out)]) == 0
    return json.loads(out.read_text(encoding="utf-8"))


UNCLEAR = (
    raw(INSIDE, "r1"),
    raw("2026-03-08T12:00:00Z", "r2"),
    raw("yesterday", "r3", purpose="fraud-detection"),
    raw("2026-03-07T23:30:00", "r4"),
)


class TestASnapshot:
    @pytest.mark.parametrize(
        "window",
        [
            ["--since", "2026-03-08T00:00:00Z"],
            ["--until", "2026-03-08T12:00:00Z"],
            ["--since", "2026-03-08T00:00:00Z", "--until", "2026-03-09T00:00:00Z"],
            # The very times of the first and last event, which a record built without a
            # window states too.
            ["--since", INSIDE, "--until", "2026-03-08T12:00:00Z"],
        ],
        ids=["since", "until", "both", "at the first and last event"],
    )
    def test_gives_the_record_again_with_the_counts_of_what_was_left_out(self, window, tmp_path):
        record, status = approved(tmp_path, UNCLEAR, *window)
        assert status == 0
        before = json.loads(record.read_text(encoding="utf-8"))
        again = reproduced(record, tmp_path)
        assert left_out(1) in again["reasons"]
        assert again["reasons"] == before["reasons"]
        for count in ("times_unreadable", "times_without_zone_left_out", "events"):
            assert again["scope"]["read"][count] == before["scope"]["read"][count]

    @pytest.mark.parametrize("raws", [UNCLEAR, UNCLEAR[2:3]], ids=["among others", "alone"])
    def test_of_a_read_without_a_window_keeps_the_event_and_counts_it_once(self, raws, tmp_path):
        record, status = approved(tmp_path, raws)
        assert status == 0
        path = manifest_path(record)
        held = (path.parent / "events.ndjson").read_text(encoding="utf-8")
        assert "yesterday" in held
        said = json.loads(path.read_text(encoding="utf-8"))["read"]
        assert said["times_unreadable_left_out"] == 0
        again = reproduced(record, tmp_path)
        assert again["scope"]["read"]["times_unreadable"] == 1
        assert kept(1) in again["reasons"]

    def test_of_a_deployer_view_does_the_same(self, tmp_path):
        record, status = approved(tmp_path, UNCLEAR, "--view", "deployer")
        assert status == 0
        assert kept(1) in reproduced(record, tmp_path)["reasons"]

    def test_an_event_that_arrived_after_the_record_is_not_one_its_window_left_out(self, tmp_path):
        # Without --until the record states its last event's time as the end of its window,
        # and a source that writes no time zone goes on after it. Nobody asked to leave
        # those events out, so they are no reason, and the record can still be frozen.
        raws = [raw("2026-03-08T10:00:00", "r1"), raw("2026-03-08T12:00:00", "r2")]
        for i, window in enumerate(([], ["--since", "2026-03-08"])):
            home = tmp_path / str(i)
            home.mkdir()
            later = [raw("2026-03-08T13:00:00", "r3")]
            record, status = approved(home, raws, *window, later=later)
            assert status == 0
            assert json.loads(manifest_path(record).read_text(encoding="utf-8"))["events"] == 2
            reproduced(record, home)

    @pytest.mark.parametrize("window", [[], ["--since", "2026-03-08"]], ids=["kept", "left out"])
    def test_a_source_that_lost_such_an_event_no_longer_gives_the_record(self, window, tmp_path):
        record, _ = approved(tmp_path, UNCLEAR, *window)
        source = written(tmp_path / "lineage", UNCLEAR[:2])
        inputs = snapshot.Inputs(config=tmp_path / "qedro.yaml")
        with pytest.raises(UsageError, match="the reasons the mark is withheld differ"):
            snapshot.freeze(record, source, inputs)

    def test_refused_names_a_file_in_the_read_s_reason_without_backticks(self, tmp_path, capsys):
        source = written(tmp_path / "lineage", UNCLEAR[:2])

        def break_a_file(_):
            (tmp_path / "lineage" / "broken.json").write_text("{", encoding="utf-8")

        assert approve(tmp_path, source, between=break_a_file)[1] == 2
        said = capsys.readouterr().err
        assert "a reason the record does not: could not read broken.json (JSONDecodeError)." in said


@contextlib.contextmanager
def windowing(kind, raws, monkeypatch):
    """A lineage API or a Kafka topic that itself leaves out what the bounds it is asked for
    exclude, so that qedro never receives it. Yields its address, the records it holds, to
    add to, and a function giving the bounds each request so far carried."""
    held = list(raws)
    if kind == "kafka":

        def stamped(record):
            # The broker took a message with no readable time before every other one.
            when = parse_event(record).event_time or datetime(2026, 3, 1, tzinfo=UTC)
            return int(when.timestamp() * 1000), json.dumps(record).encode()

        reader, starts = sources.read_kafka, []

        def topic(address, *, since, **kwargs):
            starts.append(since)
            # What the topic lost was its oldest, whose offsets no message gets again.
            gone = max(0, len(raws) - len(held))
            broker = Broker({0: sorted(map(stamped, held))}, low={0: gone})
            return reader(address, since=since, consumer=broker, **kwargs)

        monkeypatch.setattr(sources, "read_kafka", topic)
        yield ADDRESS, held, lambda: [{"after"} if since else set() for since in starts]
        return
    backend = Backend(held, windowed=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(backend))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield (
            f"http://127.0.0.1:{server.server_port}",
            held,
            lambda: [{"after", "before"} & set(query) for _, _, query in backend.requests],
        )
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("kind", ["api", "kafka"])
class TestAFreezeFromASourceThatAppliesTheWindowItself:
    """A record built without a window states its first and last event time in its place. Asked
    for those, such a source holds back the events the record counts as unclear."""

    def held_runs(self, record):
        text = (manifest_path(record).parent / "events.ndjson").read_text(encoding="utf-8")
        return sorted(json.loads(line)["run"]["runId"] for line in text.splitlines())

    def test_holds_the_unclear_events_of_a_record_built_without_a_window(
        self, kind, tmp_path, monkeypatch
    ):
        with windowing(kind, UNCLEAR, monkeypatch) as (address, _, asked):
            record, status = approve(tmp_path, address)
            assert status == 0
            assert asked()[-1] == set()
        assert self.held_runs(record) == ["r1", "r2", "r3", "r4"]
        assert kept(1) in reproduced(record, tmp_path)["reasons"]

    def test_leaves_out_what_arrived_after_the_record_was_built(self, kind, tmp_path, monkeypatch):
        # The read that finds the unclear event asks for no window, so it brings these too.
        with windowing(kind, UNCLEAR, monkeypatch) as (address, held, _):
            later = [
                raw("2026-03-08T13:00:00Z", "after"),
                raw("2026-03-08T13:00:00", "after, no zone"),
                raw("2026-03-06T10:00:00Z", "before"),
            ]
            record, status = approve(tmp_path, address, between=lambda _: held.extend(later))
        assert status == 0
        assert self.held_runs(record) == ["r1", "r2", "r3", "r4"]

    def test_is_refused_when_another_unclear_event_has_arrived(self, kind, tmp_path, monkeypatch):
        with windowing(kind, UNCLEAR, monkeypatch) as (address, held, _):
            _, status = approve(
                tmp_path, address, between=lambda _: held.append(raw("yesterday", "late"))
            )
        assert status == 2

    @pytest.mark.parametrize("since", ["2026-03-08T00:00:00Z", INSIDE])
    def test_asks_again_for_a_bound_that_was_asked_for(self, since, kind, tmp_path, monkeypatch):
        with windowing(kind, UNCLEAR, monkeypatch) as (address, _, asked):
            record, status = approve(tmp_path, address, "--since", since)
            assert status == 0
            assert all("after" in bounds for bounds in asked())
        assert self.held_runs(record) == ["r1", "r2"]

    def test_is_refused_with_the_reason_when_the_source_has_outgrown_the_limit(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        with windowing(kind, UNCLEAR, monkeypatch) as (address, held, _):

            def grow(_):
                held.extend(raw("2026-03-08T13:00:00Z", f"late {i}") for i in range(3))
                limited = functools.partial(read, max_events=4, page_size=2)
                monkeypatch.setattr(snapshot, "read", limited)

            _, status = approve(tmp_path, address, between=grow)
        assert status == 2
        said = capsys.readouterr().err
        assert "the reasons the mark is withheld differ" in said
        assert "Read now, the source gives a reason the record does not: stopped after" in said


@contextlib.contextmanager
def source_of(kind, raws, tmp_path, monkeypatch):
    """The address of a source of *kind* that holds *raws*, and a function that puts others
    in their place."""
    if kind == "directory":
        yield (
            written(tmp_path / "lineage", raws),
            lambda others: written(tmp_path / "lineage", others),
        )
    elif kind == "bucket":
        memory = pytest.importorskip("fsspec").filesystem("memory")
        root, reader = f"/{tmp_path.name}", sources.read_bucket

        def put(records):
            memory.pipe(f"{root}/events.ndjson", "\n".join(map(json.dumps, records)).encode())

        monkeypatch.setattr(sources, "read_bucket", lambda a: reader(a, filesystem=memory))
        put(raws)
        try:
            yield f"gs:/{root}/", put
        finally:
            memory.rm(root, recursive=True)
    else:
        with windowing(kind, raws, monkeypatch) as (address, held, _):
            yield address, lambda others: held.__setitem__(slice(None), others)


@pytest.mark.parametrize("kind", ["directory", "bucket", "api", "kafka"])
class TestAFreezeHoldsAsManyEventsAsTheRecordCounts:
    """What a sign-off covers has no number of events, so a source that lost one of several
    runs of a job still gives a record that states the same."""

    RUNS = (
        raw("2026-03-08T10:00:00Z", "r1"),
        raw("2026-03-08T11:00:00Z", "r2"),
        raw("2026-03-08T12:00:00Z", "r3"),
    )

    @pytest.mark.parametrize("window", [[], ["--since", "2026-03-08"]], ids=["all", "since"])
    def test_a_source_that_lost_one_is_refused_with_both_numbers(
        self, window, kind, tmp_path, monkeypatch, capsys
    ):
        # A copy of another event does not stand in for the one that is gone.
        raws = [*self.RUNS, self.RUNS[2]]
        with source_of(kind, raws, tmp_path, monkeypatch) as (address, put):
            record, status = approve(tmp_path, address, *window, between=lambda _: put(raws[1:]))
        assert status == 2
        said = capsys.readouterr().err
        assert "The source gives 2 events and the record counts 3." in said
        if kind != "kafka" or not window:  # a topic also says that its retention cut the window
            assert "differ" not in said
        assert not snapshot.home(record).exists()

    def test_an_unchanged_one_is_frozen_with_copies_and_events_left_out(
        self, kind, tmp_path, monkeypatch
    ):
        raws = [*self.RUNS, self.RUNS[1], raw("yesterday", "r4"), raw("2026-03-01T00:00:00Z", "r5")]
        with source_of(kind, raws, tmp_path, monkeypatch) as (address, _):
            record, status = approve(tmp_path, address, "--since", "2026-03-08")
        assert status == 0
        assert json.loads(manifest_path(record).read_text(encoding="utf-8"))["events"] == 3

    def test_one_that_received_more_is_frozen(self, kind, tmp_path, monkeypatch):
        late = raw("2026-03-08T11:30:00Z", "late")
        with source_of(kind, self.RUNS, tmp_path, monkeypatch) as (address, put):
            _, status = approve(tmp_path, address, between=lambda _: put([*self.RUNS, late]))
        assert status == 0


def before_0_26(record, copies=0):
    """*record* as a qedro before 0.26.0 wrote it: nothing on the read, and each copy of an
    event among the events it counts."""
    payload = json.loads(record.read_text(encoding="utf-8"))
    del payload["scope"]["read"]
    payload["scope"]["events"] += copies
    record.write_text(json.dumps(payload), encoding="utf-8")


class TestFreezingARecordThatSaysNothingOfItsRead:
    RUNS = TestAFreezeHoldsAsManyEventsAsTheRecordCounts.RUNS
    RAWS = (*RUNS, RUNS[2])

    def test_goes_ahead_from_a_source_that_holds_the_same_copies(self, tmp_path):
        source = written(tmp_path / "lineage", self.RAWS)
        assert approve(tmp_path, source, between=lambda r: before_0_26(r, copies=1))[1] == 0

    def test_is_refused_from_a_source_that_lost_an_event(self, tmp_path, capsys):
        source = written(tmp_path / "lineage", self.RAWS)

        def lose_one(record):
            before_0_26(record, copies=1)
            written(tmp_path / "lineage", self.RAWS[1:])

        assert approve(tmp_path, source, between=lose_one)[1] == 2
        assert "The source gives 3 events and the record counts 4." in capsys.readouterr().err

    @pytest.mark.parametrize("count", [None, "3"], ids=["missing", "not a number"])
    def test_goes_ahead_where_no_number_can_be_compared(self, count, tmp_path):
        def forget(record):
            before_0_26(record)
            payload = json.loads(record.read_text(encoding="utf-8"))
            payload["scope"]["events"] = count
            if count is None:
                del payload["scope"]["events"]
            record.write_text(json.dumps(payload), encoding="utf-8")

        source = written(tmp_path / "lineage", self.RUNS)
        assert approve(tmp_path, source, between=forget)[1] == 0


def drop_the_reasons(payload):
    """What *payload* said before #115 gave a reason for an unclear time."""
    new = (kept(1), kept(2), left_out(1), unzoned(1))
    payload["reasons"] = [r for r in payload["reasons"] if r not in new]
    payload["complete"] = not payload["reasons"]


def from_an_earlier_qedro(record):
    """*record* as a qedro that did not count these events wrote it."""
    payload = json.loads(record.read_text(encoding="utf-8"))
    drop_the_reasons(payload)
    del payload["scope"]["read"]["times_unreadable"]
    del payload["scope"]["read"]["times_without_zone_left_out"]
    record.write_text(json.dumps(payload), encoding="utf-8")


class TestFreezingARecordFromAnEarlierQedro:
    @pytest.mark.parametrize("window", [[], ["--since", "2026-03-08"]], ids=["kept", "left out"])
    def test_says_to_build_it_again_and_that_the_source_may_have_changed_too(
        self, window, tmp_path, capsys
    ):
        source = written(tmp_path / "lineage", UNCLEAR[:3])
        _, status = approve(tmp_path, source, *window, between=from_an_earlier_qedro)
        assert status == 2
        said = capsys.readouterr().err
        assert "written by a qedro that did not count events with an unclear time" in said
        assert "build it again with `qedro ropa` and have it approved again" in said
        assert "The source may also hold other events than when the record was built" in said
        assert "the record counts" not in said

    @pytest.mark.parametrize("kind", ["api", "kafka"])
    def test_does_so_for_a_source_that_leaves_the_unclear_event_out_itself(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        """Asked for the stated window, it gives the same record from one event less."""
        with windowing(kind, UNCLEAR[:3], monkeypatch) as (address, _, _):
            _, status = approve(tmp_path, address, between=from_an_earlier_qedro)
        assert status == 2
        said = capsys.readouterr().err
        assert "build it again with `qedro ropa` and have it approved again" in said
        assert "the record counts" not in said  # the source does give all three

    @pytest.mark.parametrize("kind", ["api", "kafka"])
    def test_counts_the_unclear_event_among_those_the_source_gives(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        with windowing(kind, UNCLEAR[:3], monkeypatch) as (address, held, _):

            def lose_one(record):
                from_an_earlier_qedro(record)
                del held[1]

            _, status = approve(tmp_path, address, between=lose_one)
        assert status == 2
        said = capsys.readouterr().err
        assert "The source gives 2 events and the record counts 3. The record was written" in said

    def test_goes_ahead_where_every_time_is_clear(self, tmp_path):
        source = written(tmp_path / "lineage", UNCLEAR[:2])
        assert approve(tmp_path, source, between=from_an_earlier_qedro)[1] == 0

    def test_blames_no_unclear_time_where_there_is_none(self, tmp_path, capsys):
        source = written(tmp_path / "lineage", UNCLEAR[:2])

        def lose_one_job(record):
            from_an_earlier_qedro(record)
            written(tmp_path / "lineage", [raw(INSIDE, "r1", purpose="fraud-detection")])

        assert approve(tmp_path, source, between=lose_one_job)[1] == 2
        said = capsys.readouterr().err
        assert "unclear time" not in said
        assert "may hold other events" in said


class TestFreezingARecordFromBefore026WithAnUnclearTime:
    """Such a record says nothing of its read, so nothing in it tells the freeze that nobody
    asked for the window it states, and an API or a topic asked for that window holds back
    the event the record counts."""

    NUMBERS = "Over the window the record states, the source gives {} and the record counts {}."

    def refusal(self, kind, raws, tmp_path, monkeypatch, capsys, *window, left=None):
        """What the freeze says from a source of *kind* that held *raws* when the record was
        built, and holds *left* now."""

        def then(record):
            from_an_earlier_qedro(record)
            before_0_26(record)
            put(raws if left is None else left)

        with source_of(kind, raws, tmp_path, monkeypatch) as (address, put):
            record, status = approve(tmp_path, address, *window, between=then)
        assert status == 2
        assert not snapshot.home(record).exists()
        return capsys.readouterr().err

    @pytest.mark.parametrize("kind", ["directory", "bucket", "api", "kafka"])
    def test_says_to_build_it_again_where_the_source_holds_them_all(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        said = self.refusal(kind, UNCLEAR[:3], tmp_path, monkeypatch, capsys)
        assert self.NUMBERS.format("2 events", 3) in said
        assert "written by a qedro that did not count events with an unclear time" in said
        assert "build it again with `qedro ropa` and have it approved again" in said
        assert "The source may also hold other events than when the record was built" in said
        assert "It may have lost events" not in said
        assert "still holds them" not in said

    @pytest.mark.parametrize("window", [[], ["--since", "2026-03-08"]], ids=["all", "since"])
    @pytest.mark.parametrize("kind", ["api", "kafka"])
    def test_gives_both_numbers_where_the_source_lost_an_event_too(
        self, kind, window, tmp_path, monkeypatch, capsys
    ):
        # With --since the unclear event is no event of the record, and does not stand in for
        # the one that is gone.
        said = self.refusal(
            kind, UNCLEAR[:3], tmp_path, monkeypatch, capsys, *window, left=UNCLEAR[1:3]
        )
        assert self.NUMBERS.format("1 event", 2 if window else 3) in said
        assert "build it again with `qedro ropa` and have it approved again" in said
        assert "The source may also hold other events than when the record was built" in said

    @pytest.mark.parametrize("kind", ["api", "kafka"])
    def test_says_the_source_may_have_lost_events_where_no_time_is_unclear(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        runs = TestAFreezeHoldsAsManyEventsAsTheRecordCounts.RUNS
        said = self.refusal(kind, runs, tmp_path, monkeypatch, capsys, left=runs[1:])
        assert "The source gives 2 events and the record counts 3." in said
        # The topic also says that its retention cut the window, which another cause explains.
        assert ("It may have lost events" if kind == "api" else "may hold other events") in said
        assert "unclear time" not in said

    @pytest.mark.parametrize("kind", ["directory", "bucket"])
    def test_reads_a_source_that_gave_every_event_only_once(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        """qedro applies the window to a directory and a bucket itself, so the read over the
        stated window has seen every event, and another one could find nothing new."""
        reads = []

        def spy(address, **kwargs):
            reads.append(kwargs)
            return read(address, **kwargs)

        monkeypatch.setattr(snapshot, "read", spy)
        runs = TestAFreezeHoldsAsManyEventsAsTheRecordCounts.RUNS
        said = self.refusal(kind, runs, tmp_path, monkeypatch, capsys, left=runs[1:])
        assert len(reads) == 1
        assert "The source gives 2 events and the record counts 3. It may have lost events" in said
        assert "unclear time" not in said

    @pytest.mark.parametrize("kind", ["directory", "bucket", "api", "kafka"])
    def test_names_no_window_where_the_record_states_none(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        """No event of the record has a time, so it has no first or last one to state."""
        raws = [raw("yesterday", "r1"), raw("yesterday", "r2")]
        said = self.refusal(kind, raws, tmp_path, monkeypatch, capsys, left=raws[1:])
        assert "The source gives 1 event and the record counts 2. The record was written" in said
        assert "Over the window" not in said
        assert "build it again with `qedro ropa` and have it approved again" in said

    @pytest.mark.parametrize("kind", ["api", "kafka"])
    def test_blames_no_unclear_time_where_the_number_is_right(
        self, kind, tmp_path, monkeypatch, capsys
    ):
        # With --since the unclear event is no event of the record, and a run changed since.
        last = raw("2026-03-08T12:00:00Z", "r2", purpose="fraud-detection")
        changed = [UNCLEAR[0], last, UNCLEAR[2]]
        said = self.refusal(
            kind, UNCLEAR[:3], tmp_path, monkeypatch, capsys, "--since", "2026-03-08", left=changed
        )
        assert "unclear time" not in said
        assert "may hold other events" in said

    def test_freezes_nothing_from_the_read_that_explains_the_refusal(
        self, tmp_path, monkeypatch, capsys
    ):
        """The broker stamped the first event a day early, so the topic gives it only to a
        read that asks for no window, and that read gives the record as it stands."""
        runs = TestAFreezeHoldsAsManyEventsAsTheRecordCounts.RUNS
        early, *others = (
            (int(datetime(2026, 3, day, 11, tzinfo=UTC).timestamp() * 1000), json.dumps(r).encode())
            for day, r in zip((7, 8, 8), runs, strict=True)
        )
        reader, starts = sources.read_kafka, []

        def topic(address, *, since, **kwargs):
            starts.append(since)
            broker = Broker({0: [early, *others]})
            return reader(address, since=since, consumer=broker, **kwargs)

        monkeypatch.setattr(sources, "read_kafka", topic)
        record, status = approve(tmp_path, ADDRESS, between=before_0_26)
        assert status == 2
        assert starts[-1] is None
        assert not snapshot.home(record).exists()
        assert "The source gives 2 events and the record counts 3." in capsys.readouterr().err

    def test_reads_a_newer_record_no_more_often_than_its_bounds_allow(self, tmp_path, monkeypatch):
        runs = TestAFreezeHoldsAsManyEventsAsTheRecordCounts.RUNS
        with windowing("kafka", runs, monkeypatch) as (address, held, asked):
            _, status = approve(
                tmp_path, address, "--since", "2026-03-08", between=lambda _: held.pop(0)
            )
        assert status == 2
        # The record's own read, then the two that take its last event time as asked for or not.
        assert asked() == [{"after"}] * 3


def without_counts(record):
    """The snapshot of *record* as an earlier qedro froze it: the same record without the
    reasons, and the same manifest without the counts. The approval names the new hash."""
    payload = json.loads(record.read_text(encoding="utf-8"))
    drop_the_reasons(payload)
    path = manifest_path(record)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    del manifest["read"]["times_unreadable_left_out"]
    del manifest["read"]["times_without_zone_left_out"]
    manifest["record"]["record_sha256"] = signoff.digest(payload)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    entries = signoff.sidecar(record)
    text = entries.read_text(encoding="utf-8")
    assert before in text
    entries.write_text(text.replace(before, after), encoding="utf-8")
    return path


class TestAManifestFromBefore:
    """Written before the two counts existed, so nobody counted, and the record approved
    then said nothing about it."""

    def test_says_that_nobody_counted_rather_than_that_there_were_none(self):
        old = {"skipped_records": 0, "unreadable": [], "truncated": False, "retained_from": None}
        carried = snapshot.Read.from_json(old)
        assert carried.times_unreadable_left_out is None
        assert carried.times_without_zone_left_out is None
        report = sources.ReadReport()
        carried.onto(report)
        assert counts(report) == (None, None)
        assert report.reasons() == []

    @pytest.mark.parametrize(
        ("raws", "window"),
        [
            (UNCLEAR, ["--since", "2026-03-08T00:00:00Z"]),
            (UNCLEAR[2:3], []),
            (UNCLEAR[:2], []),
        ],
        ids=["left out", "kept", "every time clear"],
    )
    def test_reproduces_the_record_as_it_was_approved(self, raws, window, tmp_path):
        record, status = approved(tmp_path, raws, *window)
        assert status == 0
        rebuilt = snapshot.rebuild(without_counts(record))
        assert rebuilt.same
        said = rebuilt.payload["scope"]["read"]
        assert (said["times_unreadable"], said["times_without_zone_left_out"]) == (None, None)

    def test_reproduce_says_once_that_nobody_counted_and_only_there(self, tmp_path, capsys):
        note = "did not count events with an unclear time"
        record, _ = approved(tmp_path, UNCLEAR)
        reproduced(record, tmp_path)
        assert note not in capsys.readouterr().out
        without_counts(record)
        reproduced(record, tmp_path)
        assert capsys.readouterr().out.count(note) == 1


def test_an_approval_from_before_is_needed_again(tmp_path):
    source = written(tmp_path / "lineage", UNCLEAR[1:3])
    new = json.loads(render.json(build("ropa", source)))
    old = {**new, "complete": True, "reasons": []}
    assert signoff.digest(old) != signoff.digest(new)


@pytest.mark.parametrize("projection", PROJECTIONS)
def test_a_read_with_every_time_clear_gives_both_counts_as_zero(projection, tmp_path):
    clear = [raw(INSIDE, "r1"), raw("2026-03-01T00:00:00Z", "r2")]
    record = build(projection, written(tmp_path / "lineage", clear), since=SINCE)
    said = read_block(record)
    assert (said["times_unreadable"], said["times_without_zone_left_out"]) == (0, 0)
    assert not {"event times", "window edge"} & set(dict(record.scope.statement()))
    reasons = " ".join(record.completeness.reasons)
    assert "event time" not in reasons and "time zone" not in reasons
