"""An Iceberg table's metadata, which says what its history still holds (#75).

An Iceberg table keeps earlier snapshots readable, through time travel, until they
are expired, and no lineage event shows an expiry: a capture on openlineage-spark
1.55.0 sent `expire_snapshots` as a job with no datasets. The table's own metadata
file says which snapshots it still keeps, and when each was committed, so it says
whether a snapshot from before an erasure is still there.

A user hands qedro the table's current `metadata.json`, as the catalog's own tools
give it, with `--table-metadata`; qedro reads no catalog and lists no bucket, so the
record reproduces from the same inputs (`supplied`). It is the engine's own record of
the table, written at commit time, so it is evidence, of the table as it stood at
its `last-updated-ms`, which the record names.

Read, from the table spec (https://iceberg.apache.org/spec/#table-metadata-fields),
and checked against files Iceberg 1.12.0's REST catalog served: `location`,
`last-updated-ms`, `current-snapshot-id`, `snapshots[]` with `snapshot-id`,
`timestamp-ms` and `summary`, and `refs`, the branches and tags, each naming a
`snapshot-id`.

The metadata also says when the erasure happened (#91), as a Delta history's `DELETE`
does (#82). A row-level `DELETE` sends no `lifecycleStateChange`, and Spark's
copy-on-write `DELETE` commits an `overwrite`, as `INSERT OVERWRITE`, `UPDATE` and
`MERGE` do, so the operation's name cannot say which commit removed rows. The
summary's counts can: `REMOVES` and `removed`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import supplied
from .errors import ConfigError

#: A directory of metadata holds `NNNNN-<uuid>.metadata.json` or `vN.metadata.json`.
SUFFIXES = (".metadata.json", ".json")

#: Snapshot operations that can remove rows (#91). `append` only adds, and `replace`
#: rewrites files without changing what the table holds, as a compaction does.
REMOVES = ("delete", "overwrite")


@dataclass(frozen=True)
class Snapshot:
    """One snapshot the table keeps: its id, as the lineage's `version` facet gives
    it, when it was committed, and what its summary says it did."""

    id: str
    committed: datetime
    #: The summary's `operation`: `append`, `replace`, `overwrite` or `delete`.
    operation: str = ""
    #: Rows the commit removed on balance (#91): how far the table's live rows fell,
    #: which is the records in the data files it removed less those it wrote back, plus
    #: the position deletes it added less those it removed. A copy-on-write `DELETE`
    #: rewrites a file without the row, so it removes the file's records and adds all
    #: but one back; a merge-on-read one adds a position delete or deletion vector. An
    #: `UPDATE` in either mode comes to 0, including a merge-on-read one, which replaces
    #: the table's delete file with one holding the old positions and the new.
    #: Equality deletes added are left out, since an upserting writer sends them on
    #: every write.
    #:
    #: It is a lower bound. A commit that removes data files while position or equality
    #: deletes it leaves in place were outstanding may count rows those deletes had
    #: already removed: a copy-on-write `UPDATE` of a file with a merge-on-read delete
    #: in it removes 3 records and writes 2 back, and the delete stays. So up to that
    #: many records are not counted, and such a commit can count low, never high; one
    #: that counts nothing leaves the erasure on `--since`.
    removed: int = 0


@dataclass(frozen=True)
class TableMetadata:
    """One table's metadata file, as it stood when it was written."""

    file: str
    location: str
    updated: datetime
    current: str
    snapshots: tuple[Snapshot, ...] = ()
    #: Branch and tag names, each with the snapshot id it references.
    refs: Mapping[str, str] = field(default_factory=dict)

    def snapshot(self, snapshot_id: str) -> Snapshot | None:
        return next((s for s in self.snapshots if s.id == snapshot_id), None)

    def refs_to(self, snapshot_id: str) -> tuple[str, ...]:
        """The branches and tags that keep *snapshot_id* alive."""
        return tuple(sorted(name for name, ref in self.refs.items() if ref == snapshot_id))


def load(paths: Sequence[str]) -> tuple[TableMetadata, ...]:
    """Every table's metadata *paths* name, a file each, or none when none is given."""
    return tuple(_read(f) for f in supplied.files(paths, SUFFIXES, what="table metadata"))


def deletions(table: TableMetadata, since: datetime) -> list[Snapshot]:
    """The snapshots at or after *since* that removed rows, oldest first (#91).

    Without `--since` none is asked for: on a table pruned or rebuilt on a schedule,
    the latest commit that removed rows is as likely the schedule as the erasure.
    """
    return sorted(
        (s for s in table.snapshots
         if s.operation in REMOVES and s.committed >= since and s.removed > 0),
        key=lambda s: (s.committed, s.id),
    )  # fmt: skip


def located(tables: Sequence[TableMetadata], location: str) -> TableMetadata | None:
    """The metadata whose table lives at *location*, the dataset's storage path."""
    wanted = location.rstrip("/")
    return next((t for t in tables if t.location.rstrip("/") == wanted), None)


def _read(file: Path) -> TableMetadata:
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{file}: not table metadata qedro can read ({exc})") from exc
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{file}: table metadata is a JSON object")
    location, updated = raw.get("location"), raw.get("last-updated-ms")
    if not isinstance(location, str) or not isinstance(updated, int):
        raise ConfigError(
            f"{file}: not an Iceberg table's metadata — it needs `location` and `last-updated-ms`"
        )
    snapshots = tuple(
        Snapshot(
            id=str(s["snapshot-id"]),
            committed=_time(s["timestamp-ms"]),
            operation=str(_summary(s).get("operation", "")),
            removed=_removed(_summary(s)),
        )
        for s in raw.get("snapshots") or []
        if isinstance(s, Mapping) and isinstance(s.get("timestamp-ms"), int)
        and s.get("snapshot-id") is not None
    )  # fmt: skip
    refs = {
        name: str(ref["snapshot-id"])
        for name, ref in (raw.get("refs") or {}).items()
        if isinstance(ref, Mapping) and ref.get("snapshot-id") is not None
    }
    current = raw.get("current-snapshot-id")
    return TableMetadata(
        file=str(file),
        location=location,
        updated=_time(updated),
        current="" if current in (None, -1) else str(current),
        snapshots=snapshots,
        refs=refs,
    )


def _summary(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    summary = snapshot.get("summary")
    return summary if isinstance(summary, Mapping) else {}


def _removed(summary: Mapping[str, Any]) -> int:
    """Rows a snapshot removed on balance; see `Snapshot.removed`."""

    def number(key: str) -> int:
        try:
            return int(summary.get(key, 0))
        except (TypeError, ValueError):
            return 0

    records = number("deleted-records") - number("added-records")
    deletes = number("added-position-deletes") - number("removed-position-deletes")
    # Deletes outstanding before this commit that it did not remove: the records it took
    # out with its data files may include rows they had already removed.
    outstanding = (number("total-position-deletes") - number("added-position-deletes")) + (
        number("total-equality-deletes") - number("added-equality-deletes")
    )
    already = min(max(outstanding, 0), number("deleted-records"))
    return max(records + deletes - already, 0)


def _time(ms: Any) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)
