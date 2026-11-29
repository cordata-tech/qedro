Real OpenLineage from qedro-lab, not hand-written.

`events.jsonl` is 130 events from the first 2 days of ACME's DAG, `scheduled.sh 1` to `scheduled.sh 2` under Airflow's scheduler on a fresh stack, written on 2026-11-29 with `lab capture qedro-lab-spark-4.1 --days 2`, between 2026-11-29T17:05:45.428126+00:00 and 2026-11-29T17:07:49.676033+00:00. Every name in it is fictitious.

## Versions

- `adlfs==2026.8.0`
- `apache-airflow-providers-common-sql==3.0.0`
- `apache-airflow-providers-openlineage==2.21.0`
- `apache-airflow-providers-postgres==7.1.2`
- `apache/airflow:3.4.0-python3.12`
- `apache/iceberg-rest-fixture:1.10.1@sha256:f7d679d30ac9c640bdeb2c015dff533cd3c8f1c7d491ebcb5d436f9a42db1d6f`
- `apache/kafka:4.4.0`
- `art30-emit==0.3.0`
- `confluent-kafka==2.16.2`
- `cordata-pipeline-runtime[run]==0.2.13`
- `dbt-core==1.12.7`
- `dbt-postgres==1.11.0`
- `fsouza/fake-gcs-server:1.56.1`
- `gcsfs==2026.10.1`
- `iceberg-aws-bundle==1.12.0 (Maven Central)`
- `iceberg-spark-runtime-4.1_2.13==1.12.0 (Maven Central)`
- `kafka-clients==4.3.2 (Maven Central)`
- `marquezproject/marquez-web:0.51.1`
- `marquezproject/marquez:0.51.1`
- `mcr.microsoft.com/azure-storage/azurite:3.38.0`
- `motoserver/moto:5.2.5`
- `openlineage-dbt==1.55.0`
- `openlineage-python[kafka,fsspec]==1.55.0`
- `openlineage-spark_2.13==1.55.0 (Maven Central)`
- `postgres:16.16`
- `psycopg[binary]==3.3.9`
- `pyspark==4.1.4`
- `qedro[s3,gcs,azure,pdf]==0.35.0`
- `s3fs==2026.9.0`
- `transports-s3==1.55.0 (Maven Central)`

## Jobs

- `acme.crm/newsletter-export`
- `acme/acme.marts.acme.billing_invoices`
- `acme/acme.marts.acme.crm_consent_state`
- `acme/acme.marts.acme.crm_customers`
- `acme/acme_daily`
- `acme/acme_daily.daily_revenue`
- `acme/acme_daily.dbt_run`
- `acme/acme_daily.fraud_pipelines`
- `acme/acme_daily.load_raw`
- `acme/acme_daily.newsletter_export`
- `acme/acme_daily.orders_lakehouse`
- `acme/acme_orders_lakehouse`
- `acme/acme_orders_lakehouse.atomic_replace_table_as_select.acme_orders`
- `acme/acme_orders_lakehouse.atomic_replace_table_as_select.acme_orders_daily`
- `acme/acme_orders_lakehouse.collect_limit`
- `acme/acme_orders_lakehouse.deserialize_to_object`
- `acme/acme_orders_lakehouse.overwrite_by_expression.lake_acme_orders`
- `acme/acme_orders_lakehouse.overwrite_by_expression.lake_acme_orders_daily`
- `acme/dbt-run-acme`
- `acme/fund_feed`
- `acme/fund_feed.check_prices`
- `acme/fund_feed.deliver_prices`
- `acme/fund_feed.ingest_prices`
- `acme/fund_feed.kid_reports`
- `acme/fund_feed.ongoing_charges`
- `cordata.finance/merchant-settlement-daily`
- `cordata.finance/merchant-settlement-daily.validate`
- `cordata.fraud/transactions-scored-daily`
- `cordata.fraud/transactions-scored-daily.validate`
- `cordata.policy/claims-ingest`
- `cordata.policy/claims-ingest.validate`

## Where it came from

Written from the events directory that qedro-lab's CI keeps as the `lab-events`
artifact of run 46287237041 (cordata-tech/qedro-lab, commit `adfe83e`), a full
fortnight in which every step passed, cut at the end of day 2. qedro-lab#8 added the
job this capture is for: `acme_daily.orders_lakehouse` runs a Spark job,
`acme_orders_lakehouse`, that reads the day's orders file and writes the Iceberg
tables `acme.orders` and `acme.orders_daily` through Iceberg's REST catalog, with the
files in moto's S3. Its events came through openlineage-spark's own transports, so
they are one line each in `spark.jsonl` beside the Python client's files; here they
are merged and ordered by time with the rest.

What it shows qedro: each Iceberg table named by its storage path with a `symlinks`
identifier `http://iceberg-rest:8181` + `acme.<table>`, which qedro names it by
(#67); the Spark application under the Airflow task under the DAG run, through the
standard `parent` facet; two jobs for each `createOrReplace`, an
`atomic_replace_table_as_select` and an `overwrite_by_expression`; and Spark's own
reads of the CSV header, `collect_limit` and `deserialize_to_object`.
