"""Classification a catalog keeps as tags, read from an export of them (#71).

Some catalogs keep classification as tags on tables and columns and never put it
in the lineage: OpenLineage's Spark integration on Databricks sends no tags at
all, although Unity Catalog holds them and returns them from its
`information_schema.table_tags` and `column_tags` views. A team exports those
views with the catalog's own tools, as JSON lines, and `--tags` reads the export.
Nothing here connects to a catalog, so qedro stays read-only by construction, and
the export is a file a reviewer can keep beside the record it classified.

**What it reads:** one JSON object per line, or a JSON array of them, in the
shape of those views: `table_name`, `tag_name` and `tag_value`, with
`catalog_name` and `schema_name` naming the table in full and `column_name` when
the tag is on a column. A path may be a file or a directory, as Spark writes one,
whose `.json`, `.jsonl` and `.ndjson` files are read in name order and whose
`_SUCCESS` and other files beginning with `_` or `.` are passed over.

**Snowflake's object tags** (#86) are read in the shape Snowflake returns them,
from `INFORMATION_SCHEMA.TAG_REFERENCES` and `TAG_REFERENCES_ALL_COLUMNS` or from
`SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES`: `OBJECT_DATABASE`, `OBJECT_SCHEMA`,
`OBJECT_NAME`, `TAG_NAME`, `TAG_VALUE`, and `COLUMN_NAME` where `DOMAIN` is
`COLUMN`, upper-case as Snowflake names a table and as qedro keys one (#85). A
row is recognised by those columns, so the export is handed over as Snowflake
returned it. Two kinds of row say nothing a reader needs and are counted and
passed over: one `APPLY_METHOD` marks `INHERITED`, which repeats the table's own
tag on each of its columns, and one whose `OBJECT_DELETED` is set, a table that no
longer exists, which the account view keeps after dbt replaces a table on every
run. The tag's name is `TAG_NAME` alone, as a vocabulary names it; where the tag
is defined (`TAG_DATABASE`, `TAG_SCHEMA`) is not part of it. A tag's name is an
identifier, which Snowflake returns upper-case unless it was quoted, so a name
that comes back all upper-case is read lower-case, as a vocabulary's keys are
written (`DATA_CATEGORY` is `data_category`); any other is kept as it is.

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

from . import supplied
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
    #: Snowflake rows passed over (#86): a table's tag repeated on each column
    #: (`INHERITED`), and tags on a table that no longer exists (`OBJECT_DELETED`).
    repeated: int = 0
    gone: int = 0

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
    counts = {NO_VALUE: 0, REPEATED: 0, GONE: 0}
    for file in supplied.files(paths, SUFFIXES, what="tag export"):
        for where, row in _rows(file):
            tag = _tag(row, where)
            if isinstance(tag, str):
                counts[tag] += 1
            else:
                tags.append(tag)
    return TagExport(
        origin=supplied.origin(paths),
        tags=tuple(tags),
        no_value=counts[NO_VALUE],
        repeated=counts[REPEATED],
        gone=counts[GONE],
    )


#: Why a row was passed over, as `_tag` says it.
NO_VALUE, REPEATED, GONE = "no value", "repeated", "gone"


def _rows(file: Path) -> Iterable[tuple[str, Any]]:
    """Each row of *file* and where it is, for an error to name: a line of JSON lines,
    or a row of a JSON array, as a Snowflake client writes a query's result."""
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{file}: cannot be read as a tag export: {exc}") from exc
    if text.lstrip().startswith("["):
        try:
            rows = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{file}: not a JSON array of rows ({exc.msg})") from exc
        for number, row in enumerate(rows, start=1):
            yield f"{file}, row {number}", row
        return
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            yield f"{file}, line {number}", json.loads(line)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"{file}, line {number}: not a JSON object, which a tag export holds one of "
                f"per line ({exc.msg})"
            ) from exc


def _tag(row: Any, where: str) -> ExportedTag | str:
    """The tag a row holds, or why it holds none: `NO_VALUE`, `REPEATED` or `GONE`."""
    if not isinstance(row, Mapping):
        raise ConfigError(f"{where}: a row of a tag export is a JSON object")
    if "OBJECT_NAME" in row or "TAG_NAME" in row:
        return _snowflake_tag(row, where)
    missing = [name for name in ("table_name", "tag_name") if not _text(row.get(name))]
    if missing:
        raise ConfigError(f"{where}: a tag export row needs {' and '.join(missing)}")
    value = row.get("tag_value")
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"{where}: tag_value is a string")
    if not value:
        return NO_VALUE
    parts = (row.get("catalog_name"), row.get("schema_name"), row["table_name"])
    column = row.get("column_name")
    return ExportedTag(
        table=".".join(part for part in parts if isinstance(part, str) and part),
        key=row["tag_name"],
        value=value,
        field=column if isinstance(column, str) else "",
    )


def _snowflake_tag(row: Mapping[str, Any], where: str) -> ExportedTag | str:
    """A row of Snowflake's TAG_REFERENCES, in either of its views (#86)."""
    missing = [n for n in ("OBJECT_NAME", "TAG_NAME") if not _text(row.get(n))]
    if missing:
        raise ConfigError(f"{where}: a Snowflake tag row needs {' and '.join(missing)}")
    value = row.get("TAG_VALUE")
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"{where}: TAG_VALUE is a string")
    if str(row.get("APPLY_METHOD") or "").upper() == "INHERITED":
        return REPEATED
    if row.get("OBJECT_DELETED"):
        return GONE
    if not value:
        return NO_VALUE
    parts = (row.get("OBJECT_DATABASE"), row.get("OBJECT_SCHEMA"), row["OBJECT_NAME"])
    column = row.get("COLUMN_NAME")
    on_column = str(row.get("DOMAIN") or "").upper() == "COLUMN" and _text(column)
    name = row["TAG_NAME"]
    return ExportedTag(
        table=".".join(part for part in parts if isinstance(part, str) and part),
        key=name.lower() if name == name.upper() else name,
        value=value,
        field=column if on_column else "",
    )


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)
