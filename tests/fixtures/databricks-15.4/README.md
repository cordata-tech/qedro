Real OpenLineage from Databricks, not hand-written.

`events.jsonl` is four runs of a Databricks job, captured on 2026-11-28 in a classic
workspace in eu-central-1 on Databricks Runtime 15.4 LTS (Spark 3.5.0, Scala 2.12), with
`openlineage-spark_2.12` 1.55.0 installed by a cluster init script and the file
transport on the driver. The job, its four notebooks, the init script and the commands
are in `cordata/databricks-lineage-probe`, whose `scrub.py` wrote this file.

**What was replaced:** values identifying the person who ran it and the workspace, each
consistently, so the events still join up:
- the user's email, in notebook paths, `user` and the cluster's `Creator` tag, by
  `erika.mustermann@acme.example`;
- their Databricks user id, by `22222222222222`;
- the workspace id, also the `orgId` and part of the storage bucket's name, by
  `1111111111111111`;
- the workspace host by `dbc-00000000-0000.cloud.databricks.com`.

Job and run ids, table UUIDs and private IP addresses are left as captured; the workspace
no longer exists. Nothing else was changed or removed.

**What ran:** the job is the demo's fraud pipeline as Unity Catalog tables in catalog
`qedro_ws`, on a single-node job cluster in dedicated access mode. One notebook writes
and tags `fraud_raw.transactions` and `fraud_raw.device_events`; one scores them into
`fraud_curated.transactions_scored` through the DataFrame API; one builds
`fraud_curated.scores_checked` with `CREATE OR REPLACE TABLE … AS SELECT`; a fourth
copies the events out. The first three runs used the listener's defaults. The fourth
set `spark.openlineage.appName` and `spark.openlineage.parentJobName` to `qedro-capture`
and `spark.openlineage.parentJobNamespace` to `databricks`, which renames its jobs
`qedro_capture.…` and names `databricks/qedro-capture` as the root parent.

132 events: 48 START, 32 RUNNING, 52 COMPLETE. What it shows:

- **Tables are named by where they are stored.** The namespace is `s3://` plus the
  storage bucket, and the name ends in the table's UUID. The three-part Unity Catalog
  name is only in the standard `symlinks` facet, as an identifier of type `TABLE`, which
  is what Qedro names the dataset by since #67. In the first run each table created by
  replacing it also names a staging location in its `RUNNING` events, under the same
  symlink.
- **Jobs are Spark actions.** They are named `<workspace host>.<action>.<output>`, each
  with a `parent` run facet naming the cluster's Spark application, `databricks_shell`.
  The Databricks job and notebook are named only in the `environment-properties` run
  facet on `RUNNING` events: `spark.databricks.job.id`, `spark.databricks.job.runId`,
  `spark.databricks.notebook.path`, the user and the cluster's name and tags.
- **Commands become jobs with no datasets:** setting the catalog, setting tags, creating
  a volume. Since #70 Qedro names them on the scope's `no datasets` line rather than
  listing them as activities, and withholds the mark until a rule says what they are.
- **Two `RUNNING` events in the same millisecond, with different content:** in the first
  run, one from the Spark job starting, carrying `environment-properties`, and one from
  the SQL execution, carrying the output. Until #69 Qedro's check for an event stored
  twice (#58) took each pair for two versions of one event and read the capture as not
  clean; a run may send any number of `RUNNING` events, so now it reads clean.
- **Not carried:** `sourceCodeLocation`, so no commit; `processing`; and Unity Catalog's
  tags, which the notebooks set and which only `information_schema` returns. The
  capture's export of those views is beside this directory, in
  `tests/fixtures/databricks-15.4-tags`, and `--tags` reads it (#71).
