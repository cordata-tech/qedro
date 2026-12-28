"""A record frozen with what it was built from, at its approval (#53).

A sign-off names the SHA-256 of what the record states, which shows the record has
not changed since. It does not keep what the record was built from, and lineage
backends expire old events, so a year later nobody could build the record again as
it stood when it was approved, or show an auditor the runs behind one activity.

`qedro sign --state approved --freeze SOURCE` keeps them. It reads *SOURCE* again over
the record's own window, builds the record again with the same inputs, and freezes
only when that gives the record being approved, by the same hash the sign-off makes
(`signoff.digest`), from at least as many events as the record counts: the hash covers no
number of events, so a source that lost one of several runs of a job would give it too. A
source that does not, because the backend expired events or received late ones, is refused
with what differs, and nothing is written. Events that were lost while as many others
arrived in the window are not noticed where the record states the same.
The snapshot is then a directory beside the record:

- `events.ndjson`: every event the record was built from, as the source holds it;
- copies of the configuration, the vocabulary, the references document, the
  declared activities and the tag exports the build read, each where it was used;
- `manifest.json`: the SHA-256 of each file, the window, the source as it was named,
  and what the read could not use, which no event carries (below).

The sign-off entry names the manifest's SHA-256, and a signed entry signs it, so a
snapshot changed afterwards no longer matches its approval. `qedro reproduce` builds
the record again from the snapshot and says whether it is the one approved.

**What reproducing means here.** The rebuilt record states the same as the approved
one: the hash over its covered fields is equal. It is not the same file byte for
byte, because a record also names the paths it read, its `scope.source` and the
file and line an explanation cites, and a rebuild reads the snapshot's copies.

**A read's shortfalls are carried, not rebuilt.** Records the source held that were
not usable events, files it could not read, a read stopped at the event limit, a
topic whose retention had deleted the window's start, or events the window left out
because their time is unclear (#115): each withholds the mark, and none of them is an
event the snapshot could keep. The manifest states them, and a rebuild adds them to its
own read, so the record built from the snapshot gives the same reasons. Two versions of
one event are both events, and the snapshot keeps both, as it does an event with no
readable time that the record was built from.

**A snapshot copies personal data.** Events can carry it in their facets: dataset
names, SQL, sometimes values. A snapshot is written only when the person approving
asks for one, and only beside the record; how long it is kept is the controller's
decision, which #15 and #44 take further.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import shutil
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (
    __version__,
    declared,
    deployer,
    render,
    ropa,
    runs,
    signoff,
    supplied,
    tagexport,
    vocabulary,
)
from . import checks as checks_module
from . import config as config_module
from . import references as references_module
from .errors import UsageError
from .german import EN
from .sources import Bounds, ReadReport, kind_of, read, utc
from .words import count, plain

#: The manifest's format, raised when a qedro that reads the one before could not read the
#: new one. A field added beside the others does not raise it: an earlier qedro reads the
#: manifest and passes over the field, so a snapshot that needs it can rebuild there as a
#: record that is not the one approved, as with the counts of #115 in 0.58.2.
FORMAT = 1

MANIFEST = "manifest.json"
EVENTS = "events.ndjson"

#: The kinds of record a snapshot can rebuild: the Art. 30 record and its deployer
#: view. The other projections take arguments of their own, a dataset, a depth or
#: domains, which a record does not state.
KINDS = ("ropa/art30", "ropa/deployer")


@dataclass(frozen=True)
class Inputs:
    """The documents a record is built with besides its events, as paths.

    `None` where the build read none and used what qedro ships or nothing."""

    config: Path | None = None
    vocabulary: Path | None = None
    references: Path | None = None
    #: The field checks (#51); not part of what a sign-off covers, and copied so a
    #: rebuild runs the same ones.
    checks: Path | None = None
    activities: Path | None = None
    tags: tuple[Path, ...] = ()
    #: How the tag exports were named when the record was built, which its reasons
    #: quote, so a rebuild from the snapshot's copies names them the same way.
    tags_named: str = ""

    @classmethod
    def found(
        cls,
        *,
        config: str | None,
        vocabulary: str | None = None,
        activities: str | None = None,
        tags: Sequence[str] = (),
    ) -> Inputs:
        """What `qedro ropa` would read given these flags, as it resolves them."""
        where = config_module.find(config)
        settings = config_module.load(where)
        words = vocabulary or settings.vocabulary or None
        return cls(
            config=where,
            vocabulary=Path(words) if words else None,
            references=Path(settings.references) if settings.references else None,
            checks=Path(settings.checks) if settings.checks else None,
            activities=Path(activities) if activities else None,
            tags=tuple(Path(t) for t in tags),
        )

    def load(self) -> Loaded:
        """Every document read and checked, before any event is: a typo in one that
        asserts a lawful basis should fail in the first millisecond, not after a long
        read."""
        settings = config_module.load(self.config)
        words = vocabulary.load(self.vocabulary)
        return Loaded(
            settings=settings,
            words=words,
            declared=declared.load(self.activities, vocabulary=words) if self.activities else (),
            tags=self._tags(),
            references=references_module.load(self.references),
            checklist=checks_module.load(self.checks),
        )

    def _tags(self) -> tagexport.TagExport | None:
        exported = tagexport.load([str(t) for t in self.tags])
        if exported is not None and self.tags_named:
            exported = replace(exported, origin=self.tags_named)
        return exported


@dataclass
class Read:
    """What a read could not use and no event carries, kept in the manifest."""

    skipped_records: int = 0
    unreadable: tuple[str, ...] = ()
    truncated: bool = False
    retained_from: str = ""
    #: Events the window left out because their time is unclear (#115), as the report
    #: counts them; one kept without a readable time is among the snapshot's events. None
    #: in a manifest written before they were counted, so that a record approved then is
    #: built again as it was approved, and says that nobody counted them.
    times_unreadable_left_out: int | None = 0
    times_without_zone_left_out: int | None = 0

    @classmethod
    def of(cls, report: ReadReport) -> Read:
        return cls(
            skipped_records=report.skipped_records,
            unreadable=tuple(report.unreadable),
            truncated=report.truncated,
            retained_from=report.retained_from.isoformat() if report.retained_from else "",
            times_unreadable_left_out=report.times_unreadable if report.untimed_left_out else 0,
            times_without_zone_left_out=report.times_without_zone_left_out,
        )

    def onto(self, report: ReadReport) -> None:
        report.skipped_records += self.skipped_records
        report.unreadable = (*report.unreadable, *self.unreadable)
        report.truncated = report.truncated or self.truncated
        if self.retained_from:
            report.retained_from = datetime.fromisoformat(self.retained_from)
        if self.times_unreadable_left_out is None:
            report.times_unreadable = None
        elif self.times_unreadable_left_out:
            report.times_unreadable = self.times_unreadable_left_out
            report.untimed_left_out = True
        report.times_without_zone_left_out = self.times_without_zone_left_out

    def to_json(self) -> dict[str, Any]:
        return {
            "skipped_records": self.skipped_records,
            "unreadable": list(self.unreadable),
            "truncated": self.truncated,
            "retained_from": self.retained_from or None,
            "times_unreadable_left_out": self.times_unreadable_left_out,
            "times_without_zone_left_out": self.times_without_zone_left_out,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Read:
        return cls(
            skipped_records=int(raw.get("skipped_records", 0)),
            unreadable=tuple(raw.get("unreadable", ())),
            truncated=bool(raw.get("truncated", False)),
            retained_from=raw.get("retained_from") or "",
            times_unreadable_left_out=raw.get("times_unreadable_left_out"),
            times_without_zone_left_out=raw.get("times_without_zone_left_out"),
        )


@dataclass(frozen=True)
class Loaded:
    """The documents of :class:`Inputs`, read."""

    settings: config_module.Config
    words: vocabulary.Vocabulary
    declared: Any
    tags: Any
    references: Any
    checklist: Any = None

    def build(
        self,
        events: list,
        report: ReadReport,
        *,
        since: datetime | None,
        until: datetime | None,
        view: str = "art30",
        lang: str = EN,
    ):
        """The record `qedro ropa` builds from *events*: one code path for the command,
        the freeze and the rebuild, so the three cannot drift apart. *lang* is German for
        the second build `--lang de` makes (#107), and the freeze and the rebuild leave it
        out."""
        record = ropa.build(
            events,
            config=self.settings,
            vocabulary=self.words,
            report=report,
            since=since,
            until=until,
            declared=self.declared,
            references=self.references,
            tags=self.tags,
            lang=lang,
        )
        # The field checks (#51), beside the record and outside what it states.
        if self.checklist is not None:
            record.checks = checks_module.run(record, self.checklist, events)
        if view == "deployer":
            return deployer.build(record, events, report=report, since=since, until=until)
        return record


def payload_of(record) -> dict[str, Any]:
    """A record as its JSON says it, which is what a sign-off hashes."""
    return json.loads(render.json(record))


def window(payload: Mapping[str, Any]) -> tuple[datetime | None, datetime | None]:
    """The window a record was built over, as it states it."""
    stated = (payload.get("scope") or {}).get("window") or {}
    return _instant(stated.get("since")), _instant(stated.get("until"))


def _asked(payload: Mapping[str, Any]) -> Iterator[Bounds]:
    """The bounds somebody may have asked for when *payload* was built, likeliest first.

    A record built without `--since` or `--until` states its first or last event time in
    its place, and nothing in it says which it was. A bound that is the first or last
    event time was therefore either asked for or not, and the record's own reasons decide,
    because what its window left out depends on it (#115).
    """
    since, until = window(payload)
    found = (payload.get("scope") or {}).get("read") or {}
    ends = _instant(found.get("earliest")), _instant(found.get("latest"))

    def choices(bound: datetime | None, end: datetime | None) -> tuple[datetime | None, ...]:
        observed = bound is not None and end is not None and utc(bound) == utc(end)
        return (bound, None) if observed else (bound,)

    return itertools.product(choices(since, ends[0]), choices(until, ends[1]))


def _instant(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) and value else None


def _view(payload: Mapping[str, Any]) -> str:
    kind = signoff.kind(payload)
    if kind not in KINDS:
        raise UsageError(
            f"--freeze keeps what an Art. 30 record was built from, and this is "
            f"{kind or 'a document of no known kind'}: freezing the other projections, "
            "which take arguments a record does not state, is not built yet"
        )
    return kind.split("/", 1)[1]


def _short(payload: Mapping[str, Any], report: ReadReport) -> tuple[int, int] | None:
    """How many events a read gave and how many the record counts, where it gave fewer.

    A record from before 0.26.0 has no `scope.read`. Its `scope.events` counts every copy
    of an event, so the copies this read set aside are counted for it as well. None where
    the record has no number to compare.
    """
    scope = payload.get("scope") or {}
    found = scope.get("read") or {}
    counted, given = found.get("events"), report.events
    if "events" not in found:
        counted, given = scope.get("events"), report.events + report.duplicates
    return (given, counted) if isinstance(counted, int) and given < counted else None


def _finds_unclear(report: ReadReport) -> bool:
    return bool(report.times_unreadable or report.times_without_zone_left_out)


def _held_back(source: str, payload: Mapping[str, Any], tried: Sequence[ReadReport]) -> bool:
    """Whether *source* holds events with an unclear time that no read in *tried* gave.

    A record from before 0.26.0 states a window and not whether anybody asked for it, so
    :func:`_asked` takes it as asked for, and a source that applies the window itself holds
    those events back. One more read, for no window, finds them. It only explains a refusal:
    nothing is frozen from it, whatever record it gives. To a directory and a bucket qedro
    applies the window itself, so the reads in *tried* have seen every event there.
    """
    if kind_of(source) in ("directory", "bucket"):
        return False
    if "read" in (payload.get("scope") or {}) or any(map(_finds_unclear, tried)):
        return False
    if not any(_short(payload, report) for report in tried):
        return False
    return _finds_unclear(read(source, asked=(None, None))[1])


def differences(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """What a sign-off covers that differs between two records, in phrases."""
    a, b = signoff.statements(before), signoff.statements(after)
    out = []
    for key in dict.fromkeys([*a, *b]):
        if a.get(key) == b.get(key):
            continue
        if key in ("activities", "use_cases"):
            jobs_a = {item.get("job"): item for item in a.get(key) or ()}
            jobs_b = {item.get("job"): item for item in b.get(key) or ()}
            gone = sorted(set(jobs_a) - set(jobs_b))
            new = sorted(set(jobs_b) - set(jobs_a))
            changed = sorted(j for j in set(jobs_a) & set(jobs_b) if jobs_a[j] != jobs_b[j])
            for label, jobs in (("missing", gone), ("new", new), ("changed", changed)):
                if jobs:
                    out.append(f"{label}: {', '.join(str(j) for j in jobs)}")
        else:
            out.append(_DIFFERS.get(key, f"its {key} differ"))
    return out


_DIFFERS = {
    "controller": "the controller differs",
    "declared": "the declared activities differ",
    "references": "the regulation differs",
    "complete": "the verdict differs",
    "reasons": "the reasons the mark is withheld differ",
}


@dataclass
class Pending:
    """A snapshot written to a directory of its own and not yet kept.

    `qedro sign` makes it before the entry, because the entry names its hash, and
    keeps it only once the entry is allowed: an approval refused by four eyes leaves
    no snapshot behind."""

    staging: Path
    home: Path
    sha256: str
    events: int
    target: Path = field(init=False)

    def __post_init__(self) -> None:
        self.target = self.home / self.sha256[:16]

    @property
    def manifest(self) -> Path:
        return self.target / MANIFEST

    def keep(self) -> Path:
        if self.target.exists():
            # The same events and inputs again give the same manifest, byte for byte.
            shutil.rmtree(self.staging)
        else:
            self.staging.rename(self.target)
        return self.manifest

    def discard(self) -> None:
        shutil.rmtree(self.staging, ignore_errors=True)
        if self.home.is_dir() and not any(self.home.iterdir()):
            self.home.rmdir()


def within(path: Path, root: Path) -> bool:
    """Whether *path* is in a snapshot directory under *root*: its files are what a
    record was built from, not records, so `qedro status` does not list them."""
    return any(part.endswith(SUFFIX) for part in path.relative_to(root).parts[:-1])


#: The suffix of the directory beside a record that holds its snapshots.
SUFFIX = ".snapshots"


def home(record: str | Path) -> Path:
    """Where a record's snapshots go: `record.snapshots/`, beside it."""
    return signoff.sidecar(record).with_name(
        signoff.sidecar(record).name.removesuffix(".signoff.json") + SUFFIX
    )


def freeze(record: str | Path, source: str, inputs: Inputs) -> Pending:
    """Build *record* again from *source* and *inputs*, and stage a snapshot of what
    it was built from when that gives the same record, by its covered hash, from no fewer
    events than the record counts."""
    payload = signoff.read_record(record)
    view = _view(payload)
    since, until = window(payload)
    loaded = inputs.load()
    others: list[tuple[list[str], ReadReport]] = []
    # Every pair of bounds is tried: a source that applies the window itself can hold back
    # the very events that tell them apart, so no read shows that the next one is the same.
    for asked in _asked(payload):
        events, report = read(source, since=since, until=until, asked=asked)
        rebuilt = payload_of(loaded.build(events, report, since=since, until=until, view=view))
        if signoff.digest(rebuilt) == signoff.digest(payload) and not _short(payload, report):
            break
        others.append((differences(payload, rebuilt), report))
    else:
        held_back = _held_back(source, payload, [report for _, report in others])
        raise UsageError(_refusal(record, source, payload, others, held_back=held_back))

    where = home(record)
    where.mkdir(exist_ok=True)
    staging = where / f".pending-{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        files: list[dict[str, str]] = []
        (staging / EVENTS).write_text(runs.ndjson(events), encoding="utf-8")
        files.append(_entry(staging, EVENTS, "events", source))
        kept = _copy_inputs(staging, inputs, files)
        manifest = {
            "qedro_snapshot": FORMAT,
            "qedro": __version__,
            "record": {
                "file": Path(record).name,
                "kind": signoff.kind(payload),
                "record_sha256": signoff.digest(payload),
                "coverage": signoff.COVERAGE,
            },
            "source": source,
            "window": {
                "since": since.isoformat() if since else None,
                "until": until.isoformat() if until else None,
            },
            "events": len(events),
            "read": Read.of(report).to_json(),
            "inputs": kept,
            "files": files,
        }
        text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        (staging / MANIFEST).write_text(text, encoding="utf-8")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return Pending(
        staging=staging,
        home=where,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        events=len(events),
    )


def _refusal(
    record: str | Path,
    source: str,
    payload: Mapping[str, Any],
    others: Sequence[tuple[list[str], ReadReport]],
    *,
    held_back: bool,
) -> str:
    """Why *source* cannot be frozen for *record*, from what each read gave instead, and
    whether it held back events with an unclear time (:func:`_held_back`).

    Says what differs and what the read itself reports, which qedro knows. What happened to
    the source it does not know, so that is said as a possibility.
    """
    listed = set(payload.get("reasons") or ())
    stated = (payload.get("scope") or {}).get("read") or {}
    uncounted = [
        o for o in others if stated.get("times_unreadable") is None and _finds_unclear(o[1])
    ]
    # The read that came closest, and of two as close the later, which asked for less and so
    # saw more of the source. Where the record's qedro did not count events with an unclear
    # time, only the reads that found some say what stands in the way.
    what, report = min(
        reversed(uncounted or others),
        key=lambda o: (len(o[0]), len(listed.symmetric_difference(o[1].reasons()))),
    )
    short = _short(payload, report)
    unclear = bool(uncounted) or held_back
    said = f"{source} does not give {Path(record).name} as it stands, so it cannot be frozen"
    if what or not short:
        said += f": {'; '.join(what) or 'what it states differs'}"
    said += ". "
    if short:
        # A record from before 0.26.0 was read over its window alone, which leaves out the
        # events with an unclear time that the source does hold. One without any event time
        # states no window.
        over_window = unclear and not stated and any(window(payload))
        over = "Over the window the record states, the" if over_window else "The"
        said += f"{over} source gives {count(short[0], 'event')} and the record counts "
        said += f"{short[1]}. "
    if unclear:
        return said + (
            "The record was written by a qedro that did not count events with an unclear time, "
            "and the source gives some, which this qedro counts: build it again with "
            "`qedro ropa` and have it approved again. The source may also hold other events "
            "than when the record was built"
        )
    new = [r for r in report.reasons() if r not in listed]
    if new:
        reasons = "a reason" if len(new) == 1 else "reasons"
        listing = plain("; ".join(new))
        said += f"Read now, the source gives {reasons} the record does not: {listing}. "
    if not what and short:
        return said + (
            "It may have lost events the record was built from: freeze from a source that still "
            "holds them, or build the record again with `qedro ropa` and have that one approved"
        )
    return said + (
        "The source may hold other events than when the record was built, or the record may "
        "have been built with other inputs or by another version of qedro; "
        "`qedro status --against` says which activities moved"
    )


def _copy_inputs(staging: Path, inputs: Inputs, files: list[dict[str, str]]) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    for role in ("config", "vocabulary", "references", "activities", "checks"):
        path: Path | None = getattr(inputs, role)
        if path is None:
            kept[role] = None
            continue
        # The suffix stays: it is how qedro tells YAML from TOML and JSON.
        name = f"{'qedro' if role == 'config' else role}{path.suffix}"
        _copy_file(path, staging / name)
        files.append(_entry(staging, name, role, str(path)))
        kept[role] = name
    kept["tags"] = []
    kept["tags_named"] = supplied.origin([str(t) for t in inputs.tags]) if inputs.tags else None
    for i, path in enumerate(inputs.tags):
        name = f"tags/{i}-{path.name}"
        if path.is_dir():
            shutil.copytree(path, staging / name)
            for inner in sorted(p for p in (staging / name).rglob("*") if p.is_file()):
                rel = inner.relative_to(staging).as_posix()
                files.append(
                    _entry(staging, rel, "tags", str(path / inner.relative_to(staging / name)))
                )
        else:
            (staging / "tags").mkdir(exist_ok=True)
            _copy_file(path, staging / name)
            files.append(_entry(staging, name, "tags", str(path)))
        kept["tags"].append(name)
    return kept


def _copy_file(path: Path, to: Path) -> None:
    try:
        shutil.copyfile(path, to)
    except OSError as exc:
        raise UsageError(f"cannot copy {path} into the snapshot: {exc.strerror}") from None


def _entry(staging: Path, name: str, role: str, origin: str) -> dict[str, str]:
    return {"path": name, "role": role, "from": origin, "sha256": _sha256(staging / name)}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class Rebuilt:
    """A record built again from a snapshot, and how it compares with the approval."""

    payload: dict[str, Any]
    manifest: Mapping[str, Any]
    #: Whether what the rebuilt record states is what the snapshot was frozen for.
    same: bool
    #: Whether the qedro that froze it counted the events with an unclear time (#115). One
    #: that did not could also leave some of them out of the snapshot.
    counted: bool


def rebuild(manifest_path: str | Path) -> Rebuilt:
    """Build the record again from a snapshot, after checking every file in it."""
    path = Path(manifest_path)
    root = path.parent
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files, inputs_raw = manifest["files"], manifest["inputs"]
        record = manifest["record"]
    except FileNotFoundError:
        raise UsageError(f"no snapshot manifest at {path}") from None
    except (json.JSONDecodeError, KeyError, TypeError):
        raise UsageError(f"{path} is not a snapshot manifest qedro can read") from None
    if manifest.get("qedro_snapshot") != FORMAT:
        raise UsageError(f"{path} is a snapshot in a format this qedro cannot read")

    changed = [
        f["path"]
        for f in files
        if not (root / f["path"]).is_file() or _sha256(root / f["path"]) != f["sha256"]
    ]
    if changed:
        raise UsageError(
            f"the snapshot in {root} has changed since it was frozen: {', '.join(changed)}"
        )

    def at(name: str | None) -> Path | None:
        return root / name if name else None

    inputs = Inputs(
        config=at(inputs_raw.get("config")),
        vocabulary=at(inputs_raw.get("vocabulary")),
        references=at(inputs_raw.get("references")),
        checks=at(inputs_raw.get("checks")),
        activities=at(inputs_raw.get("activities")),
        tags=tuple(root / t for t in inputs_raw.get("tags", ())),
        tags_named=inputs_raw.get("tags_named") or "",
    )
    since = _instant(manifest["window"].get("since"))
    until = _instant(manifest["window"].get("until"))
    # Without the window: every event here is one the record was built from, and one with
    # no readable time would be left out by it.
    events, report = read(str(root / EVENTS))
    carried = Read.from_json(manifest.get("read") or {})
    carried.onto(report)
    view = str(record["kind"]).split("/", 1)[1]
    payload = payload_of(inputs.load().build(events, report, since=since, until=until, view=view))
    same = signoff.digest(payload, coverage=int(record["coverage"])) == record["record_sha256"]
    counted = carried.times_unreadable_left_out is not None
    return Rebuilt(payload=payload, manifest=manifest, same=same, counted=counted)
