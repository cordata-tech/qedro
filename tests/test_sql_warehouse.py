"""A Databricks SQL warehouse's own history, as lineage beside `dbt-ol`'s (#76).

`tests/fixtures/databricks-sql-warehouse` holds the events `dbt-ol` sent for qedro-lab's
seeds, models and tests, and the events warehouse-lineage wrote from the warehouse's
history for the rest of the afternoon: the seed loads `dbt-ol` does not report, and what a
team ran in the SQL editor. These tests hold the record to treating the two as one body of
lineage: the same table is one dataset whichever producer named it, and the same work is
one activity.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from qedro import config, erasure, vocabulary
from qedro.ropa import build
from qedro.sources import read_dir

CAPTURE = Path("tests/fixtures/databricks-sql-warehouse")
HOST = "databricks://dbc-00000000-0000.cloud.databricks.com"
CONFIG = config.parse("controller: ACME GmbH\n")
#: After the dbt run and before the SQL editor's work.
BETWEEN = datetime(2026, 12, 9, 18, 11, 50, tzinfo=UTC)


def table(name: str) -> str:
    return f"unity-catalog/workspace.{name}"


def events():
    found, report = read_dir(CAPTURE)
    assert (report.events, report.skipped_records) == (28, 0)
    assert report.clean, report.reasons()
    return found


def record():
    return build(events(), config=CONFIG, vocabulary=vocabulary.load())


def activity(name: str):
    [found] = [a for a in record().activities if a.name == name]
    return found


def test_each_dbt_model_is_one_activity_although_both_producers_saw_it():
    # The history holds every statement dbt ran; warehouse-lineage left out what dbt-ol
    # reported, crm_customers by its invocation since dbt-ol gave the wrong statement id.
    # Only the SQL editor's table is written by several statements: build, MERGE, DELETE.
    writers = Counter(o for a in record().activities for o in a.outputs)
    assert {t: n for t, n in writers.items() if n > 1} == {table("bi.revenue_by_customer"): 3}
    for model in ("billing_invoices", "crm_consent_state", "crm_customer_segments",
                  "crm_customers"):  # fmt: skip
        assert writers[table(f"acme.{model}")] == 1


def test_a_statement_from_the_sql_editor_reads_the_tables_the_dbt_models_wrote():
    built = activity("qedro#76 revenue_by_customer")
    assert built.namespace == HOST
    assert built.inputs == (table("acme.billing_invoices"), table("acme.crm_customers"))
    assert built.outputs == (table("bi.revenue_by_customer"),)
    models = {o for a in record().activities if a.namespace == "acme" for o in a.outputs}
    assert set(built.inputs) <= models


def test_a_read_through_the_view_writes_nothing():
    read = activity("qedro#76 dashboard_read")
    assert read.inputs == (table("bi.revenue_by_customer"), table("bi.top_customers"))
    assert read.outputs == ()


def test_the_seed_loads_dbt_ol_does_not_report_come_from_the_history():
    seeds = {a.name: a.outputs for a in record().activities if a.name.startswith("dbt.seed.")}
    assert seeds == {
        "dbt.seed.consent_events": (table("raw.consent_events"),),
        "dbt.seed.customers": (table("raw.customers"),),
        "dbt.seed.orders": (table("raw.orders"),),
    }


class TestAnErasureAcrossBothProducers:
    def erased(self):
        return erasure.build(events(), dataset=table("raw.customers"), config=CONFIG, since=BETWEEN)

    def test_the_chain_runs_through_dbt_s_models_into_the_sql_editor_s_tables(self):
        parents = {d.dataset: d.parent for d in self.erased().descendants}
        assert parents == {
            table("acme.crm_customers"): table("raw.customers"),
            table("acme.billing_invoices"): table("acme.crm_customers"),
            table("acme.crm_customer_segments"): table("acme.crm_customers"),
            table("bi.revenue_by_customer"): table("acme.crm_customers"),
            table("bi.top_customers"): table("bi.revenue_by_customer"),
        }

    def test_erasing_the_sql_editor_s_table_takes_its_instant_from_the_delete(self):
        # #36: the history recorded the DELETE, and warehouse-lineage reported it as a
        # run with jobType DELETE, so the instant is evidence rather than typed.
        record = erasure.build(
            events(), dataset=table("bi.revenue_by_customer"), config=CONFIG, since=BETWEEN
        )
        tombstone = record.tombstone
        assert (tombstone.state, tombstone.evidenced) == ("DELETE", True)
        assert tombstone.at == datetime(2026, 12, 9, 18, 12, 1, 175000, tzinfo=UTC)
        assert tombstone.job == f"{HOST}/qedro#76 erasure"
        assert tombstone.producer.startswith("https://github.com/cordata-tech/warehouse-lineage/")
        # #93: the view over the table is reached through it, though nothing rewrote it.
        [view] = record.descendants
        assert view.dataset == table("bi.top_customers")
        assert (view.how, view.reached_through) == ("", (table("bi.revenue_by_customer"),))
        assert not any("not been written" in r for r in record.completeness.reasons)

    def test_the_view_keeps_no_earlier_versions_and_the_tables_do(self):
        history = dict(self.erased().scope.history)
        assert table("bi.top_customers") not in history
        assert history[table("bi.revenue_by_customer")] == "delta"
