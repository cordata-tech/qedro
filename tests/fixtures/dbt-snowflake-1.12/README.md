Real OpenLineage from dbt on Snowflake, not hand-written (#78).

`events.jsonl` is four `dbt-ol` commands, `seed`, `run`, `test` and `run` again,
captured on 2026-12-05 against a Snowflake trial account (Enterprise edition, AWS EU
Zurich), with dbt-core 1.12.7, dbt-snowflake 1.12.5 and openlineage-dbt 1.55.0 and the
client's file transport, one event per file, joined here into one line each in
file-name order. The project, its seeds and the scripts are in
`cordata/snowflake-dbt-probe`: qedro-lab's four models unchanged, its day-1 raw data as
seeds, two dbt tests on `crm_customers`, and object tags on that table and its `email`
column set by post-hooks. The account's own record of the same run is beside it in
`dbt-snowflake-1.12-account`.

**What was replaced:** the account identifier, `ORG-ACCOUNT`, in every dataset
namespace, `dataSource` and `externalQuery` facet, by `ACMEORG-AC00000`. The probe signed
in as a service user, `PROBE_USER`, so no person is named. Nothing else was changed or
removed; run ids and Snowflake's query ids are left as captured, and the trial account
has been closed.

26 events: 13 START, 13 COMPLETE. What it shows:

- **Tables are named `snowflake://<ORG-ACCOUNT>` + `DATABASE.schema.table`**: the
  database as the dbt profile spells it, the schema and table as dbt writes them, so
  `ACME_PROBE.acme.crm_customers`. Snowflake itself stores and returns
  `ACME_PROBE.ACME.CRM_CUSTOMERS`; qedro keys it that way, so `--dataset` finds it
  typed in any case (#85). No `symlinks`, `storage` or `catalog` facet.
- **Jobs are dbt nodes**, named `database.schema.project.model` in the namespace
  `OPENLINEAGE_NAMESPACE` gave (`acme`), each with a `parent` run facet naming the
  command's run, `dbt-run-acme`, and `externalQuery` naming Snowflake's query id, which
  is the `QUERY_ID` of the same statement in `ACCESS_HISTORY`.
- **The second `run` names every job and dataset exactly as the first did.**
- **`dbt seed` emits only the parent's two events**, as on Databricks, so
  `ACME_PROBE.raw.*` appear only as inputs.
- **The tests arrive as `dataQualityAssertions`** on `crm_customers`, as a dataset facet
  and as an input facet, three assertions that held.
- **Each model's output carries `outputStatistics`** with its row count, which the
  Databricks capture did not send, and `columnLineage` for every column; `schema` only on
  `crm_customers`, whose columns `sources.yml` declares.
- **Every table is transient** (`create or replace transient table`, dbt-snowflake's
  default), which nothing in the events says: Snowflake keeps a transient table's
  earlier versions for up to a day, so an erasure counts it as keeping them (#87).
- **The object tags are not in the events**; no `tags` facet is sent.
