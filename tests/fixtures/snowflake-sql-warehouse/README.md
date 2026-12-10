# Snowflake: `dbt-ol`'s events beside lineage rebuilt from `ACCESS_HISTORY`

One morning's work on a Snowflake trial account (Enterprise, AWS EU Zurich), on
2026-12-12, for #76: part of it reported by `dbt-ol` as it ran, the rest only in
Snowflake's own history, which
[warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage) turned into
OpenLineage events. It is the work of `databricks-sql-warehouse`, statement for
statement. Not hand-written.

**What ran:** qedro-lab's three seeds and four models, built and tested by `dbt-ol`
1.55.0 with dbt-core 1.12.7 and dbt-snowflake 1.12.5; then, through the Snowflake Python
connector, what a team does in a worksheet, each statement run with `QUERY_TAG` set to
`qedro#76 <name>`: a table `BI.REVENUE_BY_CUSTOMER` built from two of the models, a
`MERGE` refreshing it, a view `BI.TOP_CUSTOMERS` over it, a read of the view, a
`count(*)` of `RAW.CUSTOMERS`, and a `DELETE` of one customer from the table.

- `dbt-ol-events.jsonl`: the 26 events `dbt-ol` wrote for the seed, run, test and run.
- `warehouse-lineage.jsonl`: 11 events, written by warehouse-lineage at commit
  `5630ed14` from the export of `ACCESS_HISTORY` joined to `QUERY_HISTORY` in that
  repository's `tests/fixtures/snowflake-sql-warehouse`:

  ```console
  $ python -m warehouse_lineage snowflake access_history.json --account ACMEORG-AC00000 \
      --reported dbt-ol-events.jsonl --out warehouse-lineage.jsonl
  11 runs written; 15 left out as already reported; 15 objects other than a table or view left out
  ```

  The 15 left out are the work `dbt-ol` reported: its eight model builds by query id, its
  three tests by the invocation they ran in, and the four tag statements dbt runs after
  building `crm_customers`. The 11 are the six seed statements (a `CREATE TABLE` and an
  `INSERT` per seed), which `dbt-ol` does not report, and five of the worksheet's six
  statements: the `count(*)` left no row in `ACCESS_HISTORY`. The 15 objects are the
  schemas and tags dbt creates.

**What was replaced:** the account identifier, by `ACMEORG-AC00000`, as in
`dbt-snowflake-1.12`. The events carry no user. The seed data's customers are
qedro-lab's fictitious ones.

**What it shows**, each asserted in `tests/test_snowflake_sql_warehouse.py`: `dbt-ol`
spells a table `ACME_PROBE.acme.crm_customers` and Snowflake `ACME_PROBE.ACME.CRM_CUSTOMERS`,
and qedro keys both as one table (#85), so a statement from the worksheet reads the
tables the dbt models wrote and the chain from `RAW.CUSTOMERS` runs through both; each
model is one activity, not one from each producer; a read of the view and the `DELETE`
each read or write what they should and nothing else; and the view, which the converter
marks with the standard `datasetType` facet, keeps no earlier versions of an erased
customer's rows, where the table keeps them in Time Travel (#87).
