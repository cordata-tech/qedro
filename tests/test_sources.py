"""Reading events, including the parts that go wrong.

Both sources are here rather than in two files, because the property worth
protecting is that they agree. A directory and a Marquez-compatible API have to
produce the same events and the same report shape, or every projection above
them has two behaviours.

The report matters as much as the events. A projection built from 900 of
1,000 events is not wrong, but it cannot claim to be complete, and that
distinction is the whole design of `qedro.mark`.
"""

import json
import socket
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from qedro.errors import ConfigError
from qedro.sources import (
    lineage_url,
    passed_over_text,
    read,
    read_api,
    read_bucket,
    read_dir,
)

from .lineage_api import Backend, event

FIXTURES = Path(__file__).parent / "fixtures" / "pipeline-runtime-0.2.4"


class TestRealLineage:
    """Against events actually emitted by cordata-tech/pipeline-runtime."""

    def test_reads_the_fixture(self):
        _, report = read_dir(FIXTURES)
        assert report.events == 6
        assert report.clean
        assert report.skipped_records == 0

    def test_the_custom_facets_survive_the_round_trip(self):
        events, _ = read_dir(FIXTURES)
        complete = [e for e in events if e.event_type == "COMPLETE"]
        processing = [e.job_facet("processing") for e in complete]
        assert {"purpose": "fraud-detection", "legal_basis": "legitimate-interest"} in processing

    def test_provenance_reaches_the_reader_intact(self):
        # The chain from a published number back to a signed commit is the
        # thing `qedro provenance` will be built on.
        events, _ = read_dir(FIXTURES)
        prov = next(p for e in events if (p := e.run_facet("cordata_provenance")))
        assert "descriptor_sha256" in prov
        assert "descriptor_git_commit_signed" in prov

    def test_schema_facets_give_column_names(self):
        events, _ = read_dir(FIXTURES)
        cols = {c for e in events for d in e.datasets for c in d.field_names()}
        assert "iban" in cols


class TestFileShapes:
    """Three shapes turn up in practice; none is worth a flag."""

    def _write(self, tmp_path, name, content):
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        return p

    def _one(self, job="j"):
        return {
            "eventType": "COMPLETE",
            "eventTime": "2026-08-21T10:00:00Z",
            "run": {"runId": "r"},
            "job": {"namespace": "ns", "name": job},
        }

    def test_newline_delimited(self, tmp_path):
        self._write(
            tmp_path, "a.ndjson", "\n".join(json.dumps(self._one(f"j{i}")) for i in range(3))
        )
        _, report = read_dir(tmp_path)
        assert report.events == 3 and report.clean

    def test_a_json_array(self, tmp_path):
        self._write(tmp_path, "a.json", json.dumps([self._one("j1"), self._one("j2")]))
        _, report = read_dir(tmp_path)
        assert report.events == 2 and report.clean

    def test_a_single_event_object(self, tmp_path):
        self._write(tmp_path, "a.json", json.dumps(self._one()))
        _, report = read_dir(tmp_path)
        assert report.events == 1 and report.clean

    def test_blank_lines_are_not_records(self, tmp_path):
        self._write(tmp_path, "a.ndjson", json.dumps(self._one()) + "\n\n\n")
        _, report = read_dir(tmp_path)
        assert report.events == 1 and report.skipped_records == 0

    def test_an_empty_file_is_not_an_error(self, tmp_path):
        self._write(tmp_path, "a.ndjson", "")
        _, report = read_dir(tmp_path)
        assert report.events == 0 and report.clean

    def test_unrelated_suffixes_are_ignored(self, tmp_path):
        self._write(tmp_path, "notes.txt", "not lineage")
        self._write(tmp_path, "a.jsonl", json.dumps(self._one()))
        _, report = read_dir(tmp_path)
        assert report.files == 1 and report.events == 1

    def test_nested_directories_are_walked(self, tmp_path):
        (tmp_path / "2026" / "08").mkdir(parents=True)
        (tmp_path / "2026" / "08" / "a.ndjson").write_text(json.dumps(self._one()))
        _, report = read_dir(tmp_path)
        assert report.events == 1


class TestWhatTheReportIsFor:
    def test_a_bad_line_is_counted_not_fatal(self, tmp_path):
        good = json.dumps(
            {"eventType": "COMPLETE", "run": {}, "job": {"namespace": "n", "name": "j"}}
        )
        (tmp_path / "a.ndjson").write_text(f"{good}\n{{not json\n{good}\n")
        _, report = read_dir(tmp_path)
        assert report.events == 2
        assert report.skipped_records == 1
        assert not report.clean

    def test_a_record_that_is_not_an_event_is_counted(self, tmp_path):
        (tmp_path / "a.ndjson").write_text(json.dumps({"hello": "world"}))
        _, report = read_dir(tmp_path)
        assert report.events == 0 and report.skipped_records == 1

    def test_an_unreadable_file_does_not_stop_the_others(self, tmp_path):
        (tmp_path / "bad.json").write_text("{ definitely not json")
        (tmp_path / "good.ndjson").write_text(
            json.dumps({"eventType": "COMPLETE", "run": {}, "job": {"namespace": "n", "name": "j"}})
        )
        _, report = read_dir(tmp_path)
        assert report.events == 1
        assert len(report.unreadable) == 1
        assert not report.clean

    def test_a_missing_directory_reports_rather_than_raises(self, tmp_path):
        events, report = read_dir(tmp_path / "nope")
        assert events == []
        assert not report.clean
        assert "does not exist" in report.unreadable[0]

    def test_reasons_are_phrased_for_a_summary_line(self, tmp_path):
        (tmp_path / "a.ndjson").write_text('{"nope": 1}\n{"also": 2}\n')
        _, report = read_dir(tmp_path)
        assert report.reasons() == ["2 records were not usable OpenLineage events"]

    def test_a_clean_read_has_nothing_to_report(self):
        _, report = read_dir(FIXTURES)
        assert report.reasons() == []


class TestFilesTheReaderPassesOver:
    """cordata-tech/qedro#28: a file the reader does not read is counted.

    It used to be passed over without trace, so a directory read as smaller
    than it was printed a summary describing the files it did read as if they
    were all there were. The case that occurs is an appending OpenLineage file
    transport, which writes to exactly the path configured with no extension.
    """

    @staticmethod
    def _event(job="j"):
        return {
            "eventType": "COMPLETE",
            "eventTime": "2026-08-21T10:00:00Z",
            "run": {"runId": "r"},
            "job": {"namespace": "ns", "name": job},
        }

    def test_an_appended_event_log_with_no_extension_is_read(self, tmp_path):
        # The Python client's `file` transport with `append: true`, one event
        # per line with sorted keys, at `log_file_path: …/events`.
        lines = [json.dumps(self._event(f"j{i}"), sort_keys=True) for i in range(3)]
        (tmp_path / "events").write_text("\n".join(lines) + "\n", encoding="utf-8")
        events, report = read_dir(tmp_path)
        assert len(events) == 3
        assert report.files == 1 and report.passed_over == () and report.clean

    def test_one_event_with_no_extension_is_read(self, tmp_path):
        (tmp_path / "events").write_text(json.dumps(self._event()), encoding="utf-8")
        _, report = read_dir(tmp_path)
        assert report.events == 1 and report.clean

    def test_pointing_at_an_extensionless_event_log_reads_it(self, tmp_path):
        log = tmp_path / "events"
        log.write_text(json.dumps(self._event()) + "\n", encoding="utf-8")
        events, report = read_dir(log)
        assert len(events) == 1 and report.clean

    def test_other_files_are_counted_and_named_without_withholding(self, tmp_path):
        (tmp_path / "a.ndjson").write_text(json.dumps(self._event()), encoding="utf-8")
        (tmp_path / "README.md").write_text("# exported lineage", encoding="utf-8")
        (tmp_path / "2026").mkdir()
        (tmp_path / "2026" / "archive.gz").write_bytes(b"\x1f\x8b\x08\x00")
        _, report = read_dir(tmp_path)
        assert report.files == 1 and report.events == 1
        assert report.passed_over == ("2026/archive.gz", "README.md")
        # A README beside the events is what a directory looks like.
        assert report.clean and report.reasons() == []

    def test_a_readme_opening_with_a_bracket_is_not_sniffed_as_json(self, tmp_path):
        # Only a file with no extension is sniffed. A badge line opens with
        # `[`, and reading it as a broken array would withhold the mark over a
        # file nobody meant as events.
        (tmp_path / "README.md").write_text("[![CI](badge.svg)](ci)\n", encoding="utf-8")
        _, report = read_dir(tmp_path)
        assert report.passed_over == ("README.md",) and report.clean

    def test_an_extensionless_file_that_is_not_json_is_passed_over(self, tmp_path):
        (tmp_path / "LICENSE").write_text("Apache License\n", encoding="utf-8")
        _, report = read_dir(tmp_path)
        assert report.files == 0 and report.passed_over == ("LICENSE",)

    def test_hidden_files_and_directories_are_not_counted(self, tmp_path):
        (tmp_path / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        (tmp_path / ".git" / "objects").mkdir(parents=True)
        (tmp_path / ".git" / "objects" / "ab12").write_bytes(b"x\x01")
        (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        _, report = read_dir(tmp_path)
        assert report.passed_over == ()

    def test_a_recognised_suffix_in_a_hidden_directory_is_still_read(self, tmp_path):
        # As it always was: only the count and the sniffing skip hidden paths.
        (tmp_path / ".archive").mkdir()
        (tmp_path / ".archive" / "a.json").write_text(json.dumps(self._event()), encoding="utf-8")
        _, report = read_dir(tmp_path)
        assert report.events == 1

    def test_the_phrase_names_the_first_three(self):
        assert passed_over_text(()) == ""
        assert passed_over_text(("README.md",)) == (
            "1 file not read, because neither its name nor its start says it holds "
            "events: `README.md`"
        )
        many = passed_over_text(("a.md", "b.md", "c.md", "d.md", "e.md"))
        assert many.startswith("5 files not read, because neither their names")
        assert many.endswith("`a.md`, `b.md`, `c.md` and 2 more")


# --------------------------------------------------------------------------
# A Marquez-compatible API
# --------------------------------------------------------------------------


class TestTheAddress:
    """People paste whatever their browser had. All of it has to work."""

    @pytest.mark.parametrize(
        "base",
        [
            "https://marquez.internal",
            "https://marquez.internal/",
            "https://marquez.internal/api/v1",
            "https://marquez.internal/api/v1/events/lineage",
        ],
    )
    def test_every_spelling_of_the_same_host_resolves_alike(self, base):
        url = urlsplit(lineage_url(base, limit=10, offset=0))
        assert url.path == "/api/v1/events/lineage"
        assert url.netloc == "marquez.internal"

    def test_a_host_on_a_path_prefix_is_kept(self):
        # Marquez behind a reverse proxy at /lineage is common enough.
        url = urlsplit(lineage_url("https://internal/lineage", limit=10, offset=0))
        assert url.path == "/lineage/api/v1/events/lineage"

    def test_the_window_is_passed_as_marquez_spells_it(self):
        url = lineage_url(
            "https://m",
            limit=5,
            offset=10,
            since=datetime(2026, 1, 1, tzinfo=UTC),
            until=datetime(2026, 2, 1, tzinfo=UTC),
        )
        query = parse_qs(urlsplit(url).query)
        assert query["after"] == ["2026-01-01T00:00:00+00:00"]
        assert query["before"] == ["2026-02-01T00:00:00+00:00"]
        assert query["limit"] == ["5"] and query["offset"] == ["10"]

    def test_a_naive_bound_is_sent_as_utc(self):
        # Naive on purpose: `--since 2026-01-01` is what people type, and the
        # client has to decide what it means rather than refuse to compare.
        url = lineage_url(
            "https://m", limit=1, offset=0, since=datetime.fromisoformat("2026-01-01")
        )
        assert parse_qs(urlsplit(url).query)["after"] == ["2026-01-01T00:00:00+00:00"]

    def test_only_http_addresses_are_read(self):
        # `file://` through urlopen would read local paths.
        with pytest.raises(ConfigError, match="only http"):
            lineage_url("file:///etc/passwd", limit=1, offset=0)

    def test_an_address_with_no_host_is_refused(self):
        with pytest.raises(ConfigError, match="no host"):
            lineage_url("https://", limit=1, offset=0)


class TestReadingTheApi:
    def test_reads_a_page(self, serve):
        base = serve(Backend(events=[event(f"j{i}") for i in range(3)]))
        events, report = read_api(base)
        assert report.events == 3 and report.pages == 1
        assert report.clean
        assert {e.job.name for e in events} == {"j0", "j1", "j2"}

    def test_pages_until_the_backend_runs_out(self, serve):
        backend = Backend(events=[event(f"j{i}") for i in range(5)])
        base = serve(backend)
        _, report = read_api(base, page_size=2)
        assert report.events == 5
        assert report.pages == 3  # 2, 2, then a short page that ends it
        assert [q["offset"] for _, _, q in backend.requests] == [["0"], ["2"], ["4"]]

    def test_a_bare_array_is_accepted_as_well_as_an_envelope(self, serve):
        base = serve(Backend(events=[event()], envelope=False))
        _, report = read_api(base)
        assert report.events == 1 and report.clean

    def test_the_client_never_issues_anything_but_get(self, serve):
        backend = Backend(events=[event()])
        read_api(serve(backend))
        assert backend.methods == {"GET"}

    def test_the_origin_is_recorded_for_the_summary_line(self, serve):
        base = serve(Backend(events=[event()]))
        _, report = read_api(base)
        assert report.origin == base


class TestTheWindowSurvivesABackendThatIgnoresIt:
    """The stand-in ignores `after` and `before`, exactly as a backend may."""

    def test_events_outside_the_window_are_dropped_client_side(self, serve):
        base = serve(
            Backend(
                events=[
                    event("old", "2025-01-01T00:00:00Z"),
                    event("new", "2026-08-21T10:00:00Z"),
                ]
            )
        )
        events, report = read_api(base, since=datetime(2026, 1, 1, tzinfo=UTC))
        assert [e.job.name for e in events] == ["new"]
        assert report.events == 1

    def test_an_event_with_no_usable_timestamp_is_not_placed_in_a_window(self, serve):
        base = serve(Backend(events=[event("undated", "not a timestamp")]))
        events, _ = read_api(base, since=datetime(2026, 1, 1, tzinfo=UTC))
        assert events == []

    def test_and_is_kept_when_no_window_was_asked_for(self, serve):
        base = serve(Backend(events=[event("undated", "not a timestamp")]))
        events, _ = read_api(base)
        assert len(events) == 1


class TestWhatTheApiReportIsFor:
    def test_a_bad_record_in_a_page_is_counted_not_fatal(self, serve):
        base = serve(Backend(events=[event(), {"hello": "world"}, event("j2")]))
        _, report = read_api(base)
        assert report.events == 2 and report.skipped_records == 1
        assert not report.clean

    def test_an_http_error_is_reported_rather_than_raised(self, serve):
        base = serve(Backend(status=503))
        events, report = read_api(base)
        assert events == []
        assert "HTTP 503" in report.unreadable[0]
        assert not report.clean

    def test_a_body_that_is_not_json_is_reported(self, serve):
        base = serve(Backend(body="<html>proxy error</html>"))
        _, report = read_api(base)
        assert "not JSON" in report.unreadable[0]

    def test_a_json_body_with_no_events_is_reported(self, serve):
        base = serve(Backend(body=json.dumps({"totalCount": 0})))
        _, report = read_api(base)
        assert "no events" in report.unreadable[0]

    def test_an_unreachable_host_is_reported(self):
        # Bound until the read has failed, so that no server in another test process gets
        # the port. Nothing listens on it: Linux refuses the connection, and macOS lets it
        # time out, which is why the timeout is short.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            events, report = read_api(f"http://127.0.0.1:{port}", timeout=0.2)
        assert events == []
        assert report.unreadable and not report.clean


class TestTruncation:
    """A prefix of the history is worth projecting from. Claiming it is the
    whole history is not, so the budget has to be visible in the report."""

    def test_stopping_early_is_reported(self, serve):
        base = serve(Backend(events=[event(f"j{i}") for i in range(5)]))
        _, report = read_api(base, page_size=2, max_events=4)
        assert report.events == 4
        assert report.truncated and not report.clean

    def test_a_budget_that_happens_to_match_the_history_is_not_truncation(self, serve):
        # Withholding the mark here would be a false negative, and a mark that
        # is wrong in either direction stops meaning anything.
        base = serve(Backend(events=[event(f"j{i}") for i in range(4)]))
        _, report = read_api(base, page_size=2, max_events=4)
        assert report.events == 4
        assert not report.truncated and report.clean

    def test_truncation_stands_when_it_cannot_be_disproved(self, serve):
        # The probe that would settle it failed. Not being able to show the
        # history ended is not the same as showing that it did.
        backend = Backend(events=[event(f"j{i}") for i in range(4)])
        base = serve(backend)

        original = backend.events

        class Failing(list):
            def __getitem__(self, item):
                if isinstance(item, slice) and item.start >= 4:
                    raise RuntimeError("backend fell over")
                return original[item]

        backend.events = Failing(original)
        _, report = read_api(base, page_size=2, max_events=4)
        assert report.truncated

    def test_the_reason_reaches_the_summary_line(self, serve):
        base = serve(Backend(events=[event(f"j{i}") for i in range(5)]))
        _, report = read_api(base, page_size=2, max_events=4)
        assert any("not fully covered" in r for r in report.reasons())


class TestOneEntryPoint:
    """`read` is what every projection above this line calls."""

    def test_a_url_goes_to_the_api(self, serve):
        base = serve(Backend(events=[event()]))
        _, report = read(base)
        assert report.pages == 1 and report.files == 0

    def test_a_path_goes_to_the_directory_reader(self):
        _, report = read(str(FIXTURES))
        assert report.files == 1 and report.pages == 0

    def test_a_window_applies_to_a_directory_too(self, tmp_path):
        (tmp_path / "a.ndjson").write_text(
            "\n".join(
                json.dumps(e)
                for e in (
                    event("old", "2025-01-01T00:00:00Z"),
                    event("new", "2026-08-21T10:00:00Z"),
                )
            )
        )
        events, report = read(str(tmp_path), since=datetime(2026, 1, 1, tzinfo=UTC))
        assert [e.job.name for e in events] == ["new"]
        assert report.events == 1

    def test_a_path_that_looks_like_a_scheme_is_still_a_path(self, tmp_path):
        # Only http:// and https:// dispatch to the API. A directory called
        # `s3:` is a directory.
        odd = tmp_path / "s3:"
        odd.mkdir()
        (odd / "a.ndjson").write_text(json.dumps(event()))
        _, report = read(str(odd))
        assert report.files == 1


class TestReadingABucket:
    """cordata-tech/qedro#30: an `s3://`, `gs://` or `az://` prefix.

    Against fsspec's in-memory filesystem rather than a cloud — the reader is
    the same code whichever backend fsspec hands it, and what differs between
    s3fs, gcsfs and adlfs is theirs to test. A real bucket was read once and the
    result recorded on #30.
    """

    @pytest.fixture
    def bucket(self, tmp_path):
        import fsspec

        memory = fsspec.filesystem("memory")
        root = f"/{tmp_path.name}/lineage"

        def put(name, body):
            memory.pipe(f"{root}/{name}", body if isinstance(body, bytes) else body.encode())

        yield memory, root, put
        if memory.exists(f"/{tmp_path.name}"):
            memory.rm(f"/{tmp_path.name}", recursive=True)

    @staticmethod
    def _event(job="j", run="r", state="COMPLETE"):
        return {
            "eventType": state,
            "eventTime": "2026-08-21T10:00:00Z",
            "run": {"runId": run},
            "job": {"namespace": "ns", "name": job},
        }

    def read(self, memory, root):
        return read_bucket(f"memory://{root}/", filesystem=memory)

    def test_one_object_per_event_as_the_java_transports_write(self, bucket):
        # `{fileNamePrefix}{epochMillis}.json`, one event in each.
        memory, root, put = bucket
        for i, millis in enumerate((1792836000000, 1792836000417, 1792836001020)):
            put(f"ol/{millis}.json", json.dumps(self._event(f"j{i}")))
        events, report = self.read(memory, root)
        assert [e.job.name for e in events] == ["j0", "j1", "j2"]
        assert report.files == 3 and report.clean
        assert report.origin == f"memory://{root}/"

    def test_an_appended_object_with_no_extension_is_read(self, bucket):
        memory, root, put = bucket
        lines = [json.dumps(self._event(f"j{i}"), sort_keys=True) for i in range(2)]
        put("events", "\n".join(lines) + "\n")
        events, report = self.read(memory, root)
        assert len(events) == 2 and report.clean

    def test_the_same_files_read_from_disk_and_from_a_bucket_agree(self, bucket, tmp_path):
        # The rule that makes this one reader rather than two: a prefix copied
        # down with `aws s3 sync` and the same prefix read in place give the
        # same events and the same report.
        memory, root, put = bucket
        disk = tmp_path / "copy"
        files = {
            "2026/10/a.ndjson": "\n".join(json.dumps(self._event(f"a{i}")) for i in range(3)),
            "2026/10/b.json": json.dumps([self._event("b1"), {"not": "an event"}]),
            "events": json.dumps(self._event("appended")) + "\n",
            "broken.json": "{ not json",
            "README.md": "[![badge](x)](y)\n",
            ".hidden/notes.txt": "nobody's events",
        }
        for name, body in files.items():
            put(name, body)
            (disk / name).parent.mkdir(parents=True, exist_ok=True)
            (disk / name).write_text(body, encoding="utf-8")

        from_bucket, bucket_report = self.read(memory, root)
        from_disk, disk_report = read_dir(disk)

        assert [e.job.name for e in from_bucket] == [e.job.name for e in from_disk]
        for field in ("files", "events", "skipped_records", "unreadable", "passed_over"):
            assert getattr(bucket_report, field) == getattr(disk_report, field), field
        assert bucket_report.passed_over == ("README.md",)

    def test_it_can_only_list_and_read(self, bucket):
        # The bucket reader's equivalent of the HTTP source issuing only GET:
        # handed a filesystem that fails on any call but these, it still reads.
        memory, root, put = bucket
        put("a.json", json.dumps(self._event()))
        put("events", json.dumps(self._event("b")))
        allowed = {"find", "cat_file", "cat"}
        called = []

        class Guarded:
            def __getattr__(self, name):
                called.append(name)
                assert name in allowed, f"the bucket reader reached for {name!r}"
                return getattr(memory, name)

        events, report = read_bucket(f"memory://{root}/", filesystem=Guarded())
        assert len(events) == 2 and report.clean
        assert set(called) <= allowed

    def test_a_listing_that_fails_is_reported_rather_than_raised(self, bucket):
        _, root, _ = bucket

        class Denied:
            def find(self, prefix):
                raise PermissionError("AccessDenied")

        events, report = read_bucket(f"s3://{root}/", filesystem=Denied())
        assert events == []
        assert not report.clean
        # Measured against real S3 on #30: with no region set, a role that may
        # list and read is still refused, because s3fs asks for the bucket's
        # location first. The reason says which permission that is.
        [reason] = report.unreadable
        assert reason.startswith(f"s3://{root}/ (PermissionError — ")
        assert "s3:GetBucketLocation unless AWS_REGION is set" in reason

    def test_other_failures_are_named_by_their_type(self, bucket):
        _, root, _ = bucket

        class Missing:
            def find(self, prefix):
                raise FileNotFoundError(prefix)

        _, report = read_bucket(f"gs://{root}/", filesystem=Missing())
        assert report.unreadable == (f"gs://{root}/ (FileNotFoundError)",)

    def test_an_empty_prefix_is_a_reason_not_a_clean_zero(self, bucket):
        # An empty prefix does not exist in an object store, so it is nearly
        # always a typo, and a clean read of nothing would blame the lineage.
        memory, root, _ = bucket
        _, report = self.read(memory, root + "-typo")
        assert "no objects under this prefix" in report.unreadable[0]

    def test_one_object_that_fails_does_not_stop_the_others(self, bucket):
        memory, root, put = bucket
        put("a.json", json.dumps(self._event("a")))
        put("b.json", json.dumps(self._event("b")))

        class Flaky:
            def find(self, prefix):
                return memory.find(prefix)

            def cat(self, keys, on_error):
                out = memory.cat(keys, on_error=on_error)
                out[f"{root}/b.json"] = TimeoutError("read timed out")
                return out

        events, report = read_bucket(f"memory://{root}/", filesystem=Flaky())
        assert [e.job.name for e in events] == ["a"]
        assert report.unreadable == ("b.json (TimeoutError)",)

    def test_a_single_object_addressed_directly_is_read(self, bucket):
        memory, root, put = bucket
        put("events.ndjson", json.dumps(self._event()))
        events, report = read_bucket(f"memory://{root}/events.ndjson", filesystem=memory)
        assert len(events) == 1 and report.files == 1 and report.clean

    def test_read_sends_a_bucket_address_to_the_bucket_reader_and_applies_the_window(
        self, bucket, monkeypatch
    ):
        from qedro import sources

        memory, root, put = bucket
        early, late = self._event("early"), self._event("late")
        late["eventTime"] = "2026-09-01T10:00:00Z"
        put("a.ndjson", json.dumps(early) + "\n" + json.dumps(late))
        seen = []
        original = sources.read_bucket

        def through_memory(address):
            seen.append(address)
            return original(address, filesystem=memory)

        monkeypatch.setattr(sources, "read_bucket", through_memory)
        events, report = read(f"gs://{root.lstrip('/')}/", since=datetime(2026, 8, 25, tzinfo=UTC))
        assert seen == [f"gs://{root.lstrip('/')}/"]
        assert [e.job.name for e in events] == ["late"] and report.events == 1


class TestPointingAtAFile:
    """Found against a real dbt export, which is one `.jsonl` file.

    `rglob` on a file yields nothing, so this reported a clean zero and exited
    0 — with a reason that blamed the estate for having emitted nothing. A
    wrong reason is worse than no reason: it sends the reader to look in the
    wrong place, and it is the exact failure this tool exists to prevent,
    committed by the tool.
    """

    def test_a_single_file_is_read(self, tmp_path):
        events = tmp_path / "events.jsonl"
        events.write_text(
            json.dumps(
                {
                    "eventType": "COMPLETE",
                    "eventTime": "2026-03-01T10:00:00Z",
                    "run": {"runId": "r"},
                    "job": {"namespace": "n", "name": "j"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        found, report = read_dir(events)
        assert len(found) == 1
        assert report.files == 1
        assert report.clean

    def test_the_same_file_read_via_its_directory_agrees(self, tmp_path):
        events = tmp_path / "events.ndjson"
        events.write_text(
            json.dumps(
                {
                    "eventType": "COMPLETE",
                    "eventTime": "2026-03-01T10:00:00Z",
                    "run": {"runId": "r"},
                    "job": {"namespace": "n", "name": "j"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        direct, _ = read_dir(events)
        via_dir, _ = read_dir(tmp_path)
        assert [e.job.key for e in direct] == [e.job.key for e in via_dir]

    def test_a_file_it_cannot_read_says_so_rather_than_returning_nothing(self, tmp_path):
        other = tmp_path / "README.md"
        other.write_text("not lineage", encoding="utf-8")
        found, report = read_dir(other)
        assert found == []
        assert not report.clean
        assert any("not one of" in r for r in report.reasons())

    def test_the_reasons_read_as_sentences(self, tmp_path):
        # `reasons()` renders these as "could not read {entry}", so an entry
        # names a thing and parenthesises its reason. Both of these used to
        # produce "could not read /x does not exist".
        _, missing = read_dir(tmp_path / "nope")
        assert "could not read" in missing.reasons()[0]
        assert "(does not exist)" in missing.reasons()[0]
