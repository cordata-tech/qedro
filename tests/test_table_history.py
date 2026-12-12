"""A Delta table's history says whether an erasure is gone from its files (#81).

Since #80 every Unity Catalog table counts as Delta, which keeps the files earlier
versions used until `VACUUM` removes them, so an erasure on one was withheld for good.
`DESCRIBE HISTORY`, exported and handed to qedro with `--table-history`, records what
each operation did to the files, which settles it.

The real case is `tests/fixtures/databricks-delta-history`: the same `DELETE` on a table
with deletion vectors and on one without, exported after each step, on a Databricks
serverless SQL warehouse; and the seven tables dbt made in #77.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from qedro import config, erasure, render, tablehistory
from qedro.errors import ConfigError
from qedro.events import parse_event

from .as_text import as_text

FIXTURE = Path("tests/fixtures/databricks-delta-history")
CONTROLLER = config.parse("controller: ACME GmbH\n")
HOST = "databricks://dbc-00000000-0000.cloud.databricks.com"
#: When each erasure was asked for: before each table's DELETE, after its creation.
ASKED = {
    "customers_dv": datetime(2026, 12, 2, 7, 50, 30, tzinfo=UTC),
    "customers_nodv": datetime(2026, 12, 2, 7, 51, 20, tzinfo=UTC),
}


def history(stage: str, table: str) -> tablehistory.TableHistory:
    [found] = tablehistory.load(
        [str(FIXTURE / stage / f"workspace.delta_probe.{table}.history.json")]
    )
    return found


class TestReadingAnExport:
    def test_a_real_export_gives_the_table_and_its_versions(self):
        found = history("after-second-vacuum", "customers_dv")
        assert found.name == "workspace.delta_probe.customers_dv"
        assert [v.operation for v in sorted(found.versions, key=lambda v: v.version)] == [
            "CREATE OR REPLACE TABLE AS SELECT", "DELETE", "VACUUM START", "VACUUM END",
            "REORG", "VACUUM START", "VACUUM END",
        ]  # fmt: skip
        [delete] = [v for v in found.versions if v.operation == "DELETE"]
        # Read from the [key, value] pairs the SQL connector returns for a map.
        assert delete.count("numDeletionVectorsAdded") == 1

    def test_one_row_per_line_and_maps_as_objects_read_the_same(self, tmp_path):
        path = tmp_path / "c.s.t.history.jsonl"
        path.write_text(
            '{"version": 0, "timestamp": "2026-12-02T07:50:29Z", "operation": "WRITE",'
            ' "operationMetrics": {"numRemovedFiles": "0"}}\n'
        )
        [found] = tablehistory.load([str(path)])
        assert (found.name, found.versions[0].metrics) == ("c.s.t", {"numRemovedFiles": "0"})

    def test_a_directory_reads_only_the_history_exports_in_it(self):
        assert len(tablehistory.load([str(FIXTURE / "dbt")])) == 7

    @pytest.mark.parametrize(
        ("name", "content", "says"),
        [
            ("t.history.json", "[]", "name a table history after its table"),
            ("c.s.t.history.json", "not json", "not a table history"),
            ("c.s.t.history.json", "[]", "no versions"),
            (
                "c.s.t.history.json",
                '[{"version": 1}]',
                "with `version`, `timestamp` and `operation`",
            ),
        ],
    )
    def test_an_export_it_cannot_read_is_an_error_naming_it(self, tmp_path, name, content, says):
        (tmp_path / name).write_text(content)
        with pytest.raises(ConfigError, match=says):
            tablehistory.load([str(tmp_path / name)])

    def test_a_path_that_does_not_exist_is_an_error(self, tmp_path):
        with pytest.raises(ConfigError, match="no such table history"):
            tablehistory.load([str(tmp_path / "missing")])

    def test_it_is_matched_by_the_unity_catalog_name(self):
        found = history("after-delete", "customers_dv")
        key = "unity-catalog/workspace.delta_probe.customers_dv"
        assert tablehistory.named([found], key) is found
        assert tablehistory.named([found], key.upper().replace("UNITY-CATALOG", "unity-catalog"))
        assert tablehistory.named([found], "unity-catalog/workspace.delta_probe.other") is None


class TestMatchingOutsideUnityCatalog:
    """Open-source Spark names a Delta table in its own catalog `file:/<warehouse>` +
    `schema.table` in `symlinks`, with no catalog level (qedro-lab#1, #89)."""

    def export(self, tmp_path, name: str):
        path = tmp_path / f"{name}.history.json"
        path.write_text(
            '[{"version": 0, "timestamp": "2026-12-06 10:00:00", '
            '"operation": "CREATE TABLE AS SELECT"}]'
        )
        [found] = tablehistory.load([str(path)])
        return found

    def test_a_two_part_name_matches_the_key_it_ends(self, tmp_path):
        found = self.export(tmp_path, "acme.customers")
        assert found.name == "acme.customers"
        assert tablehistory.named([found], "file:/warehouse/acme.customers") is found
        assert tablehistory.named([found], "file:/warehouse/acme.orders") is None

    def test_a_name_two_datasets_end_in_is_used_for_neither(self, tmp_path):
        found = self.export(tmp_path, "acme.customers")
        keys = ["file:/warehouse/acme.customers", "s3://lake/acme.customers"]
        assert tablehistory.named([found], keys[0], keys) is None
        assert tablehistory.ambiguous([found], keys) == (found.file,)
        assert tablehistory.ambiguous([found], keys[:1]) == ()

    def test_a_one_part_name_is_still_an_error(self, tmp_path):
        path = tmp_path / "customers.history.json"
        path.write_text('[{"version": 0, "timestamp": "2026-12-06", "operation": "WRITE"}]')
        with pytest.raises(ConfigError, match="<schema>.<table>.history.json"):
            tablehistory.load([str(path)])


class TestWhatTheRealCaptureShows:
    """Each stage of the capture, against what the operations did to the files."""

    @pytest.mark.parametrize(
        ("stage", "table", "says"),
        [
            ("after-delete", "customers_dv", "no `REORG TABLE … APPLY (PURGE)` has rewritten"),
            ("after-vacuum", "customers_dv", "no `REORG TABLE … APPLY (PURGE)` has rewritten"),
            ("after-purge", "customers_dv", "no `VACUUM` has completed since"),
            ("after-delete", "customers_nodv", "no `VACUUM` has completed since"),
        ],
    )
    def test_until_the_files_are_vacuumed_they_may_still_be_there(self, stage, table, says):
        examined = tablehistory.examine(history(stage, table), ASKED[table])
        assert says in examined.held

    def test_with_deletion_vectors_a_vacuum_before_the_purge_removes_nothing(self):
        # The capture's first VACUUM deleted no file: the row was only marked deleted.
        examined = tablehistory.examine(
            history("after-vacuum", "customers_dv"), ASKED["customers_dv"]
        )
        assert examined.held and not examined.gone

    @pytest.mark.parametrize(
        ("stage", "table"),
        [("after-second-vacuum", "customers_dv"), ("after-vacuum", "customers_nodv")],
    )
    def test_a_vacuum_past_the_removal_removes_them(self, stage, table):
        examined = tablehistory.examine(history(stage, table), ASKED[table])
        assert not examined.held
        assert "`VACUUM START`" in examined.gone

    def test_the_purge_is_named_as_what_removed_them(self):
        examined = tablehistory.examine(
            history("after-second-vacuum", "customers_dv"), ASKED["customers_dv"]
        )
        assert "purged by `REORG` at version 4" in examined.gone

    def test_a_table_created_after_the_erasure_has_nothing_from_before(self):
        [customers] = [
            h for h in tablehistory.load([str(FIXTURE / "dbt")]) if h.name.endswith("crm_customers")
        ]
        examined = tablehistory.examine(customers, datetime(2026, 12, 1, 19, 0, tzinfo=UTC))
        assert examined.gone.startswith("the table has no version from before")


def rows(*versions):
    """A history export's rows: (version, time, operation, parameters, metrics)."""
    return [
        {"version": v, "timestamp": at, "operation": op,
         "operationParameters": params, "operationMetrics": metrics}
        for v, at, op, params, metrics in versions
    ]  # fmt: skip


def written(tmp_path, *versions, name="c.s.t"):
    path = tmp_path / f"{name}.history.json"
    path.write_text(json.dumps(rows(*versions)))
    [found] = tablehistory.load([str(path)])
    return found


class TestTheRule:
    BOUNDARY = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    CREATED = (0, "2026-12-02T07:00:00Z", "WRITE", {}, {"numRemovedFiles": "0"})
    DELETED = (1, "2026-12-02T08:00:05Z", "DELETE", {}, {"numRemovedFiles": "1"})

    def vacuum(self, version, at, retention_ms):
        return [
            (version, at, "VACUUM START", {"defaultRetentionMillis": str(retention_ms)}, {}),
            (version + 1, at, "VACUUM END", {"status": "COMPLETED"}, {}),
        ]

    def test_a_vacuum_whose_window_has_not_passed_the_removal_keeps_them(self, tmp_path):
        week = 7 * 24 * 3600 * 1000
        found = written(
            tmp_path, self.CREATED, self.DELETED, *self.vacuum(2, "2026-12-03T08:00:00Z", week)
        )
        examined = tablehistory.examine(found, self.BOUNDARY)
        assert (
            "keeps files removed after 2026-11-26T08:00:00+00:00, which includes them"
            in examined.held
        )

    def test_the_retention_a_vacuum_was_given_overrides_the_tables(self, tmp_path):
        start, end = self.vacuum(2, "2026-12-03T08:00:00Z", 7 * 24 * 3600 * 1000)
        start = (*start[:3], {**start[3], "specifiedRetentionMillis": "3600000"}, {})
        found = written(tmp_path, self.CREATED, self.DELETED, start, end)
        assert not tablehistory.examine(found, self.BOUNDARY).held

    def test_a_vacuum_that_did_not_complete_does_not_count(self, tmp_path):
        start, end = self.vacuum(2, "2026-12-03T08:00:00Z", 1000)
        end = (*end[:3], {"status": "FAILED"}, {})
        found = written(tmp_path, self.CREATED, self.DELETED, start, end)
        assert "no `VACUUM` has completed since" in tablehistory.examine(found, self.BOUNDARY).held

    def test_with_no_write_since_nothing_was_removed(self, tmp_path):
        found = written(tmp_path, self.CREATED, *self.vacuum(1, "2026-12-03T08:00:00Z", 1000))
        assert (
            tablehistory.examine(found, self.BOUNDARY).held
            == "no version since removed or rewrote a file"
        )

    def test_an_export_that_no_longer_reaches_back_says_so(self, tmp_path):
        found = written(tmp_path, (40, "2026-12-03T08:00:00Z", "WRITE", {}, {}))
        assert (
            "no longer shows the versions from before"
            in tablehistory.examine(found, self.BOUNDARY).held
        )


def erased_record(stage: str, table: str, *, more=()):
    """An erasure of *table* as `dbt-ol` names it, with *stage*'s history export."""
    name = f"workspace.delta_probe.{table}"
    reads = {"namespace": HOST, "name": name, "facets": {}}
    report = {"namespace": HOST, "name": "workspace.delta_probe.report", "facets": {}}
    events = [
        parse_event({
            "eventType": "COMPLETE", "eventTime": "2026-12-02T09:00:00Z",
            "run": {"runId": "11111111-1111-1111-1111-111111111111"},
            "job": {"namespace": "acme", "name": "workspace.delta_probe.report"},
            "inputs": [reads], "outputs": [report],
        })
    ]  # fmt: skip
    return erasure.build(
        events,
        dataset=f"unity-catalog/{name}",
        config=CONTROLLER,
        since=ASKED[table],
        histories=tablehistory.load([str(FIXTURE / stage / f"{name}.history.json"), *more]),
    )


class TestTheErasureRecord:
    def test_a_table_whose_files_are_gone_drops_its_reason(self):
        record = erased_record("after-second-vacuum", "customers_dv")
        [check] = record.scope.delta_checked
        assert not check.held
        assert not any("customers_dv` used before" in r for r in record.completeness.reasons)

    def test_one_still_marked_with_deletion_vectors_withholds_naming_the_purge(self):
        record = erased_record("after-vacuum", "customers_dv")
        [reason] = [r for r in record.completeness.reasons if "may still be there" in r]
        assert "REORG TABLE … APPLY (PURGE)" in reason
        assert "customers_dv.history.json" in reason

    def test_a_checked_table_is_no_longer_counted_as_unchecked_history(self):
        record = erased_record("after-second-vacuum", "customers_dv")
        assert "unity-catalog/workspace.delta_probe.customers_dv" not in dict(record.scope.history)

    def test_an_export_for_a_table_no_dataset_is_is_named_and_not_used(self, tmp_path):
        other = tmp_path / "c.s.other.history.json"
        other.write_text(json.dumps(rows((0, "2026-12-02T07:00:00Z", "WRITE", {}, {}))))
        record = erased_record("after-vacuum", "customers_nodv", more=[str(other)])
        assert record.scope.history_unmatched == (str(other),)
        lines = [v for k, v in record.scope.lines() if k == "table history"]
        assert any("not used" in line for line in lines)

    def test_the_json_carries_each_check(self):
        document = json.loads(
            render.FORMATS["json"](erased_record("after-vacuum", "customers_nodv"))
        )
        [check] = document["scope"]["table_history"]
        assert check["dataset"] == "unity-catalog/workspace.delta_probe.customers_nodv"
        assert check["format"] == "delta"
        assert check["held"] is None and "`VACUUM START`" in check["gone"]

    @pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
    def test_every_format_names_the_check(self, fmt):
        out = as_text(render.FORMATS[fmt](erased_record("after-purge", "customers_dv"))).replace(
            "`", ""
        )
        assert "no VACUUM has completed since" in out


def test_the_cli_reads_a_table_history(tmp_path, capsys):
    from qedro.__main__ import main

    lineage = tmp_path / "lineage"
    lineage.mkdir()
    event = {
        "eventType": "COMPLETE", "eventTime": "2026-12-02T09:00:00Z",
        "run": {"runId": "11111111-1111-1111-1111-111111111111"},
        "job": {"namespace": "acme", "name": "report"},
        "inputs": [{"namespace": HOST, "name": "workspace.delta_probe.customers_nodv"}],
        "outputs": [{"namespace": HOST, "name": "workspace.delta_probe.report"}],
        "producer": "https://example.com", "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json",
    }  # fmt: skip
    (lineage / "e.json").write_text(json.dumps(event))
    cfg = tmp_path / "qedro.yaml"
    cfg.write_text("controller: ACME GmbH\n")
    code = main([
        "erasure", str(lineage), "--dataset", "workspace.delta_probe.customers_nodv",
        "--since", "2026-12-02T07:51:20Z", "--config", str(cfg), "--format", "json",
        "--table-history", str(FIXTURE / "after-vacuum"),
    ])  # fmt: skip
    assert code in (0, 1)
    document = json.loads(capsys.readouterr().out)
    [check] = document["scope"]["table_history"]
    assert check["held"] is None
    # The dv table's export in the same directory names no dataset here.
    assert len(document["scope"]["table_history_unmatched"]) == 1


class TestTheOpenSourceDeltaCapture:
    """Delta Lake 4.4.1 on Spark 4.1 in qedro-lab's image, keyed by Spark's own catalog
    (`tests/fixtures/spark-delta-erasure`, #89)."""

    EVENTS = Path("tests/fixtures/spark-delta-erasure")
    HISTORY = Path("tests/fixtures/spark-delta-erasure-history")
    KEY = "file:/probe/out/warehouse/acme.customers"

    def record(self, stage: str):
        from qedro.sources import read_dir

        found, report = read_dir(self.EVENTS)
        assert (report.events, report.skipped_records) == (47, 0)
        return erasure.build(
            found,
            dataset=self.KEY,
            config=CONTROLLER,
            since=datetime(2026, 12, 6, 10, 19, 20, tzinfo=UTC),
            histories=tablehistory.load([str(self.HISTORY / stage)]),
        )

    def test_the_table_is_keyed_by_its_two_part_name_and_called_delta(self):
        record = self.record("after-delete")
        [checked] = record.scope.delta_checked
        assert checked.dataset == self.KEY
        assert record.scope.history_assumed == ()
        assert (record.scope.history_unmatched, record.scope.history_ambiguous) == ((), ())

    @pytest.mark.parametrize(
        ("stage", "held"),
        [
            ("after-delete", "marked rows deleted with deletion vectors"),
            ("after-vacuum", "no `REORG TABLE … APPLY (PURGE)` has rewritten"),
            ("after-purge", "no `VACUUM` has completed since"),
        ],
    )
    def test_each_step_before_the_last_vacuum_holds_the_rows(self, stage, held):
        [checked] = self.record(stage).scope.delta_checked
        assert held in checked.held and not checked.gone

    def test_after_the_purge_and_a_vacuum_the_files_are_gone(self):
        [checked] = self.record("after-second-vacuum").scope.delta_checked
        assert checked.held == ""
        assert "purged by `REORG` at version 4" in checked.gone


class TestARebuildOnDatabricks:
    """What dbt's second run writes into a table's history on Databricks (#83): a model's
    `CREATE OR REPLACE TABLE AS SELECT` reports the file it replaced, a seed's reload is
    a `CREATE OR REPLACE TABLE` with no metrics and a `WRITE` into the new table."""

    REBUILT = FIXTURE / "dbt-rebuild"
    #: Between dbt's first build (2026-12-01) and its rebuild (2026-12-06).
    ERASED = datetime(2026, 12, 3, tzinfo=UTC)

    def history(self, table: str) -> tablehistory.TableHistory:
        [found] = tablehistory.load([str(self.REBUILT / f"workspace.{table}.history.json")])
        return found

    def vacuumed(self, tmp_path, table: str):
        """The real history, with a VACUUM a week after the rebuild, as Databricks writes one."""
        rows_ = json.loads((self.REBUILT / f"workspace.{table}.history.json").read_text())
        top = max(r["version"] for r in rows_)
        rows_ += rows(
            (top + 1, "2026-12-14T00:00:00Z", "VACUUM START",
             {"defaultRetentionMillis": "604800000"}, {"numFilesToDelete": "1"}),
            (top + 2, "2026-12-14T00:00:05Z", "VACUUM END",
             {"status": "COMPLETED"}, {"numDeletedFiles": "1"}),
        )  # fmt: skip
        path = tmp_path / f"workspace.{table}.history.json"
        path.write_text(json.dumps(rows_))
        [found] = tablehistory.load([str(path)])
        return found

    @pytest.mark.parametrize(
        ("table", "removed_by"),
        [
            ("acme.crm_customers", "`CREATE OR REPLACE TABLE AS SELECT` at version 1"),
            ("raw.customers", "`CREATE OR REPLACE TABLE` at version 2"),
        ],
    )
    def test_a_rebuild_removes_the_files_from_before_until_a_vacuum(self, table, removed_by):
        examined = tablehistory.examine(self.history(table), self.ERASED)
        assert examined.held.startswith(f"removed from the table by {removed_by}")
        assert "no `VACUUM` has completed since" in examined.held

    def test_a_seed_reload_reports_no_removal_and_still_replaces_the_table(self):
        versions = sorted(self.history("raw.customers").versions, key=lambda v: v.version)
        reload = [v for v in versions if v.version >= 2]
        assert [(v.operation, dict(v.metrics)) for v in reload][:1] == [
            ("CREATE OR REPLACE TABLE", {})
        ]
        assert all(v.count("numRemovedFiles") == 0 for v in reload)

    @pytest.mark.parametrize("table", ["acme.crm_customers", "raw.customers"])
    def test_after_a_vacuum_past_the_retention_window_the_files_are_gone(self, tmp_path, table):
        examined = tablehistory.examine(self.vacuumed(tmp_path, table), self.ERASED)
        assert examined.held == ""
        assert examined.gone.startswith("removed by `CREATE OR REPLACE TABLE")


class TestTheErasureInstantFromTheHistory:
    """A `DELETE` in the erased Delta table's own history, at or after `--since`, is the
    erasure's instant and counts as evidence (#82): a Delta `DELETE` sends no
    `lifecycleStateChange`, so before this every Delta erasure rested on a typed date."""

    DV = "unity-catalog/workspace.delta_probe.customers_dv"

    def test_the_instant_is_the_delete_and_it_is_evidence(self):
        tombstone = erased_record("after-delete", "customers_dv").tombstone
        assert tombstone.provenance is erasure.Provenance.HISTORY and tombstone.evidenced
        assert tombstone.at == datetime(2026, 12, 2, 7, 50, 39, tzinfo=UTC)
        assert (tombstone.version, tombstone.deleted_rows) == (1, 1)
        assert tombstone.asserted_at == ASKED["customers_dv"]

    def test_the_record_no_longer_says_it_was_measured_against_a_typed_date(self):
        reasons = erased_record("after-second-vacuum", "customers_dv").completeness.reasons
        assert not any("came from `--since`" in r for r in reasons)

    def test_without_since_the_history_is_not_asked(self):
        record = erasure.build(
            [], dataset=self.DV, config=CONTROLLER,
            histories=tablehistory.load([str(FIXTURE / "after-delete")]),
        )  # fmt: skip
        assert record.tombstone.at is None

    def test_since_after_the_delete_keeps_the_typed_date(self):
        events = [
            parse_event({
                "eventType": "COMPLETE", "eventTime": "2026-12-02T09:00:00Z",
                "run": {"runId": "11111111-1111-1111-1111-111111111111"},
                "job": {"namespace": "acme", "name": "report"},
                "inputs": [{"namespace": HOST, "name": "workspace.delta_probe.customers_dv"}],
                "outputs": [{"namespace": HOST, "name": "workspace.delta_probe.report"}],
            })
        ]  # fmt: skip
        record = erasure.build(
            events, dataset=self.DV, config=CONTROLLER,
            since=datetime(2026, 12, 2, 8, 0, tzinfo=UTC),
            histories=tablehistory.load([str(FIXTURE / "after-delete")]),
        )  # fmt: skip
        assert record.tombstone.provenance is erasure.Provenance.DECLARED

    @pytest.mark.parametrize(
        ("operation", "metrics"),
        [
            ("DELETE", {"numDeletedRows": "0", "numRemovedFiles": "0"}),
            ("MERGE", {"numTargetRowsDeleted": "1", "numRemovedFiles": "1"}),
            ("UPDATE", {"numUpdatedRows": "1", "numRemovedFiles": "1"}),
        ],
    )
    def test_only_a_delete_that_removed_rows_counts(self, tmp_path, operation, metrics):
        history = written(
            tmp_path,
            (0, "2026-12-02T07:00:00Z", "WRITE", {}, {"numOutputRows": "3"}),
            (1, "2026-12-02T08:30:00Z", operation, {}, metrics),
        )
        assert tablehistory.deletions(history, TestTheRule.BOUNDARY) == []

    def test_several_deletes_take_the_first_and_say_so(self, tmp_path):
        history = written(
            tmp_path,
            (0, "2026-12-02T07:00:00Z", "WRITE", {}, {"numOutputRows": "3"}),
            (2, "2026-12-03T08:00:00Z", "DELETE", {}, {"numDeletedRows": "1"}),
            (1, "2026-12-02T08:30:00Z", "DELETE", {}, {"numDeletedRows": "2"}),
            name="workspace.delta_probe.customers_dv",
        )
        reads = {"namespace": HOST, "name": "workspace.delta_probe.customers_dv"}
        events = [
            parse_event({
                "eventType": "COMPLETE", "eventTime": "2026-12-04T09:00:00Z",
                "run": {"runId": "11111111-1111-1111-1111-111111111111"},
                "job": {"namespace": "acme", "name": "report"},
                "inputs": [reads],
                "outputs": [{"namespace": HOST, "name": "workspace.delta_probe.report"}],
            })
        ]  # fmt: skip
        tombstone = erasure.build(
            events, dataset=self.DV, config=CONTROLLER, since=TestTheRule.BOUNDARY,
            histories=[history],
        ).tombstone  # fmt: skip
        assert (tombstone.version, tombstone.deleted_rows, tombstone.candidates) == (1, 2, 2)
        assert tombstone.choice().endswith("removed rows from `--since` on; the first was taken")

    def test_the_json_names_the_row_beside_what_a_sign_off_covers(self):
        document = json.loads(render.FORMATS["json"](erased_record("after-delete", "customers_dv")))
        tombstone = document["tombstone"]
        assert (tombstone["provenance"], tombstone["evidenced"]) == ("history", True)
        assert tombstone["lifecycle_state"] == ""
        assert tombstone["history"]["version"] == 1
        assert tombstone["history"]["deleted_rows"] == 1
        assert tombstone["history"]["file"].endswith("customers_dv.history.json")

    def test_an_emitted_instant_has_no_history_row(self):
        document = json.loads(
            render.FORMATS["json"](
                erasure.build([], dataset=self.DV, config=CONTROLLER, since=ASKED["customers_dv"])
            )
        )
        assert document["tombstone"]["history"] is None

    @pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
    def test_every_format_names_the_delete(self, fmt):
        out = as_text(render.FORMATS[fmt](erased_record("after-delete", "customers_dv")))
        # The tombstone's own line; the history check's line names the same version.
        assert "customers_dv.history.json, which removed 1 row" in out.replace("`", "")

    def test_with_every_table_checked_the_record_earns_the_mark(self, tmp_path):
        report = tmp_path / "workspace.delta_probe.report.history.json"
        report.write_text(json.dumps(rows(
            (0, "2026-12-01T07:00:00Z", "CREATE OR REPLACE TABLE AS SELECT", {}, {"numFiles": "1"}),
            (1, "2026-12-02T09:00:00Z", "CREATE OR REPLACE TABLE AS SELECT", {},
             {"numRemovedFiles": "1"}),
            (2, "2026-12-10T00:00:00Z", "VACUUM START",
             {"defaultRetentionMillis": "604800000"}, {"numFilesToDelete": "1"}),
            (3, "2026-12-10T00:00:05Z", "VACUUM END", {"status": "COMPLETED"}, {}),
        )))  # fmt: skip
        record = erased_record("after-second-vacuum", "customers_dv", more=[str(report)])
        assert record.completeness.reasons == ()
        assert record.completeness.complete

    def test_the_open_source_capture_takes_its_instant_from_the_delete_too(self):
        tombstone = TestTheOpenSourceDeltaCapture().record("after-delete").tombstone
        assert tombstone.provenance is erasure.Provenance.HISTORY
        assert (tombstone.version, tombstone.at.isoformat()) == (
            1,
            "2026-12-06T10:19:37.354000+00:00",
        )


class TestAnErasedTableNothingReads:
    """An erased table with no descendants still gets a reason for its own files (#90):
    the record stopped at "no descendants were found", so a table whose files still
    held the erased rows and one whose files were gone gave the same reasons, as
    qedro-lab's Delta customers table did on days 8 and 9."""

    def record(self, stage: str):
        # The job that loads the table writes it; nothing reads it.
        written_by = parse_event({
            "eventType": "COMPLETE", "eventTime": "2026-12-02T07:00:00Z",
            "run": {"runId": "11111111-1111-1111-1111-111111111111"},
            "job": {"namespace": "acme", "name": "load_customers"},
            "inputs": [],
            "outputs": [{"namespace": HOST, "name": "workspace.delta_probe.customers_dv"}],
        })  # fmt: skip
        return erasure.build(
            [written_by],
            dataset="unity-catalog/workspace.delta_probe.customers_dv",
            config=CONTROLLER,
            since=ASKED["customers_dv"],
            histories=tablehistory.load([str(FIXTURE / stage)]),
        )

    def test_files_that_still_hold_the_rows_are_a_reason_beside_the_missing_descendants(self):
        reasons = self.record("after-delete").completeness.reasons
        assert any("no descendants were found" in r for r in reasons)
        assert any("marked rows deleted with deletion vectors" in r for r in reasons)

    def test_once_the_files_are_gone_only_the_missing_descendants_remain(self):
        [reason] = self.record("after-second-vacuum").completeness.reasons
        assert "no descendants were found" in reason

    def test_a_table_nothing_checked_is_a_reason_too(self):
        written_by = parse_event({
            "eventType": "COMPLETE", "eventTime": "2026-12-02T07:00:00Z",
            "run": {"runId": "11111111-1111-1111-1111-111111111111"},
            "job": {"namespace": "acme", "name": "load_customers"},
            "inputs": [],
            "outputs": [{"namespace": HOST, "name": "workspace.delta_probe.customers_dv"}],
        })  # fmt: skip
        record = erasure.build(
            [written_by],
            dataset="unity-catalog/workspace.delta_probe.customers_dv",
            config=CONTROLLER,
            since=ASKED["customers_dv"],
        )
        reasons = record.completeness.reasons
        assert any("no descendants were found" in r for r in reasons)
        assert any("keeps earlier versions readable" in r for r in reasons)
