"""dbt on Databricks, as `dbt-ol` sends it (#77).

`tests/fixtures/dbt-databricks-1.13` is qedro-lab's four models run with dbt-core 1.12.6,
dbt-databricks 1.13.0 and openlineage-dbt 1.55.0 on a Databricks SQL warehouse. `dbt-ol`
names a table `databricks://<host>` + `catalog.schema.table`, with no `symlinks` facet.
qedro keys it `unity-catalog/catalog.schema.table`, as it keys the same table from
openlineage-spark (#79), so these tests hold every projection to that name, and to a
person finding a table by the three-part name they know from the catalog.
"""

from __future__ import annotations

from pathlib import Path

from qedro import config, erasure, provenance, quality, render, tagexport, vocabulary
from qedro.ropa import build
from qedro.sources import read_dir

CAPTURE = Path("tests/fixtures/dbt-databricks-1.13")
HOST = "databricks://dbc-00000000-0000.cloud.databricks.com"
CONFIG = config.parse("controller: ACME GmbH\n")


def table(name: str) -> str:
    return f"unity-catalog/workspace.{name}"


def events():
    found, report = read_dir(CAPTURE)
    assert (report.events, report.skipped_records) == (16, 0)
    assert report.clean, report.reasons()
    return found


def test_the_key_drops_the_host_and_the_location_keeps_it():
    [written] = [d for e in events() for d in e.outputs if d.name.endswith("crm_customers")][:1]
    assert written.key == table("acme.crm_customers")
    assert written.location == f"{HOST}/workspace.acme.crm_customers"


class TestTheArt30Record:
    def test_each_model_is_an_activity_writing_its_table_by_the_catalog_name(self):
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        writers = {a.name: a.outputs for a in record.activities if a.outputs}
        assert writers == {
            f"workspace.acme.acme.{m}": (table(f"acme.{m}"),)
            for m in ("billing_invoices", "crm_consent_state", "crm_customer_segments",
                      "crm_customers")
        }  # fmt: skip

    def test_the_dbt_tests_are_an_activity_that_reads_the_table_it_checks(self):
        # A test reads the personal data it checks, so it is processing like any other.
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        [checks] = [a for a in record.activities if not a.outputs]
        assert (checks.name, checks.inputs) == (
            "workspace.acme.acme.crm_customers.test",
            (table("acme.crm_customers"),),
        )

    def test_the_dbt_command_is_a_parent_and_not_an_activity(self):
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        assert record.scope.parents == ("acme/dbt-run-acme",)

    def test_a_unity_catalog_tag_export_classifies_a_dbt_named_table(self, tmp_path):
        # Rows in the shape of information_schema.table_tags, as in
        # tests/fixtures/databricks-15.4-tags, for the tags dbt set on the table.
        (tmp_path / "table_tags.json").write_text(
            '{"catalog_name":"workspace","schema_name":"acme","table_name":"crm_customers",'
            '"tag_name":"data_category","tag_value":"contact"}\n'
        )
        tags = tagexport.load([str(tmp_path)])
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load(), tags=tags)
        [customers] = [a for a in record.activities if a.name.endswith(".crm_customers")]
        assert table("acme.crm_customers") not in customers.unclassified
        assert "contact (tag export)" in render.FORMATS["text"](record)


class TestTheOtherProjections:
    def test_a_typed_three_part_name_finds_the_table(self):
        assert provenance.resolve(events(), "workspace.acme.crm_customers") == [
            table("acme.crm_customers")
        ]

    def test_the_provenance_chain_runs_back_to_the_seeded_tables(self):
        found = events()
        chain = provenance.build(found, dataset=table("acme.crm_customer_segments"), config=CONFIG)
        reached = {s.dataset for s in chain.steps}
        assert {table("acme.billing_invoices"), table("acme.crm_customers")} <= reached

    def test_the_dbt_tests_are_the_assertion_history_of_their_table(self):
        history = quality.build(events(), config=CONFIG)
        [customers] = history.datasets
        assert customers.key == table("acme.crm_customers")
        assert sorted((e.assertion, e.column, e.failures) for e in customers.expectations) == [
            ("not_null", "customer_id", 0),
            ("not_null", "email", 0),
            ("unique", "customer_id", 0),
        ]

    def test_an_erasure_from_a_seeded_table_reaches_every_model_built_on_it(self):
        from datetime import UTC, datetime

        record = erasure.build(
            events(),
            dataset=table("raw.customers"),
            config=CONFIG,
            since=datetime(2026, 12, 1, 19, 21, tzinfo=UTC),
        )
        assert {d.dataset for d in record.descendants} == {
            table("acme.crm_customers"),
            table("acme.billing_invoices"),
            table("acme.crm_customer_segments"),
        }
        assert all(d.written for d in record.descendants)
