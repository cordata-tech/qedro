"""A Delta table's history, which says whether an erasure is gone from its files (#81).

A Delta table keeps the files an earlier version used until `VACUUM` removes them,
and no lineage event shows a `VACUUM`. Unlike an Iceberg table, no single file lists
what is still kept (`tablemetadata`); it follows from the table's history, which
`DESCRIBE HISTORY` gives, one row per version, with what each operation did.

Captured on Databricks (serverless SQL, Runtime 19.15, #81) and checked against what
the operations did to the files, the erased rows are gone from the table's files when:

- the version that removed them is past, which is the first write since that reports
  removing files (`numRemovedFiles`, as a `DELETE` without deletion vectors did) or
  replaces the table (`REPLACES`) or, where the write only marked them with deletion
  vectors (`numDeletionVectorsAdded`), the later `REORG TABLE … APPLY (PURGE)`
  (`applyPurge`) that rewrote those files. A dbt model's rebuild, `CREATE OR REPLACE
  TABLE AS SELECT`, reports the files it replaced in `numRemovedFiles`; a dbt seed's
  reload is a `CREATE OR REPLACE TABLE` with no metrics at all, then a `WRITE` into the
  new table, and drops every file all the same (#83);
- and a `VACUUM` completed whose retention window had passed that version: `VACUUM
  START`'s `specifiedRetentionMillis`, else `defaultRetentionMillis`, before its own
  time is after the removal. A `VACUUM` before the purge removes nothing of them.

Databricks refuses time travel past `delta.deletedFileRetentionDuration` whether or not
the files are still there, so a refused `VERSION AS OF` is not evidence they are gone;
the rule rests on the file operations the history records.

A user hands qedro one export per table with `--table-history`, named after the table:
`<catalog>.<schema>.<table>.history.json`, or `<schema>.<table>.history.json` where the
catalog has no catalog level, as open-source Spark's own does (#89); a JSON array of
`DESCRIBE HISTORY`'s rows or one row per line. It is matched to the dataset whose key
ends in that name (`named`). `operationParameters` and `operationMetrics` are read as an object or
as a list of `[key, value]` pairs, the two ways a client returns a map. qedro reads no
catalog, so a record reproduces from its inputs (`supplied`), and it names the file and
the newest version the export holds.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import supplied, words
from .errors import ConfigError

if TYPE_CHECKING:
    from .tableretention import TableRetention

#: A directory of exports holds `<catalog>.<schema>.<table>.history.json`; the other
#: exports a user may keep beside them (`DESCRIBE DETAIL`, `SHOW TBLPROPERTIES`) are
#: passed over.
SUFFIXES = (".history.json", ".history.jsonl")


@dataclass(frozen=True)
class Version:
    """One row of the history: a version, when it was committed, and what it did."""

    version: int
    at: datetime
    operation: str
    parameters: Mapping[str, str] = field(default_factory=dict)
    metrics: Mapping[str, str] = field(default_factory=dict)

    def count(self, metric: str) -> int:
        try:
            return int(self.metrics.get(metric, 0) or 0)
        except ValueError:
            return 0

    @property
    def label(self) -> str:
        return f"{words.code(self.operation)} at version {self.version}, {self.at.isoformat()}"


@dataclass(frozen=True)
class TableHistory:
    """One table's history export, as it stood when it was taken."""

    file: str
    #: The table's Unity Catalog name, `catalog.schema.table`, from the file's name.
    name: str
    versions: tuple[Version, ...] = ()

    @property
    def updated(self) -> datetime:
        """The newest version the export holds, which is when it describes the table."""
        return max(v.at for v in self.versions)


@dataclass(frozen=True)
class Examined:
    """Whether the files holding what was erased are gone, and the versions that say so.

    `held` is the reason they may still be there, or "" when the history shows them
    removed; `gone` says by which versions, for the record to name either way.
    """

    held: str = ""
    gone: str = ""


def load(paths: Sequence[str]) -> tuple[TableHistory | TableRetention, ...]:
    """Every table history *paths* name, a file each, or none when none is given: a
    Delta table's `DESCRIBE HISTORY`, or an export of Snowflake's `TABLES` view, which
    says how long each table it lists keeps its earlier data (`tableretention`, #88)."""
    return tuple(_read(f) for f in supplied.files(paths, SUFFIXES, what="table history"))


def _tail(key: str) -> str:
    """The table's name a dataset's key ends in, after its last `/`, for comparing."""
    return key.rsplit("/", 1)[-1].lower()


def named(
    histories: Sequence[TableHistory], key: str, keys: Iterable[str] = ()
) -> TableHistory | None:
    """The history of the table keyed *key* (#81, #89): the export whose name is the end
    of the key after its last `/`, where a `symlinks` table identifier puts a table's
    name: `unity-catalog/<catalog.schema.table>` on Databricks (#79), or
    `file:/<warehouse>/<schema.table>` from open-source Spark's own catalog. Compared
    without regard to case, as those catalogs compare a table's name.

    With *keys*, the datasets an export could be meant for, an export whose name ends
    more than one of them is ambiguous and matches none (`ambiguous`).
    """
    tail = _tail(key)
    found = next((h for h in histories if h.name.lower() == tail), None)
    if found is None or sum(1 for k in set(keys) if _tail(k) == tail) > 1:
        return None
    return found


def ambiguous(histories: Sequence[TableHistory], keys: Iterable[str]) -> tuple[str, ...]:
    """The exports whose name ends more than one of *keys*, so none is chosen (#89)."""
    tails = [_tail(k) for k in set(keys)]
    return tuple(h.file for h in histories if tails.count(h.name.lower()) > 1)


#: Metrics a write reports when it marks rows deleted rather than rewriting their files.
MARKS = ("numDeletionVectorsAdded", "numDeletionVectorsUpdated")

#: Operations that replace a table outright, dropping every file it had whatever their
#: metrics say: Databricks records a dbt seed's reload as `CREATE OR REPLACE TABLE`
#: with empty `operationMetrics` (#83), and the `AS SELECT` forms are a model's rebuild.
REPLACES = ("CREATE OR REPLACE TABLE", "REPLACE TABLE")


def _replaces(version: Version) -> bool:
    return version.operation.upper().startswith(REPLACES)


def deletions(history: TableHistory, since: datetime) -> list[Version]:
    """The `DELETE`s at or after *since* that removed rows, oldest first (#82).

    The erasure's instant on a Delta table, which sends no `lifecycleStateChange`
    for a `DELETE`. Only `DELETE` counts: a `MERGE` or `UPDATE` may remove rows too,
    but its history row does not say whether that was the erasure or the day's
    load, and a `DELETE` that removed no rows (`numDeletedRows` 0) erased nothing.
    """
    return sorted(
        (
            v
            for v in history.versions
            if v.operation.upper() == "DELETE" and v.at >= since and v.count("numDeletedRows")
        ),
        key=lambda v: v.version,
    )


def examine(history: TableHistory, boundary: datetime) -> Examined:
    """Whether the files *history*'s table used before *boundary* are gone."""
    versions = sorted(history.versions, key=lambda v: v.version)
    first = versions[0]
    if first.at >= boundary:
        if first.version == 0:
            return Examined(gone=f"the table has no version from before: {first.label}")
        return Examined(
            held=f"the export starts at {first.label}, after the boundary, so it no longer "
            "shows the versions from before"
        )
    since = [v for v in versions if v.at >= boundary]
    removal = next(
        (
            v
            for v in since
            if v.count("numRemovedFiles") or _replaces(v) or any(v.count(m) for m in MARKS)
        ),
        None,
    )
    if removal is None:
        return Examined(held="no version since removed or rewrote a file")
    removed_by = removal.label
    if any(removal.count(m) for m in MARKS):
        purge = next(
            (
                v
                for v in versions
                if v.version > removal.version
                and v.operation.upper().startswith("REORG")
                and str(v.parameters.get("applyPurge", "")).lower() == "true"
            ),
            None,
        )
        if purge is None:
            return Examined(
                held=f"{removal.label} marked rows deleted with deletion vectors, and no "
                "`REORG TABLE … APPLY (PURGE)` has rewritten their files since, so the rows "
                "are still in the table's current files"
            )
        removal, removed_by = purge, f"{removed_by}, purged by {purge.label}"
    vacuums = _vacuums(versions, after=removal.version)
    for start, retention in vacuums:
        if start.at - retention > removal.at:
            return Examined(
                gone=f"removed by {removed_by}; {start.label} kept no file removed before "
                f"{(start.at - retention).isoformat()}"
            )
    if not vacuums:
        return Examined(
            held=f"removed from the table by {removed_by}, and no `VACUUM` has completed since, "
            "so the files are still in storage"
        )
    start, retention = vacuums[-1]
    return Examined(
        held=f"removed from the table by {removed_by}; the latest {start.label} keeps files "
        f"removed after {(start.at - retention).isoformat()}, which includes them"
    )


def _vacuums(versions: Sequence[Version], *, after: int) -> list[tuple[Version, timedelta]]:
    """Each completed `VACUUM` after version *after*: its start, and the retention it kept."""
    out = []
    starts: dict[int, Version] = {}
    for v in versions:
        operation = v.operation.upper()
        if operation == "VACUUM START":
            starts[v.version] = v
        elif operation == "VACUUM END" and v.version > after:
            if str(v.parameters.get("status", "")).upper() != "COMPLETED":
                continue
            start = max((s for n, s in starts.items() if n < v.version), key=lambda s: s.version,
                        default=None)  # fmt: skip
            if start is None or start.version <= after:
                continue
            millis = start.parameters.get("specifiedRetentionMillis") or start.parameters.get(
                "defaultRetentionMillis"
            )
            try:
                retention = timedelta(milliseconds=int(millis or ""))
            except ValueError:
                continue
            out.append((start, retention))
    return out


def _read(file: Path) -> TableHistory | TableRetention:
    from . import tableretention  # it imports `Examined` from here

    try:
        text = file.read_text(encoding="utf-8")
        stripped = text.lstrip()
        rows = (
            json.loads(text)
            if stripped.startswith("[")
            else [json.loads(line) for line in text.splitlines() if line.strip()]
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{file}: not a table history qedro can read ({exc})") from exc
    if tableretention.recognises(rows):
        return tableretention.read(file, rows)
    name = file.name
    for suffix in (*SUFFIXES, ".jsonl", ".json"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    if len(name.split(".")) not in (2, 3) or not all(name.split(".")):
        raise ConfigError(
            f"{file}: name a table history after its table, "
            "`<catalog>.<schema>.<table>.history.json`, or `<schema>.<table>.history.json` "
            "for a catalog that has no catalog level"
        )
    versions = tuple(_version(file, row) for row in rows)
    if not versions:
        raise ConfigError(f"{file}: a table history with no versions")
    return TableHistory(file=str(file), name=name, versions=versions)


def _version(file: Path, row: Any) -> Version:
    if not isinstance(row, Mapping) or not isinstance(row.get("operation"), str):
        raise ConfigError(
            f"{file}: every row of a table history is one of `DESCRIBE HISTORY`'s, "
            "with `version`, `timestamp` and `operation`"
        )
    try:
        version = int(row["version"])
        at = _time(row["timestamp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"{file}: a row without a readable `version` or `timestamp`") from exc
    return Version(
        version=version,
        at=at,
        operation=row["operation"],
        parameters=_pairs(row.get("operationParameters")),
        metrics=_pairs(row.get("operationMetrics")),
    )


def _pairs(raw: Any) -> dict[str, str]:
    """A map as an object or as `[key, value]` pairs, with every value as a string."""
    if isinstance(raw, Mapping):
        items = raw.items()
    elif isinstance(raw, list):
        items = (p for p in raw if isinstance(p, list | tuple) and len(p) == 2)
    else:
        return {}
    return {str(k): "" if v is None else str(v) for k, v in items}


def _time(raw: Any) -> datetime:
    """A history timestamp: ISO 8601 with a space or a `T`, or epoch milliseconds. One
    with no offset is UTC, the session time zone a SQL warehouse uses unless set."""
    if isinstance(raw, int | float):
        return datetime.fromtimestamp(raw / 1000, tz=UTC)
    at = datetime.fromisoformat(str(raw))
    return at if at.tzinfo else at.replace(tzinfo=UTC)
