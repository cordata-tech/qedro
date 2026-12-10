# A Databricks SQL warehouse: `dbt-ol`'s events beside lineage rebuilt from its history

One afternoon's work in a Databricks Free Edition workspace, on 2026-12-09, for #76: part
of it reported by `dbt-ol` as it ran, the rest only in the warehouse's own history, which
[warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage) turned into
OpenLineage events. Not hand-written.

**What ran**, on the workspace's serverless SQL warehouse: qedro-lab's three seeds and
four models, built and tested by `dbt-ol` 1.55.0 with dbt-core 1.12.6 and
dbt-databricks 1.13.0; then, through the Databricks SQL connector, what a team does in
the SQL editor, each statement starting with a `-- qedro#76 <name>` comment: a table
`bi.revenue_by_customer` built from two of the models, a `MERGE` refreshing it, a view
`bi.top_customers` over it, a read of the view, a read of `raw.customers`, and a
`DELETE` of one customer from the table.

- `dbt-ol-events.jsonl`: the 16 events `dbt-ol` wrote for the seed, run and test.
- `warehouse-lineage.jsonl`: 12 events, written by warehouse-lineage at commit
  `3e184bd3` from the export of `system.access.table_lineage` and
  `system.query.history` in that repository's `tests/fixtures/databricks-sql-warehouse`:

  ```console
  $ python -m warehouse_lineage databricks table_lineage.jsonl \
      --host dbc-00000000-0000.cloud.databricks.com \
      --query-history query_history.jsonl --reported dbt-ol-events.jsonl \
      --out warehouse-lineage.jsonl
  12 runs written; 11 left out as already reported; 0 rows naming something other than a table or view left out
  ```

  The 11 left out are the work `dbt-ol` reported: its models and tests, matched by
  statement id and by dbt invocation. The 12 are the six seed loads, which `dbt-ol`
  does not report, and the six statements from the SQL editor.

**What was replaced** in the export, with the stand-ins qedro's Databricks fixtures use:
the user's email by `erika.mustermann@acme.example`, the workspace host by
`dbc-00000000-0000.cloud.databricks.com`, and the workspace, account and metastore ids.
The events carry no user. The seed data's customers are qedro-lab's fictitious ones.

**What it shows**, each asserted in `tests/test_sql_warehouse.py`: both producers name a
table the same way, so a statement from the SQL editor reads the tables the dbt models
wrote and the chain from `raw.customers` runs through both; each model is one activity,
not one from each producer; a read of the view writes nothing; and the view, which the
converter marks with the standard `datasetType` facet, keeps no earlier versions of an
erased customer's rows.
