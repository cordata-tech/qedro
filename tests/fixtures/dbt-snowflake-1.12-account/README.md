What the Snowflake account itself recorded of the dbt run in `dbt-snowflake-1.12`, as
its own views returned it (#78, #76, #86). Real exports, not hand-written: written by
`export.py` in `cordata/snowflake-dbt-probe` with the Snowflake Python connector, a
JSON array per file, rows as Snowflake returned them with VARIANT columns parsed from
their JSON text, the session in UTC. The account identifier was replaced as in the
events (`ACMEORG-AC00000`); the user is the probe's service user, `PROBE_USER`.

- `tags/information_schema.json`: `ACME_PROBE.INFORMATION_SCHEMA.TAG_REFERENCES` and
  `TAG_REFERENCES_ALL_COLUMNS` for `ACME_PROBE.ACME.CRM_CUSTOMERS`, exported straight
  after the run. 14 rows: the table's two tags, the tag set on `email`, and the table's
  tags repeated on each column with `APPLY_METHOD` `INHERITED`.
- `tags/account_usage.json`: `SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES` for the database,
  exported the next morning, since the view lags by up to two hours. 5 rows, every one
  set directly: the three live tags, and the two on the first run's `CRM_CUSTOMERS`,
  which the second run replaced, with `OBJECT_DELETED` set.
- `access_history.json`: `SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY` joined to
  `QUERY_HISTORY` for `QUERY_TYPE`, `QUERY_TEXT`, `QUERY_TAG` and `EXECUTION_STATUS`,
  every query from a minute before the first event that read or wrote an object in
  `ACME_PROBE`, exported the next morning (up to three hours' lag). 14 queries: the three
  seed loads, four `CREATE_TABLE_AS_SELECT` per `run` (`OBJECT_MODIFIED_BY_DDL` `CREATE`
  on the first, `REPLACE` on the second), and one `SELECT` per dbt test. Objects are
  named upper-case. The seed loads' query text holds qedro-lab's fictitious customers.

`--tags` reads both tag exports as they are (#86), and the tests hold it to them.
Nothing reads `ACCESS_HISTORY` yet (#76); it is here so that work is built against
what Snowflake returns.
