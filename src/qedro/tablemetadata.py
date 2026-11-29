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
`last-updated-ms`, `current-snapshot-id`, `snapshots[]` with `snapshot-id` and
`timestamp-ms`, and `refs`, the branches and tags, each naming a `snapshot-id`.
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


@dataclass(frozen=True)
class Snapshot:
    """One snapshot the table keeps: its id, as the lineage's `version` facet gives
    it, and when it was committed."""

    id: str
    committed: datetime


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
        Snapshot(id=str(s["snapshot-id"]), committed=_time(s["timestamp-ms"]))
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


def _time(ms: Any) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)
