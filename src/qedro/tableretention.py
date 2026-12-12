"""A Snowflake table's retention, which says how long an erasure stays readable (#88).

Snowflake keeps a table's earlier data readable through Time Travel for the table's
retention period after it was overwritten: a `DELETE`'s rows, and the whole of a table a
`CREATE OR REPLACE` replaced. No lineage event says a table's retention or whether it is
transient (#87), so an erasure record counts every Snowflake table as keeping its
earlier data unless the user hands qedro an export of what Snowflake says about its
tables, with `--table-history` beside the Delta histories. Two statements, run in one
session, the second reading what the first returned:

    SHOW STREAMS IN ACCOUNT;
    WITH s AS (
      SELECT SPLIT_PART("table_name", '.', -1) AS table_name, COUNT(*) AS streams
      FROM TABLE(RESULT_SCAN(LAST_QUERY_ID())) GROUP BY 1)
    SELECT CURRENT_TIMESTAMP() AS EXPORTED_AT, t.*, COALESCE(s.streams, 0) AS STREAMS
    FROM <database>.INFORMATION_SCHEMA.TABLES t
    LEFT JOIN s ON s.table_name = t.TABLE_NAME;

or the same over `SNOWFLAKE.ACCOUNT_USAGE.TABLES`, which also lists the versions dropped or
replaced, as a JSON array or one row per line. An export is recognised by its columns
(`TABLE_CATALOG`, `TABLE_SCHEMA`, `TABLE_NAME`, `RETENTION_TIME`), one file for as many
tables as it lists, and each row is matched to the dataset whose Snowflake key ends in
`DATABASE.SCHEMA.TABLE` (#85). A row with no retention is a view, which stores nothing,
and is passed over.

Two columns the query adds are required. `EXPORTED_AT`: nothing else in the export says
when it was taken, and qedro judges whether a retention period has passed against that
moment, never against its own clock, so the same inputs give the same record. `STREAMS`:
a stream on a table that has not been read keeps the table's data past a retention under
14 days, up to its `MAX_DATA_EXTENSION_TIME_IN_DAYS` (14 unless set otherwise, at most 90;
https://docs.snowflake.com/en/user-guide/streams-intro), and no `TABLES` view shows
streams. `SHOW STREAMS` writes a stream's table as `DATABASE.SCHEMA.TABLE`, unquoted, on
the probe's account, where a stream created on a table with a retention of one day was
stale only after 14; how it writes a quoted name was not seen, so the query counts every
stream whose table has the same last part, in any schema or database: two tables of one
name can only make the record withhold longer.

Captured on a Snowflake trial account for #88 (`retention_probe.py` in
`cordata/snowflake-dbt-probe`), with Snowflake's documentation of Time Travel
(https://docs.snowflake.com/en/user-guide/data-time-travel), the table's data from before
a moment it was overwritten is readable until that moment plus `RETENTION_TIME` days.
The retention the export gives is the one applied: Snowflake moves data already in Time
Travel out when the period is shortened and keeps it longer when it is lengthened, so a
later change can only end it sooner than the record says or keep it as long. After that a
transient or temporary table keeps nothing; a permanent table's data is in Fail-safe for
seven more days, recoverable by Snowflake Support and readable by nobody
(https://docs.snowflake.com/en/user-guide/data-failsafe). Decided on #88: the record counts
data in Fail-safe as kept, since it can still be recovered, and withholds the mark until
those seven days have passed too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .tablehistory import Examined

#: The columns that make an export one of Snowflake's `TABLES` views.
COLUMNS = ("TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME", "RETENTION_TIME")

#: The columns the export query adds, without which nothing can be settled.
ADDED = ("EXPORTED_AT", "STREAMS")

#: How long Fail-safe keeps a permanent table's data after Time Travel, fixed by
#: Snowflake.
FAILSAFE = timedelta(days=7)

#: A retention at or above this is not extended by a stream (streams-intro).
STREAM_EXTENDS_BELOW = 14

#: Where the query is written out, for a message naming a missing column.
QUERY = (
    "the query in the documentation of `--table-history`: `SHOW STREAMS IN ACCOUNT`, then "
    "`SELECT CURRENT_TIMESTAMP() AS EXPORTED_AT, t.*, … AS STREAMS FROM "
    "<database>.INFORMATION_SCHEMA.TABLES t …`"
)


@dataclass(frozen=True)
class Table:
    """One row of the export: a table, whether it keeps Fail-safe, and its retention."""

    name: str
    transient: bool
    retention_days: int
    #: How many streams name a table of this name, from the query's `STREAMS`.
    streams: int = 0
    #: When it was dropped or replaced, from `ACCOUNT_USAGE.TABLES`' `DELETED`.
    dropped: datetime | None = None


@dataclass(frozen=True)
class TableRetention:
    """One export, and the moment Snowflake answered it."""

    file: str
    exported_at: datetime
    tables: tuple[Table, ...] = ()

    @property
    def updated(self) -> datetime:
        """When the export describes the tables: `EXPORTED_AT`."""
        return self.exported_at


def recognises(rows: Sequence[Any]) -> bool:
    """Whether *rows* are an export of Snowflake's `TABLES` view rather than a history."""
    return bool(rows) and isinstance(rows[0], Mapping) and all(c in rows[0] for c in COLUMNS)


def read(file: Path, rows: Sequence[Any]) -> TableRetention:
    """The export in *file*, whose rows `recognises` accepted."""
    tables = []
    exported = []
    for row in rows:
        if not isinstance(row, Mapping) or any(c not in row for c in COLUMNS):
            raise ConfigError(
                f"{file}: every row of a Snowflake table export has "
                f"{', '.join(f'`{c}`' for c in COLUMNS)}"
            )
        missing = [c for c in ADDED if row.get(c) in (None, "")]
        if missing:
            raise ConfigError(
                f"{file}: a Snowflake table export needs {' and '.join(f'`{c}`' for c in missing)}"
                ": when Snowflake answered it, and how many streams can keep a table's data "
                f"past its retention; export it with {QUERY}"
            )
        if row["RETENTION_TIME"] is None:
            continue  # a view, which stores nothing to keep
        try:
            exported.append(_time(row["EXPORTED_AT"]))
            retention = int(row["RETENTION_TIME"])
            streams = int(row["STREAMS"])
            dropped = _time(row["DELETED"]) if row.get("DELETED") else None
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"{file}: a row without a readable `EXPORTED_AT`, `RETENTION_TIME`, `STREAMS` "
                "or `DELETED`"
            ) from exc
        name = ".".join(str(row[c]) for c in ("TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME"))
        tables.append(
            Table(
                name=name,
                transient=_yes(row.get("IS_TRANSIENT")) or _yes(row.get("IS_TEMPORARY")),
                retention_days=retention,
                streams=streams,
                dropped=dropped,
            )
        )
    if not exported:
        raise ConfigError(f"{file}: a Snowflake table export that lists no table")
    # Rows of one query share its CURRENT_TIMESTAMP(); for exports put together, the
    # earliest is the moment all of them describe.
    return TableRetention(file=str(file), exported_at=min(exported), tables=tuple(tables))


def _tail(key: str) -> str:
    """A Snowflake dataset key's `DATABASE.SCHEMA.TABLE`, upper-cased as #85 keys it."""
    return key.rsplit("/", 1)[-1].upper()


def located(exports: Iterable[TableRetention], key: str) -> tuple[TableRetention, Table] | None:
    """The export and row for the table keyed *key*: the table as it stands if the export
    lists it, else the version most recently dropped. The latest export wins."""
    tail = _tail(key)
    for export in sorted(exports, key=lambda e: e.exported_at, reverse=True):
        rows = [t for t in export.tables if t.name.upper() == tail]
        live = [t for t in rows if t.dropped is None]
        if live:
            return export, live[0]
        if rows:
            return export, max(rows, key=lambda t: t.dropped or datetime.min.replace(tzinfo=UTC))
    return None


def examine(export: TableRetention, table: Table, overwritten: datetime | None) -> Examined:
    """Whether the data *table* held before it was *overwritten* is still readable."""
    if overwritten is None:
        return Examined(
            held="no write since appears in the events, so nothing shows the data from "
            "before was overwritten"
        )
    days = table.retention_days
    period = f"{days} {'day' if days == 1 else 'days'}"
    until = overwritten + timedelta(days=days)
    written = f"overwritten at {overwritten.isoformat()}"
    if export.exported_at < until:
        return Examined(
            held=f"{written}, and Time Travel keeps the table as it stood before that "
            f"readable for its retention of {period}, until {until.isoformat()}"
        )
    if table.streams and days < STREAM_EXTENDS_BELOW:
        n = table.streams
        return Examined(
            held=f"{written}; its retention of {period} ended at {until.isoformat()}, but "
            f"{n} {'stream names' if n == 1 else 'streams name'} a table of its name, and a "
            "stream not yet read keeps the table's data past a retention under 14 days, up to "
            "its `MAX_DATA_EXTENSION_TIME_IN_DAYS`; the export cannot say whether it was read"
        )
    if table.transient:
        return Examined(
            gone=f"{written}; its retention of {period} ended at {until.isoformat()}, no "
            "stream names it, and a transient table has no Fail-safe"
        )
    failsafe = until + FAILSAFE
    if export.exported_at < failsafe:
        return Examined(
            held=f"{written}; its retention of {period} ended at {until.isoformat()}, and "
            f"Fail-safe keeps a permanent table's data until {failsafe.isoformat()}, "
            "recoverable by Snowflake Support"
        )
    return Examined(
        gone=f"{written}; its retention of {period} ended at {until.isoformat()}, no stream "
        f"names it, and Fail-safe's seven days ended at {failsafe.isoformat()}"
    )


def _yes(raw: Any) -> bool:
    return str(raw).strip().upper() in ("YES", "TRUE", "Y")


def _time(raw: Any) -> datetime:
    """A time as a Snowflake client writes it, with a space or a `T`; UTC with no offset."""
    at = datetime.fromisoformat(str(raw))
    return at if at.tzinfo else at.replace(tzinfo=UTC)
