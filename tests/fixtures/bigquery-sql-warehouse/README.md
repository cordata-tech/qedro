# BigQuery: `dbt-ol`'s events beside lineage rebuilt from `INFORMATION_SCHEMA.JOBS`

One evening's work in a BigQuery project with billing enabled, EU multi-region, on
2026-12-14, for #76 and #95: part of it reported by `dbt-ol` as it ran, the rest only in
BigQuery's own job history, which
[warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage) turned into
OpenLineage events. It is the work of `snowflake-sql-warehouse` and
`databricks-sql-warehouse`, statement for statement, with two scheduled queries before
the erasure. Not hand-written.

**What ran:** qedro-lab's three seeds and four models, built and tested by `dbt-ol`
1.55.0 with dbt-core 1.12.7 and dbt-bigquery 1.12.4, every job as a service account;
then, through the BigQuery Python client, each statement starting with a
`-- qedro#76 <name>` comment: a table `bi.revenue_by_customer` built from two of the
models, a `MERGE` refreshing it, a view `bi.top_customers` over it, a read of the view,
and a `count(*)` of `raw.customers`. Then two scheduled queries, each run once by hand:
`bi.daily_revenue`, a `CREATE OR REPLACE TABLE` from `billing_invoices`, and
`bi.revenue_snapshot`, a copy of `revenue_by_customer`. Last, at 19:08:44 UTC, a
`DELETE` of one customer from `revenue_by_customer`, 80 seconds after the snapshot.

- `dbt-ol-events.jsonl`: the 26 events `dbt-ol` wrote for the seed, run, test and run.
- `warehouse-lineage.jsonl`: 11 events, written by warehouse-lineage at commit
  `48e1bc21`, which still reports itself as 0.2.0 in each event's `producer`, from the
  export of `JOBS_BY_PROJECT` in that repository's `tests/fixtures/bigquery-jobs`:

  ```console
  $ warehouse-lineage bigquery jobs.json --reported dbt-ol-events.jsonl --out warehouse-lineage.jsonl
  11 runs written; 11 left out as already reported; 2 query results kept in an anonymous table left out; 0 unfinished jobs left out
  ```

  The 11 left out are `dbt-ol`'s eight model builds, by job id, and its three tests, by
  invocation. The 11 written are the three seed loads, which `dbt-ol` does not report,
  the six statements and the two scheduled queries.

**What was replaced:** the project id, by `acme-probe`, as in the warehouse-lineage
fixture the events were converted from. The events carry no user. The seed data's
customers are qedro-lab's fictitious ones.

**What it shows**, each asserted in `tests/test_bigquery_sql_warehouse.py`: both
producers name a table `bigquery` + `project.dataset.table`, so a statement reads the
tables the dbt models wrote and each model is one activity; a scheduled query is an
activity writing its destination; the `DELETE` is the erasure's instant, the view is
reached through the table, and the snapshot is named as not written since; and the
erased table is counted as keeping earlier versions through time travel and fail-safe,
assumed, while the view keeps none (#95).
