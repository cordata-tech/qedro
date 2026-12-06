Real OpenLineage from an erasure on an open-source Delta table, not hand-written (#89,
qedro-lab#1).

`events.jsonl` is one run of `delta_probe.py` in `cordata/delta-oss-probe`, captured on
2026-12-06 inside qedro-lab's Airflow image: Spark 4.1.4 (`local[2]`), Delta Lake 4.4.1
(`delta-spark_4.1_2.13`, `delta-storage`), `openlineage-spark_2.13` 1.55.0 with the
Java client's file transport. Nothing was changed; the only machine-specific value is
the container's random host name.

The job makes `acme.customers`, 100 fictitious customers in one file, with deletion
vectors on and a one-second `delta.deletedFileRetentionDuration`, and reads it into
`acme.customer_report`; deletes `C0001`, then runs `VACUUM`, `REORG TABLE … APPLY
(PURGE)`, `VACUUM` again, and finally replaces the report. 47 events. The table's
history after each step is in `spark-delta-erasure-history`. What it shows:

- **Each table is named by its path** (`file` + `/probe/out/warehouse/acme.db/customers`)
  with a `symlinks` table identifier `file:/probe/out/warehouse` + `acme.customers`, so
  qedro keys it `file:/probe/out/warehouse/acme.customers`: a two-part name, since
  Spark's own catalog has no catalog level. A history export is named after that,
  `acme.customers.history.json`, not `spark_catalog.acme.customers`.
- **The format is stated:** the writes carry `storage.storageLayer: delta` and a
  `catalog` facet, so an erasure counts the tables as Delta without assuming it, unlike
  `dbt-ol` on Databricks (#80).
- **Open-source Delta writes the history Databricks does** (`databricks-delta-history`):
  the `DELETE` adds a deletion vector and removes no file, the `VACUUM` before the purge
  deletes 0 files, the `REORG` with `applyPurge` rewrites the file, and the `VACUUM`
  after it deletes 2. qedro's rule from #81 reads both the same.
- **A rebuild reports what it replaced:** the report's `CREATE OR REPLACE TABLE AS
  SELECT` recorded `numRemovedFiles 1` (from the probe's output; its history is not
  exported here). On Databricks this is still to capture (#83).

The first run of the probe, with three rows, deleted a customer alone in its file, and
Delta dropped the file instead of adding a deletion vector (`numRemovedFiles 1`,
`numDeletionVectorsAdded 0`); the probe now puts 100 rows in one file, so a `DELETE`
takes the path a real table usually does.
