"""BigQuery's own history, as lineage beside `dbt-ol`'s (#76, #95).

`tests/fixtures/bigquery-sql-warehouse` holds the events `dbt-ol` sent for qedro-lab's
seeds, models and tests in a BigQuery project, and the events warehouse-lineage wrote
from that project's `INFORMATION_SCHEMA.JOBS` for the rest of the evening: the seed loads
`dbt-ol` does not report, what a team ran in BigQuery Studio, two scheduled queries, and
a `DELETE`. It is the work of the Snowflake and Databricks captures, statement for
statement, with the scheduled queries added; both producers name a table
`project.dataset.table` in namespace `bigquery`, so they meet without translation.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from qedro import config, erasure, render, vocabulary
from qedro.ropa import build
from qedro.sources import read_dir

CAPTURE = Path("tests/fixtures/bigquery-sql-warehouse")
CONFIG = config.parse("controller: ACME GmbH\n")
#: After the scheduled queries and before the DELETE.
BEFORE_DELETE = datetime(2026, 12, 14, 19, 8, tzinfo=UTC)


def table(name: str) -> str:
    return f"bigquery/acme-probe.{name}"


def events():
    found, report = read_dir(CAPTURE)
    assert (report.events, report.skipped_records) == (37, 0)
    assert report.clean, report.reasons()
    return found


def record():
    return build(events(), config=CONFIG, vocabulary=vocabulary.load())


def activity(name: str):
    [found] = [a for a in record().activities if a.name == name]
    return found


def erased():
    return erasure.build(
        events(), dataset=table("bi.revenue_by_customer"), config=CONFIG, since=BEFORE_DELETE
    )


def test_each_dbt_model_is_one_activity_although_both_producers_saw_it():
    writers = Counter(o for a in record().activities for o in a.outputs)
    assert {t: n for t, n in writers.items() if n > 1} == {table("bi.revenue_by_customer"): 3}
    for model in ("billing_invoices", "crm_consent_state", "crm_customer_segments",
                  "crm_customers"):  # fmt: skip
        assert writers[table(f"acme.{model}")] == 1


def test_a_statement_from_bigquery_studio_reads_the_tables_the_dbt_models_wrote():
    built = activity("qedro#76 revenue_by_customer")
    assert built.inputs == (table("acme.billing_invoices"), table("acme.crm_customers"))
    assert built.outputs == (table("bi.revenue_by_customer"),)
    models = {o for a in record().activities if a.namespace == "acme" for o in a.outputs}
    assert set(built.inputs) <= models


def test_a_scheduled_query_is_an_activity_writing_its_destination():
    snapshot = activity("qedro#76 scheduled_revenue_snapshot")
    assert snapshot.inputs == (table("bi.revenue_by_customer"),)
    assert snapshot.outputs == (table("bi.revenue_snapshot"),)


class TestTheErasureOfATableInBigQuery:
    def test_the_instant_is_the_delete_and_the_view_is_reached_through_the_table(self):
        found = erased()
        tombstone = found.tombstone
        assert (tombstone.state, tombstone.evidenced) == ("DELETE", True)
        assert tombstone.at == datetime(2026, 12, 14, 19, 8, 44, 155000, tzinfo=UTC)
        assert tombstone.job == "bigquery/qedro#76 erasure"
        by_key = {d.dataset: d for d in found.descendants}
        view = by_key[table("bi.top_customers")]
        assert view.reached_through == (table("bi.revenue_by_customer"),)

    def test_a_copy_a_scheduled_query_took_before_the_delete_is_not_reached(self):
        # The snapshot ran 80 seconds before the DELETE and not again.
        found = erased()
        assert [d.dataset for d in found.descendants if not d.reached] == [
            table("bi.revenue_snapshot")
        ]
        assert not found.complete


class TestTheHistoryOfATableInBigQuery:
    """BigQuery keeps a table's changed or deleted data readable through time travel,
    two to seven days as its dataset or project sets it, then seven days of fail-safe,
    and no event says the window (#95)."""

    def test_the_erased_table_is_counted_as_keeping_history(self):
        # The snapshot the erasure did not reach is a gap already, and not counted again.
        found = erased()
        assert dict(found.scope.history) == {table("bi.revenue_by_customer"): "bigquery"}
        assert found.scope.history_assumed == (table("bi.revenue_by_customer"),)

    def test_the_view_keeps_no_earlier_versions(self):
        # warehouse-lineage marks it with the standard datasetType facet.
        assert table("bi.top_customers") not in dict(erased().scope.history)

    def test_the_reason_names_time_travel_and_fail_safe(self):
        [reason] = [r for r in erased().completeness.reasons if "earlier versions" in r]
        assert "No event says how long BigQuery keeps its earlier versions" in reason
        assert "two to seven days" in reason
        assert "fail-safe keeps deleted data for seven days after that" in reason
        assert "Snowflake" not in reason and "Delta" not in reason

    def test_the_json_marks_each_as_assumed(self):
        document = json.loads(render.FORMATS["json"](erased()))
        assert {(h["format"], h["assumed"]) for h in document["scope"]["history"]} == {
            ("bigquery", True)
        }

    def test_the_mark_is_withheld_for_time_travel_when_every_descendant_is_rewritten(self):
        # Without the snapshot, the record would otherwise have nothing to withhold for.
        found = erasure.build(
            [e for e in events() if not any(o.key == table("bi.revenue_snapshot")
                                            for o in e.outputs)],
            dataset=table("bi.revenue_by_customer"), config=CONFIG, since=BEFORE_DELETE,
        )  # fmt: skip
        assert all(d.reached for d in found.descendants)
        assert not found.complete
        assert any("BigQuery keeps" in r for r in found.completeness.reasons)
