"""Documents a user hands qedro about the datasets it reads (#75).

A catalog's tag export (`tagexport`, #71) and an Iceberg table's metadata
(`tablemetadata`, #75) are both files a person gives qedro beside the lineage,
rather than anything qedro connects to: nothing here can reach a catalog, so qedro
stays read-only by construction, and a record reproduces from its inputs.

`docs/compatibility.md` said the adapter interface would be extracted at the second
adapter, so that the first did not fix its shape. This is what the two share and
nothing more: where the documents are and how a path names them. What a document
means, and how it is matched to a dataset, stays with each adapter, because a tag
classifies and a table's metadata states its history.

What the user wrote is an error when it cannot be read, as a config is; lineage is
never raised on.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from .errors import ConfigError


def files(paths: Sequence[str], suffixes: tuple[str, ...], *, what: str) -> list[Path]:
    """Every file *paths* name: a file as given, or a directory's files ending in one of
    *suffixes*, in name order, passing over the markers a writer leaves, whose names
    start with `_` or `.` (Spark's `_SUCCESS`, `_committed_…`).

    *what* names the kind of document in an error, as `tag export` or `table metadata`.
    """
    out: list[Path] = []
    for given in paths:
        path = Path(given)
        if path.is_file():
            out.append(path)
        elif path.is_dir():
            out += sorted(
                p
                for p in path.iterdir()
                if p.is_file() and p.name.endswith(suffixes) and not p.name.startswith(("_", "."))
            )
        else:
            raise ConfigError(f"{path}: no such {what}")
    return out


def origin(paths: Sequence[str]) -> str:
    """The paths as given, which a record names as what it read."""
    return ", ".join(paths)
