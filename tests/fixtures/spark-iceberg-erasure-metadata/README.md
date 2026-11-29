Real Iceberg table metadata, not hand-written, from the same run as
`tests/fixtures/spark-iceberg-erasure` (cordata-tech/qedro#75).

Each file is a table's current metadata as `apache/iceberg-rest-fixture` 1.10.1 served
it (`GET /v1/namespaces/acme/tables/<table>`, the response's `metadata`), saved by
`erasure_job.py` in `cordata/iceberg-lineage-probe`, standing in for what a catalog's own
tools export. Iceberg 1.12.0, format version 2, files in moto's S3.

- `orders.before-expiry.metadata.json`: `acme.orders` after the `DELETE`, keeping the
  pre-delete snapshot `3842200283422314682`, from which the deleted row was still
  readable, and the post-delete `5501709749978610945`.
- `orders.after-expiry.metadata.json`: the same table after
  `expire_snapshots(retain_last => 1)`, keeping only the post-delete snapshot.
- `orders_daily.after-rebuild.metadata.json`: `acme.orders_daily` after its rebuild,
  still keeping its pre-erasure snapshot `838802445082835810`, which nothing expired.

The only value not about the tables is the catalog's table property `owner: root`.
`tests/test_table_metadata.py` reads them beside the events.
