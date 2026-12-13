# Snowflake: three erasures, each table's retention exported inside it and after it

A Snowflake trial account (Enterprise, AWS EU Zurich), for #88: three tables from which a
`DELETE` removed one row on 2026-12-12, the export of Snowflake's `TABLES` view that
`qedro erasure --table-history` reads, taken inside the tables' one-day retention and
after it, and what Snowflake itself showed at each moment. Real exports, not
hand-written, from `retention_probe.py` in `cordata/snowflake-dbt-probe`.

**What ran**, in the account's database `ACME_PROBE`, every table with
`DATA_RETENTION_TIME_IN_DAYS` 1 from the account and nothing narrower:

- qedro-lab's seeds and four dbt models, built by `dbt-ol` 1.55.0 with dbt-core 1.12.7 and
  dbt-snowflake 1.12.5, every one transient, as dbt-snowflake builds them;
- the work of `snowflake-sql-warehouse`, statement for statement, among it a permanent
  table `BI.REVENUE_BY_CUSTOMER` and, at 16:19:41 UTC, a `DELETE` of customer `C0001` from
  it;
- at 16:19:42, a `DELETE` of `C0001` from the transient `ACME.CRM_CUSTOMERS`;
- a permanent table `STREAM_CHECK.THROWAWAY` with a stream on it that nothing read, a row
  inserted into it, and at 16:46:18 a `DELETE` of that row.

**The files:**

- `events/dbt-ol-events.jsonl`: the 26 events `dbt-ol` wrote.
- `events/warehouse-lineage.jsonl`: 34 runs warehouse-lineage 0.2.0 wrote from
  `ACCOUNT_USAGE.ACCESS_HISTORY` joined to `QUERY_HISTORY`, exported at 18:34 UTC that day,
  with `--reported dbt-ol-events.jsonl`, among them each `DELETE` as a run with `jobType`
  `DELETE` and the table as its output. The probe's own reads, which follow, are `SELECT`
  runs that write nothing.
- `during/acme_probe.tables.history.json`: the export, taken at 2026-12-13 08:27:01 UTC,
  inside every table's retention, with the query `docs/erasure.md` gives: `SHOW STREAMS IN
  ACCOUNT`, then `INFORMATION_SCHEMA.TABLES` with `EXPORTED_AT` and `STREAMS`.
- `after/acme_probe.tables.history.json`: the same at 2026-12-13 20:04:25 UTC, past each
  `DELETE` plus one day.
- `observed/time_travel_reads.during.json` and `.after.json`: for each table, how many of
  the deleted rows a query read then, and as the table stood before its `DELETE`
  (`BEFORE(STATEMENT => <its query id>)`), or the error Snowflake gave.
- `observed/table_storage_metrics.after.json`: `ACCOUNT_USAGE.TABLE_STORAGE_METRICS` for
  the database at 20:04, each table object's active, Time Travel and Fail-safe bytes.

**What was replaced:** the account identifier, by `ACMEORG-AC00000`, in the `dbt-ol`
events; the history and the exports hold none. The user they name is the probe's service
user, `PROBE_USER`. The seed data's customers are qedro-lab's fictitious ones.

**What Snowflake did**, which `tests/test_table_retention.py::TestTheTrialAccount` holds
the record to:

| Table | At 08:27 | At 20:04 |
|---|---|---|
| `BI.REVENUE_BY_CUSTOMER`, permanent | the row read before the `DELETE` | refused; 0 Time Travel bytes, 3,072 in Fail-safe |
| `ACME.CRM_CUSTOMERS`, transient | the row read before the `DELETE` | refused; 0 bytes in either |
| `STREAM_CHECK.THROWAWAY`, permanent, a stream nobody read | the row read before the `DELETE` | refused; 1,024 Time Travel bytes still stored |

The stream kept the table's data past its retention without keeping it readable through
Time Travel; the record says the stream keeps it, and withholds.
