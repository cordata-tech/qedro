"""An `eventTime` that names no time zone is read as UTC, and the record says so (#111).

OpenLineage defines `eventTime` as a `date-time`, which carries a time zone, and some
sources leave it out. Two promises rest on what qedro does then: bad lineage never
raises, and the same events give the same record on any computer. The time zone is
qedro's assumption, so a record built from such a time does not earn the mark.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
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
    signoff,
    snapshot,
    staleness,
    vocabulary,
)
from qedro.__main__ import main
from qedro.attribution import Attributor, Context
from qedro.events import parse_event
from qedro.sources import read

from .as_text import as_text
from .test_read_order import raw_events, records

CONFIG = config.parse("controller: ACME GmbH\n")
PROJECTIONS = ["ropa", "deployer", "quality", "provenance", "erasure"]

#: The two runs of the issue: 02:30 did not exist in New York that night, so a computer
#: there put it after 03:00.
EARLIER, LATER = "2026-03-08T02:30:00", "2026-03-08T03:00:00"
ALL_ZONED = (f"{EARLIER}Z", f"{LATER}Z")
MIXED = (EARLIER, f"{LATER}Z")
NO_ZONE = (EARLIER, LATER)


def raw(at, run, *, purpose="invoicing", job="load", erased=False, datasets=True):
    """A run that every projection has something to say about."""
    written = {"namespace": "wh", "name": "orders", "facets": {}}
    if erased:
        written = {
            "namespace": "wh",
            "name": "raw",
            "facets": {"lifecycleStateChange": {"lifecycleStateChange": "TRUNCATE"}},
        }
    out = {
        "eventType": "COMPLETE",
        "eventTime": at,
        "run": {
            "runId": run,
            "facets": {
                "tags": {"tags": [{"key": "model_version", "value": "v1", "source": "USER"}]}
            },
        },
        "job": {
            "namespace": "acme.crm",
            "name": job,
            "facets": {"processing": {"purpose": purpose, "legal_basis": "contract"}},
        },
    }
    if datasets:
        checked = {"assertions": [{"assertion": "not_null", "column": "id", "success": True}]}
        out["inputs"] = [
            {
                "namespace": "wh",
                "name": "raw",
                "inputFacets": {"dataQualityAssertions": checked},
            }
        ]
        out["outputs"] = [written]
    return out


def two_runs(times):
    first, second = times
    return [raw(first, "r1"), raw(second, "r2", purpose="fraud-detection")]


def written(directory, raws):
    directory.mkdir(exist_ok=True)
    lines = "".join(json.dumps(r) + "\n" for r in raws)
    (directory / "events.ndjson").write_text(lines, encoding="utf-8")
    return str(directory)


def build(projection, source, *, since=None, until=None):
    """*projection* of *source*, read as every command reads it."""
    events, report = read(source, since=since, until=until)
    if projection in ("ropa", "deployer"):
        record = ropa.build(events, config=CONFIG, vocabulary=vocabulary.load(), report=report)
        return record if projection == "ropa" else deployer.build(record, events, report=report)
    if projection == "quality":
        return quality.build(events, config=CONFIG, report=report)
    if projection == "provenance":
        return provenance.build(events, dataset="wh/orders", config=CONFIG, report=report)
    # Measured from a typed date, so that every descendant is compared with one.
    since = datetime(2026, 3, 8, tzinfo=UTC)
    return erasure.build(events, dataset="wh/raw", config=CONFIG, report=report, since=since)


def formats(record):
    return {
        fmt: write(record)
        for fmt, write in render.FORMATS.items()
        if render.supports(fmt, type(record))
    }


def read_block(record):
    return json.loads(render.json(record))["scope"]["read"]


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


@pytest.mark.parametrize("projection", PROJECTIONS)
def test_a_read_that_mixes_times_with_and_without_a_zone_builds_every_projection(
    projection, tmp_path
):
    record = build(projection, written(tmp_path / "lineage", two_runs(MIXED)))
    assert set(formats(record)) >= {"text", "markdown", "json", "xlsx"}
    assert read_block(record)["events"] == 2


@pytest.mark.parametrize("times", [MIXED, NO_ZONE], ids=["mixed", "none has a zone"])
@pytest.mark.parametrize("projection", PROJECTIONS)
def test_the_same_events_give_the_same_bytes_on_computers_in_two_time_zones(
    projection, times, tmp_path
):
    source = written(tmp_path / "lineage", two_runs(times))
    with computer_in("UTC"):
        assert datetime(2026, 7, 1).astimezone().utcoffset() == timedelta(0)
        one = formats(build(projection, source))
    with computer_in("America/New_York"):
        assert datetime(2026, 7, 1).astimezone().utcoffset() == timedelta(hours=-4)
        other = formats(build(projection, source))
    assert one == other


def test_the_purpose_is_the_later_run_s_wherever_the_record_is_built(tmp_path):
    source = written(tmp_path / "lineage", two_runs(NO_ZONE))
    for zone in ("UTC", "America/New_York", "Asia/Tokyo"):
        with computer_in(zone):
            [activity] = build("ropa", source).activities
        assert activity.purpose.value == "fraud-detection", zone


@settings(deadline=None, max_examples=50)
@given(st.lists(raw_events(), min_size=1, max_size=5))
def test_any_events_give_every_projection_the_same_in_two_time_zones(raws):
    made = []
    for zone in ("UTC", "America/New_York"):
        with computer_in(zone):
            built = records([parse_event(r) for r in raws])
            made.append({name: render.json(record) for name, record in built.items()})
    assert made[0] == made[1]


class TestTheCount:
    @pytest.mark.parametrize("projection", PROJECTIONS)
    @pytest.mark.parametrize(("times", "n"), [(ALL_ZONED, 0), (MIXED, 1), (NO_ZONE, 2)])
    def test_the_json_gives_it_zero_included(self, projection, times, n, tmp_path):
        record = build(projection, written(tmp_path / "lineage", two_runs(times)))
        assert read_block(record)["times_without_zone"] == n

    @pytest.mark.parametrize("projection", PROJECTIONS)
    def test_the_scope_statement_gives_it_in_every_format(self, projection, tmp_path):
        record = build(projection, written(tmp_path / "lineage", two_runs(NO_ZONE)))
        for fmt, out in formats(record).items():
            assert "2 event times had no time zone and were read as UTC" in as_text(out), fmt

    def test_the_scope_statement_has_no_such_row_when_every_time_had_a_zone(self, tmp_path):
        record = build("ropa", written(tmp_path / "lineage", two_runs(ALL_ZONED)))
        assert "time zone" not in dict(record.scope.statement())

    def test_it_covers_the_events_the_record_is_built_from(self, tmp_path):
        # A copy is set aside and an event outside the window dropped, so neither counts.
        before = raw("2026-01-01T00:00:00", "r0")
        source = written(tmp_path / "lineage", [before, *two_runs(NO_ZONE), raw(EARLIER, "r1")])
        _, report = read(source, since=datetime(2026, 3, 1))
        assert (report.events, report.duplicates, report.times_without_zone) == (2, 1, 2)

    def test_a_time_that_cannot_be_read_or_is_missing_is_not_one(self, tmp_path):
        missing = raw(None, "r2")
        del missing["eventTime"]
        _, report = read(written(tmp_path / "lineage", [raw("yesterday", "r1"), missing]))
        assert (report.events, report.times_without_zone) == (2, 0)

    def test_one_instant_with_and_without_its_zone_is_two_versions_of_one_event(self, tmp_path):
        source = written(tmp_path / "lineage", [raw(EARLIER, "r1"), raw(f"{EARLIER}Z", "r1")])
        _, report = read(source)
        assert (report.duplicates, report.conflicting) == (0, 1)


class TestTheMark:
    def reason(self, n, them):
        return f"the source gave no time zone for {n}, so qedro assumed UTC for {them}"

    @pytest.mark.parametrize("projection", PROJECTIONS)
    def test_one_such_time_withholds_it_for_that_reason_alone(self, projection, tmp_path):
        clean = build(projection, written(tmp_path / "lineage", two_runs(ALL_ZONED)))
        record = build(projection, written(tmp_path / "lineage", two_runs(MIXED)))
        assert not record.completeness.complete
        assert record.completeness.reasons == (
            self.reason("1 event time", "it"),
            *clean.completeness.reasons,
        )

    def test_the_same_events_with_their_zone_earn_it(self, tmp_path):
        assert build(
            "ropa", written(tmp_path / "lineage", two_runs(ALL_ZONED))
        ).completeness.complete

    def test_the_reason_gives_the_count_in_every_format(self, tmp_path):
        record = build("ropa", written(tmp_path / "lineage", two_runs(NO_ZONE)))
        for fmt, out in formats(record).items():
            assert self.reason("2 event times", "them") in as_text(out), fmt

    def test_the_reader_s_own_summary_withholds_it_too(self, tmp_path, capsys):
        assert main(["events", written(tmp_path / "lineage", two_runs(MIXED))]) == 0
        said = capsys.readouterr()
        assert "∎" not in said.out
        assert self.reason("1 event time", "it") in said.err

    @pytest.mark.parametrize("command", ["ropa", "quality"])
    def test_a_record_that_lists_nothing_is_still_written(self, command, tmp_path):
        # Nothing the source held is missing, so the read did not fail; it is withheld.
        source = written(tmp_path / "lineage", [raw(EARLIER, "r1", datasets=False)])
        out = tmp_path / "record.json"
        assert main([command, source, "--out", str(out)]) == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["complete"] is False
        assert self.reason("1 event time", "it") in payload["reasons"]


class TestWhatIsKept:
    def test_the_event_stays_as_the_source_emitted_it(self):
        event = parse_event(raw(EARLIER, "r1"))
        assert event is not None
        assert event.raw["eventTime"] == EARLIER
        assert event.event_time == datetime(2026, 3, 8, 2, 30, tzinfo=UTC)

    def test_a_snapshot_gives_the_record_again_with_its_count(self, tmp_path):
        source = written(tmp_path / "lineage", two_runs(MIXED))
        record, again = tmp_path / "ropa.json", tmp_path / "again.json"
        assert main(["ropa", source, "--out", str(record)]) == 0
        assert main(["sign", str(record), "--as", "Max", "--state", "for sign-off"]) == 0
        approve = ["sign", str(record), "--as", "Erika", "--state", "approved"]
        assert main([*approve, "--freeze", source]) == 0
        assert main(["reproduce", str(record), "--out", str(again)]) == 0
        payload = json.loads(again.read_text(encoding="utf-8"))
        assert payload["scope"]["read"]["times_without_zone"] == 1

    def test_the_manifest_of_a_snapshot_does_not_count_them(self):
        # The events carry the fact, so a manifest from before #111 lacks nothing. The two
        # counts at the end are of events the window left out, which no event kept shows.
        assert set(snapshot.Read().to_json()) == {
            "skipped_records",
            "unreadable",
            "truncated",
            "retained_from",
            "times_unreadable_left_out",
            "times_without_zone_left_out",
        }


class TestARecordFromBefore:
    """A record written before #111 can state its window without a zone, and so can one
    built with `--since 2026-03-01`."""

    def old(self, payload, since, until):
        old = json.loads(json.dumps(payload))
        old["scope"]["window"] = {"since": since, "until": until}
        return old

    def test_it_is_compared_with_a_new_one(self, tmp_path):
        source = written(tmp_path / "lineage", two_runs(MIXED))
        new = json.loads(render.json(build("ropa", source)))
        for old, overlap, same_length in (
            (self.old(new, *NO_ZONE), "identical", True),
            (self.old(new, "2026-03-08T02:00:00", EARLIER), "adjacent", True),
            (self.old(new, "2026-03-08T01:30:00", ALL_ZONED[1]), "overlapping", False),
            (self.old(new, "2026-03-07T00:00:00", "2026-03-07T12:00:00"), "disjoint", False),
        ):
            for one, other in ((old, new), (new, old)):
                result = compare.compare(
                    compare.side(one, origin="one"), compare.side(other, origin="other")
                )
                assert result.comparability.overlap == overlap
                assert result.comparability.same_length is same_length
                assert "2026-03-0" in render.text(result)

    def test_its_window_is_printed_as_it_states_it(self, tmp_path):
        source = written(tmp_path / "lineage", two_runs(MIXED))
        old = self.old(json.loads(render.json(build("ropa", source))), *NO_ZONE)
        assert compare.side(old, origin="old").window() == f"{EARLIER} to {LATER}"

    @pytest.mark.parametrize("times", [ALL_ZONED, MIXED, NO_ZONE])
    def test_a_fresh_run_is_split_where_its_window_ends(self, times):
        events = [parse_event(r) for r in two_runs(times)]
        context = Context(events, datetime.fromisoformat(EARLIER))
        assert [e.run.run_id for e in context.before(context.every)] == ["r1"]
        assert [e.run.run_id for e in context.after(context.every)] == ["r2"]

    def test_its_approval_needs_a_new_look_because_the_reasons_changed(self, tmp_path):
        source = written(tmp_path / "lineage", two_runs(NO_ZONE))
        new = json.loads(render.json(build("ropa", source)))
        old = {**new, "complete": True, "reasons": []}
        assert signoff.digest(old) != signoff.digest(new)


@pytest.mark.parametrize("zone", ["", "Z"], ids=["no zone", "zoned"])
class TestOneInstantSpelledTwoWays:
    """23:30 in UTC and 01:30+02:00 the next day are one instant with two dates, so
    whatever names one of them must not take the one that happened to be read first."""

    def raws(self, zone):
        return [
            {**raw(at, "r2", purpose="fraud-detection"), "eventType": "RUNNING"}
            for at in (f"2026-03-08T23:30:00{zone}", "2026-03-09T01:30:00+02:00")
        ]

    @pytest.mark.parametrize("form", ["listed", "load.ndjson", "load.xlsx"])
    def test_the_runs_behind_an_activity_do_not_depend_on_the_read_order(
        self, form, zone, tmp_path, capsys
    ):
        made = []
        for raws in (self.raws(zone), self.raws(zone)[::-1]):
            source, out = written(tmp_path / "lineage", raws), tmp_path / form
            to = [] if form == "listed" else ["--out", str(out)]
            assert main(["events", source, "--for", "acme.crm/load", *to]) == 0
            said = capsys.readouterr().out
            made.append((said, out.read_bytes() if to else b""))
        assert made[0] == made[1]

    def test_the_cause_of_a_change_does_not_depend_on_the_read_order(self, zone, tmp_path):
        before = raw("2026-03-01T00:00:00Z", "r1")
        signed = json.loads(render.json(build("ropa", written(tmp_path / "signed", [before]))))
        causes = []
        for raws in (self.raws(zone), self.raws(zone)[::-1]):
            events, report = read(written(tmp_path / "lineage", [before, *raws]))
            record = ropa.build(events, config=CONFIG, vocabulary=vocabulary.load(), report=report)
            checked = staleness.check(
                signed,
                json.loads(render.json(record)),
                origin="signed",
                attributor=Attributor(record, events),
            )
            causes.append(checked.activities)
        assert "first emitted as fraud-detection by run r2" in str(causes[0])
        assert causes[0] == causes[1]


@pytest.mark.parametrize("zone", ["", "Z"], ids=["no zone", "zoned"])
def test_a_schedule_is_checked_against_a_window_typed_without_a_zone(zone, tmp_path):
    # `--since 2026-03-01` is a date with no zone, and is read as UTC like the events.
    airflow = {"dag": {"dag_id": "load", "timetable_summary": "@daily"}}
    raws = [raw(f"2026-03-0{d}T06:00:00{zone}", f"r{d}") for d in range(1, 5)]
    for r in raws:
        r["run"]["facets"]["airflow"] = airflow
    since, until = datetime(2026, 3, 1), datetime(2026, 3, 9)
    events, report = read(written(tmp_path / "lineage", raws), since=since, until=until)
    record = ropa.build(
        events,
        config=CONFIG,
        vocabulary=vocabulary.load(),
        report=report,
        since=since,
        until=until,
    )
    [(_, results)] = checks.run(record, checks.load(None), events).activities
    [found] = [r for r in results if r.check.rule not in ("stated", "recognised")]
    assert found.outcome == checks.FAIL
    assert "2026-03-04T06:00:00+00:00 and 2026-03-09T00:00:00+00:00" in found.found
