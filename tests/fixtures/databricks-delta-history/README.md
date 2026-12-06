Real Delta table history from Databricks, not hand-written (#81).

Each file is `DESCRIBE HISTORY` of one table, as the Databricks SQL connector 4.4.0
returned it (`operationParameters` and `operationMetrics` as `[key, value]` pairs), saved
as JSON and named after the table, as `--table-history` reads it. Captured on 2026-12-01
and 2026-12-02 against a Databricks Free Edition workspace's serverless SQL warehouse
(`engineInfo` `Databricks-Runtime/19.15.x-aarch64-photon-scala2.13`) by
`history_probe.py` in `cordata/databricks-dbt-probe`.

**What was replaced:** the person who ran each operation, `userName` by
`erika.mustermann@acme.example` and `userId` by `22222222222222`. Nothing else
identified the workspace or the person; table ids and the warehouse's statement ids
(`queryHistoryStatementId`) are left as captured.

**What ran.** Two copies of the seeded `raw.customers`, `customers_dv` with
`delta.enableDeletionVectors = true` and `customers_nodv` with `false`, each with
`delta.deletedFileRetentionDuration = 'interval 1 seconds'` so `VACUUM` need not wait
seven days. One customer, `C0001`, was deleted from each, then `VACUUM` ran; on
`customers_dv`, `REORG TABLE … APPLY (PURGE)` and a second `VACUUM` followed. Each
directory is the history exported after that step:

| Directory | `customers_dv` | `customers_nodv` |
|---|---|---|
| `after-delete/` | `DELETE` added a deletion vector, removed no file | `DELETE` rewrote the file without the row |
| `after-vacuum/` | `VACUUM` deleted no file | `VACUUM` deleted the old file |
| `after-purge/` | `REORG` rewrote the file without the row | |
| `after-second-vacuum/` | `VACUUM` deleted the old file and the deletion vector | |

`dbt/` is the history of the seven tables `dbt-ol` captured in
`tests/fixtures/dbt-databricks-1.13` made, with nothing set on them: the seeds as
`CREATE TABLE` and `WRITE`, the models as `CREATE OR REPLACE TABLE AS SELECT`. All seven
have deletion vectors on, which Databricks set by default.

`dbt-rebuild/` is the same seven after a second `dbt-ol seed` and `run` on 2026-12-06
(#83), `run.sh` again then `history_probe.py dbt-tables dbt-rebuild`, the person
replaced as above. Each model's rebuild is a `CREATE OR REPLACE TABLE AS SELECT`
reporting the file it replaced, `numRemovedFiles 1`. Each seed's reload is a `CREATE OR
REPLACE TABLE` with no `operationMetrics` at all, then a `WRITE` into the new table
with `numRemovedFiles 0`: it drops every file the table had, and only the operation
says so.

**What it shows.** The row stays in the table's files after a `DELETE` with deletion
vectors, and after a `VACUUM` that ran before a purge; it is removed by the `VACUUM`
whose retention window passed the version that rewrote its file. Databricks refused
`VERSION AS OF 0` on both tables from the `DELETE` on
(`DELTA_UNSUPPORTED_TIME_TRAVEL_BEYOND_DELETED_FILE_RETENTION_DURATION`), while the
files were still there, so a refused time-travel read is not evidence that they are
gone.
