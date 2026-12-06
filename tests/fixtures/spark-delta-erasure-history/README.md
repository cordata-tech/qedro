`DESCRIBE HISTORY acme.customers` after each step of the run in `spark-delta-erasure`,
as Spark 4.1.4 with Delta Lake 4.4.1 returned it (`Row.asDict(recursive=True)`, the
timestamp as a string in the container's UTC), saved as JSON and named after the table
as qedro keys it, `acme.customers.history.json` (#89). Nothing was changed.

| Directory | What the newest version did |
|---|---|
| `after-create/` | `CREATE TABLE AS SELECT`, 100 rows in 1 file |
| `after-delete/` | `DELETE` of `C0001`: `numDeletionVectorsAdded 1`, `numRemovedFiles 0` |
| `after-vacuum/` | `VACUUM START` and `END`: `numFilesToDelete 0` |
| `after-purge/` | `REORG` with `applyPurge true`: `numRemovedFiles 1`, `numDeletionVectorsRemoved 1` |
| `after-second-vacuum/` | `VACUUM START` and `END`: `numDeletedFiles 2` |

With `--since 2026-12-06T10:19:20Z`, between the table's creation and the `DELETE`,
`qedro erasure --table-history` withholds the mark from `after-delete` to `after-purge`,
naming the missing purge and then the missing `VACUUM`, and says the files are gone from
`after-second-vacuum`.
