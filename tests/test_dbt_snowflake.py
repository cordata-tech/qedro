"""dbt on Snowflake, as `dbt-ol` sends it and as Snowflake records it (#78).

`tests/fixtures/dbt-snowflake-1.12` is qedro-lab's four models run twice with dbt-core
1.12.7, dbt-snowflake 1.12.5 and openlineage-dbt 1.55.0 on a Snowflake trial account.
`dbt-ol` names a table `snowflake://<ORG-ACCOUNT>` + `DATABASE.schema.table`, the
database as the profile spells it and the rest as dbt writes it, where Snowflake keeps
`DATABASE.SCHEMA.TABLE`. `tests/fixtures/dbt-snowflake-1.12-account` is Snowflake's own
record of the same run: its tag views and `ACCESS_HISTORY`.

The tests hold every projection to the capture as it stands. Two are expected to fail
until their issue is closed, strictly, so the day one passes it says so: a name typed as
Snowflake shows it (#85), and Snowflake's tag export (#86).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from qedro import config, erasure, provenance, quality, tagexport, vocabulary
from qedro.ropa import build
from qedro.sources import read_dir

CAPTURE = Path("tests/fixtures/dbt-snowflake-1.12")
ACCOUNT_RECORD = Path("tests/fixtures/dbt-snowflake-1.12-account")
NAMESPACE = "snowflake://ACMEORG-AC00000"
CONFIG = config.parse("controller: ACME GmbH\n")
MODELS = ("billing_invoices", "crm_consent_state", "crm_customer_segments", "crm_customers")


def table(name: str) -> str:
    return f"{NAMESPACE}/ACME_PROBE.{name}"


def events():
    found, report = read_dir(CAPTURE)
    assert (report.events, report.skipped_records) == (26, 0)
    assert report.clean, report.reasons()
    return found


def exported(name: str) -> list[dict]:
    return json.loads((ACCOUNT_RECORD / name).read_text())


class TestWhatDbtOlSends:
    def test_a_table_is_named_with_the_case_dbt_wrote_it_in(self):
        written = {(d.namespace, d.name) for e in events() for d in e.outputs}
        assert written == {(NAMESPACE, f"ACME_PROBE.acme.{m}") for m in MODELS}

    def test_two_runs_name_every_job_and_dataset_the_same_way(self):
        def named(run_events):
            return {(e.job.name, tuple(d.key for d in (*e.inputs, *e.outputs))) for e in run_events}

        by_parent: dict[str, list] = {}
        for e in events():
            parent = (e.run_facet("parent") or {}).get("run", {}).get("runId")
            if parent and e.job.name.endswith(MODELS):
                by_parent.setdefault(parent, []).append(e)
        first, second = by_parent.values()
        assert named(first) == named(second)


class TestTheArt30Record:
    def test_each_model_is_an_activity_writing_its_table(self):
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        writers = {a.name: a.outputs for a in record.activities if a.outputs}
        assert writers == {f"ACME_PROBE.acme.acme.{m}": (table(f"acme.{m}"),) for m in MODELS}

    def test_the_dbt_tests_are_an_activity_that_reads_the_table_it_checks(self):
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        [checks] = [a for a in record.activities if not a.outputs]
        assert (checks.name, checks.inputs) == (
            "ACME_PROBE.acme.acme.crm_customers.test",
            (table("acme.crm_customers"),),
        )

    def test_the_dbt_commands_are_one_parent_and_not_an_activity(self):
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load())
        assert record.scope.parents == ("acme/dbt-run-acme",)

    @pytest.mark.xfail(strict=True, reason="#86: --tags reads no Snowflake export yet")
    def test_snowflakes_own_tag_export_classifies_the_table(self):
        tags = tagexport.load([str(ACCOUNT_RECORD / "tags" / "information_schema.json")])
        record = build(events(), config=CONFIG, vocabulary=vocabulary.load(), tags=tags)
        [customers] = [a for a in record.activities if a.name.endswith(".crm_customers")]
        assert table("acme.crm_customers") not in customers.unclassified


class TestTheOtherProjections:
    @pytest.mark.parametrize("typed", ["ACME_PROBE.acme.crm_customers", "crm_customers"])
    def test_the_name_dbt_ol_sent_or_the_bare_table_finds_it(self, typed):
        assert provenance.resolve(events(), typed) == [table("acme.crm_customers")]

    @pytest.mark.xfail(strict=True, reason="#85: names are matched with dbt's case")
    def test_the_name_as_snowflake_shows_it_finds_the_table(self):
        assert provenance.resolve(events(), "ACME_PROBE.ACME.CRM_CUSTOMERS") != []

    def test_the_provenance_chain_runs_back_to_the_seeded_tables(self):
        chain = provenance.build(
            events(), dataset=table("acme.crm_customer_segments"), config=CONFIG
        )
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

    def test_an_erasure_from_a_seeded_table_reaches_every_model_built_on_it_twice(self):
        record = erasure.build(
            events(),
            dataset=table("raw.customers"),
            config=CONFIG,
            since=datetime(2026, 12, 5, 18, 44, tzinfo=UTC),
        )
        assert {d.dataset: d.runs_since for d in record.descendants} == {
            table("acme.crm_customers"): 2,
            table("acme.billing_invoices"): 2,
            table("acme.crm_customer_segments"): 2,
        }


class TestWhatSnowflakeRecordedOfTheSameRun:
    """The account's own views, for #76 and #86: what they name and how they join."""

    def test_each_model_build_is_the_query_dbt_ol_names(self):
        history = {q["QUERY_ID"]: q for q in exported("access_history.json")}
        joined = []
        for e in events():
            facet = e.run_facet("externalQuery") or {}
            if e.event_type == "COMPLETE" and facet.get("externalQueryId"):
                query = history[facet["externalQueryId"]]
                joined.append(
                    ([d.name.upper() for d in e.outputs],
                     [o["objectName"] for o in query["OBJECTS_MODIFIED"]])
                )  # fmt: skip
        assert len(joined) == 8
        assert all(sent == recorded for sent, recorded in joined)

    def test_snowflake_names_every_object_upper_case(self):
        names = {
            o["objectName"]
            for q in exported("access_history.json")
            for key in ("BASE_OBJECTS_ACCESSED", "OBJECTS_MODIFIED")
            for o in q[key] or []
        }
        assert names == {n.upper() for n in names}
        assert "ACME_PROBE.ACME.CRM_CUSTOMERS" in names

    def test_it_records_the_seed_loads_that_dbt_ol_does_not_send(self):
        loads = [q for q in exported("access_history.json") if q["QUERY_TYPE"] == "INSERT"]
        assert sorted(o["objectName"] for q in loads for o in q["OBJECTS_MODIFIED"]) == [
            "ACME_PROBE.RAW.CONSENT_EVENTS",
            "ACME_PROBE.RAW.CUSTOMERS",
            "ACME_PROBE.RAW.ORDERS",
        ]
        seeded = {d.name.upper() for e in events() for d in e.outputs}
        assert not seeded & {"ACME_PROBE.RAW.CUSTOMERS"}

    def test_the_column_functions_repeat_a_table_tag_on_every_column(self):
        rows = exported("tags/information_schema.json")
        methods = sorted((r["DOMAIN"], r["APPLY_METHOD"]) for r in rows)
        assert methods.count(("COLUMN", "INHERITED")) == 11
        assert methods.count(("TABLE", "MANUAL")) == 2

    def test_the_account_view_keeps_the_tags_of_a_table_dbt_replaced(self):
        rows = exported("tags/account_usage.json")
        assert {r["APPLY_METHOD"] for r in rows} == {"MANUAL"}
        gone = [r for r in rows if r["OBJECT_DELETED"]]
        assert len(gone) == 2
        assert {r["OBJECT_ID"] for r in gone}.isdisjoint(
            {r["OBJECT_ID"] for r in rows if not r["OBJECT_DELETED"]}
        )
