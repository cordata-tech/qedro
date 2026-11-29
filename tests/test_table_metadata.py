"""An Iceberg table's metadata says whether its history still holds what was erased (#75).

Step 1 withheld the mark for every table that keeps history, because no lineage event
shows an expiry. A table's own `metadata.json`, handed to qedro with `--table-metadata`,
lists the snapshots it keeps and when each was committed, which settles it: a table
whose kept snapshots all postdate the erasure reached it in its history too.

The real case is `tests/fixtures/spark-iceberg-erasure` with the metadata the same run
wrote, in `tests/fixtures/spark-iceberg-erasure-metadata`: `acme.orders` before and
after `expire_snapshots`, and `acme.orders_daily` after its rebuild, which was never
expired.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from qedro import config, erasure, tablemetadata
from qedro.errors import ConfigError
from qedro.sources import read_dir

from .test_erasure import ERASED, at, kept

CONTROLLER = config.parse("controller: ACME GmbH\n")
METADATA = Path("tests/fixtures/spark-iceberg-erasure-metadata")
ORDERS = "http://iceberg-rest:8181/acme.orders"
DAILY = "http://iceberg-rest:8181/acme.orders_daily"


def metadata(tmp_path, location, *snapshots, refs=None, name="table.metadata.json"):
    """A metadata file for a table at *location*, keeping *snapshots* as (id, when)."""
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "format-version": 2,
                "location": location,
                "last-updated-ms": int(max(w for _, w in snapshots).timestamp() * 1000),
                "current-snapshot-id": snapshots[-1][0],
                "snapshots": [
                    {"snapshot-id": i, "timestamp-ms": int(w.timestamp() * 1000)}
                    for i, w in snapshots
                ],
                "refs": refs or {"main": {"snapshot-id": snapshots[-1][0], "type": "branch"}},
            }
        )
    )
    return str(path)


class TestReadingTheMetadata:
    def test_a_real_file_gives_its_snapshots_and_location(self):
        [table] = tablemetadata.load([str(METADATA / "orders.before-expiry.metadata.json")])
        assert table.location == "s3://warehouse/acme/orders"
        assert [s.id for s in table.snapshots] == ["3842200283422314682", "5501709749978610945"]
        assert table.refs == {"main": "5501709749978610945"}
        assert table.current == "5501709749978610945"

    def test_a_directory_is_every_metadata_file_in_it(self):
        assert len(tablemetadata.load([str(METADATA)])) == 3

    @pytest.mark.parametrize(
        ("content", "says"),
        [("not json", "not table metadata"), ("[1]", "a JSON object"), ("{}", "needs `location`")],
    )
    def test_a_file_it_cannot_read_is_an_error_naming_it(self, tmp_path, content, says):
        path = tmp_path / "t.metadata.json"
        path.write_text(content)
        with pytest.raises(ConfigError, match=says):
            tablemetadata.load([str(path)])

    def test_a_path_that_does_not_exist_is_an_error(self, tmp_path):
        with pytest.raises(ConfigError, match="no such table metadata"):
            tablemetadata.load([str(tmp_path / "missing")])


def capture(*files):
    events, report = read_dir(Path("tests/fixtures/spark-iceberg-erasure"))
    # The erasure was asked for when the DELETE started; it sent no lifecycle facet.
    [asked] = [e.event_time for e in events
               if e.job.name.endswith("replace_data.lake_acme_orders") and e.event_type == "START"]  # fmt: skip
    return erasure.build(
        events,
        dataset=ORDERS,
        config=CONTROLLER,
        report=report,
        since=asked,
        tables=tablemetadata.load([str(METADATA / f) for f in files]),
    )


def checks(record):
    return {c.dataset: c for c in record.scope.history_checked}


class TestTheRealErasure:
    def test_before_the_expiry_the_pre_delete_snapshot_is_still_kept(self):
        out = capture("orders.before-expiry.metadata.json")
        [(snapshot, _, refs)] = checks(out)[ORDERS].kept_before
        assert (snapshot, refs) == ("3842200283422314682", ())
        assert any("`3842200283422314682`" in r for r in out.completeness.reasons)

    def test_after_the_expiry_the_table_keeps_nothing_from_before(self):
        out = capture("orders.after-expiry.metadata.json")
        assert checks(out)[ORDERS].kept_before == ()
        assert not any(ORDERS in r and "snapshot" in r for r in out.completeness.reasons)

    def test_the_descendant_still_keeps_its_snapshot_from_before_its_rebuild(self):
        # openlineage-spark reports the rebuild's old version first; measured against
        # when the rebuild started, the pre-erasure snapshot is still found.
        out = capture(
            "orders.after-expiry.metadata.json", "orders_daily.after-rebuild.metadata.json"
        )
        [(snapshot, committed, _)] = checks(out)[DAILY].kept_before
        assert snapshot == "838802445082835810"
        assert committed < checks(out)[DAILY].boundary
        assert any(f"`{DAILY}` still keeps 1 snapshot" in r for r in out.completeness.reasons)

    def test_a_table_with_no_metadata_withholds_as_before(self):
        out = capture("orders.after-expiry.metadata.json")
        assert out.scope.history == ((DAILY, "iceberg"),)

    def test_the_record_names_the_file_and_what_it_describes(self):
        out = capture("orders.after-expiry.metadata.json")
        [line] = [v for k, v in out.scope.lines() if k == "table metadata"]
        assert "orders.after-expiry.metadata.json" in line
        assert "as of 2026-11-29T20:11:13.525000+00:00" in line


class TestEarningTheMarkBack:
    DAILY = "wh/crm_curated.contacts"

    def events(self):
        return [
            kept("erase", writes=[ERASED], day=5, lifecycle="OVERWRITE"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE"),
        ]

    def build(self, tables):
        return erasure.build(self.events(), dataset=ERASED, config=CONTROLLER, tables=tables)

    def test_every_kept_snapshot_after_the_erasure_earns_the_mark(self, tmp_path):
        tables = tablemetadata.load([
            metadata(tmp_path, ERASED, (1, at(5)), name="erased.metadata.json"),
            metadata(tmp_path, self.DAILY, (2, at(10)), name="daily.metadata.json"),
        ])  # fmt: skip
        out = self.build(tables)
        assert out.complete, out.completeness.reasons
        assert {c.kept_before for c in out.scope.history_checked} == {()}

    def test_without_the_metadata_the_mark_stays_withheld(self):
        assert not self.build(()).complete

    def test_a_snapshot_a_tag_keeps_from_before_withholds_naming_the_tag(self, tmp_path):
        old, new = (1, at(4)), (2, at(10))
        refs = {
            "main": {"snapshot-id": 2, "type": "branch"},
            "audit": {"snapshot-id": 1, "type": "tag"},
        }
        tables = tablemetadata.load([
            metadata(tmp_path, ERASED, (3, at(5)), name="erased.metadata.json"),
            metadata(tmp_path, self.DAILY, old, new, refs=refs, name="daily.metadata.json"),
        ])  # fmt: skip
        out = self.build(tables)
        assert not out.complete
        [reason] = [r for r in out.completeness.reasons if "still keeps" in r]
        assert "`1` committed 2026-03-04T10:00:00+00:00, kept by `audit`" in reason

    def test_metadata_for_a_table_no_dataset_is_at_is_named_and_not_used(self, tmp_path):
        tables = tablemetadata.load([
            metadata(tmp_path, "s3://elsewhere/t", (1, datetime(2026, 3, 1, tzinfo=UTC)),
                     name="other.metadata.json"),
        ])  # fmt: skip
        out = self.build(tables)
        assert out.scope.metadata_unmatched == (tables[0].file,)
        lines = [v for k, v in out.scope.lines() if k == "table metadata"]
        assert any("not used" in line for line in lines)

    @pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
    def test_every_format_names_the_check(self, tmp_path, fmt):
        from qedro import render

        from .as_text import as_text

        tables = tablemetadata.load([
            metadata(tmp_path, ERASED, (1, at(5)), name="erased.metadata.json"),
            metadata(tmp_path, self.DAILY, (2, at(10)), name="daily.metadata.json"),
        ])  # fmt: skip
        out = as_text(render.FORMATS[fmt](self.build(tables))).replace("`", "")
        assert "keeps no snapshot from before" in out


def test_the_cli_reads_table_metadata(tmp_path, capsys):
    from qedro.__main__ import main

    cfg = tmp_path / "qedro.yaml"
    cfg.write_text("controller: ACME GmbH\n")
    code = main([
        "erasure", "tests/fixtures/spark-iceberg-erasure", "--dataset", "acme.orders",
        "--since", "2026-11-29T20:11:12.257Z", "--config", str(cfg), "--format", "json",
        "--table-metadata", str(METADATA / "orders.after-expiry.metadata.json"),
    ])  # fmt: skip
    assert code in (0, 1)
    document = json.loads(capsys.readouterr().out)
    [check] = document["scope"]["table_metadata"]
    assert (check["dataset"], check["kept_before"]) == (ORDERS, [])
