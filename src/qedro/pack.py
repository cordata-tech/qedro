"""`qedro pack`: the records a records directory holds for one scope, in one archive (#44).

An auditor asks about something specific: one domain, one group of jobs, one AI
use case. The pack collects what the directory already holds for it — each record
as it was written and signed, the files rendered beside it, its sign-off file, and
the comparisons made of it — into one ZIP with a manifest of every file's SHA-256,
so the recipient can tell the files belong together and have not changed since.

Nothing is rebuilt. A record rebuilt from lineage would be a new draft rather than
the one a person approved, so the pack holds the files and only reads their JSON
to decide what the scope covers. An Art. 30 record goes in whole even when the
scope covers some of its activities: it is the document that was signed, and the
manifest names the activities the scope covers within it.

The pack has no mark of its own. Each part keeps its own verdict and scope
statement, and the manifest and the summary page list them side by side without
combining them, because a pack of proven parts is still only as complete as the
directory it was drawn from.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from . import __version__, signoff, snapshot, words
from .errors import UsageError

#: Formats a projection renders beside its JSON, under the same name.
RENDERED = (".pdf", ".xlsx", ".md", ".txt")

#: Every entry's time in the archive. A ZIP stores one per file, and the clock's
#: would make two packs of the same files differ byte for byte.
EPOCH = (1980, 1, 1, 0, 0, 0)

CAVEAT = (
    "This pack has no mark of its own. Each record in it keeps its own verdict and "
    "scope statement; the pack is complete only in the sense its parts say they are, "
    "and only as complete as the directory it was drawn from."
)


@dataclass(frozen=True)
class Selector:
    """What the pack is for: everything, one domain, a job pattern, or one AI use case."""

    kind: str  # "all" | "domain" | "jobs" | "use_case"
    value: str = ""

    def describe(self) -> str:
        return {
            "all": "everything the directory holds",
            "domain": f"the {self.value} domain",
            "jobs": f"the jobs matching {self.value}",
            "use_case": f"the AI use case {self.value}",
        }[self.kind]

    def covers(self, entry: Mapping[str, Any]) -> bool:
        """Whether an activity or a use case is in scope, from what its record says."""
        job = str(entry.get("job") or "")
        if self.kind == "all":
            return True
        if self.kind == "domain":
            return entry.get("domain") == self.value
        if self.kind == "use_case":
            return job == self.value
        # As a rule in qedro.yaml matches: `namespace/name` first, then the bare name.
        name = str(entry.get("name") or job.rsplit("/", 1)[-1])
        return fnmatchcase(job, self.value) or fnmatchcase(name, self.value)


@dataclass(frozen=True)
class Part:
    """One record in the pack, as its own JSON says it stands."""

    file: str
    kind: str
    complete: bool
    reasons: tuple[str, ...]
    #: Where its sign-off stands, as `qedro status` says it; "" for a kind nobody signs.
    signoff: str
    #: The activities, use cases or datasets the scope covers in it.
    covers: tuple[str, ...]
    #: The JSON and every file beside it that belongs to it, relative to the directory.
    files: tuple[str, ...]

    @property
    def verdict(self) -> str:
        return "mark earned" if self.complete else "mark withheld"


@dataclass(frozen=True)
class Pack:
    directory: str
    selector: Selector
    parts: tuple[Part, ...]
    #: Records qedro wrote in the directory that the scope does not cover.
    left_out: tuple[str, ...]
    #: JSON files in the directory that are not records qedro wrote.
    passed_over: int
    summary: str = ""
    files: tuple[tuple[str, str, int], ...] = field(default=())

    @property
    def statement(self) -> str:
        """The pack's scope, in the words its manifest and summary page print."""
        held = words.count(len(self.parts), "record")
        line = f"{held} from {self.directory}, for {self.selector.describe()}"
        if self.left_out:
            line += f"; {words.count(len(self.left_out), 'other record')} there left out"
        if self.passed_over:
            line += (
                f"; {words.count(self.passed_over, 'JSON file')} passed over as not "
                "records qedro wrote"
            )
        return line + "."


def _documents(root: Path) -> tuple[list[tuple[Path, Mapping[str, Any]]], int]:
    """Every record qedro wrote under *root*, as `qedro status` finds them."""
    found: list[tuple[Path, Mapping[str, Any]]] = []
    passed_over = 0
    for path in sorted(root.rglob("*.json")):
        if path.name.endswith(".signoff.json") or snapshot.within(path, root):
            continue
        try:
            payload = signoff.read_record(path)
        except UsageError:
            passed_over += 1
            continue
        if payload["qedro"].get("projection") in ("status", "rules"):
            # Reports about the records rather than records: what is signed and stale,
            # and what each rule in qedro.yaml governs.
            continue
        found.append((path, payload))
    return found, passed_over


def _beside(path: Path, root: Path) -> tuple[str, ...]:
    """The record's JSON, the formats rendered beside it, and its sign-off file."""
    stem = path.name[: -len(".json")]
    near = [path.with_name(f"{stem}{suffix}") for suffix in RENDERED]
    near.append(signoff.sidecar(path))
    return tuple(
        p.relative_to(root).as_posix() for p in sorted({path, *(p for p in near if p.is_file())})
    )


def _origin(value: Any, root: Path, held: set[str]) -> str | None:
    """Which held record a comparison names as one of its sides, if any."""
    if not isinstance(value, str) or not value:
        return None
    named = Path(value)
    for candidate in (named, root / named):
        try:
            relative = candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        if relative in held:
            return relative
    matches = [h for h in held if Path(h).name == named.name]
    return matches[0] if len(matches) == 1 else None


def build(
    directory: str,
    selector: Selector,
    standing: Callable[[Path, Mapping[str, Any]], str],
) -> Pack:
    """Decide what the pack holds. *standing* says where a record's sign-off stands."""
    root = Path(directory)
    if not root.is_dir():
        raise UsageError(f"no directory at {directory}")
    documents, passed_over = _documents(root)

    if selector.kind == "use_case":
        cases = sorted(
            {
                str(e.get("job"))
                for _, payload in documents
                if signoff.kind(payload) == "ropa/deployer"
                for e in payload.get("use_cases", [])
                if isinstance(e, dict) and e.get("job")
            }
        )
        if selector.value not in cases:
            listed = ", ".join(cases) if cases else "none: no deployer view is in the directory"
            raise UsageError(
                f"no deployer view under {directory} lists {selector.value} as an AI use "
                f"case; the use cases there: {listed}"
            )

    parts: dict[str, Part] = {}
    touched: set[str] = set()
    published: set[str] = set()

    def keep(path: Path, payload: Mapping[str, Any], covers: Sequence[str]) -> None:
        kind = signoff.kind(payload)
        parts[path.relative_to(root).as_posix()] = Part(
            file=path.relative_to(root).as_posix(),
            kind=kind,
            complete=bool(payload.get("complete")),
            reasons=tuple(str(r) for r in payload.get("reasons") or ()),
            signoff=standing(path, payload) if kind in signoff.COVERED else "",
            covers=tuple(covers),
            files=_beside(path, root),
        )

    # The records of activities first: they say which datasets the scope touches.
    for path, payload in documents:
        kind = signoff.kind(payload)
        if kind not in ("ropa/art30", "ropa/deployer"):
            continue
        entries = [
            e
            for e in (*payload.get("activities", []), *payload.get("use_cases", []))
            if isinstance(e, dict)
        ]
        inside = [e for e in entries if selector.covers(e)]
        if not inside:
            continue
        for entry in inside:
            touched.update(map(str, entry.get("reads") or ()))
            touched.update(map(str, entry.get("writes") or ()))
            published.update(map(str, entry.get("writes") or ()))
        keep(path, payload, sorted({str(e.get("job")) for e in inside}))

    everything = selector.kind == "all"
    for path, payload in documents:
        kind = signoff.kind(payload)
        if kind == "quality":
            datasets = [d for d in payload.get("datasets", []) if isinstance(d, dict)]
            inside = [
                str(d.get("dataset"))
                for d in datasets
                if everything
                or d.get("dataset") in touched
                or (selector.kind == "domain" and d.get("domain") == selector.value)
            ]
            if inside:
                keep(path, payload, sorted(inside))
        elif kind == "provenance":
            if everything or payload.get("dataset") in published:
                keep(path, payload, [str(payload.get("dataset"))])
        elif kind == "erasure":
            keys = {
                str(payload.get("dataset")),
                *(
                    str(d.get("dataset"))
                    for d in payload.get("descendants", [])
                    if isinstance(d, dict)
                ),
            }
            if everything or keys & touched:
                keep(path, payload, sorted(keys & touched) if not everything else [])

    # A comparison goes with a record it compares, once that record is in.
    held = set(parts)
    for path, payload in documents:
        if signoff.kind(payload) != "diff":
            continue
        scope = payload.get("scope") or {}
        sides = [
            _origin((scope.get(side) or {}).get("origin"), root, held)
            for side in ("before", "after")
        ]
        named = sorted({s for s in sides if s})
        if everything or named:
            keep(path, payload, named)

    left_out = tuple(
        path.relative_to(root).as_posix()
        for path, _ in documents
        if path.relative_to(root).as_posix() not in parts
    )
    return Pack(
        directory=directory,
        selector=selector,
        parts=tuple(parts[k] for k in sorted(parts)),
        left_out=left_out,
        passed_over=passed_over,
    )


def manifest(pack: Pack) -> dict[str, Any]:
    """`MANIFEST.json`: the scope, each part's own verdict, and every file's hash."""
    return {
        "qedro": {"schema": 1, "projection": "pack", "version": __version__},
        "scope": {
            "directory": pack.directory,
            "for": {"kind": pack.selector.kind, "value": pack.selector.value or None},
            "statement": pack.statement,
            "left_out": list(pack.left_out),
            "passed_over": pack.passed_over,
        },
        "caveat": CAVEAT,
        "summary": pack.summary,
        "parts": [
            {
                "file": p.file,
                "kind": p.kind,
                "complete": p.complete,
                "reasons": list(p.reasons),
                "signoff": p.signoff or None,
                "covers": list(p.covers),
                "files": list(p.files),
            }
            for p in pack.parts
        ],
        "files": [{"path": n, "sha256": h, "bytes": b} for n, h, b in pack.files],
    }


#: What a part's `covers` lists, by kind of record: singular and plural.
COVERED_NOUN = {
    "ropa/art30": ("activity", "activities"),
    "ropa/deployer": ("use case", "use cases"),
    "quality": ("dataset", "datasets"),
    "provenance": ("dataset", "datasets"),
    "erasure": ("dataset", "datasets"),
    "diff": ("record compared", "records compared"),
}


def covered(part: Part) -> str:
    """`5 activities in scope`, in the noun the kind of record uses."""
    n = len(part.covers)
    one, many = COVERED_NOUN.get(part.kind, ("entry", "entries"))
    return f"{n} {words.plural(n, one, many)} in scope"


def summary_lines(pack: Pack) -> list[str]:
    """The summary page's text, one line per part: never one verdict for them all."""
    lines = []
    for part in pack.parts:
        said = f"{part.file} — {part.kind}, {part.verdict}"
        if part.signoff:
            said += f"; sign-off: {part.signoff}"
        if part.covers:
            said += f"; {covered(part)}"
        lines.append(said)
    return lines


def markdown(pack: Pack) -> str:
    """The summary page as Markdown, where the PDF extra is not installed."""
    out = ["# Evidence pack", "", pack.statement, "", CAVEAT, ""]
    for part in pack.parts:
        out.append(f"- **{part.file}** ({part.kind}): {part.verdict}")
        if part.signoff:
            out.append(f"  - sign-off: {part.signoff}")
        if part.reasons:
            n = words.count(len(part.reasons), "reason")
            out.append(f"  - {n}; the first: {part.reasons[0]}")
    out += ["", "Every file and its SHA-256 is listed in MANIFEST.json.", ""]
    return "\n".join(out)


def archive(pack: Pack, root: Path, summary: tuple[str, bytes]) -> tuple[Pack, bytes]:
    """The ZIP: every part's files, the summary page and `MANIFEST.json`.

    Entries are stored uncompressed, in path order and with a fixed time, so the
    same files give the same archive on any machine; deflate's output depends on
    the zlib a Python was built with.
    """
    contents: dict[str, bytes] = {}
    for part in pack.parts:
        for name in part.files:
            contents[name] = (root / name).read_bytes()
    summary_name, summary_bytes = summary
    contents[summary_name] = summary_bytes
    hashed = tuple(
        (name, hashlib.sha256(data).hexdigest(), len(data))
        for name, data in sorted(contents.items())
    )
    pack = Pack(
        directory=pack.directory,
        selector=pack.selector,
        parts=pack.parts,
        left_out=pack.left_out,
        passed_over=pack.passed_over,
        summary=summary_name,
        files=hashed,
    )
    contents["MANIFEST.json"] = (
        json.dumps(manifest(pack), indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as out:
        for name in sorted(contents):
            info = zipfile.ZipInfo(name, date_time=EPOCH)
            info.external_attr = 0o644 << 16
            info.create_system = 3
            out.writestr(info, contents[name])
    return pack, buffer.getvalue()
