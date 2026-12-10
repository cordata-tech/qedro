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


SINCE = "2026-12-01T19:21:00+00:00"


def erased(found=None, dataset="raw.customers"):
    from datetime import datetime

    return erasure.build(
        events() if found is None else found,
        dataset=table(dataset),
        config=CONFIG,
        since=datetime.fromisoformat(SINCE),
    )


def write(name: str, *, reads=(), facets=None, run="r1", when="2026-12-01T19:22:00Z"):
    """A completed dbt-ol write on Databricks, with *facets* on what it writes."""
    from qedro.events import parse_event

    def named(n, f=None):
        return {"namespace": HOST, "name": f"workspace.{n}", "facets": f or {}}

    return parse_event({
        "eventType": "COMPLETE", "eventTime": when, "run": {"runId": run},
        "job": {"namespace": "acme", "name": f"workspace.{name}"},
        "inputs": [named(r) for r in reads], "outputs": [named(name, facets)],
    })  # fmt: skip


class TestTheHistoryOfATableDbtBuilds:
    """`dbt-ol` names no table format, and Unity Catalog makes a table Delta unless
    told otherwise, which keeps earlier versions readable (#80)."""

    def test_every_table_in_the_erasure_is_counted_as_keeping_history(self):
        record = erased()
        assert dict(record.scope.history) == {
            table("raw.customers"): "delta",
            table("acme.crm_customers"): "delta",
            table("acme.billing_invoices"): "delta",
            table("acme.crm_customer_segments"): "delta",
        }
        assert set(record.scope.history_assumed) == set(dict(record.scope.history))

    def test_the_reason_says_the_format_was_assumed_and_why(self):
        [reason] = [r for r in erased().completeness.reasons if "earlier versions" in r]
        assert "No event named their format, so they are counted as Delta" in reason
        assert "unless it is created as another" in reason

    def test_the_json_marks_each_format_as_assumed(self):
        import json

        document = json.loads(render.FORMATS["json"](erased()))
        assert {(h["format"], h["assumed"]) for h in document["scope"]["history"]} == {
            ("delta", True)
        }

    def test_a_format_an_event_names_is_stated_not_assumed(self):
        found = [
            write("raw.customers", facets={"storage": {"storageLayer": "delta"}}),
            write("acme.copy", reads=["raw.customers"], run="r2", when="2026-12-01T19:23:00Z"),
        ]
        record = erased(found)
        assert record.scope.history_assumed == (table("acme.copy"),)
        assert table("raw.customers") in dict(record.scope.history)

    def test_a_table_an_event_calls_parquet_is_not_assumed_to_keep_history(self):
        found = [
            write("raw.customers"),
            write("acme.copy", reads=["raw.customers"], run="r2", when="2026-12-01T19:23:00Z",
                  facets={"storage": {"storageLayer": "parquet"}}),
        ]  # fmt: skip
        assert table("acme.copy") not in dict(erased(found).scope.history)

    def test_a_dbt_view_stores_nothing_to_keep(self):
        view = {"dbt_model": {"config": {"materialized": "view"}}}
        found = [
            write("raw.customers"),
            write("acme.v", reads=["raw.customers"], facets=view, run="r2",
                  when="2026-12-01T19:23:00Z"),
        ]  # fmt: skip
        assert table("acme.v") not in dict(erased(found).scope.history)

    def test_a_view_the_standard_facet_names_stores_nothing_to_keep(self):
        # A view made outside dbt, such as one a warehouse's history names (#76), says
        # so in the `datasetType` facet; a materialised view stores rows and keeps them.
        def made(name, facet, run):
            return write(name, reads=["raw.customers"], facets={"datasetType": facet},
                         run=run, when="2026-12-01T19:23:00Z")  # fmt: skip

        found = [
            write("raw.customers"),
            made("bi.v", {"datasetType": "VIEW"}, "r2"),
            made("bi.mv", {"datasetType": "VIEW", "subType": "MATERIALIZED"}, "r3"),
        ]
        history = dict(erased(found).scope.history)
        assert table("bi.v") not in history
        assert history[table("bi.mv")] == "delta"

    def test_a_table_outside_unity_catalog_is_not_assumed_to(self):
        from qedro.events import parse_event

        def pg(name):
            return {"namespace": "postgres://db:5432", "name": f"acme.{name}", "facets": {}}

        found = [parse_event({
            "eventType": "COMPLETE", "eventTime": "2026-12-01T19:22:00Z", "run": {"runId": "r"},
            "job": {"namespace": "acme", "name": "copy"},
            "inputs": [pg("customers")], "outputs": [pg("copy")],
        })]  # fmt: skip
        from datetime import datetime

        record = erasure.build(
            found,
            dataset="postgres://db:5432/acme.customers",
            config=CONFIG,
            since=datetime.fromisoformat(SINCE),
        )
        assert record.scope.history == ()
