"""A Snowflake table's retention, handed to qedro with `--table-history` (#88).

The rows here have the columns of `INFORMATION_SCHEMA.TABLES` and `ACCOUNT_USAGE.TABLES`
as a trial account returned them for #88, with `EXPORTED_AT` from `CURRENT_TIMESTAMP()`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from qedro import config, erasure, render, tablehistory, tableretention
from qedro.errors import ConfigError
from qedro.events import parse_event
from qedro.sources import read_dir
from qedro.tableretention import Table, TableRetention

NAMESPACE = "snowflake://ACMEORG-AC00000"
CONFIG = config.parse("controller: ACME GmbH\n")
#: The erasure was asked for, then the DELETE ran a minute later.
SINCE = datetime(2026, 12, 12, 16, 19, tzinfo=UTC)
DELETED = "2026-12-12T16:19:41Z"


def row(table: str, *, transient: bool, retention: int | None = 1, exported: str, **more) -> dict:
    schema, name = table.split(".")
    return {
        "EXPORTED_AT": exported, "TABLE_CATALOG": "ACME_PROBE", "TABLE_SCHEMA": schema,
        "TABLE_NAME": name, "TABLE_TYPE": "BASE TABLE",
        "IS_TRANSIENT": "YES" if transient else "NO", "RETENTION_TIME": retention,
        "STREAMS": 0, **more,
    }  # fmt: skip


def export(tmp_path, rows, name="acme_probe.tables.history.json") -> TableRetention:
    path = tmp_path / name
    path.write_text(json.dumps(rows))
    [found] = tablehistory.load([str(path)])
    assert isinstance(found, TableRetention)
    return found


def key(table: str) -> str:
    return f"{NAMESPACE}/ACME_PROBE.{table.upper()}"


class TestReadingTheExport:
    def test_an_export_of_the_tables_view_is_recognised_by_its_columns(self, tmp_path):
        found = export(tmp_path, [
            row("BI.REVENUE_BY_CUSTOMER", transient=False, exported="2026-12-12 16:36:09.049000+00:00"),
            row("ACME.CRM_CUSTOMERS", transient=True, exported="2026-12-12 16:36:09.049000+00:00"),
        ])  # fmt: skip
        assert found.exported_at == datetime(2026, 12, 12, 16, 36, 9, 49000, tzinfo=UTC)
        assert {(t.name, t.transient, t.retention_days) for t in found.tables} == {
            ("ACME_PROBE.BI.REVENUE_BY_CUSTOMER", False, 1),
            ("ACME_PROBE.ACME.CRM_CUSTOMERS", True, 1),
        }

    def test_an_export_without_exported_at_is_refused_with_the_query_to_run(self, tmp_path):
        bare = row("ACME.CRM_CUSTOMERS", transient=True, exported="")
        del bare["EXPORTED_AT"]
        with pytest.raises(ConfigError, match="CURRENT_TIMESTAMP"):
            export(tmp_path, [bare])

    def test_an_export_without_streams_is_refused(self, tmp_path):
        # A stream not yet read keeps a table's data past its retention, and no TABLES
        # view shows streams, so the query has to count them.
        bare = row("ACME.CRM_CUSTOMERS", transient=True, exported="2026-12-12 16:36:09")
        del bare["STREAMS"]
        with pytest.raises(ConfigError, match="`STREAMS`"):
            export(tmp_path, [bare])

    def test_a_view_with_no_retention_is_passed_over(self, tmp_path):
        # INFORMATION_SCHEMA.TABLES lists views with RETENTION_TIME null.
        found = export(tmp_path, [
            row("BI.TOP_CUSTOMERS", transient=False, retention=None, exported="2026-12-12 16:40:58",
                TABLE_TYPE="VIEW", IS_TRANSIENT=None),
            row("BI.REVENUE_BY_CUSTOMER", transient=False, exported="2026-12-12 16:40:58"),
        ])  # fmt: skip
        assert [t.name for t in found.tables] == ["ACME_PROBE.BI.REVENUE_BY_CUSTOMER"]

    def test_a_delta_history_is_still_read_as_one(self):
        histories = tablehistory.load(["tests/fixtures/databricks-delta-history/after-delete"])
        assert histories and all(not isinstance(h, TableRetention) for h in histories)


class TestFindingTheTable:
    EXPORT = TableRetention(
        file="t.history.json",
        exported_at=datetime(2026, 12, 12, 16, 36, tzinfo=UTC),
        tables=(
            Table("ACME_PROBE.ACME.CRM_CUSTOMERS", True, 1,
                  dropped=datetime(2026, 12, 12, 16, 16, 58, tzinfo=UTC)),
            Table("ACME_PROBE.ACME.CRM_CUSTOMERS", True, 1),
            Table("ACME_PROBE.BI.GONE", False, 3,
                  dropped=datetime(2026, 12, 12, 14, 49, tzinfo=UTC)),
        ),
    )  # fmt: skip

    def test_the_table_as_it_stands_is_chosen_over_the_versions_replaced(self):
        found = tableretention.located([self.EXPORT], key("acme.crm_customers"))
        assert found is not None and found[1].dropped is None

    def test_a_table_only_dropped_is_found_by_its_last_version(self):
        found = tableretention.located([self.EXPORT], key("bi.gone"))
        assert found is not None and found[1].retention_days == 3

    def test_a_table_the_export_does_not_list_is_not_found(self):
        assert tableretention.located([self.EXPORT], key("bi.other")) is None


class TestTheRule:
    OVERWRITTEN = datetime(2026, 12, 12, 16, 19, 41, tzinfo=UTC)

    def examine(
        self, *, transient, exported, retention=1, streams=0,
        overwritten: datetime | None = OVERWRITTEN,
    ):  # fmt: skip
        table = Table("ACME_PROBE.X.T", transient, retention, streams=streams)
        found = TableRetention("t.history.json", exported, (table,))
        return tableretention.examine(found, table, overwritten)

    def test_within_the_retention_period_time_travel_still_reads_it(self):
        examined = self.examine(transient=True, exported=self.OVERWRITTEN + timedelta(hours=1))
        assert "until 2026-12-13T16:19:41+00:00" in examined.held
        assert not examined.gone

    def test_a_transient_table_past_its_retention_keeps_nothing(self):
        examined = self.examine(transient=True, exported=self.OVERWRITTEN + timedelta(days=1))
        assert not examined.held
        assert "no Fail-safe" in examined.gone

    def test_a_stream_on_the_table_keeps_it_past_its_retention(self):
        examined = self.examine(
            transient=True, exported=self.OVERWRITTEN + timedelta(days=2), streams=1
        )
        assert "a stream not yet read keeps the table's data" in examined.held
        assert not examined.gone

    def test_a_stream_does_not_extend_a_retention_of_fourteen_days_or_more(self):
        examined = self.examine(
            transient=False, exported=self.OVERWRITTEN + timedelta(days=15), retention=14,
            streams=1,
        )  # fmt: skip
        assert "Fail-safe" in examined.held and "stream" not in examined.held

    def test_a_permanent_table_past_its_retention_is_still_in_fail_safe(self):
        # Decided on #88: Snowflake Support can still recover it, so it counts as kept.
        examined = self.examine(transient=False, exported=self.OVERWRITTEN + timedelta(days=2))
        assert "Fail-safe keeps a permanent table's data until 2026-12-20T16:19:41" in examined.held

    def test_a_permanent_table_keeps_nothing_once_fail_safe_has_passed(self):
        examined = self.examine(transient=False, exported=self.OVERWRITTEN + timedelta(days=8))
        assert not examined.held
        assert "Fail-safe's seven days ended at 2026-12-20T16:19:41" in examined.gone

    def test_a_retention_of_zero_days_ends_when_the_table_is_overwritten(self):
        examined = self.examine(transient=True, exported=self.OVERWRITTEN, retention=0)
        assert examined.gone

    def test_nothing_overwritten_since_keeps_it(self):
        examined = self.examine(transient=True, exported=self.OVERWRITTEN, overwritten=None)
        assert "no write since" in examined.held


def write(name: str, *, reads=(), run="r1", when=DELETED, job_type=None):
    def named(n):
        return {"namespace": NAMESPACE, "name": f"ACME_PROBE.{n}"}

    facets = {"jobType": {"jobType": job_type}} if job_type else {}
    event = parse_event({
        "eventType": "COMPLETE", "eventTime": when, "run": {"runId": run},
        "job": {"namespace": NAMESPACE, "name": f"job.{name}", "facets": facets},
        "inputs": [named(r) for r in reads], "outputs": [named(name)],
    })  # fmt: skip
    assert event is not None
    return event


class TestAnErasureRecord:
    """The erased table: dbt's load before the erasure, then the DELETE after it."""

    EVENTS = (
        write("ACME.CRM_CUSTOMERS", run="load", when="2026-12-12T16:16:58Z"),
        write("ACME.CRM_CUSTOMERS", run="delete", job_type="DELETE"),
    )

    def record(self, tmp_path, *, exported, transient=True):
        found = export(
            tmp_path, [row("ACME.CRM_CUSTOMERS", transient=transient, exported=exported)]
        )
        return erasure.build(
            self.EVENTS, dataset=key("acme.crm_customers"), config=CONFIG, since=SINCE,
            histories=[found],
        )  # fmt: skip

    def test_within_its_retention_the_record_says_until_when_and_withholds(self, tmp_path):
        record = self.record(tmp_path, exported="2026-12-12 16:36:09+00:00")
        [checked] = record.scope.retention_checked
        assert checked.held and "overwritten at 2026-12-12T16:19:41+00:00" in checked.held
        assert record.scope.history == ()
        assert any("may still be kept" in r for r in record.completeness.reasons)
        assert not record.complete

    def test_past_a_transient_tables_retention_it_no_longer_withholds_for_it(self, tmp_path):
        record = self.record(tmp_path, exported="2026-12-13 18:00:00+00:00")
        [checked] = record.scope.retention_checked
        assert checked.gone and not checked.held
        assert not any("ACME.CRM_CUSTOMERS" in r and "Time Travel" in r
                       for r in record.completeness.reasons)  # fmt: skip

    def test_an_export_that_lists_no_table_in_the_events_is_unmatched(self, tmp_path):
        other = export(tmp_path, [row("BI.OTHER", transient=False, exported="2026-12-13 18:00:00")])
        record = erasure.build(
            self.EVENTS, dataset=key("acme.crm_customers"), config=CONFIG, since=SINCE,
            histories=[other],
        )  # fmt: skip
        assert record.scope.history_unmatched == (other.file,)
        assert record.scope.retention_checked == ()

    def test_every_format_prints_the_check(self, tmp_path):
        record = self.record(tmp_path, exported="2026-12-12 16:36:09+00:00")
        document = json.loads(render.FORMATS["json"](record))
        [entry] = document["scope"]["table_history"]
        assert entry["dataset"] == key("acme.crm_customers") and entry["held"]
        # So a reader labels it a Snowflake check from the record, not as a Delta history.
        assert entry["format"] == "snowflake"
        for fmt in ("markdown", "text"):
            assert "may still be kept" in render.FORMATS[fmt](record)


#: The trial account's three erased tables, each with the moment its erasure was asked
#: for, just before its DELETE.
TRIAL_TABLES = {
    "BI.REVENUE_BY_CUSTOMER": datetime(2026, 12, 12, 16, 19, tzinfo=UTC),
    "ACME.CRM_CUSTOMERS": datetime(2026, 12, 12, 16, 19, tzinfo=UTC),
    "STREAM_CHECK.THROWAWAY": datetime(2026, 12, 12, 16, 46, tzinfo=UTC),
}


class TestTheTrialAccount:
    """The capture in tests/fixtures/snowflake-retention (#88): three tables a DELETE
    erased from on 2026-12-12, each table's export taken inside its one-day retention
    and after it, and what Snowflake itself showed at those moments. The record has to
    say, table by table, what Snowflake did."""

    FIXTURE = Path("tests/fixtures/snowflake-retention")

    def check(self, table: str, when: str):
        events, report = read_dir(self.FIXTURE / "events")
        assert report.clean, report.reasons()
        record = erasure.build(
            list(events), dataset=key(table.lower()), config=CONFIG, since=TRIAL_TABLES[table],
            histories=tablehistory.load([str(self.FIXTURE / when)]),
        )  # fmt: skip
        # The instant is the table's own DELETE, as warehouse-lineage reported it (#36).
        assert record.tombstone.state == "DELETE" and record.tombstone.evidenced
        [checked] = record.scope.retention_checked
        return checked

    def observed(self, name: str) -> dict:
        rows = json.loads((self.FIXTURE / "observed" / name).read_text())
        return {row.get("table", "").removeprefix("ACME_PROBE."): row for row in rows}

    def storage(self) -> dict:
        rows = json.loads((self.FIXTURE / "observed/table_storage_metrics.after.json").read_text())
        return {
            f"{r['TABLE_SCHEMA']}.{r['TABLE_NAME']}": r
            for r in rows
            if not r["DELETED"] and r["TABLE_CREATED"] >= "2026-12-12 16"
        }

    @pytest.mark.parametrize("table", list(TRIAL_TABLES))
    def test_inside_its_retention_each_table_is_held_and_snowflake_still_read_it(self, table):
        checked = self.check(table, "during")
        assert "Time Travel keeps the table as it stood before that readable" in checked.held
        assert self.observed("time_travel_reads.during.json")[table]["rows_before_delete"] == 1

    def test_after_it_a_transient_table_is_gone_and_snowflake_kept_nothing(self):
        checked = self.check("ACME.CRM_CUSTOMERS", "after")
        assert not checked.held and "a transient table has no Fail-safe" in checked.gone
        assert (
            self.observed("time_travel_reads.after.json")["ACME.CRM_CUSTOMERS"][
                "rows_before_delete"
            ]
            is None
        )
        kept = self.storage()["ACME.CRM_CUSTOMERS"]
        assert (kept["TIME_TRAVEL_BYTES"], kept["FAILSAFE_BYTES"]) == (0, 0)

    def test_after_it_a_permanent_table_is_held_for_fail_safe_where_snowflake_moved_it(self):
        checked = self.check("BI.REVENUE_BY_CUSTOMER", "after")
        assert "Fail-safe keeps a permanent table's data until 2026-12-20" in checked.held
        kept = self.storage()["BI.REVENUE_BY_CUSTOMER"]
        assert kept["TIME_TRAVEL_BYTES"] == 0 and kept["FAILSAFE_BYTES"] > 0

    def test_after_it_a_table_with_a_stream_is_held_and_snowflake_still_stored_it(self):
        # Snowflake refused the read through Time Travel, and still held the bytes: the
        # stream kept the data, which is what the record says, not that it is readable.
        checked = self.check("STREAM_CHECK.THROWAWAY", "after")
        assert "a stream not yet read keeps the table's data" in checked.held
        read = self.observed("time_travel_reads.after.json")["STREAM_CHECK.THROWAWAY"]
        assert read["rows_before_delete"] is None
        assert self.storage()["STREAM_CHECK.THROWAWAY"]["TIME_TRAVEL_BYTES"] > 0
