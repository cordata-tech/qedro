"""Classification a catalog keeps as tags, read from an export of them (#71).

Some catalogs keep classification as tags on tables and columns and never put it
in the lineage: OpenLineage's Spark integration on Databricks sends no tags at
all, although Unity Catalog holds them and returns them from its
`information_schema.table_tags` and `column_tags` views. A team exports those
views with the catalog's own tools, as JSON lines, and `--tags` reads the export.
Nothing here connects to a catalog, so qedro stays read-only by construction, and
the export is a file a reviewer can keep beside the record it classified.

**What it reads:** one JSON object per line, in the shape of those views:
`table_name`, `tag_name` and `tag_value`, with `catalog_name` and `schema_name`
naming the table in full and `column_name` when the tag is on a column. A path
may be a file or a directory, as Spark writes one, whose `.json`, `.jsonl` and
`.ndjson` files are read in name order and whose `_SUCCESS` and other files
beginning with `_` or `.` are passed over.

**How a tag finds its dataset:** by the table's full name, `catalog.schema.table`,
against the end of each dataset's key after its last `/`. That is where a
`symlinks` table identifier puts it (`unity-catalog/qedro_ws.fraud_raw.transactions`)
and where a warehouse namespace puts `database.schema.table`, so nothing here
knows which catalog wrote the export. A table that names no dataset in the events
is reported and attached to nothing.

**A tag from an export is an assertion.** It says what the catalog held when the
export was made, not what a run carried, so the record labels it with the export
it came from and withholds the mark, as it does for a purpose from the mapping
file. An emitted `tags` facet wins: the export only answers a key no event tagged
the dataset with.

The export is something the user hands qedro, like a config, so a row it cannot
read is an error naming the file and line, not a record that is skipped.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigError

#: Files in a directory that hold rows; Spark writes `part-….json`.
SUFFIXES = (".json", ".jsonl", ".ndjson")


@dataclass(frozen=True)
class ExportedTag:
    """One row of an export: a tag on a table, or on one of its columns."""

    table: str
    key: str
    value: str
    #: The column, for a tag on a column. Kept so the tag can be told apart,
    #: and never printed: column names are disclosive on their own.
    field: str = ""


@dataclass(frozen=True)
class TagExport:
    """Every tag read from the paths `--tags` named."""

    #: The paths as given, so the record names what it was classified from.
    origin: str
    tags: tuple[ExportedTag, ...] = ()
    #: Rows with no value, as a catalog allows for a tag used as a label only.
    #: No vocabulary term can match them, so they are counted and left out.
    no_value: int = 0

    @property
    def tables(self) -> tuple[str, ...]:
        return tuple(sorted({tag.table for tag in self.tags}))

    def on(self, dataset: str) -> tuple[ExportedTag, ...]:
        """The tags on the table whose full name ends *dataset*'s key."""
        name = dataset.rsplit("/", 1)[-1]
        return tuple(tag for tag in self.tags if tag.table == name)

    def unmatched(self, datasets: Iterable[str]) -> tuple[str, ...]:
        """Tables in the export that name none of *datasets*."""
        names = {dataset.rsplit("/", 1)[-1] for dataset in datasets}
        return tuple(table for table in self.tables if table not in names)


def load(paths: Sequence[str]) -> TagExport | None:
    """Read every row from *paths*, or ``None`` when none was given."""
    if not paths:
        return None
    tags: list[ExportedTag] = []
    no_value = 0
    for path in paths:
        for file in _files(Path(path)):
            for number, row in _rows(file):
                tag = _tag(row, file, number)
                if tag is None:
                    no_value += 1
                else:
                    tags.append(tag)
    return TagExport(origin=", ".join(paths), tags=tuple(tags), no_value=no_value)


def _files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(
            p
            for p in path.iterdir()
            if p.is_file() and p.suffix in SUFFIXES and not p.name.startswith(("_", "."))
        )
    raise ConfigError(f"{path}: no such tag export")


def _rows(file: Path) -> Iterable[tuple[int, Any]]:
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{file}: cannot be read as a tag export: {exc}") from exc
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            yield number, json.loads(line)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"{file}, line {number}: not a JSON object, which a tag export holds one of "
                f"per line ({exc.msg})"
            ) from exc


def _tag(row: Any, file: Path, number: int) -> ExportedTag | None:
    where = f"{file}, line {number}"
    if not isinstance(row, Mapping):
        raise ConfigError(f"{where}: a row of a tag export is a JSON object")
    missing = [name for name in ("table_name", "tag_name") if not _text(row.get(name))]
    if missing:
        raise ConfigError(f"{where}: a tag export row needs {' and '.join(missing)}")
    value = row.get("tag_value")
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"{where}: tag_value is a string")
    if not value:
        return None
    parts = (row.get("catalog_name"), row.get("schema_name"), row["table_name"])
    column = row.get("column_name")
    return ExportedTag(
        table=".".join(part for part in parts if isinstance(part, str) and part),
        key=row["tag_name"],
        value=value,
        field=column if isinstance(column, str) else "",
    )


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)
