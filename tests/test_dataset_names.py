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

from pathlib import Path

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

    def test_so_does_the_schema_and_table_a_person_types(self):
        key = "unity-catalog/qedro_ws.fraud_curated.transactions_scored"
        assert provenance.resolve(self.EVENTS, "fraud_curated.transactions_scored") == [key]
        # At a dot only: the end of a word is not the end of a name.
        assert provenance.resolve(self.EVENTS, "scored") == []

    def test_and_so_does_the_storage_path_the_platform_shows(self):
        stored = f"{BUCKET}/{TABLES}/01dc73ff"
        assert provenance.resolve(self.EVENTS, stored) == [
            "unity-catalog/qedro_ws.fraud_curated.transactions_scored"
        ]


def dbt(name: str, host: str = "dbc-1.cloud.databricks.com") -> dict:
    """A table as `dbt-ol` 1.55.0 names it on Databricks: no `symlinks` (#77)."""
    return {"namespace": f"databricks://{host}", "name": name, "facets": {}}


class TestOneUnityCatalogTableWhicheverToolNamesIt:
    """dbt and a notebook write the same Unity Catalog tables on Databricks, and name
    them differently: `dbt-ol` as `databricks://<host>` + `catalog.schema.table`, the
    Spark integration with `unity-catalog` + the same name in `symlinks` (#79)."""

    def test_a_table_dbt_writes_and_a_notebook_reads_is_one_dataset(self):
        dbt_run = event("r1", "2026-12-01T10:00:00Z", writes=[dbt("qedro_ws.crm.customers")])
        notebook = event("r2", "2026-12-01T11:00:00Z",
                         reads=[dataset("9a", "qedro_ws.crm.customers")],
                         writes=[dataset("9b", "qedro_ws.crm.scores")])  # fmt: skip
        [written], [read] = dbt_run.outputs, notebook.inputs
        assert written.key == read.key == "unity-catalog/qedro_ws.crm.customers"
        # The chain from the notebook's table runs back through dbt's run.
        chain = provenance.build(
            [dbt_run, notebook],
            dataset="unity-catalog/qedro_ws.crm.scores",
            config=config.parse("controller: ACME GmbH\n"),
        )
        assert [s.dataset for s in chain.steps] == [
            "unity-catalog/qedro_ws.crm.scores",
            "unity-catalog/qedro_ws.crm.customers",
        ]
        assert chain.steps[1].production is not None

    def test_two_workspaces_on_one_metastore_name_one_table(self):
        one = dbt("qedro_ws.crm.customers", host="dbc-1.cloud.databricks.com")
        two = dbt("qedro_ws.crm.customers", host="dbc-2.cloud.databricks.com")
        [a], [b] = (event(r, "2026-12-01T10:00:00Z", writes=[d]).outputs
                    for r, d in (("r1", one), ("r2", two)))  # fmt: skip
        assert a.key == b.key == "unity-catalog/qedro_ws.crm.customers"

    def test_the_naming_conventions_spelling_joins_them_too(self):
        spec = {"namespace": "unitycatalog://dbc-1.cloud.databricks.com:443",
                "name": "qedro_ws.crm.customers", "facets": {}}  # fmt: skip
        [written] = event("r1", "2026-12-01T10:00:00Z", writes=[spec]).outputs
        assert written.key == "unity-catalog/qedro_ws.crm.customers"

    def test_the_host_stays_where_it_was_stored_and_finds_the_table(self):
        events = [event("r1", "2026-12-01T10:00:00Z", writes=[dbt("qedro_ws.crm.customers")])]
        [written] = events[0].outputs
        assert written.location == "databricks://dbc-1.cloud.databricks.com/qedro_ws.crm.customers"
        assert provenance.resolve(events, written.location) == [written.key]

    def test_a_hive_metastore_table_keeps_its_workspace(self):
        # The workspace's own metastore is not shared, so the host names the table.
        for name in ("hive_metastore.crm.customers", "spark_catalog.crm.customers",
                     "crm.customers"):  # fmt: skip
            [written] = event("r1", "2026-12-01T10:00:00Z", writes=[dbt(name)]).outputs
            assert written.key == f"databricks://dbc-1.cloud.databricks.com/{name}"

    def test_another_platforms_three_part_name_keeps_its_namespace(self):
        other = {"namespace": "snowflake://acme-xy12345", "name": "DB.SCHEMA.T", "facets": {}}
        [written] = event("r1", "2026-12-01T10:00:00Z", writes=[other]).outputs
        # Not Unity Catalog: it keeps its namespace, in Snowflake's case (#85).
        assert written.key == "snowflake://ACME-XY12345/DB.SCHEMA.T"


def snow(name: str, account: str = "acme-xy12345", **facets) -> dict:
    """A table as `dbt-ol` names it on Snowflake (`tests/fixtures/dbt-snowflake-1.12`)."""
    return {"namespace": f"snowflake://{account}", "name": name, "facets": facets}


class TestOneSnowflakeTableWhateverItsCase:
    """Snowflake upper-cases an identifier that is not quoted, so `dbt-ol`'s
    `ACME.crm.orders` and Snowflake's own `ACME.CRM.ORDERS` are one table (#85)."""

    def key(self, dataset: dict) -> str:
        [written] = event("r1", "2026-12-05T18:44:00Z", writes=[dataset]).outputs
        return written.key

    def test_three_spellings_of_one_table_are_one_dataset(self):
        spellings = ("ACME.crm.orders", "acme.crm.orders", "ACME.CRM.ORDERS")
        assert {self.key(snow(n)) for n in spellings} == {
            "snowflake://ACME-XY12345/ACME.CRM.ORDERS"
        }

    def test_the_account_is_one_namespace_in_any_case(self):
        assert self.key(snow("A.B.C", "Acme-XY12345")) == self.key(snow("A.B.C", "ACME-XY12345"))

    def test_a_quoted_identifier_keeps_its_case_and_its_dot(self):
        # Snowflake keeps "orders" and "my.table" as written; ORDERS is another table.
        assert self.key(snow('acme.crm."orders"')) == 'snowflake://ACME-XY12345/ACME.CRM."orders"'
        assert self.key(snow('acme."my.schema".t')) == 'snowflake://ACME-XY12345/ACME."my.schema".T'

    def test_the_location_keeps_the_name_as_the_event_sent_it(self):
        [written] = event("r1", "2026-12-05T18:44:00Z", writes=[snow("ACME.crm.orders")]).outputs
        assert written.location == "snowflake://acme-xy12345/ACME.crm.orders"

    def test_another_platform_keeps_its_case(self):
        pg = {"namespace": "postgres://db:5432", "name": "Acme.Crm.Orders", "facets": {}}
        assert self.key(pg) == "postgres://db:5432/Acme.Crm.Orders"

    def test_a_name_typed_in_any_case_finds_the_table(self):
        found = [event("r1", "2026-12-05T18:44:00Z", writes=[snow("ACME.crm.orders")])]
        for typed in ("ACME.CRM.ORDERS", "acme.crm.orders", "crm.Orders", "orders",
                      "snowflake://acme-xy12345/acme.crm.orders"):  # fmt: skip
            assert provenance.resolve(found, typed) == ["snowflake://ACME-XY12345/ACME.CRM.ORDERS"]

    def test_a_name_typed_in_another_case_does_not_find_another_platforms_table(self):
        pg = {"namespace": "postgres://db:5432", "name": "acme.crm.orders", "facets": {}}
        found = [event("r1", "2026-12-05T18:44:00Z", writes=[pg])]
        assert provenance.resolve(found, "ACME.CRM.ORDERS") == []


class TestTheDatabricksCapture:
    """`tests/fixtures/databricks-15.4`: four runs of a Databricks job on Runtime 15.4
    with openlineage-spark 1.55.0, every projection over it (#67)."""

    @staticmethod
    def events():
        from pathlib import Path

        from qedro.sources import read_dir

        events, report = read_dir(Path("tests/fixtures/databricks-15.4"))
        assert (report.events, report.skipped_records) == (132, 0)
        # Its first run's two RUNNING events per table, in one millisecond each,
        # are two events and not two versions of one (#69).
        assert report.clean, report.reasons()
        return events

    CONFIG = config.parse("controller: ACME GmbH\n")
    TABLES = (
        "unity-catalog/qedro_ws.fraud_curated.scores_checked",
        "unity-catalog/qedro_ws.fraud_curated.transactions_scored",
        "unity-catalog/qedro_ws.fraud_raw.device_events",
        "unity-catalog/qedro_ws.fraud_raw.transactions",
    )

    def test_the_record_names_each_table_once_by_its_catalog_name(self):
        record = build(self.events(), config=self.CONFIG, vocabulary=vocabulary.load())
        written = sorted({d for a in record.activities for d in a.outputs})
        assert written == list(self.TABLES)

    def test_commands_are_named_on_the_no_datasets_line_not_listed(self):
        # USE CATALOG, SET TAGS and CREATE VOLUME are sent as jobs of their own with
        # no datasets (#70); each run sends them under its own job prefix.
        record = build(self.events(), config=self.CONFIG, vocabulary=vocabulary.load())
        actions = {key.rsplit(".", 1)[-1] for key in record.scope.no_datasets}
        assert actions == {
            "execute_create_volume_command",
            "execute_set_catalog_command",
            "execute_set_column_kv_tags_command",
            "execute_set_securable_kv_tags_command",
        }
        assert all(a.inputs or a.outputs for a in record.activities)
        # The mark waits for a rule saying they process no personal data.
        assert not record.completeness.complete

    def test_every_projection_reads_it_and_names_the_same_tables(self):
        from qedro import erasure, quality, render

        events = self.events()
        # Resolved as `--dataset` resolves what a person types, then built.
        [scores] = provenance.resolve(events, "fraud_curated.scores_checked")
        [transactions] = provenance.resolve(events, "fraud_raw.transactions")
        chain = provenance.build(events, dataset=scores, config=self.CONFIG)
        assert [s.dataset for s in chain.steps] == [
            self.TABLES[0], self.TABLES[1], self.TABLES[2], self.TABLES[3],
        ]  # fmt: skip
        erased = erasure.build(events, dataset=transactions, config=self.CONFIG)
        assert erased.dataset == self.TABLES[3]
        history = quality.build(events, config=self.CONFIG)
        assert sorted(history.unchecked) == list(self.TABLES)
        for record in (chain, erased, history):
            for fmt in ("text", "json"):
                assert "__unitystorage" not in render.FORMATS[fmt](record)


class TestTheLineageSystemTable:
    """`tests/fixtures/databricks-15.4-lineage`: Databricks' own lineage of the same job,
    `system.access.table_lineage`, names each table as the events do (#73).

    The system table is Databricks' record of what read and wrote each table, kept
    apart from OpenLineage. Read beside a record, a table it named differently would
    read as a second dataset.
    """

    @staticmethod
    def rows() -> list[dict]:
        import json
        from pathlib import Path

        path = Path("tests/fixtures/databricks-15.4-lineage/table_lineage.json")
        return [json.loads(line) for line in path.read_text().splitlines()]

    @staticmethod
    def tables(rows) -> set[tuple[str, str]]:
        """Each (full name, storage path or "") a row names as a table."""
        out = set()
        for row in rows:
            for side in ("source", "target"):
                if row.get(f"{side}_type") == "TABLE":
                    out.add((row[f"{side}_table_full_name"], row.get(f"{side}_path") or ""))
        return out

    def test_every_table_it_names_is_a_dataset_by_its_symlinks_name(self):
        keys = {d.key for e in TestTheDatabricksCapture.events() for d in (*e.inputs, *e.outputs)}
        named = {f"unity-catalog/{full}" for full, _ in self.tables(self.rows())}
        assert named == set(TestTheDatabricksCapture.TABLES)
        assert named <= keys

    def test_its_storage_path_is_the_location_of_that_same_dataset(self):
        events = TestTheDatabricksCapture.events()
        by_location = {d.location: d.key for e in events for d in (*e.inputs, *e.outputs)}
        stored = [(full, path) for full, path in self.tables(self.rows()) if path]
        assert len(stored) == 3
        for full, path in stored:
            assert by_location[path] == f"unity-catalog/{full}"

    def test_its_job_is_the_job_the_events_name_in_environment_properties(self):
        # The rows of the tables name the job in the capture by its Databricks job id.
        # The other four are the export notebook reading the tag views into paths.
        events = TestTheDatabricksCapture.events()
        jobs = {
            str(props.get("spark.databricks.job.id"))
            for e in events
            for props in [
                (e.run.facets.get("environment-properties") or {}).get("environment-properties")
                or {}
            ]
            if props.get("spark.databricks.job.id")
        }
        tables = [r for r in self.rows() if "TABLE" in (r.get("source_type"), r.get("target_type"))]
        assert len(tables) == 5
        assert {r["entity_id"] for r in tables} <= jobs
        views = [r for r in self.rows() if r not in tables]
        assert {r["source_table_full_name"] for r in views} == {
            "qedro_ws.information_schema.column_tags",
            "qedro_ws.information_schema.table_tags",
        }


class TestTheLabsSparkJob:
    """`tests/fixtures/qedro-lab-spark-4.1`: Spark under Airflow writing Iceberg tables
    through a REST catalog, two days of qedro-lab's fortnight (qedro-lab#8).

    The naming from #67 again, from a catalog that is not Databricks' and with no
    cloud account: openlineage-spark 1.55.0 names each Iceberg table by its S3 path
    and gives `http://iceberg-rest:8181` + `acme.<table>` in `symlinks`.
    """

    CATALOG = "http://iceberg-rest:8181"

    @staticmethod
    def events():
        from qedro.sources import read_dir

        events, report = read_dir(Path("tests/fixtures/qedro-lab-spark-4.1"))
        assert (report.events, report.skipped_records) == (130, 0)
        assert report.clean, report.reasons()
        return events

    def record(self):
        return build(self.events(), config=config.parse("controller: ACME GmbH\n"),
                     vocabulary=vocabulary.load())  # fmt: skip

    def test_each_iceberg_table_is_named_by_the_catalog(self):
        spark = [a for a in self.record().activities if a.name.startswith("acme_orders_lakehouse.")]
        assert {d for a in spark for d in a.outputs} == {
            f"{self.CATALOG}/acme.orders",
            f"{self.CATALOG}/acme.orders_daily",
        }
        assert "file:///warehouse/raw/orders.csv" in {d for a in spark for d in a.inputs}

    def test_the_spark_application_sits_under_the_airflow_task(self):
        record = self.record()
        assert {"acme/acme_daily.orders_lakehouse", "acme/acme_orders_lakehouse"} <= set(
            record.scope.parents
        )
        application = [e for e in self.events() if e.job.key == "acme/acme_orders_lakehouse"]
        named = {(e.run_facet("parent") or {}).get("job", {}).get("name") for e in application}
        assert named == {"acme_daily.orders_lakehouse"}

    def test_a_table_is_found_by_the_name_a_person_types(self):
        assert provenance.resolve(self.events(), "acme.orders_daily") == [
            f"{self.CATALOG}/acme.orders_daily"
        ]
