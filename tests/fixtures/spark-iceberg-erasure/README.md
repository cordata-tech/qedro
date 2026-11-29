Real OpenLineage from an erasure on an Iceberg table, not hand-written.

`events.jsonl` is one local run of `erasure_job.py` in `cordata/iceberg-lineage-probe`,
captured on 2026-11-29: Spark 4.1.4 on Java 21 in `python:3.12-slim-trixie`,
`openlineage-spark_2.13` 1.55.0 with the file transport, Iceberg 1.12.0's Spark runtime
through `apache/iceberg-rest-fixture` 1.10.1, the files in moto 5.2.5's S3. Nothing was
changed or removed: the only machine-specific values are the application's name and
`local[2]`.

The job writes the Iceberg table `acme.orders` and reads it into `acme.orders_daily`;
deletes customer `C002` from `acme.orders` (the erasure); rebuilds `acme.orders_daily`
from it (the descendant); and expires `acme.orders`'s older snapshots. 49 events. What
it shows (cordata-tech/qedro#75):

- Each table is named by its `symlinks` identifier, `http://iceberg-rest:8181` +
  `acme.<table>` (#67), and its standard `storage` facet says `storageLayer: iceberg`,
  as its `catalog` facet says `framework: iceberg`: the events say the table keeps
  its history.
- The `DELETE` is a job `replace_data.lake_acme_orders` whose output carries the new
  snapshot in `version` and no `lifecycleStateChange`, so the erasure instant has to
  come from `--since`.
- The rebuild reads `acme.orders` at the post-delete snapshot, in the input's `version`
  facet.
- `expire_snapshots` is a `command_result` job with no datasets: nothing in the events
  says a snapshot was expired. Read with Spark at the time, the deleted row stayed
  readable in the pre-delete snapshot until that expiry.
