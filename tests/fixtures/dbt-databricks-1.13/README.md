Real OpenLineage from dbt on Databricks, not hand-written (#77).

`events.jsonl` is three `dbt-ol` commands, `seed`, `run` and `test`, captured on
2026-12-01 against a Databricks Free Edition workspace's serverless SQL warehouse, with
dbt-core 1.12.6, dbt-databricks 1.13.0 and openlineage-dbt 1.55.0 and the client's file
transport, one event per file, joined here into one line each in file-name order. The
project, its seeds and the run script are in `cordata/databricks-dbt-probe`: qedro-lab's
four models unchanged, its day-1 raw data as seeds, two dbt tests on `crm_customers`,
and Unity Catalog tags on that table set through `databricks_tags`.

**What was replaced:** the workspace host, in every dataset namespace, `dataSource` and
`externalQuery` facet, by `dbc-00000000-0000.cloud.databricks.com`. Nothing else
identified the workspace or the person, and nothing else was changed or removed. Run ids
and the warehouse's query ids are left as captured.

16 events: 8 START, 8 COMPLETE. What it shows:

- **Tables are named `databricks://<host>` + `catalog.schema.table`**, with no
  `symlinks` facet. openlineage-spark on the same platform names a table by its storage
  path with `unity-catalog` + `catalog.schema.table` as a symlink
  (`tests/fixtures/databricks-15.4`), so a table both write is two datasets in qedro,
  which differ only in the namespace.
- **Jobs are dbt nodes**, named `catalog.schema.project.model` in the namespace
  `OPENLINEAGE_NAMESPACE` gave (`acme`), each with a `parent` run facet naming the
  command's run, `dbt-run-acme`, and `externalQuery` naming the warehouse's query id.
- **`dbt seed` emits only the parent's two events**, no job writing the seeded tables,
  so `workspace.raw.*` appear only as inputs.
- **The tests arrive as `dataQualityAssertions`** on `crm_customers`, as a dataset facet
  and as an input facet, three assertions that held.
- **Nothing says the tables are Delta.** No facet names a storage layer or a file
  format, so an erasure record cannot tell that each table keeps earlier versions
  readable, which Spark's events on the same platform do say.
- **The Unity Catalog tags dbt set are not in the events**; no `tags` facet is sent.
- **A dbt command that fails before it writes `run_results.json` emits nothing**: the
  first attempt, refused by a read-only token, left no event at all.
