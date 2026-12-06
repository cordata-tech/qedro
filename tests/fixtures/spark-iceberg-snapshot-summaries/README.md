Real Iceberg table metadata, not hand-written: what each kind of write records in its
snapshot's `summary`, in each delete mode (#91).

Captured on 2026-12-08 by `instant_job.py` in `cordata/iceberg-lineage-probe`: Spark
4.1.4 (`local[2]`) with `iceberg-spark-runtime-4.1_2.13` 1.12.0, through
`apache/iceberg-rest-fixture` 1.10.1, files in moto 5.2.5's S3, on a fresh catalog.
Each `*.metadata.json` is a table's metadata as the REST catalog served it
(`GET /v1/namespaces/acme/tables/<table>`, the response's `metadata`) after the last
statement; nothing was expired, so it holds every snapshot. The only values not about
the tables are the catalog's `owner: root` and Spark's `app-id`.

Four tables, each made with six orders in one file and then given the same statements
in the same order: append 2 orders, `DELETE` 1, `UPDATE` 1, a `MERGE` that deletes 1, a
`MERGE` that updates 1 and inserts 1, `rewrite_data_files`, an `INSERT OVERWRITE` that
drops 1, and one that keeps every row.

| Table | Format | Deletes | Updates and merges |
|---|---|---|---|
| `orders_cow` | 2 | copy-on-write | copy-on-write |
| `orders_mor` | 2 | merge-on-read, position delete files | merge-on-read |
| `orders_dv` | 3 | merge-on-read, deletion vectors | merge-on-read |
| `orders_mixed` | 2 | merge-on-read | copy-on-write |

`statements.jsonl` says which statement made which snapshot, with the table's row count
before and after it, which is what `tests/test_table_metadata.py` checks qedro's count
against. It is JSON lines rather than `.json` so that `--table-metadata` given this
directory reads only the metadata.

What the summaries show:

- **The operation does not name the statement.** A copy-on-write `DELETE` commits an
  `overwrite`, as `UPDATE`, `MERGE` and `INSERT OVERWRITE` do; a merge-on-read `DELETE`
  and a merge-on-read `MERGE` that only deletes commit a `delete`; `rewrite_data_files`
  commits a `replace`.
- **A merge-on-read `UPDATE` replaces the table's delete file**, with
  `removed-position-deletes 1` and `added-position-deletes 2` beside `added-records 1`,
  so position deletes have to be counted net of those removed.
- **A compaction can leave position deletes behind on format 2.** On `orders_mor`,
  `rewrite_data_files` rewrote every data file and kept 3 of the 4 position deletes,
  which no longer point at any row; the next `INSERT OVERWRITE` removed them. On format
  3, `orders_dv`, the compaction removed the deletion vectors with their files.
- **A copy-on-write rewrite can take out rows already deleted.** On `orders_mixed`, the
  `UPDATE` rewrote the file holding the row the merge-on-read `DELETE` had marked:
  `deleted-records 3`, `added-records 2`, and the position delete stayed.

qedro's count (`tablemetadata.Snapshot.removed`) is therefore a lower bound. It equals
the rows the table lost for every snapshot here but two, which it counts low and never
high: the `INSERT OVERWRITE` after the compaction on `orders_mor`, and the copy-on-write
`MERGE` that deletes on `orders_mixed`, after the merge-on-read `DELETE`.
