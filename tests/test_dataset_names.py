"""A dataset is named by its catalog table where the event says which one (#67).

OpenLineage's Spark integration on Databricks names each Unity Catalog table by
where it is stored, `s3://<bucket>` and `unity-catalog/<ids>/tables/<uuid>`, and
gives the table's own name in the standard `symlinks` dataset facet, as an
identifier of type `TABLE`. Keyed by storage, a record lists UUIDs nobody can
read, and a table created by `CREATE OR REPLACE TABLE … AS SELECT` shows twice:
its first run writes a staging location before the table's own, both naming the
same table. The shapes below are trimmed from a capture on Databricks Runtime 15.4
with openlineage-spark 1.55.0.
"""

from __future__ import annotations

from qedro import config, provenance, vocabulary
from qedro.events import parse_event
from qedro.ropa import build

BUCKET = "s3://databricks-storage-7"
TABLES = "unity-catalog/7/__unitystorage/catalogs/c0/tables"


def dataset(path: str, table: str | None, *, kind: str = "TABLE", extra=None) -> dict:
    out: dict = {"namespace": BUCKET, "name": f"{TABLES}/{path}", "facets": {}}
    if table is not None:
        identifiers = [{"namespace": "unity-catalog", "name": table, "type": kind}]
        out["facets"]["symlinks"] = {"identifiers": [*(extra or []), *identifiers]}
    return out


def event(run: str, when: str, *, kind="COMPLETE", reads=(), writes=()):
    parsed = parse_event(
        {
            "eventType": kind,
            "eventTime": when,
            "run": {"runId": run},
            "job": {"namespace": "qedro-capture", "name": "atomic_replace_table_as_select.scores"},
            "inputs": list(reads),
            "outputs": list(writes),
        }
    )
    assert parsed is not None
    return parsed


class TestTheNameADatasetIsKnownBy:
    def test_the_catalog_table_from_symlinks_not_where_it_is_stored(self):
        [written] = event("r1", "2026-11-28T16:25:00Z", writes=[
            dataset("88557b37", "qedro_ws.fraud_raw.transactions")
        ]).outputs  # fmt: skip
        assert written.key == "unity-catalog/qedro_ws.fraud_raw.transactions"
        assert written.location == f"{BUCKET}/{TABLES}/88557b37"

    def test_without_a_table_identifier_it_is_where_it_is_stored(self):
        # A LOCATION identifier, or none, leaves the storage path as the name.
        for raw in (dataset("a1", None), dataset("a1", "s3://x/y", kind="LOCATION")):
            [written] = event("r1", "2026-11-28T16:25:00Z", writes=[raw]).outputs
            assert written.key == written.location == f"{BUCKET}/{TABLES}/a1"

    def test_a_malformed_symlinks_facet_is_passed_over_not_raised_on(self):
        for facet in ({"identifiers": "x"}, {"identifiers": [{"type": "TABLE"}]}, ["x"]):
            raw = {"namespace": BUCKET, "name": "t/1", "facets": {"symlinks": facet}}
            [written] = event("r1", "2026-11-28T16:25:00Z", writes=[raw]).outputs
            assert written.key == f"{BUCKET}/t/1"

    def test_the_first_table_identifier_listed_wins(self):
        raw = dataset(
            "b2", "qedro_ws.a.second",
            extra=[{"namespace": "unity-catalog", "name": "qedro_ws.a.first", "type": "TABLE"}],
        )  # fmt: skip
        [written] = event("r1", "2026-11-28T16:25:00Z", writes=[raw]).outputs
        assert written.key == "unity-catalog/qedro_ws.a.first"


class TestAStagingLocationIsTheTableItStagesFor:
    def test_a_table_created_by_replace_is_written_once_in_the_record(self):
        # The first run's RUNNING event names a staging location, its COMPLETE the
        # table's own; both name the same table in symlinks.
        events = [
            event("r1", "2026-11-28T16:25:10Z", kind="RUNNING",
                  writes=[dataset("face0ed0", "qedro_ws.fraud_raw.transactions")]),
            event("r1", "2026-11-28T16:25:36Z",
                  writes=[dataset("88557b37", "qedro_ws.fraud_raw.transactions")]),
        ]  # fmt: skip
        record = build(
            events, config=config.parse("controller: ACME GmbH\n"), vocabulary=vocabulary.load()
        )
        [activity] = record.activities
        assert activity.outputs == ("unity-catalog/qedro_ws.fraud_raw.transactions",)


class TestTypingADatasetsName:
    EVENTS = (
        event("r1", "2026-11-28T16:26:49Z",
              reads=[dataset("88557b37", "qedro_ws.fraud_raw.transactions")],
              writes=[dataset("01dc73ff", "qedro_ws.fraud_curated.transactions_scored")]),
    )  # fmt: skip

    def test_the_catalog_name_or_its_table_finds_it(self):
        key = "unity-catalog/qedro_ws.fraud_curated.transactions_scored"
        assert provenance.resolve(self.EVENTS, key) == [key]
        assert provenance.resolve(self.EVENTS, "transactions_scored") == [key]

    def test_and_so_does_the_storage_path_the_platform_shows(self):
        stored = f"{BUCKET}/{TABLES}/01dc73ff"
        assert provenance.resolve(self.EVENTS, stored) == [
            "unity-catalog/qedro_ws.fraud_curated.transactions_scored"
        ]
