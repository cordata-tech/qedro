# Proving an erasure reached what was derived from it

![A tree of six datasets descended from warehouse/crm_raw.contacts, erased on 22 July. Each box names its dataset, its state, and what ran it and where it lives, with an icon for each kind and a legend below: two rebuilt since the erasure, two written without saying how, and two tinted — marketing.audiences, only appended to, and billing_curated.dunning_cases, not written since the erasure. Each edge names the job that derived the dataset below it.](images/erasure-tree.png)

*What an erasure reached, from the erasure record's PDF
(`qedro erasure docs/examples/erasure --dataset crm_raw.contacts --out erasure.pdf`).
Each dataset derived from the erased one says whether a job has replaced it since; the
tinted ones still hold what the erasure removed upstream.*

Art. 17 needs three things and this does one of them. Finding where a subject's data
lives is a catalog's job; deleting it is an orchestrator's, and never this tool's.
Proving it happened — and saying where the proof does not reach — is what lineage is
actually for, because every failure mode is a derived dataset somebody forgot: the
materialised view, the monthly rollup, the vector index that already ingested the row.

`qedro erasure` walks the graph forwards from the erased dataset:

```console
$ qedro erasure demo/lineage-declared --dataset crm_raw.contacts
Erasure of warehouse/crm_raw.contacts

    tombstone     2026-07-22T09:18:00+00:00 — emitted overwrite, not a drop or truncate

    warehouse/crm_curated.customers
      platform      dbt · PostgreSQL
      state         written 2026-07-26T01:36:00+00:00 — 4 runs since the tombstone
      how           not reported, so not shown to have replaced the contents

      warehouse/billing_curated.invoices
        platform      Airflow · PostgreSQL
        state         written 2026-07-26T04:06:00+00:00 — 4 runs since the tombstone
        how           not reported, so not shown to have replaced the contents

        warehouse/billing_curated.dunning_cases
          platform      dbt · PostgreSQL
          state         not written since the tombstone

  this record does not claim to be a proof:
    ! 1 of 3 descendants has not been written since the tombstone:
      warehouse/billing_curated.dunning_cases
```

The weekly dunning job has not run since the erasure, so one branch of the closure is
a place the proof does not reach. **That list is the output.** A record where
everything had been written in time would be a record nobody needs.

**A write is not necessarily a replacement.** An incremental model adds to a table on
each run and leaves what it held before the erasure where it was. qedro counts a
descendant as **rebuilt** where the event says the contents were replaced — an
`OVERWRITE`, `TRUNCATE` or `DROP` lifecycle state, or dbt's `table` or `view`
materialisation — and as **only appended to** where dbt says `incremental` or
`snapshot`, which withholds the mark and names the dataset. Most emitters say neither,
and then the descendant is counted as **written**, with a line saying how it was
written was not reported. dbt does not report `--full-refresh`, so a full refresh of an
incremental model reads as an append, which errs toward withholding.

**A view nothing rewrote is reached through what it reads** (#93). A view stores no rows
of its own, so once the datasets under it no longer hold the erased rows, neither does
the view, and no job has to rewrite it. qedro knows a view from dbt's `view`
materialisation or from the standard `datasetType` facet saying `VIEW`, as warehouse-lineage
sends for a view in a warehouse's history, and reads what it is defined over from the
inputs of the runs that created it. Such a view is **reached** when every one of those
inputs that is the erased dataset or descends from it is reached, rewritten or itself a
view reached the same way, so a view over a view waits for the chain under it, and a
view joining a rebuilt table to one nothing has rewritten stays **not written** and
withholds the mark. An input that does not descend from the erased dataset counts
neither way. A materialised view, `VIEW` with `subType` `MATERIALIZED`, stores its rows
and still needs a rewrite. The descendant's state says `a view, storing no rows — reached
through <dataset>` instead of a write time, the scope statement counts such views apart
from what was rewritten and gives each a `view` line naming what it was reached through,
and the JSON gives `how: null`, `reached: true` and `reached_through`, with the count in
`scope.through_view`.

**A table that keeps its history still holds what was erased from it.** Iceberg, Delta
and Hudi tables keep earlier versions readable, through time travel, until they are
expired or vacuumed. A delete or a rewrite changes the current version; the rows stay in
the versions before it. A capture on Iceberg (`tests/fixtures/spark-iceberg-erasure`,
#75) showed a deleted customer gone from the current snapshot and still readable in
the one before, until `expire_snapshots` ran, and that expiry sent no lineage that says
so. So where an event's standard `storage` facet (`storageLayer`) or `catalog` facet
(`framework`) says a dataset is one of those formats, qedro counts it as rewritten in
its current version only, names it on a `history` line, and withholds the mark with a
reason naming it, the erased table and each descendant alike. A `DELETE` on such a
table sends no `lifecycleStateChange`, so its instant comes from `--since`, or on Delta
from the table's own history export, below.

**A Unity Catalog table is counted as Delta when no event names its format** (#80).
`dbt-ol` 1.55.0 on Databricks sends no `storage` or `catalog` facet, and Unity Catalog
creates a table as Delta unless it is told to make another, so a table dbt builds there
would otherwise read as keeping no history. qedro counts a table keyed
`unity-catalog/…` as Delta unless an event names another format, such as a `storage`
facet saying `parquet`, or dbt says it is a `view`, which stores nothing of its own. The
reason says the format was assumed, and the JSON marks each such table `"assumed":
true`. The assumption only ever withholds the mark.

**A Snowflake table is counted as keeping its earlier versions** (#87). Snowflake's
Time Travel keeps a table's earlier data readable, with `AT` or `BEFORE`, for the
table's retention period: up to a day on a transient table, which is what dbt builds
unless a model says `transient: false`, and up to 90 days on a permanent one on
Enterprise edition. A permanent table's data then stays seven days in Fail-safe, which
Snowflake can recover and nobody can query. No event says a table's retention or
whether it is transient, so qedro counts every table keyed `snowflake://…` as keeping
earlier versions, as it counts a Unity Catalog table as Delta, unless an event names
a format, such as a Snowflake-managed Iceberg table, or dbt says it is a `view`. The
reason says so, and the JSON's `scope.history` names the format `snowflake`, marked
`"assumed": true`. An export of Snowflake's `TABLES` view, passed with
`--table-history`, settles it (below), as `--table-metadata` and the same flag settle
Iceberg and Delta.

**A BigQuery table is counted as keeping its earlier versions** (#95). BigQuery's time
travel keeps a table's changed or deleted data readable, with `FOR SYSTEM_TIME AS OF`,
for the window its dataset or project sets, from two to seven days and seven by
default; a table's contents before a `CREATE OR REPLACE TABLE`, and a dropped table,
are kept the same way. Deleted data then stays seven days in fail-safe, which nobody
can query and Google can recover
([time travel and fail-safe](https://docs.cloud.google.com/bigquery/docs/time-travel)).
No event says the window, so qedro counts every table keyed `bigquery/…` as keeping
earlier versions unless an event names a format or says the dataset is a view, and the
JSON's `scope.history` names the format `bigquery`, marked `"assumed": true`. Nothing
yet reads a dataset's window to settle it.

**An Iceberg table's own metadata settles it.** Its current `metadata.json`, which the
catalog's own tools give, lists every snapshot the table still keeps and when each was
committed. Handed to qedro with `--table-metadata` (a file, or a directory of them, and
repeatable), it is matched to a dataset by the table's `location`, and qedro reads
nothing else: no catalog, no bucket listing. A table whose kept snapshots were all
committed after the erasure reached it in its history too, and no longer withholds the
mark; one that still keeps an older snapshot withholds it, naming the snapshot, when it
was committed and any branch or tag that keeps it alive. "After" is measured against the
start of the run that erased the table, or the `--since` instant, and for a descendant
the start of its first rewrite since, because a snapshot is committed while its run is
running and some writes report the version from before they wrote. The record names the
file and the moment it describes, its `last-updated-ms`:

```console
$ qedro erasure lineage/ --dataset acme.orders --since 2026-11-29T20:11:12Z \
    --table-metadata orders.metadata.json
    table metadata orders.metadata.json, as of 2026-11-29T20:11:13.525000+00:00:
                  http://iceberg-rest:8181/acme.orders keeps no snapshot from before
                  --since, 2026-11-29T20:11:12+00:00
```

**The same metadata gives the erasure's instant** (#91), as a Delta history does
(below). With `--since`, the first snapshot of the erased table at or after it that
removed rows is the erasure, and its commit time is what every descendant is measured
against. The snapshot's operation cannot decide that alone: Spark's copy-on-write
`DELETE` commits an `overwrite`, as `INSERT OVERWRITE`, `UPDATE` and `MERGE` do. Its
summary's counts can, so a `delete` or `overwrite` snapshot counts when the table's
live rows fell: the records in the files it removed less those it wrote back, plus the
position deletes it added less those it removed. A copy-on-write `DELETE` of one row
rewrites the file without it (2 records out, 1 back in the capture), a merge-on-read one
adds a position delete or a deletion vector, and an `UPDATE` in either mode comes to 0,
so it does not count. The count is a lower bound: a commit that removes data files while
other deletes are outstanding may take out rows those deletes had already removed (a
copy-on-write `UPDATE` of a file a merge-on-read `DELETE` had marked removes 3 records
and writes 2 back), so up to that many are not counted. Such a commit can count low,
and then the erasure stays on `--since`, but never high. Checked against every kind of
write in each delete mode, from a real capture in
`tests/fixtures/spark-iceberg-snapshot-summaries`, whose README names the two writes
it counts low.
A compaction (`replace`) and an append never count, and equality deletes are left out,
since an upserting writer sends them on every write. What the counts cannot tell apart
is an `INSERT OVERWRITE` or `MERGE` that leaves fewer rows; `--since` narrows that to the
first such commit after the request, and the tombstone line names the snapshot, its
operation and the rows it removed, so a reader can check it. Without `--since` the
metadata is not asked. In the JSON, `tombstone.provenance` is `history`, and
`tombstone.history` names the file, the snapshot, its operation and the rows removed.

**A Delta table's history settles it too** (#81). No single Delta file lists what the
table still keeps: a version's files stay in storage until `VACUUM` removes them, and
`VACUUM` keeps every file removed more recently than its retention window, seven days
by default. The table's history, which `DESCRIBE HISTORY` gives, records what each
operation did to the files, and that is what qedro reads. Export it as JSON, one file
per table named after it, `<catalog>.<schema>.<table>.history.json`, or
`<schema>.<table>.history.json` where the catalog has no catalog level, as open-source
Spark's own does, and pass the file or a directory with `--table-history`. It is matched
to the dataset whose key ends in that name: `unity-catalog/<catalog.schema.table>` on
Databricks, or the `symlinks` table name open-source Spark gives, such as
`file:/<warehouse>/acme.customers` (#89). An export whose name ends more than one
Delta dataset's key is used for none and named on the scope's `table history` line.
The files from before the erasure are gone when:

- a write since then removed them, which is the first one reporting `numRemovedFiles`
  or replacing the table (`CREATE OR REPLACE TABLE`, which is how Databricks records a
  dbt seed's reload, with no metrics at all, #83);
- where that write only marked the rows with deletion vectors, as a `DELETE` does on a
  table that has them, a later `REORG TABLE … APPLY (PURGE)` rewrote the files, since a
  `VACUUM` before it removes nothing of the erased rows;
- and a `VACUUM` completed whose retention window had passed that removal.

Databricks turns deletion vectors on by default: every table dbt made in a capture had
them (`tests/fixtures/databricks-delta-history`). So an erasure on Databricks usually
needs a purge and a `VACUUM` a week later before the record can show the rows gone, and
until then the reason names which of the two is missing. A refused `VERSION AS OF` is not
evidence of either: Databricks refuses time travel past the retention setting while the
files are still there.

```console
$ qedro erasure lineage/ --dataset workspace.crm.customers --since 2026-12-02T07:50:30Z \
    --table-history histories/
    table history histories/workspace.crm.customers.history.json, as of …: the files
                  unity-catalog/workspace.crm.customers used before the DELETE at version
                  1, … may still be
                  there: DELETE at version 1, … marked rows deleted with deletion vectors,
                  and no REORG TABLE … APPLY (PURGE) has rewritten their files since, so
                  the rows are still in the table's current files
```

**The same export gives the erasure's instant** (#82). With `--since`, the first
`DELETE` in the erased table's history at or after it that removed rows
(`numDeletedRows`) is the erasure, and its commit time is what every descendant is
measured against: the tombstone line names the export and the version, and the record
no longer withholds the mark for a typed date. That is the same footing as an emitted
drop, because the history is the table's own record of the operation, and the mark was
already earned on what the same file says about `VACUUM`. A `MERGE` or `UPDATE` does
not count, since its row cannot say whether it was the erasure or the day's load, and
without `--since` the history is not asked, since on a table pruned on a schedule the
latest `DELETE` is as likely the schedule. In the JSON, `tombstone.provenance` is
`history` and `tombstone.history` names the file, the version and the rows removed.

**A Snowflake table's retention settles it** (#88), from an export of Snowflake's own
`TABLES` view passed with `--table-history`, beside or instead of Delta histories. A
table's data from before it was overwritten stays readable through Time Travel for the
table's retention period, which `INFORMATION_SCHEMA.TABLES` gives as `RETENTION_TIME` in
days, beside `IS_TRANSIENT`. Two things the view does not give have to be added to it,
so run, in one session:

```sql
SHOW STREAMS IN ACCOUNT;
WITH s AS (
  SELECT SPLIT_PART("table_name", '.', -1) AS table_name, COUNT(*) AS streams
  FROM TABLE(RESULT_SCAN(LAST_QUERY_ID())) GROUP BY 1)
SELECT CURRENT_TIMESTAMP() AS EXPORTED_AT, t.*, COALESCE(s.streams, 0) AS STREAMS
FROM <database>.INFORMATION_SCHEMA.TABLES t
LEFT JOIN s ON s.table_name = t.TABLE_NAME;
```

and save the result as a JSON array or one row per line, in a file whose name ends in
`.history.json` if it goes in a directory with other exports. One file covers every
table it lists; `SNOWFLAKE.ACCOUNT_USAGE.TABLES` works in place of the database's own
view, and also lists the versions dbt's `CREATE OR REPLACE` dropped. qedro recognises
the export by its columns and matches each row to the dataset whose key ends in
`DATABASE.SCHEMA.TABLE`, in any case (#85). A row with no `RETENTION_TIME` is a view,
which stores nothing, and is passed over.

`EXPORTED_AT` and `STREAMS` are required, and an export without them is refused, naming
the query. `EXPORTED_AT` is the moment the record judges against: nothing else in the
export says when it was taken, and qedro never uses its own clock, so the same files
give the same record tomorrow. `STREAMS` is there because a stream nobody has read yet
keeps its table's data past a retention under 14 days, up to the table's
`MAX_DATA_EXTENSION_TIME_IN_DAYS`, 14 days unless set otherwise; a stream created on the
probe's account on a table with a retention of one day was stale only after 14. The
query counts every stream whose table has the same last name, in any schema or
database, because how `SHOW STREAMS` writes a quoted name has not been seen; a second
table of the same name can only make the record withhold longer.

For each Snowflake table the erasure reached, the record takes the moment its data from
before was overwritten, the end of the first completed write to it at or after the
erasure (for the erased table, the `DELETE` that
[warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage) or an emitter
reports; for a descendant, its first rebuild since), and adds the retention:

- if `EXPORTED_AT` is before that, Time Travel still reads the earlier data, and the
  record withholds the mark, saying until when;
- after it, a transient table keeps nothing, unless a stream names it and the retention
  is under 14 days, in which case the record withholds and says the export cannot tell
  whether the stream was read;
- a permanent table's data then stays seven days in Fail-safe, which Snowflake Support
  can recover and nobody can query. The record counts it as kept and withholds until
  those seven days have passed as well, decided on #88 because the data can still be
  brought back.

On a trial account, `tests/fixtures/snowflake-retention`, the transient
`ACME.CRM_CUSTOMERS` lost a customer to a `DELETE` at 16:19 UTC, and its export taken the
next evening settles it; Snowflake by then refused the read from before the `DELETE` and
held no bytes of the table's earlier data:

```console
$ qedro erasure tests/fixtures/snowflake-retention/events \
    --dataset ACME_PROBE.ACME.CRM_CUSTOMERS --since 2026-12-12T16:19:00Z \
    --table-history tests/fixtures/snowflake-retention/after
    table history tests/fixtures/snowflake-retention/after/acme_probe.tables.history.json,
                  as of 2026-12-13T20:04:25.474000+00:00: what
                  snowflake://ACMEORG-AC00000/ACME_PROBE.ACME.CRM_CUSTOMERS held before
                  the start of the erasure's run, 2026-12-12T16:19:42.879000+00:00, is
                  no longer kept: overwritten at 2026-12-12T16:19:42.879000+00:00; its
                  retention of 1 day ended at 2026-12-13T16:19:42.879000+00:00, no
                  stream names it, and a transient table has no Fail-safe
```

The same export says the permanent table erased from at the same time is in Fail-safe
until 2026-12-20, where Snowflake had moved its bytes, and that a table with a stream
nobody read is kept by the stream: Snowflake refused that table's read through Time Travel
and still stored its bytes, which is why the record says *kept* rather than *readable*.

When no write to the table at or after the erasure appears in the events, nothing shows
its data was overwritten, and the record withholds. The retention the export gives is
the one the record uses: Snowflake moves data out of Time Travel when the period is
shortened and keeps it longer when it is lengthened, so a change after the export can
end it sooner than the record says, or keep it as long, and the record names the export
and its `EXPORTED_AT` so a reader can see which moment it describes. Dropping the
table's database does not end it either: the probe's account listed the dropped database
in `SHOW DATABASES HISTORY` with its retention of a day, and Snowflake's documentation
says `UNDROP` restores a dropped database with its tables until that has passed.

Hudi keeps its history differently, and stays withheld until something reads it.

The demo's erasure is a straight chain, so it shows two of those states. The tree at
the top of this page is the same projection run against `docs/examples/erasure`, a
small set of events that branches and shows all of them; `--out erasure.pdf` draws it.

**The tombstone is evidence or an assertion.** OpenLineage already has the facet —
`lifecycleStateChange`, whose `DROP`, `TRUNCATE` and `OVERWRITE` values are erasures
and whose `ALTER`, `CREATE` and `RENAME` values are not. An erasure job that emits it
gives an instant somebody proved, as does a Delta table's history (above). `--since`
gives the same instant typed by hand, works
against any lineage at all, and withholds the mark, because every write below is then
measured against a date rather than an event. It does not cut the read: what descends
from the erased dataset is known from runs before the erasure, and a descendant nothing
has written since is the one the record most needs to name.

**An overwrite is weaker evidence than a drop or a truncate.** Spark reports
`OVERWRITE` on every overwriting write, so on a table rewritten nightly most of those
events are routine. qedro counts the completed runs that dropped, truncated or
overwrote the dataset, prefers a drop or truncate where there is one, and with
`--since` takes the first after it — the first run that could have carried out the
request. Without `--since` it takes the latest, and withholds the mark when that is one
of several overwrites, since nothing then says which run was the erasure.

**A `DELETE` statement in the lineage is evidence too, with `--since`** (#36). A run that
wrote the erased dataset and carries the standard `jobType` facet with `jobType`
`DELETE` is a removal beside a drop or truncate, and the first one completed at or after
`--since` is the erasure, its completion the instant. That is the run
[warehouse-lineage](https://github.com/cordata-tech/warehouse-lineage) writes for each
`DELETE` a warehouse's own history recorded, on Snowflake from `ACCESS_HISTORY` and on
Databricks from `system.access.table_lineage` with the query history, so an erasure done
in a SQL editor or a worksheet no longer rests on a typed date once its history is
converted. Without `--since` such a run is not asked, because on a table pruned on a
schedule the latest `DELETE` is as likely the schedule as the erasure. The tombstone
line names the run's job and the event's `producer`, since the instant rests on what that
producer reported; in the JSON, `tombstone.provenance` is `facet`, `lifecycle_state` is
empty, and `tombstone.run` names the job and producer. Two limits come with it, accepted
on #36: `DELETE` is the warehouse's statement type rather than one of the kinds of job
OpenLineage's `jobType` lists, so this reads a convention warehouse-lineage uses; and the
events carry no row count, so a `DELETE` that matched nothing is taken as readily as one
that removed the subject's rows, where a Delta history's `DELETE` counts only with
`numDeletedRows` above zero (#82).

**It reports datasets, not rows.** It can show that a dataset descends from the erased
one and that a job wrote it afterwards. It cannot show that a particular data
subject's rows are gone, because no lineage event carries that — and a tool that blurred
the two would be producing the artefact this project exists to argue against. The
sentence is in the scope statement of every run, including one that earns the mark.
