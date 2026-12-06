# What Qedro runs against

## The rule that makes this page worth keeping

**A row may only say `works` if a test names it and would fail if it broke.**

Everything in this project rests on the argument that a claim without evidence
is worth less than no claim. A compatibility matrix is nothing but claims, and
it is the easiest document in any repository to let rot — an integration listed
as supported that nobody has run in six months is the invisible hole this tool
exists to prevent, applied to its own documentation.

So each `works` row carries the test that proves it. A row with no test is
`candidate`, however finished the code feels.

| | Meaning |
|---|---|
| **works** | verified, and named by a test |
| **planned** | committed, with an issue |
| **candidate** | wanted, not committed, no date |
| **no** | deliberately not, and the reason is written down |

Tracked in [#5](https://github.com/cordata-tech/qedro/issues/5).

## Sources — where events are read from

| | State | Notes |
|---|---|---|
| Directory of `.json` / `.ndjson` / `.jsonl` | **works** | `tests/test_sources.py`, `tests/test_demo.py`. Nested directories are walked |
| A file with no extension that starts with JSON | **works** | `tests/test_sources.py::TestFilesTheReaderPassesOver`. What an appending OpenLineage file transport writes, in the Python client and the Java one. Any other file in the directory is not read, and is named in the summary and the scope statement without withholding the mark (#28) |
| Marquez-compatible HTTP API | **works** | `tests/test_cli.py::TestRopaAgainstAnApi` — the source-neutrality acceptance test. Marquez stores each attempt when the OpenLineage HTTP client retries after its timeout, 5 seconds by default, so a slow Marquez can hold one event several times; qedro counts an identical record once and says so (#58, `tests/test_cli.py::TestAgainstAnApi`), and [qedro-lab](https://github.com/cordata-tech/qedro-lab) measured it with openlineage-python 1.55.0 and Marquez 0.51.1 |
| S3 / GCS / Azure Blob prefix — `s3://`, `gs://`, `az://` | **works** | `tests/test_sources.py::TestReadingABucket`, which includes reading one set of files from disk and from a bucket and comparing events and report, and `tests/test_cli.py::test_a_bucket_reads_end_to_end`. Through fsspec, with one optional extra per cloud — `qedro[s3]`, `qedro[gcs]`, `qedro[azure]` — and the same selection rule as a directory. Read from a real S3 bucket on 2026-10-23 with s3fs 2026.9.0 — the demo as `.ndjson`, the same 218 events as one object each, and openlineage-python 1.53.0's own output — and the Art. 30 record matched the one read from disk; the transcript is on #30. Set `AWS_REGION`, or grant `s3:GetBucketLocation`: without either a list-and-read role is refused. GCS and Azure go through the same code with their own backend and have not been run against a real cloud; [qedro-lab](https://github.com/cordata-tech/qedro-lab) reads all three from emulators — moto 5.2.5, fake-gcs-server 1.56.1 and Azurite 3.38.0 — and checks they give the same events as a directory, with qedro 0.25.0 on 2026-11-20, which tests the reading code and fsspec but not a real cloud's permissions. The OpenLineage Python client's `file` transport writes to a bucket through the same library, and its `composite` transport sends each event there as well as to an existing backend ([client configuration](https://openlineage.io/docs/client/python/configuration)), which makes a bucket the route for every catalog below that cannot give the events back |
| Kafka topic — `kafka://broker:9092/topic` | **works** | `tests/test_kafka.py`, against a stand-in broker that fails the test if anything subscribes or commits. With `qedro[kafka]` (confluent-kafka). Partitions are assigned, no consumer group is joined and no offset committed; `--since` maps to offsets through the broker's timestamp index; a window starting before the topic's retention withholds the mark (#59). Authentication through `QEDRO_KAFKA_*` in librdkafka's names. Read on 2026-11-21 from [qedro-lab](https://github.com/cordata-tech/qedro-lab)'s Kafka 4.4.0, filled by the OpenLineage Python client's own kafka transport (openlineage-python 1.55.0) from Airflow, dbt-ol, art30-emit and pipeline-runtime: the same 56 events as the directory beside it, and no consumer group on the broker afterwards |
| Amazon DataZone / SageMaker Unified Studio | **candidate** | The only catalog found that documents returning a posted event as it was sent: `GetLineageEvent` returns the event as the response body, and `ListLineageEvents` filters by `timestampAfter` and `timestampBefore` ([API reference](https://docs.aws.amazon.com/datazone/latest/APIReference/API_GetLineageEvent.html)). Two read actions, neither in the default domain policy. Whether custom facets such as `processing` survive, and how long events are kept, is not documented — check both on a real domain before building a reader |
| Google Dataplex Data Lineage API | **no** | It keeps a named list of Spark and GCP facets and drops the rest — "the Data Lineage API doesn't store all facets data" — keeps no dataset or input facets, and retains lineage for 30 days ([OpenLineage in Dataplex](https://docs.cloud.google.com/dataplex/docs/open-lineage)). A reader would lose `processing`, `tags` and `dataQualityAssertions`, which is everything the projections depend on beyond the graph. Keep a copy in a bucket with a composite transport instead |
| DataHub, OpenMetadata | **candidate** | Both accept OpenLineage and translate it into their own entity model; neither documents a way to read an event back. A reader would reconstruct runs from entities rather than read what was emitted, and neither says which facets survive the translation. Worth doing only where somebody runs one and cannot add a second transport |
| Egeria | **candidate** | Has its own API, and has not been checked for whether an event can be read back |
| Microsoft Purview, Databricks Unity Catalog | **no** | No route back to OpenLineage events. Purview's OpenLineage path was a sample connector converting to Apache Atlas entities, archived on 2026-09-21; Unity Catalog does not accept OpenLineage, and its lineage system tables cover Databricks' own jobs only |
| AWS Glue Data Catalog, to resolve the version a run read | **no** | The event already names the publisher — `source_published_by` and `source_published_release`, #25 — so reading the catalog would add a cloud dependency and no new fact, and would put catalog state where the record otherwise has evidence from the run. It would also be least reliable where a pinned version matters: on an Iceberg table written with `pyiceberg`'s defaults, the Glue version a descriptor pinned is gone two commits later unless the writing engine sets `glue.skip-archive=false`, measured in `pipeline-runtime`'s [`glue-iceberg-commit.md`](https://github.com/cordata-tech/pipeline-runtime/blob/main/docs/evidence/glue-iceberg-commit.md). A crawler keeps both the producer keys and the version, [`glue-crawler-recrawl.md`](https://github.com/cordata-tech/pipeline-runtime/blob/main/docs/evidence/glue-crawler-recrawl.md). If a projection comes to need the schema a run read, rather than its publisher, that is a separate `candidate` |
| Accepting pushed events into a store of ours | **no** | It would make Qedro a second lineage warehouse competing with the backend you already run, and re-acquire the precondition that reading OpenLineage removed. Adapters run client-side instead |

## Documents read, other than events

Not every input is lineage. These are the documents a run can be handed, and each is
read for a different reason — which matters, because most of them are assertions and
the page would be misleading if it listed them beside evidence without saying so.

| | State | Notes |
|---|---|---|
| `qedro.yaml` — controller, domains, mapping rules | **works** | `tests/test_config.py`. YAML, JSON or TOML. The `jobs:` rules are a **fallback**, labelled as asserted wherever a value comes from them |
| A vocabulary document | **works** | `tests/test_vocabulary.py`. Replaces the shipped GDPR baseline wholesale rather than merging with it |
| A declared-activities document, `--activities` | **works** | `tests/test_ropa.py::TestDeclaredActivities` and `tests/test_deployer.py::TestDeclaredUseCases`. Processing that emits no lineage, **merged into the record** and marked declared; any declared entry withholds the mark (#6) |
| A catalog's tag export, `--tags` | **works** | `tests/test_tag_export.py`. JSON lines or a JSON array, in the shape of Unity Catalog's `information_schema.table_tags` and `column_tags` or of Snowflake's `TAG_REFERENCES` (#86), a file or a directory as Spark writes one. Classifies a dataset **only for a key no event tagged it with**, labelled as from the export wherever it prints, and withholds the mark as a mapping does (#71). See *Classification vocabularies* below |
| An Iceberg table's metadata, `--table-metadata` | **works** | `tests/test_table_metadata.py`. The table's current `metadata.json`, a file or a directory, as the catalog's own tools give it, matched to a dataset by `location`. Read by `qedro erasure` as evidence of which snapshots a table still keeps, against real metadata from Iceberg 1.12.0's REST catalog before and after `expire_snapshots` (#75). With `--since`, also the erasure's instant: the first snapshot from then on that removed rows on balance, checked against the summaries of every kind of write in each delete mode (#91) |
| A Delta table's history, `--table-history` | **works** | `tests/test_table_history.py`. `DESCRIBE HISTORY` exported as JSON, a file per table named `<catalog>.<schema>.<table>.history.json`, or `<schema>.<table>.history.json` for a catalog with no catalog level, or a directory of them, matched to the dataset whose key ends in that name, in any case: a Unity Catalog table's, or the `symlinks` table name open-source Spark gives (#89). `operationParameters` and `operationMetrics` read as an object or as `[key, value]` pairs. Read by `qedro erasure` as evidence of when the erasure happened, with `--since`: the first `DELETE` at or after it that removed rows (#82); and of whether the files a table used before the erasure are gone: a removal, a purge where the removal only added deletion vectors, and a completed `VACUUM` whose retention window passed it. Against real histories from a Databricks serverless SQL warehouse, Runtime 19.15, after each step of a `DELETE`, `VACUUM` and `REORG … APPLY (PURGE)` with and without deletion vectors, `tests/fixtures/databricks-delta-history` (#81); and from open-source Delta Lake 4.4.1 on Spark 4.1 with openlineage-spark 1.55.0, which writes the same history, `tests/fixtures/spark-delta-erasure` and `spark-delta-erasure-history` (#89). A dbt model's rebuild reports the file it replaced in `numRemovedFiles` on Databricks as on open-source Delta, and a dbt seed's reload is a `CREATE OR REPLACE TABLE` with no metrics, read as replacing every file (`databricks-delta-history/dbt-rebuild`, #83) |
| A register, as a side of `qedro diff` | **works** | `tests/test_register.py`. The declared-activities shape plus `job` and `owner`, **never merged into a record** — it is an outside claim being checked against one (#24) |
| A record this tool wrote, as a side of `qedro diff` | **works** | `tests/test_compare.py::TestTheReaderMatchesTheWriter`. The JSON output of an earlier run, identified by its `qedro` block; schema 0 is a document from 0.1 to 0.3 and is read with the difference stated (#14) |
| A spreadsheet register | **candidate** | The trigger is written down rather than left to feel: the first register somebody actually has that is a CSV. What its columns mean is a different question from the one `register.py` answers |

## Emitters — who produces what we read

**This column needs no work from us**, which is the point of the design. Anything
that emits OpenLineage is readable. The second and third columns are what change
the output.

| | Lineage | Art. 30 `processing` facet | `dataQualityAssertions` | `sourceCodeLocation` |
|---|---|---|---|---|
| dbt | **works** — openlineage-dbt 1.53.0, `tests/fixtures/dbt-1.53`, read in `tests/test_ropa.py::TestOrchestrationParents` | no | not in the captured `dbt-ol run`, which ran no tests | not in the capture |
| Airflow | **works** — provider 2.20.1 on Airflow 3.3.1, `tests/fixtures/airflow-3.3.1`, read in `tests/test_ropa.py::TestOrchestrationParents`; and provider 2.21.0 on Airflow 3.4.0 under the scheduler, with dbt-ol run from a task as its child, `tests/fixtures/qedro-lab-airflow-3.4`, captured in [qedro-lab](https://github.com/cordata-tech/qedro-lab) and read in the same class. Capture under the scheduler: `airflow dags test` emits no `START` for the DAG run and files one task's hook-level SQL lineage under the next | no | not in the capture; a Great Expectations operator would send it | not in the capture: the provider sent `sourceCode`, the bash command itself |
| Spark | **works** — openlineage-spark 1.53.0 on Spark 4.2.0, `tests/fixtures/spark-4.2.0`, read in `tests/test_ropa.py::TestOrchestrationParents` | no | not in the capture | not in the capture |
| Spark with Iceberg's REST catalog, under Airflow | **works** — openlineage-spark 1.55.0 on Spark 4.1.4, Iceberg 1.12.0 through `apache/iceberg-rest-fixture` 1.10.1 with the files in S3, run from a task of qedro-lab's DAG, `tests/fixtures/qedro-lab-spark-4.1`, read in `tests/test_dataset_names.py::TestTheLabsSparkJob`. Each table is named by its `symlinks` identifier, the catalog's URI and `namespace.table` (#67), and the Spark application sits under the Airflow task through the `parent` facet. Each `createOrReplace` is two jobs, an `atomic_replace_table_as_select` and an `overwrite_by_expression`. Inside a composite transport, openlineage-spark 1.55.0 splits Kafka's `bootstrap.servers` Spark setting at its dots and sends nothing; a YAML configuration avoids it, and OpenLineage PR #5117 fixes it after 1.55.0 | no | not in the capture | not in the capture |
| dbt on Databricks | **works** — openlineage-dbt 1.55.0 with dbt-core 1.12.6 and dbt-databricks 1.13.0 on a Free Edition serverless SQL warehouse, `tests/fixtures/dbt-databricks-1.13`, read through every projection in `tests/test_dbt_databricks.py` (#77). Tables are named `databricks://<host>` + `catalog.schema.table` with no `symlinks` facet; qedro keys them `unity-catalog/catalog.schema.table`, as it keys the same table from Spark, so a table both write is one dataset, and the host stays in its location (#79). No facet names the table's format, so an erasure counts a Unity Catalog table as Delta, keeping earlier versions, and says it assumed so (#80). The parent `dbt-run-<project>` is a parent; `dbt seed` sends only the parent's events, so seeded tables appear only as inputs; a dbt test is an activity reading the table it checks. Unity Catalog's tags are not in the events, and a tag export classifies the tables by their three-part name. A dbt command that fails before writing `run_results.json` sends nothing | no | **yes**, from dbt tests: `not_null` and `unique` on `crm_customers`, as a dataset facet and as an input facet | not in the capture |
| dbt on Snowflake | **works** — openlineage-dbt 1.55.0 with dbt-core 1.12.7 and dbt-snowflake 1.12.5 on a trial account, `tests/fixtures/dbt-snowflake-1.12`, read through every projection in `tests/test_dbt_snowflake.py` (#78). Tables are named `snowflake://<ORG-ACCOUNT>` + `DATABASE.schema.table`, the database as the profile spells it and the schema and table as dbt writes them, where Snowflake keeps them upper-case; qedro keys a Snowflake table in Snowflake's case, the account and every unquoted part upper-cased, so `--dataset` finds it typed in any case and the location keeps the name as sent (#85). Two runs name every job and dataset the same way. The parent and `dbt seed` behave as on Databricks; each model's output carries `outputStatistics`. dbt builds every table transient, which no event says, so an erasure counts every Snowflake table as keeping earlier versions through Time Travel, and says it assumed so (#87). Object tags are not in the events; Snowflake's tag export, from either `TAG_REFERENCES` view, classifies the tables with `--tags` (`tests/fixtures/dbt-snowflake-1.12-account`, #86); `ACCESS_HISTORY` names the same statements by the query id `externalQuery` carries, and nothing reads it (#76) | no | **yes**, from dbt tests: `not_null` and `unique` on `crm_customers`, as a dataset facet and as an input facet | not in the capture |
| Spark on Databricks | **works** — openlineage-spark 1.55.0 on Databricks Runtime 15.4 LTS, classic compute, `tests/fixtures/databricks-15.4`, read through every projection in `tests/test_dataset_names.py::TestTheDatabricksCapture`. Unity Catalog tables are named by their `symlinks` identifier (#67). Commands such as setting the catalog are jobs with no datasets, named on the scope's `no datasets` line and withholding the mark until a rule in the mapping file says what they are (#70). Two `RUNNING` events in one millisecond are two events, so the capture reads clean (#69). Unity Catalog's tags are not in the events; exported from `information_schema`, `tests/fixtures/databricks-15.4-tags`, `--tags` classifies the tables from them (#71). Databricks' own lineage table, `system.access.table_lineage`, names each table by the same three-part name as the `symlinks` facet and its storage by the same path, read beside the events in `tests/test_dataset_names.py::TestTheLineageSystemTable` from `tests/fixtures/databricks-15.4-lineage` (#73); qedro does not read it as a source. Serverless compute cannot install the listener | no | not in the capture | not in the capture; the Databricks job and notebook are in the `environment-properties` run facet |
| Flink | **works** — Flink 1.20.5 with `openlineage-flink` 1.53.0, `tests/fixtures/flink-1.20.5`, read in `tests/test_ropa.py::TestOrchestrationParents` | no | not in the capture | not in the capture |
| Dagster, Trino | **candidate** | no | — | — |
| `pipeline-runtime` | **works** — pipeline-runtime 0.2.13 sending through `OPENLINEAGE_CONFIG` from an Airflow task and naming it as parent, `tests/fixtures/qedro-lab-airflow-3.4`; pipeline-runtime 0.2.4, `tests/fixtures/pipeline-runtime-0.2.4`, read in `tests/test_cli.py::test_clean_read_earns_the_tombstone`; 0.2.10, which adds `OVERWRITE` on replaced outputs, in `tests/fixtures/pipeline-runtime-0.2.10` (#38) | **works** — on every job, including the `.validate` jobs since 0.2.4; `tests/test_ropa.py::test_the_processing_facet_is_read_from_the_pipeline_runtime_capture` | **works** — `tests/test_quality.py::test_assertions_are_read_from_the_pipeline_runtime_capture` | no |
| Anything else, wrapped in [`art30-emit`](https://github.com/cordata-tech/art30-emit) | **works** — art30-emit 0.1.0, `tests/fixtures/art30-emit-0.1.0`; and 0.2.0 launched from an Airflow task and naming it as parent, `tests/fixtures/qedro-lab-airflow-3.4`, read in `tests/test_ropa.py::TestOrchestrationParents` | **works** — the second emitter that sends it, and the only one that is not `pipeline-runtime`; `tests/test_ropa.py::TestTheArt30EmitCapture` | — | — |

Each `works` in the first column is a real capture from that emitter, run through every
projection. Flink is the narrowest of them: its integration reads lineage from a short
list of connectors rather than from the job's plan, so a Flink job using anything else
emits a job with no datasets, and the capture also names the source only on `START`.

The other columns say what the capture contained rather than what the integration can
emit in some configuration. Until 2026-09-17 they said *emits it* for
`sourceCodeLocation` on dbt, Airflow and Spark, and none of the five captures carries
it. What the captures found is tracked in #8, #9, #22 and #23.

The gap in the second column is the product problem rather than a coverage
problem. A pipeline emitting lineage but no `processing` facet produces a record
that falls back on the mapping file, which is assertion rather than evidence.
Closing it needs a small vendor-neutral emitter for the published facet rather than
another source adapter, which is what
[`art30-emit`](https://github.com/cordata-tech/art30-emit) is: `declare(...)` around
the work, or `art30-emit … -- <command>` around a command that cannot be imported.
It reaches the systems no integration can — a Lambda, a stored procedure, a cron
job — rather than adding the facet to dbt or Airflow, where it would have to come
from those projects.

## Facets read

| | State | Needed by |
|---|---|---|
| `processing` (this repo's Art. 30 facet) | **works** | `ropa` — `tests/test_ropa.py::TestProvenancePrecedence`, and against the real `pipeline-runtime` capture; the key is held to that capture by `tests/test_facet_schema.py` |
| `dataQualityAssertions` (standard, input facet) | **works** | `quality` — `tests/test_quality.py::TestReadingTheFacet`, and against the real `pipeline-runtime` capture |
| `sourceCodeLocation` (standard, job facet) | **works** | `provenance` — `tests/test_provenance.py::TestWalkingBackwards::test_the_code_and_commit_come_from_the_standard_facet`. None of the real captures carries it. Where it names no commit, the commit is read from `cordata_provenance.descriptor_git_commit`, which is where `pipeline-runtime` reports it, and the output says which facet named it — `tests/test_provenance.py::TestTheCommitAndItsVerdict`, including a pipeline-runtime 0.2.5 run from a git checkout. The standard facet is preferred and neither is required, because pipeline-runtime#13 may move the commit there (#33) |
| `schema` (standard, dataset facet) | **works** | dataset columns — `tests/test_events.py::TestDatasets::test_field_names_come_from_the_schema_facet` |
| `tags` (standard, dataset facet) | **works** — read, including `field`-level tags — `tests/test_events.py::TestTheTagsDatasetFacet`, and from a real capture in `tests/test_ropa.py::TestTheArt30EmitCapture` | classification, for the Art. 30(1)(c)–(f) fields (#13). The spec has it and both clients generate it — `openlineage-python` ships `TagsDatasetFacet` from 1.52.0 — but **no integration emits it** as of 1.53.0: the repository builds job and run tag facets only, and none of the four captures from dbt, Airflow, Spark or Flink carries one. What was missing is an emitter, and two now send it: `art30-emit`, and `pipeline-runtime` from 0.2.0 on what each job writes, read from the 0.2.4 capture in `tests/test_ropa.py::test_the_tags_facet_is_read_from_the_pipeline_runtime_capture`. pipeline-runtime sends `sensitivity`, `domain`, `residency` and `subject_type`, of which the last two are Art. 30 keys. A dataset's own tags reach every job in the window that touches it, named as declared by the job whose event carried them, so a job reading a dataset untagged is not left unclassified; a classification is never carried from one dataset to another — `tests/test_ropa.py::TestADatasetsOwnTagsReachEveryJobThatTouchesIt` (#32) |
| `lifecycleStateChange` (standard, dataset facet) | **works** | `erasure`, as the instant an erasure happened — `tests/test_erasure.py::TestTheTombstone` and, against the demo estate,
`tests/test_erasure.py::TestTheDemoEstate` — spelled in full because
`tests/test_compare.py::TestTheDemoEstate` is a different class. `DROP`, `TRUNCATE` and `OVERWRITE` are read as erasures and `ALTER`, `CREATE` and `RENAME` are not, because a rename is not a deletion. **Spark emits it** — `OVERWRITE` on every event of each overwriting write in the `spark-4.2.0` capture, read in `tests/test_erasure.py::TestChoosingTheErasureAmongSeveral` — and the dbt, Airflow and Flink captures carry none. Because Spark's overwrites are routine writes, candidates are counted per completed run, a drop or truncate is preferred over an overwrite, `--since` picks the first after it, and several overwrites with no `--since` withhold the mark (#29). Where the facet is absent, `--since` supplies the instant and the record says it was asserted |
| `dbt_model` (openlineage-dbt, output facet) and `lifecycleStateChange` on a descendant | **works** | `erasure`, to tell a rebuild from an append (#35) — `tests/test_erasure.py::TestHowADescendantWasWritten`, including against the `dbt-1.53` capture, whose models report `materialized: table`. `OVERWRITE`, `TRUNCATE` or `DROP` on a descendant's output, or dbt's `table` or `view`, is a rebuild; dbt's `incremental` or `snapshot` is an append, which withholds the mark because what the dataset held before the erasure is still in it. **pipeline-runtime says so from 0.2.10**, with `OVERWRITE` on every output a writer replaces whole ([pipeline-runtime#15](https://github.com/cordata-tech/pipeline-runtime/issues/15)), read from a real capture in `tests/test_erasure.py::TestARealEmitterSaysItRebuilt`; its 0.2.4 capture, kept beside it, says nothing (#38). Spark appends, Airflow and `art30-emit` say nothing either way, and their writes are reported as written without saying how. dbt does not report `--full-refresh`, so a full refresh of an incremental model reads as an append |
| `storage` and `catalog` (standard, dataset facets) | **works** | `erasure`, to tell a table that keeps earlier versions readable from one that does not (#75) — `tests/test_erasure.py::TestATableThatKeepsItsHistory`, and from a real capture in `::TestAnErasureOnARealIcebergTable`: `storageLayer` or `framework` of `iceberg`, `delta` or `hudi` makes a dataset rewritten in its current version only, and withholds the mark. openlineage-spark 1.55.0 sends both on every Iceberg table. The `version` facet on an input is kept as the version a rewrite read |
| `symlinks` (standard, dataset facet) | **works** | dataset names, in every projection — `tests/test_dataset_names.py`. The first identifier of type `TABLE` names the dataset, and where it is stored is kept as its location, which `--dataset` also finds. OpenLineage's Spark integration on Databricks names a Unity Catalog table by its storage path, `s3://<bucket>` and a path ending in the table's UUID, and its three-part name only here; a table created by `CREATE OR REPLACE TABLE … AS SELECT` also names a staging location on its first run, which the same identifier resolves to the table. Read from the capture on Databricks Runtime 15.4 with openlineage-spark 1.55.0 in `tests/fixtures/databricks-15.4` (#67). A Unity Catalog table has one key however its namespace is spelled — `unity-catalog` from Spark, `databricks://<host>` from `dbt-ol`, `unitycatalog://<host>` from the naming conventions — when its name has three parts and its catalog is not the workspace's Hive metastore (`hive_metastore`, `spark_catalog`), whose tables keep their host: `tests/test_dataset_names.py::TestOneUnityCatalogTableWhicheverToolNamesIt` (#79) |
| `parent` (standard, run facet) | **works** | `ropa`, to leave orchestration parents out of the activities — `tests/test_ropa.py::TestOrchestrationParents`, against real dbt, Airflow and Spark lineage: the dbt invocation, the Airflow DAG run, and the Spark application run |
| A model version per run | **works** for the standard `tags` run facet (key `model_version`) and `cordata_provenance.step_params.*.model_version` | `ropa --view deployer` — `tests/test_deployer.py`, including against the captured `pipeline-runtime` event in `docs/evidence/`. There is **no standard facet** for this, which is why the list is short and documented |
| The application release behind what a run read | **works** for `cordata_provenance.source_published_by` and `.source_published_release`, with `source_schema_version` and `source_table` naming what was published — `tests/test_provenance.py::TestTheApplicationBehindWhatWasRead`, and from a real capture in `tests/test_provenance.py::TestTheApplicationBehindWhatWasRead::test_read_from_the_pipeline_runtime_capture`. There is **no standard facet**: `datasetVersion` says which version a run read and never who published it, and `ownership` names owners of the dataset as a standing fact, with no release. pipeline-runtime emits them from 0.2.0, and the 0.2.4 capture carries them on every producing run (#31) |
| A signed-commit report | **works** for `cordata_provenance`, `gitProvenance`, `provenance` | `provenance` — `tests/test_provenance.py::TestEverySignatureSpellingIsRead`. There is **no standard spelling** for this, which is why the common answer is *unknown*. A verdict counts only when the step names a commit, from either source above; one sent with no commit is set aside and said to be, rather than read as *not signed* — the rule `pipeline-runtime`'s schema states as `dependentRequired` since 0.2.5, after its 0.2.4 wheel sent `false` with no commit (#33). From a checkout the 0.2.5 capture reports `signed: true` against a named commit |
| Everything else | **works** | Nothing. Facets are raw dictionaries and unknown ones arrive intact — the shallow-model rule, and why this table is short; `tests/test_events.py::TestFacets::test_the_raw_event_survives_for_facets_nobody_modelled` |

## Classification vocabularies

`ropa` reports classification as of #13: categories of personal data and of data
subjects, residency and retention, read from the standard `tags` dataset facet and
resolved against the loaded vocabulary. The adapters below are ways a classification
could arrive from a catalog instead; they are adapters onto one vocabulary, never the
shape of the model.

**The trigger for building the first one, written down rather than left to feel: an
organisation whose classification lives in a catalog and *not* in the events.** #13 set
out expecting to need one and did not — the standard `tags` dataset facet carried
categories, subjects, residency and retention — so the demand that would justify a
catalog adapter has not appeared yet. The interface is extracted at the **second**
adapter, not the first: one member is not a set, and a shape fitted to whichever
catalog arrives first is how *source-neutral* quietly becomes *LakeFormation-shaped*.

**Unity Catalog met the trigger in #71**: openlineage-spark on Databricks sends no
tags, and the catalog returns them from `information_schema`. The first adapter is
therefore an export rather than a connection — a file in the shape of those views,
which qedro reads and never asks for — and it is matched to datasets by the table's
full name, so nothing in it knows which catalog wrote the export.

**The second adapter extracted the interface, in #75**: an Iceberg table's metadata,
read by `qedro erasure`. What the two share is in `src/qedro/supplied.py` and is only
where a document is and how a path names it, a file or a directory with a writer's
markers passed over, and an error naming the file a user handed qedro that it cannot
read. What a document means, and how it finds its dataset, stays with each: a tag export
by a table's full name, table metadata by its storage location.

**A catalog value is an assertion, not evidence, and the record has to say so.** A
catalog answers *what is the policy on this dataset right now*; an Art. 30 record
answers *what happened, and can I prove it*. A classification read today is not
evidence about a run in March, so it would arrive below `FACET` in the provenance
order and be marked as asserted wherever it printed — the same treatment the mapping
file gets. Wiring a current-state lookup in as though it were evidence is the mistake
this row exists to prevent.

| | State |
|---|---|
| A loaded vocabulary document (YAML / JSON / TOML) | **works** — `src/qedro/vocabularies/dsgvo.yaml`, `tests/test_vocabulary.py`. The shipped document carries `purpose`, `legal_basis`, and, for v0.3, `data_category`, `special_category` (closed on the Art. 9(1) list), `subject_type`, `residency` and `retention` |
| Unity Catalog tags, from an export of `information_schema.table_tags` and `column_tags` | **works** — `tests/test_tag_export.py`, against the tags exported beside the capture on Databricks Runtime 15.4, `tests/fixtures/databricks-15.4-tags`. A tag export classifies a dataset whose full name, `catalog.schema.table`, ends its key — where a `symlinks` table identifier puts it — and a table no dataset matches is named on the scope's `tag export` line and attached to nothing. Read as what the catalog held when exported: below an emitted facet, labelled `(tag export)`, and a reason to withhold the mark (#71) |
| Snowflake object tags, from an export of `TAG_REFERENCES` | **works** — `tests/test_tag_export.py` and `tests/test_dbt_snowflake.py`, against both views exported from a trial account, `tests/fixtures/dbt-snowflake-1.12-account`: the database's `INFORMATION_SCHEMA.TAG_REFERENCES` and `TAG_REFERENCES_ALL_COLUMNS`, and `SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES`. A row is recognised by Snowflake's columns, names its table `OBJECT_DATABASE.OBJECT_SCHEMA.OBJECT_NAME` as qedro keys it (#85), and its tag by `TAG_NAME`, read lower-case when Snowflake returns it upper-case. A table's tag repeated on each column (`APPLY_METHOD` `INHERITED`) and a tag on a table that no longer exists (`OBJECT_DELETED`) are counted on the scope's `tag export` line and not used (#86) |
| LakeFormation LF-tags | **candidate** — most likely to arrive through [`cordata-catalog-mcp`](https://github.com/cordata-tech/catalog-mcp), which is LF-tag-native by design. That binding is correct there and must not reach this side |
| GCP Data Catalog policy tags | **candidate** |
| Purview classifications | **candidate** |
| OpenMetadata glossary terms | **candidate** |

## Output

| | State |
|---|---|
| text, markdown, json | **works** — `tests/test_render.py`, parametrised over format **and** projection |
| xlsx | **works** — `tests/test_xlsx.py` |
| CSV | **candidate** — trivial, and nobody has asked |
| A person's sign-off beside the verdict | **works** for every projection and every format, with `--signoff` — `tests/test_signoff.py::TestEveryFormat`, which also asserts it never changes the verdict and that an unsigned record is byte-identical to before. `qedro sign` and `qedro status` keep and read it (#40) |
| What ran a step and where its data lives | **works** for the erasure record and the provenance chain, in every format, and in the Art. 30 record's JSON for each activity and dataset (`tests/test_stack.py::TestTheArt30Record`) — `tests/test_stack.py`, including what each real capture above yields: dbt on DuckDB, Spark and Airflow on local files, nothing for pipeline-runtime, whose `cordata://` namespaces are logical names and which sends no `jobType` facet. Read from the `jobType` facet or the `producer` URL and from the namespace scheme or the `dataSource` facet, never from a name; labels can be added in `qedro.yaml` under `platforms:` (#39). In the PDF trees each dataset and step has an icon for its kind — database, object storage, files or stream; transformation, orchestrator, processing engine or data quality — from `stack.KINDS`, with a legend naming the ones used, `tests/test_stack.py::TestKinds` and `::TestTheDiagram`. Vendor logos are not drawn |
| PDF, for the erasure record | **works** — `tests/test_render.py::TestThePdf`, and every erasure test that loops over formats reads the PDF back. The version somebody files, prints and signs (#37): the verdict first, then the descendant tree with each state labelled, the descendants and the scope statement. Byte-identical from the same events. An optional extra, `qedro[pdf]`, which installs reportlab |
| PDF, for the provenance chain | **works** — `tests/test_render.py::TestTheProvenancePdf`, and the provenance tests that loop over formats read the PDF back. The verdict, then the chain drawn from the published dataset back to its sources, each step's box naming its job, commit and signature in words and tinted where the step is not shown to be authorised; then the steps with their evidence, and the scope statement |
| PDF, for the Art. 30 record | **works** — `tests/test_render.py::TestTheArt30Pdf`, and every Art. 30 test that loops over formats reads the PDF back. The controller and the verdict, an overview of the activities, then one table per activity giving each Art. 30(1) item, its value and where the value came from, tinted where it is part of why the mark is withheld; declared activities say *no lineage* wherever the events would have spoken |
| PDF, for the other projections | **planned** — #56, the deployer view and the quality history. Until then `--out *.pdf` is refused with a sentence naming the workbook instead, `tests/test_render.py::TestPdfIsRefusedWhereItDoesNotExistYet` |
| PDF/A, the archival profile | **candidate** — reportlab does not produce it on its own; worth asking a DPO whether an archive requires it before building it (#56) |

## Python

| | State |
|---|---|
| 3.12, 3.13, 3.14 | **works** — CI runs all three |
| 3.11 and below | **no** — `datetime.fromisoformat` handles `Z` natively from 3.12, and adding a normalising workaround for older versions is a maintenance cost with no user behind it |

## Writing anywhere

| | State |
|---|---|
| Any write path into a system Qedro reads | **no** — read-only is a property of what the code can reach, not a policy. See [SECURITY.md](../SECURITY.md) |
| Files it is told to write | **yes**, and only those: the file named by `--out`, and the sign-off file `qedro sign` writes beside the record it is given (#40), which is only ever added to. Neither is a system Qedro reads lineage from |
