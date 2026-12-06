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


def summarised(tmp_path, *snapshots, name="t.metadata.json"):
    """Metadata at s3://w/t keeping *snapshots* as (id, when, summary)."""
    path = tmp_path / name
    path.write_text(
        json.dumps({
            "format-version": 2,
            "location": "s3://w/t",
            "last-updated-ms": int(max(w for _, w, _ in snapshots).timestamp() * 1000),
            "current-snapshot-id": snapshots[-1][0],
            "snapshots": [
                {"snapshot-id": i, "timestamp-ms": int(w.timestamp() * 1000), "summary": s}
                for i, w, s in snapshots
            ],
        })
    )  # fmt: skip
    [table] = tablemetadata.load([str(path)])
    return table


class TestTheErasureInstantFromTheMetadata:
    """A snapshot in the erased Iceberg table's metadata that removed rows, at or after
    `--since`, is the erasure's instant and counts as evidence (#91), as a Delta
    `DELETE` in the table's history is (#82). Spark's copy-on-write `DELETE` commits an
    `overwrite`, so the summary's counts decide, not the operation's name."""

    #: The `DELETE` of `C002`'s order in the real capture: an `overwrite` that rewrote
    #: the file holding it, 2 records out and the other 1 back in.
    DELETE = "5501709749978610945"
    BOUNDARY = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)

    def test_the_instant_is_the_delete_snapshot_and_it_is_evidence(self):
        out = capture("orders.before-expiry.metadata.json")
        tombstone = out.tombstone
        assert tombstone.provenance is erasure.Provenance.HISTORY and tombstone.evidenced
        assert tombstone.at == datetime(2026, 11, 29, 20, 11, 12, 655000, tzinfo=UTC)
        assert (tombstone.snapshot, tombstone.operation, tombstone.deleted_rows) == (
            self.DELETE, "overwrite", 1,
        )  # fmt: skip
        assert tombstone.history_file.endswith("orders.before-expiry.metadata.json")
        assert tombstone.asserted_at is not None

    def test_the_record_no_longer_says_it_was_measured_against_a_typed_date(self):
        def typed(record):
            return any("came from `--since`" in r for r in record.completeness.reasons)

        # Without the instant from the metadata, the same run says it; with it, not.
        events, report = read_dir(Path("tests/fixtures/spark-iceberg-erasure"))
        assert typed(
            erasure.build(
                events,
                dataset=ORDERS,
                config=CONTROLLER,
                report=report,
                since=datetime(2026, 11, 29, 20, 11, 12, 257000, tzinfo=UTC),
            )
        )
        assert not typed(capture("orders.after-expiry.metadata.json"))

    def test_the_tombstone_line_names_the_snapshot_and_the_rows(self):
        line = capture("orders.before-expiry.metadata.json").tombstone.describe()
        assert f"the `overwrite` snapshot {self.DELETE} in" in line
        assert line.endswith("which removed 1 row")

    def test_the_kept_snapshots_are_measured_against_the_delete(self):
        out = capture("orders.before-expiry.metadata.json")
        check = checks(out)[ORDERS]
        assert check.boundary == out.tombstone.at
        assert check.boundary_from == f"the snapshot {self.DELETE}"

    def test_without_since_the_metadata_is_not_asked(self):
        events, report = read_dir(Path("tests/fixtures/spark-iceberg-erasure"))
        out = erasure.build(
            events, dataset=ORDERS, config=CONTROLLER, report=report,
            tables=tablemetadata.load([str(METADATA / "orders.before-expiry.metadata.json")]),
        )  # fmt: skip
        assert out.tombstone.provenance is not erasure.Provenance.HISTORY

    def test_with_both_tables_expired_the_real_erasure_earns_the_mark(self, tmp_path):
        # The capture never expired orders_daily; drop its snapshot from before the
        # rebuild, as expire_snapshots would have, and nothing is left to withhold for.
        daily = json.loads((METADATA / "orders_daily.after-rebuild.metadata.json").read_text())
        daily["snapshots"] = [
            s for s in daily["snapshots"] if s["snapshot-id"] == daily["current-snapshot-id"]
        ]
        expired = tmp_path / "orders_daily.after-expiry.metadata.json"
        expired.write_text(json.dumps(daily))
        events, report = read_dir(Path("tests/fixtures/spark-iceberg-erasure"))
        out = erasure.build(
            events, dataset=ORDERS, config=CONTROLLER, report=report,
            since=datetime(2026, 11, 29, 20, 11, 12, 257000, tzinfo=UTC),
            tables=tablemetadata.load(
                [str(METADATA / "orders.after-expiry.metadata.json"), str(expired)]
            ),
        )  # fmt: skip
        assert out.complete, out.completeness.reasons
        assert out.tombstone.earned().startswith(
            f"every descendant was written after the `overwrite` snapshot {self.DELETE}"
        )

    @pytest.mark.parametrize(
        ("operation", "summary", "removed"),
        [
            # copy-on-write DELETE: the file out, the rows it kept back in
            ("overwrite", {"deleted-records": "6", "added-records": "5"}, 1),
            # merge-on-read DELETE: a position delete, no data file touched
            ("delete", {"added-position-deletes": "1"}, 1),
            # a metadata-only DELETE of a whole file
            ("delete", {"deleted-records": "3"}, 3),
            # UPDATE, either mode: as many rows back as went out
            ("overwrite", {"deleted-records": "6", "added-records": "6"}, 0),
            ("overwrite", {"added-position-deletes": "1", "added-records": "1"}, 0),
            # merge-on-read UPDATE as Spark commits it: the table's delete file replaced
            # by one holding the old position delete and the new one
            (
                "overwrite",
                {
                    "added-records": "1",
                    "added-position-deletes": "2",
                    "removed-position-deletes": "1",
                },
                0,
            ),
            # merge-on-read INSERT OVERWRITE: 11 records out with their 4 position
            # deletes, 7 live rows, and 6 back
            (
                "overwrite",
                {"deleted-records": "11", "removed-position-deletes": "4", "added-records": "6"},
                1,
            ),
            # an append, and a compaction
            ("append", {"added-records": "2"}, 0),
            ("replace", {"deleted-records": "6", "added-records": "5"}, 0),
            # equality deletes are what an upserting writer sends on every write
            ("delete", {"added-equality-deletes": "1"}, 0),
        ],
    )
    def test_a_snapshot_counts_only_when_it_removed_rows_on_balance(
        self, tmp_path, operation, summary, removed
    ):
        table = summarised(
            tmp_path,
            (1, datetime(2026, 11, 29, 19, tzinfo=UTC), {"operation": "append"}),
            (2, datetime(2026, 11, 29, 21, tzinfo=UTC), {"operation": operation, **summary}),
        )
        found = tablemetadata.deletions(table, self.BOUNDARY)
        assert [(s.id, s.removed) for s in found] == ([("2", removed)] if removed else [])

    def test_a_snapshot_before_since_does_not_count(self, tmp_path):
        table = summarised(
            tmp_path,
            (1, datetime(2026, 11, 29, 19, tzinfo=UTC), {"operation": "delete", "deleted-records": "3"}),
        )  # fmt: skip
        assert tablemetadata.deletions(table, self.BOUNDARY) == []

    def test_several_take_the_first_and_say_so(self, tmp_path):
        rows = {"operation": "delete", "added-position-deletes": "1"}
        table = summarised(
            tmp_path,
            (7, datetime(2026, 11, 29, 22, tzinfo=UTC), rows),
            (5, datetime(2026, 11, 29, 21, tzinfo=UTC), rows),
        )
        assert [s.id for s in tablemetadata.deletions(table, self.BOUNDARY)] == ["5", "7"]

    @pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
    def test_every_format_names_the_snapshot(self, fmt):
        from qedro import render

        from .as_text import as_text

        out = as_text(render.FORMATS[fmt](capture("orders.before-expiry.metadata.json")))
        assert f"overwrite snapshot {self.DELETE}" in out.replace("`", "")


SUMMARIES = Path("tests/fixtures/spark-iceberg-snapshot-summaries")


def written():
    """Each statement in the capture, with the snapshot it made and qedro's count of
    the rows it removed, beside how far the table's rows actually fell."""
    tables = {
        t.file.rsplit("/", 1)[-1].removesuffix(".metadata.json"): t
        for t in tablemetadata.load([str(f) for f in SUMMARIES.glob("*.metadata.json")])
    }
    rows = [json.loads(line) for line in (SUMMARIES / "statements.jsonl").read_text().splitlines()]
    out = []
    for row in rows:
        snapshot = tables[row["table"]].snapshot(row["snapshot"])
        assert snapshot is not None, row
        counted = snapshot.removed if snapshot.operation in tablemetadata.REMOVES else 0
        fell = max(row.get("rows_before", 0) - row.get("rows_after", 0), 0)
        out.append((row["table"], row["statement"], snapshot.operation, counted, fell))
    return out


class TestTheRuleOnEveryKindOfWrite:
    """The count checked against a real capture of every kind of write, in each delete
    mode (#91): `tests/fixtures/spark-iceberg-snapshot-summaries`."""

    def test_the_capture_has_every_statement_in_every_table(self):
        assert len(written()) == 36

    def test_no_snapshot_counts_more_rows_than_the_table_lost(self):
        assert [w for w in written() if w[3] > w[4]] == []

    def test_every_delete_counts_the_row_it_removed(self):
        deletes = [w for w in written() if w[1].startswith("DELETE")]
        assert [(t, counted) for t, _, _, counted, _ in deletes] == [
            ("orders_cow", 1), ("orders_mor", 1), ("orders_dv", 1), ("orders_mixed", 1),
        ]  # fmt: skip

    def test_no_update_and_no_compaction_counts(self):
        kept = [
            w for w in written() if w[1].startswith(("UPDATE", "rewrite", "MERGE that updates"))
        ]
        assert len(kept) == 12 and {w[3] for w in kept} == {0}

    def test_the_two_writes_it_counts_low_are_the_known_ones(self):
        # Position deletes a compaction left behind on format 2, and a copy-on-write
        # rewrite of a file a merge-on-read delete had marked: see the fixture's README.
        low = [(t, s) for t, s, _, counted, fell in written() if counted < fell]
        assert low == [
            ("orders_mor", "INSERT OVERWRITE that drops 1 order"),
            ("orders_mixed", "MERGE that deletes 1 order"),
        ]

    def test_the_merge_on_read_delete_commits_a_delete_and_copy_on_write_an_overwrite(self):
        ops = {t: op for t, s, op, _, _ in written() if s.startswith("DELETE")}
        assert ops == {
            "orders_cow": "overwrite", "orders_mor": "delete",
            "orders_dv": "delete", "orders_mixed": "delete",
        }  # fmt: skip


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
