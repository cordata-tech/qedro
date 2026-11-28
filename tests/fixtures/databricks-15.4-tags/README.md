Real Unity Catalog tags, exported from the workspace `databricks-15.4` was captured in.

`table_tags.json` and `column_tags.json` are `information_schema.table_tags` and
`information_schema.column_tags` of catalog `qedro_ws`, limited to the schemas
`fraud_raw` and `fraud_curated`, as the fourth notebook of the captured job wrote them
on 2026-11-28 with Spark's JSON writer:

```python
spark.sql(
    f"SELECT * FROM `{catalog}`.information_schema.table_tags WHERE schema_name IN {schemas}"
).coalesce(1).write.mode("overwrite").json(target)
```

Each is the one `part-….json` file of that run's output directory, renamed; Spark's
`_SUCCESS`, `_started_…` and `_committed_…` markers are left out, as `--tags` passes
them over in a directory. Every run of the job exported the same rows. The rows name
only the catalog, schema, table, column and tag, so nothing was replaced or removed.

12 table tags on three tables — `data_category`, `subject_type`, `residency` and
`retention` on `fraud_raw.transactions`, `fraud_curated.transactions_scored` and
`fraud_curated.scores_checked` — and one column tag, `data_category: identification`
on `fraud_raw.transactions.iban`. `fraud_raw.device_events` carries none. The
OpenLineage events beside them carry no tags at all, which is why this export exists
(#71); `tests/test_tag_export.py` reads the two together.
