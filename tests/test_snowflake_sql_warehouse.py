"""Snowflake's own history, as lineage beside `dbt-ol`'s (#76).

`tests/fixtures/snowflake-sql-warehouse` holds the events `dbt-ol` sent for qedro-lab's
seeds, models and tests on a Snowflake account, and the events warehouse-lineage wrote
from that account's `ACCESS_HISTORY` for the rest of the morning: the seed loads `dbt-ol`
does not report, and what a team ran in a worksheet. It is the work of
`tests/fixtures/databricks-sql-warehouse`, statement for statement, and these tests hold
the record to the same results: the same table is one dataset whichever producer named
it, although `dbt-ol` spells it `ACME_PROBE.acme.crm_customers` and Snowflake
`ACME_PROBE.ACME.CRM_CUSTOMERS` (#85), and the same work is one activity.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from qedro import config, erasure, provenance, vocabulary
from qedro.ropa import build
from qedro.sources import read_dir

CAPTURE = Path("tests/fixtures/snowflake-sql-warehouse")
NAMESPACE = "snowflake://ACMEORG-AC00000"
CONFIG = config.parse("controller: ACME GmbH\n")
#: After the dbt run and before the worksheet's work.
BETWEEN = datetime(2026, 12, 12, 10, 22, 30, tzinfo=UTC)


def table(name: str) -> str:
    """A table's key, in Snowflake's case (#85)."""
    return f"{NAMESPACE}/ACME_PROBE.{name.upper()}"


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


def test_each_dbt_model_is_one_activity_although_both_producers_saw_it():
    # ACCESS_HISTORY holds every statement dbt ran; warehouse-lineage left out what
    # dbt-ol reported. Only the worksheet's table is written by several statements.
    writers = Counter(o for a in record().activities for o in a.outputs)
    assert {t: n for t, n in writers.items() if n > 1} == {table("bi.revenue_by_customer"): 3}
    for model in ("billing_invoices", "crm_consent_state", "crm_customer_segments",
                  "crm_customers"):  # fmt: skip
        assert writers[table(f"acme.{model}")] == 1


def test_a_statement_from_a_worksheet_reads_the_tables_the_dbt_models_wrote():
    built = activity("qedro#76 revenue_by_customer")
    assert built.namespace == NAMESPACE
    assert built.inputs == (table("acme.billing_invoices"), table("acme.crm_customers"))
    assert built.outputs == (table("bi.revenue_by_customer"),)
    models = {o for a in record().activities if a.namespace == "acme" for o in a.outputs}
    assert set(built.inputs) <= models


def test_a_read_through_the_view_writes_nothing():
    read = activity("qedro#76 dashboard_read")
    assert read.inputs == (table("bi.revenue_by_customer"), table("bi.top_customers"))
    assert read.outputs == ()


def test_the_erasure_writes_the_table_and_reads_nothing():
    deleted = activity("qedro#76 erasure")
    assert deleted.inputs == ()
    assert deleted.outputs == (table("bi.revenue_by_customer"),)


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

    def test_the_chain_runs_through_dbt_s_models_into_the_worksheet_s_tables(self):
        parents = {d.dataset: d.parent for d in self.erased().descendants}
        assert parents == {
            table("acme.crm_customers"): table("raw.customers"),
            table("acme.billing_invoices"): table("acme.crm_customers"),
            table("acme.crm_customer_segments"): table("acme.crm_customers"),
            table("bi.revenue_by_customer"): table("acme.crm_customers"),
            table("bi.top_customers"): table("bi.revenue_by_customer"),
        }

    def test_erasing_the_worksheet_s_table_takes_its_instant_from_the_delete(self):
        # #36, as on Databricks: ACCESS_HISTORY recorded the DELETE, and
        # warehouse-lineage reported it as a run with jobType DELETE.
        record = erasure.build(
            events(), dataset=table("bi.revenue_by_customer"), config=CONFIG, since=BETWEEN
        )
        tombstone = record.tombstone
        assert (tombstone.state, tombstone.evidenced) == ("DELETE", True)
        assert tombstone.at == datetime(2026, 12, 12, 10, 23, 6, 741000, tzinfo=UTC)
        assert tombstone.job == f"{NAMESPACE}/qedro#76 erasure"
        # #93, as on Databricks: the view over the table is reached through it.
        [view] = record.descendants
        assert view.dataset == table("bi.top_customers")
        assert (view.how, view.reached_through) == ("", (table("bi.revenue_by_customer"),))
        assert not any("not been written" in r for r in record.completeness.reasons)

    def test_the_view_keeps_no_earlier_versions_and_the_table_keeps_them_in_time_travel(self):
        history = dict(self.erased().scope.history)
        assert table("bi.top_customers") not in history
        assert history[table("bi.revenue_by_customer")] == "snowflake"


def test_a_table_both_producers_named_resolves_to_one_dataset():
    # dbt-ol sent `ACME_PROBE.raw.customers` and warehouse-lineage
    # `ACME_PROBE.RAW.CUSTOMERS`; whichever is typed, there is one table to erase.
    for typed in ("ACME_PROBE.raw.customers", "ACME_PROBE.RAW.CUSTOMERS", "raw.customers"):
        assert provenance.resolve(events(), typed) == [table("raw.customers")], typed
