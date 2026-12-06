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
`"assumed": true`. Nothing yet reads a table's retention to settle it, as
`--table-metadata` and `--table-history` settle Iceberg and Delta.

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

**It reports datasets, not rows.** It can show that a dataset descends from the erased
one and that a job wrote it afterwards. It cannot show that a particular data
subject's rows are gone, because no lineage event carries that — and a tool that blurred
the two would be producing the artefact this project exists to argue against. The
sentence is in the scope statement of every run, including one that earns the mark.
