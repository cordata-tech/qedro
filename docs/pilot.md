# Running qedro on your own lineage

This is the guide for a first run against real events rather than the demo: what you
need before you start, how to keep a copy of your events if the place they go today
cannot give them back, and what the first hour produces. Everything runs on your
machine. qedro reads events and writes files where you tell it to, contacts nothing
except an API address you give it, and sends nothing to Cordata or anyone else
([SECURITY.md](../SECURITY.md) says what it can reach).

If you have not seen it work yet, `qedro demo` writes a fictional company's lineage and
prints the commands to run against it. That takes about a minute and shows what each
output looks like before your own events are involved.

## Before you start

Five questions decide what a pilot can show on your platform, and the answers are what
we ask for first:

1. **What runs your warehouse transformations?** dbt, an orchestrator such as Airflow,
   the warehouse's own scheduling (Snowflake tasks, BigQuery scheduled queries,
   stored procedures), or a mix, and roughly in what share.
2. **Which warehouse and which compute?** Snowflake, Databricks (classic clusters, SQL
   warehouses, serverless), BigQuery, Redshift, or another.
3. **Does anything emit OpenLineage today, and where do the events go?** A Marquez,
   a catalog such as DataHub or Purview, a bucket, a Kafka topic, or nowhere yet.
4. **Where does classification live?** In tags in the catalog (Unity Catalog,
   Snowflake object tags), in a spreadsheet, or nowhere written down.
5. **Which question would make the pilot worth it?** An Art. 30 record a data
   protection officer can review, proof that an erasure reached everything derived from
   it, where a published figure came from, or the history of data quality checks.

The first three decide which of the paths below apply to you, and the next section says
what qedro sees on each.

## What you need

- **OpenLineage events**, as files in a directory, objects under an S3, GCS or Azure
  prefix, on a Kafka topic, or behind a Marquez-compatible HTTP API. qedro reads what any
  emitter sends; dbt, Airflow, Spark, Spark on Databricks, Spark writing Iceberg tables
  and Flink are tested against real captures ([compatibility.md](compatibility.md) lists
  versions).
- **Or a warehouse that keeps its own history.** Work that runs in Snowflake, Databricks
  or BigQuery needs no OpenLineage to begin with: the history the warehouse already has
  gives [a first record the same day](#a-first-record-the-same-day-from-your-warehouses-history).
- **Two weeks of events or more.** The projections describe what ran in a window, so a
  weekly job needs at least two runs before its absence means anything, and the quality
  history and erasure check both compare runs over time.
- **Python 3.12 or later**, and `pipx install qedro`.

## What qedro sees of your platform

qedro reads OpenLineage and connects to no warehouse, so a step appears in a record
when whatever runs it emits events. That depends on the step rather than on the
warehouse:

| A step that runs as | Emits OpenLineage through | Tested against a real capture |
|---|---|---|
| a dbt model on Snowflake | `dbt-ol`, naming tables `snowflake://<ORG-ACCOUNT>` + `DATABASE.schema.table` in dbt's case | **yes**, dbt-snowflake 1.12 on a trial account (#78), keyed in Snowflake's case so a name typed as Snowsight shows it finds the table (#85); object tags classify it from a `TAG_REFERENCES` export (#86); an erasure counts Time Travel, so it withholds the mark on Snowflake (#87) |
| a dbt model on Databricks | `dbt-ol`, naming tables `databricks://<host>` + `catalog.schema.table` | **yes**, dbt-databricks 1.13 on a SQL warehouse (#77), named as Spark names the same table (#79); an erasure counts its tables as Delta (#80), and a `DESCRIBE HISTORY` export settles whether the erased rows are gone (#81) |
| a notebook or job on Databricks classic compute | openlineage-spark, installed on the cluster by an init script | **yes**, Runtime 15.4 (#67); tables are named by their Unity Catalog name |
| a job on Databricks serverless compute, or a Databricks SQL warehouse query | nothing: the Spark listener cannot be installed there | not from events, but **yes** from [the warehouse's history](#a-first-record-the-same-day-from-your-warehouses-history) for a SQL warehouse (#76) |
| statements run inside Snowflake or BigQuery, such as a worksheet's or a scheduled query's | nothing | not from events, but **yes** from [the warehouse's history](#a-first-record-the-same-day-from-your-warehouses-history) (#76); Snowflake tasks, stored procedures and Snowpipe have no capture yet |
| an Airflow task | the OpenLineage provider | **yes**, Airflow 3.3 and 3.4 |
| Spark writing Iceberg tables through a REST catalog | openlineage-spark | **yes**, Spark 4.1 (qedro-lab#8) |

Two consequences matter for a first run. A platform where much of the work runs inside
the warehouse gives a record that covers only part of it, and every record says that in
its scope statement rather than leaving it to be noticed; converting the warehouse's own
history, below, adds the rest.
And on Databricks with dbt, dbt and Spark name a Unity Catalog table differently,
`databricks://<host>` and `unity-catalog` before the same `catalog.schema.table`; qedro
names both `unity-catalog/catalog.schema.table`, from 0.38.0, so a provenance chain or an
erasure crosses from a dbt model to a notebook and back. Tables in the workspace's own
Hive metastore keep the workspace host in their name.

## A first record the same day, from your warehouse's history

Snowflake, Databricks and BigQuery each keep a history of the statements they ran and the
tables those read and wrote. [warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage)
turns an export of it into OpenLineage events, so a first record needs no change to any
pipeline. It takes three steps: export, convert, and list the jobs.

**The export stays on your machine.** It holds SQL text, and SQL can hold personal data,
such as an e-mail address in a `WHERE`. Neither tool sends it anywhere, and the events
made from it hold no statement text and no user, only a name taken from a statement's
comment or tag where it has one. Delete the export once it is converted.

**These queries take the last 30 days, and only statements that wrote a table or view.**
Every read by a dashboard or a person would otherwise become an activity of its own,
because a read without a tag or a comment has only its query id for a name. Such reads can
be processing too, so a record made this way does not cover them; take the last condition
out of the query to add them.

### Snowflake

`ACCESS_HISTORY` needs Enterprise edition or higher. It keeps a year and can be three hours
behind. Reading it takes a role with the `GOVERNANCE_VIEWER` database role on the
`SNOWFLAKE` database, or `IMPORTED PRIVILEGES` on that database, which
[an account administrator grants](https://docs.snowflake.com/en/sql-reference/account-usage).
Save this as `history.sql`:

```sql
SELECT a.QUERY_ID,
       TO_VARCHAR(a.QUERY_START_TIME, 'YYYY-MM-DD"T"HH24:MI:SS.FF6TZH:TZM') AS QUERY_START_TIME,
       TO_VARCHAR(q.END_TIME, 'YYYY-MM-DD"T"HH24:MI:SS.FF6TZH:TZM') AS END_TIME,
       a.DIRECT_OBJECTS_ACCESSED, a.BASE_OBJECTS_ACCESSED,
       a.OBJECTS_MODIFIED, a.OBJECT_MODIFIED_BY_DDL,
       q.QUERY_TYPE, q.QUERY_TEXT, q.QUERY_TAG, q.EXECUTION_STATUS
FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY a
JOIN SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY q ON q.QUERY_ID = a.QUERY_ID
WHERE a.QUERY_START_TIME >= DATEADD(day, -30, CURRENT_TIMESTAMP())
  AND (ARRAY_SIZE(a.OBJECTS_MODIFIED) > 0 OR a.OBJECT_MODIFIED_BY_DDL IS NOT NULL);
```

```console
$ snow sql -f history.sql --format json > history.json
$ mkdir events
$ warehouse-lineage snowflake history.json --account <ORG-ACCOUNT> --out events/history.jsonl
```

### Databricks

`system.access.table_lineage` and `system.query.history` keep 395 days unless an
administrator changed it. Reading them takes `USE CATALOG` on `system`, and `USE SCHEMA`
and `SELECT` on both schemas,
[which an administrator grants](https://docs.databricks.com/aws/en/admin/system-tables/).
In a notebook, with a volume you may write to:

```python
where = "event_date >= current_date() - INTERVAL 30 DAYS AND target_table_full_name IS NOT NULL"
lineage = spark.table("system.access.table_lineage").where(where)
history = spark.table("system.query.history").where(
    "start_time >= current_date() - INTERVAL 30 DAYS"
)
for name, rows in (("table_lineage", lineage), ("query_history", history)):
    rows.coalesce(1).write.mode("overwrite").json(f"/Volumes/<catalog>/<schema>/<volume>/{name}")
```

Each directory then holds one `part-….json` file. Download both and convert them:

```console
$ mkdir events
$ warehouse-lineage databricks table_lineage.json --query-history query_history.json \
    --host <workspace>.cloud.databricks.com --out events/history.jsonl
```

Databricks shows `<REDACTED>` in place of the statement's text to anyone who is neither an
account administrator nor in the `databricks_pii_access` group. The conversion works either
way, but a statement named only in a comment then goes by its id, and those written by one
notebook or job by that notebook's or job's.

### BigQuery

`JOBS_BY_PROJECT` keeps 180 days. Reading it takes the
[BigQuery User and BigQuery Resource Viewer roles](https://cloud.google.com/bigquery/docs/information-schema-jobs)
on the project. Save this as `history.sql`, with the region your datasets are in:

```sql
SELECT job_id, creation_time, end_time, job_type, statement_type, state, query,
       referenced_tables, referenced_logical_views, destination_table, labels, error_result
FROM `region-eu`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
  AND destination_table.dataset_id IS NOT NULL
  AND NOT STARTS_WITH(destination_table.dataset_id, '_')
```

```console
$ bq query --nouse_legacy_sql --format=json --max_rows=1000000 < history.sql > history.json
$ mkdir events
$ warehouse-lineage bigquery history.json --out events/history.jsonl
```

The last condition leaves out results BigQuery keeps in a hidden dataset, which is where a
plain `SELECT` writes.

### Then, for any of the three

`qedro init` reads the events and writes a `qedro.yaml` that lists the jobs in groups, with
the tables each group reads and writes. On the Snowflake history in this repository:

```console
$ qedro init tests/fixtures/snowflake-sql-warehouse
  wrote qedro.yaml  13 jobs in 13 groups, with nothing answered

  Fill in the controller, and a purpose and legal basis for each group, then:
    qedro ropa tests/fixtures/snowflake-sql-warehouse --config qedro.yaml
```

Everything a person has to answer is blank in it, and the record says so until somebody
does. [The first hour](#the-first-hour) takes it from there. If `dbt-ol` already sends
events for part of the work, pass them to `warehouse-lineage` with `--reported` and put
them in the same directory, so that nothing is counted twice.

## Where your events are, and how qedro reads them

| Your events go to | What to do |
|---|---|
| Marquez | Pass its base URL wherever these commands take a directory: `qedro events http://marquez:5000` |
| Files on a disk | Pass the directory. qedro reads files ending in `.json`, `.ndjson` or `.jsonl`, and files with no extension that start with JSON. Any other file is not read, and the summary names it |
| An S3, GCS or Azure bucket | Install the extra for that cloud — `pipx install 'qedro[s3]'`, `'qedro[gcs]'` or `'qedro[azure]'` — and pass the prefix: `qedro events s3://bucket/openlineage/`. It is read with the same rules as a directory, using the credentials your environment already has. With 0.7.0 or earlier, copy the prefix to a directory first (`aws s3 sync`, `gcloud storage rsync -r`, `azcopy sync`) and pass that |
| A Kafka topic | Install `pipx install 'qedro[kafka]'` and pass the topic: `qedro events kafka://broker:9092/topic`. qedro reads without joining a consumer group or committing, so nobody's position on the topic moves; authentication goes in `QEDRO_KAFKA_*` variables, such as `QEDRO_KAFKA_SECURITY_PROTOCOL=SASL_SSL`. A topic reaches back only as far as its retention, and the record says when the window starts earlier — keep a copy as below if your retention is shorter than the period a record covers |
| OpenMetadata | Its OpenLineage connector reads events from a Kafka topic or from AWS Kinesis, and its HTTP endpoint, `/api/v1/openlineage/lineage`, takes them straight from an emitter. If the connector reads a Kafka topic, pass that topic as in the row above: qedro reads the same events as they were sent, and OpenMetadata's position on the topic does not move. If your emitters post to the HTTP endpoint, or the connector reads Kinesis, which qedro does not read, keep a copy as below. OpenMetadata turns each event into lineage edges between its own entities and documents no way to give the event back |
| Google Dataplex, DataHub, Microsoft Purview | Keep a copy as below. These turn events into their own model and cannot give them back as they were sent; Dataplex also drops custom facets and keeps 30 days |
| Amazon DataZone / SageMaker Unified Studio | Keep a copy as below. DataZone can return the events it received, and a reader for it is a candidate once it is known whether custom facets survive |
| Nowhere yet | Start from [your warehouse's history](#a-first-record-the-same-day-from-your-warehouses-history), if the work runs in Snowflake, Databricks or BigQuery. For everything else, switch OpenLineage on in your orchestrator with the file transport below, and come back in two weeks |

[compatibility.md](compatibility.md) has the sources for each of these.

## Keeping a copy of your events

OpenLineage clients can send every event to more than one place. A `composite` transport
keeps your current backend exactly as it is and adds a second destination that writes
the raw events, which is what qedro reads. Nothing about the existing backend changes,
and the copy can be removed when the pilot ends.

This is also the route when your backend keeps the events somewhere qedro cannot read
them back from. Datadog is one: its Data Observability takes OpenLineage events and
documents no API to read them out ([compatibility.md](compatibility.md)). With the Python
client, its `datadog` transport goes in as the backend below, `type: datadog` in place of
`type: http`, and reads `DD_API_KEY` and `DD_SITE` from the environment; if your events
reach Datadog through the Datadog Agent's OpenLineage proxy instead, keep the proxy's URL
as the `http` backend, since the Agent forwards only to Datadog.

**dbt (`dbt-ol`), Airflow, and anything else using the Python client.** Put this in
`openlineage.yml`, or point `OPENLINEAGE_CONFIG` at it:

```yaml
transport:
  type: composite
  transports:
    archive:                # the copy qedro reads, listed first
      type: file
      log_file_path: /var/lib/openlineage/events
      append: false
    backend:                # what you send to today, unchanged
      type: http
      url: https://lineage.example.internal
```

**List the archive first.** The composite transport sends to its destinations in the
order they are listed, and an emitter that stops an emission part-way stops it there.
Airflow's provider does exactly that after `[openlineage] execution_timeout`, 10 seconds
by default: in [qedro-lab](https://github.com/cordata-tech/qedro-lab), with
openlineage-python 1.55.0 and provider 2.21.0, a Marquez that took 17 seconds to accept
one event kept a task's `START` while the archive listed after it never received it,
and nothing logged an error. With the archive first, a slow backend can only delay
itself. Both defaults otherwise work in your favour: the composite sends to every
destination and carries on past one that fails.

With `append: false` every event becomes its own file, named
`events-<time>.json`, which qedro reads as it is. With `append: true` the client
writes every event to one file at exactly the path given, with no extension added.
qedro reads a file with no extension when it starts with JSON, which this one does.
Versions before 0.7.0 skipped it without saying so (#28); with one of those, give the
path an `.ndjson` ending. Both forms were run with openlineage-python 1.53.0 and read back by
qedro.

`log_file_path` can also be a bucket — `s3://…`, `gs://…`, `az://…` — once
`openlineage-python[fsspec]` and the matching filesystem package (`s3fs`, `gcsfs`,
`adlfs`) are installed wherever the client runs. The client's documentation warns
that object stores may turn appending into overwriting, so keep `append: false`
there. qedro then reads the prefix where it is. Both halves were run against a real S3
bucket on #30 — openlineage-python 1.53.0 writing with `append: false`, and qedro
reading what it wrote.

**On S3, set the region the bucket is in** — `AWS_REGION=eu-central-1`, or
`AWS_DEFAULT_REGION` — wherever the client and qedro run. Without it, the underlying
library first asks the bucket where it is, which needs `s3:GetBucketLocation`; with a
role that lacks it, both the client's write and qedro's read were refused, and qedro
says so in its reason.

**Give qedro a role that can list and read and nothing more**: `s3:ListBucket` and
`s3:GetObject` on the prefix (plus `s3:GetBucketLocation` if you would rather not set a
region), `roles/storage.objectViewer` on Google Cloud, or *Storage Blob Data Reader* on
Azure. qedro has no code that writes to a bucket, and a test holds it to listing and
reading, but the credentials it uses are whatever your environment provides, and a
narrow role keeps that true of the credentials as well as of the code.

For Airflow, point the provider at the same file with `[openlineage] config_path`, or
set `[openlineage] transport` to the same structure as JSON, and raise two limits
above the slowest your destinations answer, so an emission is not stopped before the
last of them: `[openlineage] execution_timeout`, 10 seconds by default, and from
Airflow 2.10 `[core] task_success_overtime`, 20 seconds by default, which is how long a
task that succeeded keeps its process for listeners. Under Airflow 3.4's scheduler in
qedro-lab, a task's `COMPLETE` to six destinations outran the second one, and the
supervisor ended it after the first three. The Airflow documentation
has no composite example, and the key names above come from the Python client that the
provider hands its configuration to. The filesystem packages have to be installed on
every worker.

**Spark and Flink** use the Java client, which is configured differently:

- Its `file` transport writes NDJSON to a local path only. On a cluster that is the
  driver's disk, which is rarely where you want it. qedro reads it under any name with
  no extension, or ending in `.ndjson`.
- For a bucket, the Java client has separate `s3` and `gcs` transports, shipped as the
  `io.openlineage:transports-s3` and `transports-gcs` artefacts rather than inside the
  Spark integration. Each writes one `.json` object per event, named after the event's
  time in milliseconds, and **an event whose name is already taken is dropped** — two
  events in the same millisecond keep only the first.
- **Give a composite transport as a YAML file, not as Spark settings**, and name it in
  `OPENLINEAGE_CONFIG` where the Spark driver starts. Given as
  `spark.openlineage.transport.transports.<name>.…` settings, openlineage-spark 1.55.0
  splits a Kafka child's `properties.bootstrap.servers` at its dots, cannot build the
  composite, and sends nothing to any destination while the job itself succeeds.
  qedro-lab met it in #8; OpenLineage fixed it after 1.55.0 (PR #5117). A `file`, `s3`,
  `kafka` and `http` child in one YAML composite run every day there.
- **Check that events arrive.** A listener that cannot start says so only in the Spark
  driver's log, and the job's run succeeds either way, so `qedro events` on the archive
  after the first run is the check.
- **On Databricks,** install the listener with a cluster init script on classic compute;
  serverless compute does not allow it. Unity Catalog tables then arrive named by their
  storage path, with the catalog name in the `symlinks` facet, and qedro names them by
  the catalog name.

## The first hour

Start by finding out whether your events are readable at all:

```console
$ qedro events ./events
```

On the demo this prints `218 events · 7 jobs · 12 datasets · 3 files  ∎`, and yours
has the same shape. The ∎ means every file parsed and every record was an event. When
it is missing, the lines below the summary say what was skipped and why, and the same
counts decide whether any later output can claim to be complete. Against an API, qedro
stops at 10,000 events and says so, because a window it did not finish reading is not
covered; narrow it with `--since` and `--until`.

Then the Art. 30 record, first with nothing but the events:

```console
$ qedro ropa ./events
```

Expect every activity to say it has no purpose and no legal basis. That is accurate:
lineage records what ran, and none of the standard integrations emits why. The next step
is a `qedro.yaml` naming the controller, your domains, and a purpose and legal basis
for each group of jobs. Let qedro list the groups:

```console
$ qedro init ./events
```

It writes `qedro.yaml` with one entry for each group of jobs, saying in comments what the
group reads and writes, and leaves the controller and every purpose and legal basis blank.
It suggests none of them, because a job's name is not evidence of why it runs. That
leaves the part a data protection officer can answer without knowing the platform, and
a blank entry stays undeclared in the record. It never changes a file that is already
there. Rules match
`namespace/job name` as a pattern, and a job's domain is the last dot-separated part of
its namespace unless a rule sets `domain:`:

```yaml
controller:
  name: Example GmbH
  contact: datenschutz@example.com
domains: [billing, crm]      # a listed domain with no lineage is reported, not ignored
jobs:
  "example.billing/invoices-*":
    purpose: invoicing
    legal_basis: contract
```

```console
$ qedro ropa ./events --config qedro.yaml --out ropa.xlsx
$ qedro ropa ./events --config qedro.yaml --out ropa.json      # keep this one
$ qedro quality ./events --config qedro.yaml
$ qedro provenance ./events --dataset <a table somebody reports from>
$ qedro erasure ./events --dataset <a table you erased from> --since <when>
```

Keep the JSON record. To read the records without a terminal, see the next section. Run the same command a month later and `qedro diff` says what
changed between the two, including a purpose that stopped being emitted even where its
value stayed the same. If you keep a register of processing activities or AI use cases
by hand, `qedro diff register.yaml ropa.json` says where it and the lineage disagree;
`register.yaml` in the demo shows the format.

## Reading the records without a terminal

A data protection officer reviews the records in the console: a set of static web pages,
given to pilot partners as an archive, that reads a directory of qedro's output in the
browser. [cordata.tech/qedro/demo/](https://cordata.tech/qedro/demo/) shows it with a day
of qedro-lab's records for a fictitious company, so it can be seen before your own
records exist. The console needs no build and no server of its own. Unpack it, put the records
directory beside it, write the index the pages read, and serve both:

```console
$ qedro status records --format json --out records/status.json
$ tar -xzf qedro-console-0.2.0.tar.gz && cd qedro-console-0.2.0
$ ln -s /path/to/records records
$ python3 -m http.server 8000 --bind 127.0.0.1
```

`--bind 127.0.0.1` keeps the records off the network. Rewrite the index after each
qedro run, and with `--against` it also says whether each signed record still describes
what runs. The index needs qedro 0.32.0 or later.

## What to expect from standard emitters

These gaps are in what dbt, Airflow, Spark and Flink emit today rather than in qedro,
and each output names them rather than filling them in:

- **No ∎ on the Art. 30 record.** Purposes and legal bases come from `qedro.yaml`, so
  every one is marked as asserted. The record earns the mark only when the pipelines
  emit the `processing` facet themselves — [`art30-emit`](https://github.com/cordata-tech/art30-emit)
  adds it to any Python job, and [art30-facet.md](art30-facet.md) describes it.
- **Categories of data and data subjects are blank** unless your datasets carry the
  standard `tags` facet. No integration emits it as of OpenLineage 1.53.0, so the record
  says nobody declared a category rather than that there is no personal data. Where the
  categories are tags in Unity Catalog, export `information_schema.table_tags` and
  `column_tags` as JSON lines and pass them with `--tags`; the record labels each value
  as from the export and withholds the mark, since an export says what the catalog held
  when it was made. For Snowflake's object tags, export `TAG_REFERENCES`, from the
  database's `INFORMATION_SCHEMA` or from `SNOWFLAKE.ACCOUNT_USAGE`, as Snowflake
  returns it, and pass that file the same way (#86).
- **The provenance chain may name no commit.** It needs `sourceCodeLocation`, which
  none of the captured integrations sent.
- **Erasure usually needs `--since`.** Only the Spark capture carried
  `lifecycleStateChange`, so for dbt and Airflow the moment of erasure is typed by you,
  and the output says it was typed rather than proved. Spark reports every overwrite
  that way, so pass `--since` with the date the erasure was requested there too: qedro
  then takes the first completed drop, truncate or overwrite after it, preferring a
  drop or truncate. Versions before 0.7.0 took the latest in the window instead, which
  on a table Spark overwrites every night is last night's run rather than the erasure
  (#29); with one of those, check the tombstone line against the date you expect.
  On a Delta table, pass its history export with `--table-history` as well: since
  0.41.0 the first `DELETE` in it at or after `--since` that removed rows is the
  moment of erasure, and the record counts it as evidence rather than as typed (#82).
  On Snowflake or Databricks, where the `DELETE` ran as a statement rather than from an
  instrumented job, convert the warehouse's history with warehouse-lineage and read its
  events beside the rest: since 0.44.0, the first `DELETE` run on the
  erased table at or after `--since` is the moment of erasure, also counted as evidence
  (#36).
- **An erasure on an Iceberg, Delta or Hudi table is withheld** unless the table's
  history is checked. These formats keep earlier versions readable until they are
  expired, and no event shows an expiry, so a deleted row can still be read from a
  version before the delete. For Iceberg, pass the table's current `metadata.json` with
  `--table-metadata`, and the record says whether any version from before the erasure is
  still kept ([erasure.md](erasure.md)). On Databricks, a table dbt builds is counted as
  Delta, because dbt names no format and Delta is what Unity Catalog creates. Pass each
  table's `DESCRIBE HISTORY`, exported as `<catalog>.<schema>.<table>.history.json`, with
  `--table-history`. Databricks gives new tables deletion vectors, so a `DELETE` leaves
  the rows in the files until `REORG TABLE … APPLY (PURGE)` and a `VACUUM` past the
  retention window, seven days by default, remove them; the record names which is
  missing.
- **On Snowflake, an erasure is withheld for Time Travel.** Snowflake keeps a
  table's earlier versions readable for its retention period, up to a day on the
  transient tables dbt builds by default and up to 90 days on a permanent table, and
  no event says which, so qedro counts every Snowflake table as keeping them and
  withholds the mark (#87). Once the retention period has passed since the erasure,
  the rows are out of Time Travel; a permanent table's stay seven more days in
  Fail-safe, which only Snowflake Support can recover. Since 0.44.0, an export of
  Snowflake's `TABLES` view with `EXPORTED_AT` and `STREAMS` added, passed with
  `--table-history`, settles it from each table's own retention: the record says until
  when the erased rows may still be kept, and stops withholding for a table once that
  and, for a permanent table, Fail-safe's seven days have passed (#88). The query is in
  [erasure.md](erasure.md).
- **On BigQuery, an erasure is withheld for time travel.** BigQuery keeps a table's
  changed or deleted data readable for its dataset's or project's time-travel window,
  seven days unless set shorter, down to two, and deleted data seven days more in
  fail-safe, which only Google can recover. No event says the window, so qedro counts
  every BigQuery table as keeping earlier versions and, since 0.45.0, withholds the
  mark (#95); once the window has passed since the erasure, the rows can no longer be
  read back.

## Telling us how it went

Open an issue on this repository or write to contact@cordata.tech. We do not need your
events or your records. The most useful things to hear are:

- the `qedro events` summary line, and which emitters and versions produced the events;
- which steps of your platform the record left out, and how they run;
- which output answered a question you actually have, and which did not;
- whether you would want records kept and compared over months, rather than as files
  you manage yourself, which decides whether qedro gains a store (#15);
- what a reviewer would need before signing a record, which decides what the review
  workflow does next.
