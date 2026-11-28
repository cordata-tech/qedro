Databricks' own lineage of the job in `databricks-15.4`, not hand-written.

`table_lineage.json` is the rows of `system.access.table_lineage` for catalog
`qedro_ws`, as the capture's fourth notebook exported them on 2026-11-28 with Spark's
JSON writer:

```python
spark.sql(f"SELECT * FROM system.access.table_lineage WHERE {in_catalog}").coalesce(1).write.mode(
    "overwrite"
).json(target)
```

where `in_catalog` matches the catalog on either side. Only the export written by the
job's last run held rows: the system table filled in after the runs, and its 9 rows
cover the first run, `1063064546310996`, whose events are in `databricks-15.4`, and a
separate job, `993959032269315`, that ran only the export notebook. `cordata/databricks-lineage-probe`'s
`scrub_lineage.py` wrote this file from that export.

**What was replaced**, with the stand-ins `databricks-15.4` uses, so a row still names
the storage paths the events do:
- the user's email, in `created_by`, by `erika.mustermann@acme.example`;
- the workspace id, in `workspace_id` and in the bucket and path of `source_path`, by
  `1111111111111111`;
- the account id by `00000000-0000-0000-0000-000000000001` and the metastore id by
  `00000000-0000-0000-0000-000000000002`, which only these rows carry.

Job, run, notebook, record and event ids and table UUIDs are left as captured; the
workspace no longer exists. Nothing else was changed or removed.

**What it shows:** each table is named by `source_table_full_name` and
`target_table_full_name` in three parts, `qedro_ws.fraud_raw.transactions`, which is
the name the events give it in the `symlinks` facet, and a source table's
`source_path` is the storage path the events name it by, which qedro keeps as the
dataset's location (#67). A row names the Databricks job by `entity_id`, the
`spark.databricks.job.id` of the events' `environment-properties` facet. Five rows are
the first run's reads and writes of the four tables. The other four are the export
notebook reading `information_schema.table_tags` and `column_tags`, which are views,
into paths: two in that run and two in the separate export job. `tests/test_dataset_names.py::TestTheLineageSystemTable` reads it beside the
events (#73). `system.access.column_lineage` held 42 rows in the same export; they are
kept in the probe and not here.
