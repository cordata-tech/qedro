"""CLI entry point.

One command so far. ``qedro events`` reads a directory or a Marquez-compatible
API and says what it found — not a projection, and it does not pretend to be
one, but it is the thing to run first to find out whether your lineage is
readable at all.

The projections come next. This exists so the reader is usable before they
land, and so the completeness rule is exercised end to end rather than only
in tests.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import shlex
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import (
    __version__,
    attribution,
    changes,
    compare,
    declared,
    demo,
    deployer,
    document,
    erasure,
    pack,
    provenance,
    quality,
    render,
    review,
    ropa,
    rules,
    runs,
    signoff,
    snapshot,
    staleness,
    starter,
    tablehistory,
    tablemetadata,
    tagexport,
    translation,
    vocabulary,
    words,
)
from . import config as config_module
from . import references as references_module
from .errors import ConfigError, QedroError, UsageError
from .german import DE, EN
from .mark import Completeness
from .scope import Scope
from .sources import passed_over_text, read

#: What every command that reads events accepts, said once.
SOURCE_HELP = (
    "a directory of OpenLineage events (.json, .ndjson, .jsonl), an s3://, gs:// or az:// "
    "prefix holding them, or the base URL of a Marquez-compatible API"
)


def _instant(value: str) -> datetime:
    """A `--since` / `--until` argument.

    A bare date is the start of that day. `--since 2026-01-01` meaning
    *"anything on or after the first"* is what everyone expects it to mean, and
    `fromisoformat` already reads both spellings on the 3.12 floor.
    """
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not an ISO-8601 date or timestamp (try 2026-01-01)"
        ) from None


def _day(value: str) -> date:
    """A `--review-by` or `--as-of` argument: one calendar day."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a date (try 2027-05-01)") from None


def _window(args: argparse.Namespace) -> tuple[datetime | None, datetime | None]:
    """`--days 90`, resolved against `--until` or against now.

    Sugar over `--since`, because *the last quarter* is how anybody asks for an
    assertion history and computing the date by hand is a papercut. An explicit
    `--since` wins: two flags meaning the same thing must not silently
    disagree, and the one the user typed is the one they meant.
    """
    since, until = args.since, args.until
    if args.days is not None and since is None:
        end = until or datetime.now(UTC)
        since = end - timedelta(days=args.days)
    return since, until


def _events(
    target: str,
    *,
    symbol: bool,
    since: datetime | None,
    until: datetime | None,
    job: str | None = None,
    out: str | None = None,
) -> int:
    if out and not job:
        raise UsageError("--out writes one job's events; name it with --for JOB")
    if out and Path(out).suffix.lower() not in (".ndjson", ".jsonl", ".xlsx"):
        raise UsageError(
            f"--out {out}: write the events as .ndjson (as the source held them) or .xlsx"
        )
    events, report = read(target, since=since, until=until)
    if job is not None:
        return _job_events(target, job, events, report, since=since, until=until, out=out)

    completeness = Completeness()
    for reason in report.reasons():
        completeness = completeness.degraded(reason)

    if not events and report.clean:
        # A clean read of nothing is not a proof of anything. The mark says
        # *this stands on its own evidence*, and there is no evidence here —
        # which is the difference between "nothing happened" and "nothing was
        # recorded" that a reviewer needs flagged.
        completeness = completeness.degraded(
            "no events in the window — nothing was recorded, "
            "which is not the same as nothing having happened"
        )

    if not events and not report.clean:
        # Nothing read and something wrong: a failure, not a quiet success
        # with an empty result.
        for reason in report.reasons():
            print(f"  {words.plain(reason)}", file=sys.stderr)
        if passed := passed_over_text(report.passed_over):
            print(f"  {words.plain(passed)}", file=sys.stderr)
        return 1

    by_type = Counter(e.event_type for e in events)
    jobs = {e.job.key for e in events}
    datasets = {d.key for e in events for d in e.datasets}

    # A directory has files and an API has pages, and naming the wrong one
    # reads as a bug in the tool. Decided by the source rather than by which
    # count is non-zero, which said `0 pages` of a directory it read nothing in.
    fetched = (
        words.count(report.pages, "page")
        if report.origin.startswith(("http://", "https://"))
        else words.count(report.partitions, "partition")
        if report.origin.startswith("kafka://")
        else words.count(report.files, "file")
    )
    summary = " · ".join(
        [
            words.count(report.events, "event"),
            words.count(len(jobs), "job"),
            words.count(len(datasets), "dataset"),
            fetched,
        ]
    )
    suffix = completeness.suffix(symbol=symbol)
    print(f"  {summary}{'  ' + suffix if suffix else ''}")

    if by_type:
        print("  " + ", ".join(f"{t.lower()} {n}" for t, n in sorted(by_type.items())))
    # Not a reason: the mark stands. But a directory read as smaller than it is
    # has to say so, or the summary describes the files it read as if they
    # were everything it was pointed at (#28).
    if passed := passed_over_text(report.passed_over):
        print(f"  {words.plain(passed)}")
    # Not a reason either: each event is counted once, and the source held copies (#58).
    if report.duplicates:
        copies = words.count(report.duplicates, "record")
        print(f"  {copies} identical to one already read, counted once")

    # Reasons are printed, not only counted. A reader who cannot see why the
    # mark is missing has been told nothing useful.
    for reason in completeness.reasons:
        print(f"  ! {words.plain(reason)}", file=sys.stderr)

    return 0


def _job_events(
    target: str,
    wanted: str,
    events: list,
    report,
    *,
    since: datetime | None,
    until: datetime | None,
    out: str | None,
) -> int:
    """One job's events, for the auditor who asks to see the runs behind an activity
    (#53): its runs listed, or its events written as the source held them or as a
    workbook. What the read could not use is said either way."""
    if not events and not report.clean:
        for reason in report.reasons():
            print(f"  {words.plain(reason)}", file=sys.stderr)
        return 1
    matches = runs.resolve(events, wanted)
    if not matches:
        jobs = words.count(len({e.job.key for e in events}), "job")
        raise UsageError(
            f"no job {wanted} among the {jobs} in {target}"
            f"{' in that window' if since or until else ''}; name it as the record does, "
            "namespace/name"
        )
    if len(matches) > 1:
        raise UsageError(f"{wanted} names {len(matches)} jobs; give one of {', '.join(matches)}")
    job = matches[0]
    own = runs.of(events, job)
    listed = runs.runs(own)

    if out:
        if Path(out).suffix.lower() == ".xlsx":
            window = Scope(since=since, until=until).window()
            from . import xlsx

            data = xlsx.events_workbook(
                job,
                own,
                source=target,
                window=window,
                reasons=tuple(report.reasons()),
                whole=report.whole,
            )
            Path(out).write_bytes(data)
        else:
            Path(out).write_text(runs.ndjson(own), encoding="utf-8")
    print(
        f"  {job}: {words.count(len(own), 'event')} from {words.count(len(listed), 'run')}, "
        f"of {words.count(report.events, 'event')} read"
    )
    if not out:
        for run in listed:
            print(f"    {run.describe()}")
    else:
        print(f"  wrote {out}")
    for reason in report.reasons():
        print(f"  ! {words.plain(reason)}", file=sys.stderr)
    return 0


def _ropa(
    source: str,
    *,
    symbol: bool,
    since: datetime | None,
    until: datetime | None,
    config_path: str | None,
    vocabulary_path: str | None,
    fmt: str | None,
    out: str | None,
    view: str = "art30",
    activities_path: str | None = None,
    signoff_path: str | None = None,
    explain_values: bool = False,
    tags_paths: Sequence[str] = (),
    lang: str = EN,
) -> int:
    fmt = _format(fmt, out)
    beside = _german_beside(fmt, out, view) if lang == DE else None
    # `--vocabulary` beats `vocabulary:` in the config, which beats the shipped
    # default. The flag is what someone reaches for while trying one out. Every
    # document is read before the events, and the build is the one `qedro sign
    # --freeze` and `qedro reproduce` make (#53).
    loaded = snapshot.Inputs.found(
        config=config_path, vocabulary=vocabulary_path, activities=activities_path, tags=tags_paths
    ).load()

    events, report = read(source, since=since, until=until)
    record = loaded.build(events, report, since=since, until=until)

    if not record.activities and not report.whole:
        # Nothing projected and something wrong reading: a failure, not an
        # empty record that looks like an answer.
        for reason in report.reasons():
            print(f"  {words.plain(reason)}", file=sys.stderr)
        return 1

    if view == "deployer":
        # Built from the Art. 30 record rather than from the events alone, so
        # the two views share purpose and legal basis instead of restating them.
        record = deployer.build(record, events, report=report, since=since, until=until)

    code = _emit(
        record,
        fmt=fmt,
        out=out,
        symbol=symbol,
        signoff_path=signoff_path,
        signers=_signers(loaded.settings),
        explain_values=explain_values and view != "deployer",
    )
    if beside is not None and out:
        german = loaded.build(events, report, since=since, until=until, lang=DE)
        # What `_emit` found out about the record goes with it: the file it was written
        # to, and where it stands against a sign-off.
        german.file, german.signoff = record.file, record.signoff
        german.field_review = record.field_review
        written = translation.document(german, Path(out))
        beside.write_text(translation.dumps(written), encoding="utf-8")
        print(
            f"  wrote {beside}  {words.count(len(written['texts']), 'text')} in German, "
            f"{len(written['untranslated'])} still in English"
        )
    return code


def _german_beside(fmt: str, out: str | None, view: str) -> Path:
    """Where `--lang de` writes its file, or why it cannot, before an event is read (#107)."""
    if view == "deployer":
        raise UsageError(
            "--lang de covers the Art. 30 record, and the deployer view has no German yet — "
            "leave out --lang de or --view deployer"
        )
    if fmt != "json" or not out:
        raise UsageError(
            "--lang de writes the German texts beside a JSON record, and the other outputs "
            "have no German yet — use --out with a file name that ends in .json"
        )
    return translation.path_for(out)


def _quality(
    source: str,
    *,
    symbol: bool,
    since: datetime | None,
    until: datetime | None,
    domains: list[str],
    config_path: str | None,
    fmt: str | None,
    out: str | None,
    signoff_path: str | None = None,
) -> int:
    fmt = _format(fmt, out)
    settings = config_module.load(config_module.find(config_path))

    events, report = read(source, since=since, until=until)
    record = quality.build(
        events,
        config=settings,
        report=report,
        since=since,
        until=until,
        domains=domains,
    )

    if not record.datasets and not record.unchecked and not report.whole:
        for reason in report.reasons():
            print(f"  {words.plain(reason)}", file=sys.stderr)
        return 1

    return _emit(
        record,
        fmt=fmt,
        out=out,
        symbol=symbol,
        signoff_path=signoff_path,
        signers=_signers(settings),
    )


def _provenance(
    source: str,
    *,
    symbol: bool,
    since: datetime | None,
    until: datetime | None,
    dataset: str,
    depth: int,
    config_path: str | None,
    fmt: str | None,
    out: str | None,
    signoff_path: str | None = None,
) -> int:
    fmt = _format(fmt, out)
    settings = config_module.load(config_module.find(config_path))

    events, report = read(source, since=since, until=until)
    events = list(events)

    # Nobody types the namespace, so a bare name is matched — but an ambiguous
    # one is handed back as a question. Picking the first would produce a chain
    # for a dataset the user did not ask about, and nothing downstream would
    # ever say so.
    matches = provenance.resolve(events, dataset)
    if not matches:
        raise ConfigError(
            f"no dataset named {dataset!r} appears in {report.origin or source} "
            "— check the spelling, or widen the window"
        )
    if len(matches) > 1:
        listed = "\n    ".join(matches)
        raise ConfigError(
            f"{dataset!r} matches more than one dataset. Name one in full:\n    {listed}"
        )

    record = provenance.build(
        events,
        dataset=matches[0],
        config=settings,
        report=report,
        since=since,
        until=until,
        depth=depth,
    )
    return _emit(
        record,
        fmt=fmt,
        out=out,
        symbol=symbol,
        signoff_path=signoff_path,
        signers=_signers(settings),
    )


def _erasure(
    source: str,
    *,
    symbol: bool,
    since: datetime | None,
    until: datetime | None,
    dataset: str,
    depth: int,
    config_path: str | None,
    fmt: str | None,
    out: str | None,
    signoff_path: str | None = None,
    metadata_paths: Sequence[str] = (),
    history_paths: Sequence[str] = (),
) -> int:
    fmt = _format(fmt, out)
    settings = config_module.load(config_module.find(config_path))
    # Read before the events, as a config is: a broken file fails at once (#75).
    tables = tablemetadata.load(metadata_paths)
    histories = tablehistory.load(history_paths)

    # Everything up to --until, not from --since on: what descends from the erased
    # dataset is known from runs before the erasure, and one nothing wrote since is
    # the descendant the record most needs to name. Read from --since, it was missing
    # instead. The tombstone and the writes measured against it take --since apart.
    events, report = read(source, until=until)
    events = list(events)

    # The same resolution `provenance` does, and for the same reason: nobody
    # types the namespace, and an ambiguous name is a question rather than a
    # silently wrong answer. Here a wrong answer would be a proof about the
    # wrong dataset, which is worse than no answer.
    matches = provenance.resolve(events, dataset)
    if not matches:
        raise ConfigError(
            f"no dataset named {dataset!r} appears in {report.origin or source} "
            "— check the spelling, or widen the window"
        )
    if len(matches) > 1:
        listed = "\n    ".join(matches)
        raise ConfigError(
            f"{dataset!r} matches more than one dataset. Name one in full:\n    {listed}"
        )

    record = erasure.build(
        events,
        dataset=matches[0],
        config=settings,
        report=report,
        since=since,
        until=until,
        depth=depth,
        tables=tables,
        histories=histories,
    )
    return _emit(
        record,
        fmt=fmt,
        out=out,
        symbol=symbol,
        signoff_path=signoff_path,
        signers=_signers(settings),
    )


def _format(fmt: str | None, out: str | None) -> str:
    """Resolve the output format before a single event is read.

    An explicit `--format` wins; otherwise `--out history.md` means markdown
    and `--out history.xlsx` means a workbook. A combination that cannot work
    should fail in the first millisecond rather than after a long read against
    a remote backend.
    """
    fmt = fmt or render.infer(out)
    if render.is_binary(fmt) and not out:
        raise UsageError(
            f"--format {fmt} produces a file rather than text, and there is nowhere "
            f"to put it — add --out record.{fmt}"
        )
    return fmt


def _deliver(rendered, out: str | None) -> bool:
    """Print it or write it. Whether it earned a mark is not this function's business.

    Split out because a comparison has no verdict to report and must not borrow
    one — see cordata-tech/qedro#14. Returns whether it went to a file.
    """
    if not out:
        print(rendered, end="")
        return False

    path = Path(out)
    if isinstance(rendered, bytes):
        path.write_bytes(rendered)
    else:
        path.write_text(rendered, encoding="utf-8")
    return True


def _diff(
    before: str, after: str, *, fmt: str | None, out: str | None, view: str = "activities"
) -> int:
    """Two records, and what changed between them.

    No `--since` or `--until`: the window is whatever each document was built
    with, and re-cutting it here would be inventing coverage neither record has.
    """
    comparison = compare.compare(compare.read(before), compare.read(after))
    fmt = _format(fmt, out)
    renderer = render.FORMATS[fmt]
    if view == "changes":
        # The same findings, by kind, each saying whether it needs re-approval (#43).
        listing = changes.build(comparison)
        if _deliver(renderer(listing), out):
            print(
                f"  wrote {out}  {words.count(listing.count, 'change')}, "
                f"{listing.needing} {words.plural(listing.needing, 'needs', 'need')} re-approval"
            )
        for caution in comparison.comparability.cautions():
            print(f"  ! {caution}", file=sys.stderr)
        return 0
    if _deliver(renderer(comparison), out):
        found = len(comparison.changes)
        # A register disagreeing with a record has lost nothing — the two were
        # never in step — so the second half of this line has to say something
        # else or it would be telling the reader the wrong thing about it.
        detail = (
            f"{comparison.unchanged} entries agree throughout"
            if comparison.drift
            else f"{len(comparison.regressions)} a loss of evidence"
        )
        print(f"  wrote {out}  {found} findings, {detail}")
    # Cautions reach stderr even when the file was written, for the same reason
    # withheld reasons do: the run succeeded and the answer is still conditional.
    for caution in comparison.comparability.cautions():
        print(f"  ! {caution}", file=sys.stderr)
    return 0


def _init(source: str, *, since: datetime | None, until: datetime | None, out: str) -> int:
    """Write a first qedro.yaml for the jobs in *source*, answering nothing (#105)."""
    path = Path(out)
    if path.suffix.lower() not in (".yaml", ".yml"):
        raise UsageError(f"qedro init writes YAML, so --out should end in .yaml, not {out}")
    # Somebody's answers may be in it, and one in another format beside it would be
    # shadowed by the new file rather than overwritten.
    there = path if path.exists() else document.alongside(path.parent, path.stem)
    if there is not None:
        raise UsageError(
            f"{there} is already there and may hold somebody's answers; "
            "give --out another name to write a starter file beside it"
        )

    events, report = read(source, since=since, until=until)
    words_of = vocabulary.load()
    record = ropa.build(
        events,
        config=config_module.Config(),
        vocabulary=words_of,
        report=report,
        since=since,
        until=until,
    )
    for reason in report.reasons():
        print(f"  ! {words.plain(reason)}", file=sys.stderr)
    if not record.activities:
        print(
            f"  no job in {source} reads or writes a dataset, so nothing to list", file=sys.stderr
        )
        return 1

    found = starter.groups(events, record.activities)
    with path.open("x", encoding="utf-8") as file:
        file.write(starter.text(events, record, words_of))
    jobs, groups = len(record.activities), len(found)
    print(
        f"  wrote {out}  {jobs} {words.plural(jobs, 'job', 'jobs')} in "
        f"{groups} {words.plural(groups, 'group', 'groups')}, with nothing answered\n"
        "\n"
        "  Fill in the controller, and a purpose and legal basis for each group, then:\n"
        f"    qedro ropa {shlex.quote(source)} --config {shlex.quote(out)}"
    )
    return 0


def _demo(target: str) -> int:
    """Write the demo company and say what to run against it.

    The commands are printed rather than run: the point is that somebody types
    them, sees each output, and then types the same thing against their own
    lineage.
    """
    written = demo.write(Path(target))
    at = shlex.quote(target.rstrip("/"))
    # Both directories hold the same runs, so one of them is the count.
    events = sum(body.count("\n") for name, body in written.items() if name.startswith("lineage/"))
    record = shlex.quote(f"{target.rstrip('/')}/fraud.json")
    print(
        f"  wrote {demo.CONTROLLER}, a company that does not exist, to {at}/\n"
        f"  {len(demo.PIPELINES)} pipelines over {demo.DAYS} days, {events:,} events, twice: "
        "the two directories differ only in whether each job declares its purpose; "
        "lineage-later/ continues the declaring one by a week in which two fraud jobs change\n"
        "\n"
        "  lineage alone, with purposes from the mapping file: no mark\n"
        f"    qedro ropa {at}/lineage --config {at}/qedro.yaml\n"
        "  the same pipelines, declaring their purpose: the record earns the mark\n"
        f"    qedro ropa {at}/lineage-declared --config {at}/qedro.yaml\n"
        "  which data-quality checks ran, and on which days they failed\n"
        f"    qedro quality {at}/lineage --config {at}/qedro.yaml\n"
        "  from a published table back to the commits that built it\n"
        f"    qedro provenance {at}/lineage --dataset billing_curated.dunning_cases\n"
        "  everything derived from an erased table, and whether the erasure reached it\n"
        f"    qedro erasure {at}/lineage-declared --dataset crm_raw.contacts "
        f"--config {at}/qedro.yaml\n"
        "  a register kept by hand, checked against the record\n"
        f"    qedro ropa {at}/lineage-declared --config {at}/qedro.yaml --out record.json\n"
        f"    qedro diff {at}/register.yaml record.json\n"
        "  a record signed over the three weeks, and what changed in the fourth, and why\n"
        f"    qedro ropa {at}/lineage-declared --config {at}/qedro.yaml --out {record}\n"
        f"    qedro sign {record} --as 'Max Mustermann' --state 'for sign-off'\n"
        f"    qedro sign {record} --as 'Erika Mustermann' --state approved\n"
        f"    qedro status {at} --against {at}/lineage-later --config {at}/qedro.yaml\n"
        "\n"
        "  Then run the same commands against your own lineage: a directory of "
        "OpenLineage events, or the URL of a Marquez-compatible API."
    )
    return 0


def _signers(settings: config_module.Config) -> signoff.Signers:
    """The files qedro.yaml names for checking signed sign-off entries (#72)."""
    return signoff.Signers(settings.allowed_signers or None, settings.revoked_signers or None)


def _sign(
    record: str,
    *,
    state: str,
    by: str,
    note: str,
    config_path: str | None = None,
    key: str | None = None,
    freeze: str | None = None,
    vocabulary_path: str | None = None,
    activities_path: str | None = None,
    tags_paths: Sequence[str] = (),
    review_by: date | None = None,
) -> int:
    """Add one sign-off entry beside a record's JSON (#40), with four eyes as
    qedro.yaml sets it (#47), signed with *key* when one is given (#72), with
    what the record was built from frozen beside it when *freeze* names its source
    (#53), and with the day the approval is to be reviewed by (#52)."""
    if freeze is None and (vocabulary_path or activities_path or tags_paths):
        raise UsageError(
            "--vocabulary, --activities and --tags say what to freeze with the record; "
            "use them with --freeze SOURCE"
        )
    settings = config_module.load(config_module.find(config_path))
    staging = None
    if freeze is not None:
        inputs = snapshot.Inputs.found(
            config=config_path,
            vocabulary=vocabulary_path,
            activities=activities_path,
            tags=tags_paths,
        )
        staging = functools.partial(snapshot.freeze, record, freeze, inputs)

    path, entry = signoff.sign(
        record,
        state=state,
        by=by,
        at=datetime.now(UTC).replace(microsecond=0),
        note=note,
        four_eyes=settings.four_eyes,
        key=key,
        signers=_signers(settings),
        freeze=staging,
        review_by=review_by,
    )
    standing = signoff.load(path).standing(signoff.read_record(record), _signers(settings))
    print(
        f"  {Path(record).name}: {standing.describe() if state == 'approved' else entry.describe()}"
    )
    if entry.signature is not None:
        print(f"  signed with {entry.signature.fingerprint}")
    if entry.snapshot is not None:
        manifest = path.parent / entry.snapshot.manifest
        frozen = json.loads(manifest.read_text(encoding="utf-8"))
        print(
            f"  froze {words.count(frozen['events'], 'event')} and "
            f"{words.count(len(frozen['files']) - 1, 'input file')} it was built from in "
            f"{manifest.parent}"
        )
    print(f"  wrote {path}")
    return 0


def _approve_fields(
    record: str,
    names: Sequence[str],
    *,
    by: str,
    note: str,
    config_path: str | None = None,
    key: str | None = None,
) -> int:
    """Approve single flagged fields of an Art. 30 record (#41), with four eyes as
    qedro.yaml sets it, each signed with *key* when one is given."""
    settings = config_module.load(config_module.find(config_path))
    path, added = signoff.approve_fields(
        record,
        names,
        by=by,
        at=datetime.now(UTC).replace(microsecond=0),
        note=note,
        four_eyes=settings.four_eyes,
        key=key,
    )
    for approval in added:
        print(f"  approved {approval.name}")
    review = signoff.load(path).review(signoff.read_record(record), _signers(settings))
    print(f"  {Path(record).name}: {review.describe()}")
    print(f"  {review.CAVEAT}")
    print(f"  wrote {path}")
    return 0


def _reproduce(record: str, *, out: str | None = None) -> int:
    """Build a record again from the snapshot its approval froze, and say whether
    it states what was approved (#53)."""
    path = signoff.sidecar(record)
    frozen = next((e for e in reversed(signoff.load(path).entries) if e.snapshot is not None), None)
    if frozen is None or frozen.snapshot is None:
        raise UsageError(
            f"no approval in {path} froze what {Path(record).name} was built from; "
            "`qedro sign --state approved --freeze SOURCE` does"
        )
    manifest = path.parent / frozen.snapshot.manifest
    try:
        sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    except FileNotFoundError:
        raise UsageError(f"the snapshot's manifest is not at {manifest}") from None
    approval = f"the approval by {frozen.by} on {frozen.at.date()}"
    if sha != frozen.snapshot.sha256:
        print(f"  {manifest} is not the manifest {approval} froze: it has changed since")
        return 1
    rebuilt = snapshot.rebuild(manifest)
    if out:
        Path(out).write_text(
            json.dumps(rebuilt.payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    events = words.count(rebuilt.manifest["events"], "event")
    if rebuilt.same:
        print(
            f"  {Path(record).name}: rebuilt from {events} in {manifest.parent}, it states "
            f"what {approval} covers"
        )
        status = 0
    else:
        print(
            f"  {Path(record).name}: rebuilt from {events} in {manifest.parent}, it does not "
            f"state what {approval} covers"
        )
        status = 1
    if not rebuilt.counted:
        print(
            "  the qedro that froze this snapshot did not count events with an unclear time, "
            "and may have left some out of it"
        )
    if out:
        print(f"  wrote {out}")
    return status


def _status(
    directory: str,
    config_path: str | None = None,
    *,
    today: date | None = None,
    fail_on_overdue: bool = False,
) -> int:
    """Every record under *directory* and where its sign-off stands (#40).

    Read from the files alone: each record's JSON, hashed as `qedro sign` hashes
    it, against the sign-off file beside it, with each signed entry checked against
    the allowed-signers file qedro.yaml names (#72). A JSON file that is not a record
    qedro wrote is counted rather than listed, as a directory read counts what
    it passed over. Below them, each approval due for review (#52).
    """
    root = Path(directory)
    if not root.is_dir():
        raise UsageError(f"no directory at {directory}")
    settings = config_module.load(config_module.find(config_path))
    signers = _signers(settings)
    triggers = review.load(settings.review_triggers or None)
    today = today or datetime.now(UTC).date()
    items: list[review.Item] = []
    dated = False
    rows: list[tuple[str, str, str, str]] = []
    states: Counter[str] = Counter()
    passed_over = 0
    alone = 0
    for path in sorted(root.rglob("*.json")):
        if path.name.endswith(".signoff.json") or snapshot.within(path, root):
            continue
        if translation.is_translation(path):
            continue
        try:
            payload = signoff.read_record(path)
        except UsageError:
            passed_over += 1
            continue
        if payload["qedro"].get("projection") == "status":
            # `qedro status --format json` written into the directory it reads.
            continue
        if signoff.kind(payload) not in signoff.COVERED:
            # A comparison is a record qedro wrote but not one anybody signs.
            passed_over += 1
            continue
        standing = signoff.load(signoff.sidecar(path)).standing(payload, signers)
        states[standing.state] += 1
        if standing.second_person is False:
            alone += 1
        when = _due(standing, settings)
        dated = dated or when is not None
        items += review.dated(
            str(path.relative_to(root)),
            when,
            triggers=triggers,
            today=today,
            horizon=settings.review_horizon,
        )
        verdict = "mark earned" if payload.get("complete") else "mark withheld"
        rows.append(
            (str(path.relative_to(root)), str(payload["qedro"].get("projection", "")), verdict,
             standing.describe())
        )  # fmt: skip
    if not rows:
        print(f"  no records qedro wrote under {directory}")
    width = max((len(r[0]) for r in rows), default=0)
    for name, projection, verdict, standing in rows:
        print(f"  {name:<{width}}  {projection:<10}  {verdict:<13}  {standing}")
    if rows:
        counts = ", ".join(f"{states[s]} {s}" for s in signoff.STATES)
        print(f"\n  {words.count(len(rows), 'record')}: {counts}")
        if alone:
            print(
                f"  {words.count(alone, 'approval')} with no second person: the record was "
                "prepared and approved by the same person"
            )
        print(f"  a sign-off is {signoff.Standing.CAVEAT}")
    if passed_over:
        print(f"  {words.count(passed_over, 'JSON file')} passed over: not a record qedro wrote")
    if dated:
        _print_review(items, triggers, today=today, note=review.not_compared(triggers))
    return _overdue(items) if fail_on_overdue else 0


def _rules(
    source: str,
    *,
    records_dir: str | None,
    config_path: str | None,
    vocabulary_path: str | None = None,
    activities_path: str | None = None,
    tags_paths: Sequence[str] = (),
    since: datetime | None = None,
    until: datetime | None = None,
    if_changed: str | None = None,
    fmt: str = "text",
    out: str | None = None,
) -> int:
    """What each rule and default in qedro.yaml governs in a fresh run, and with
    *records_dir* the records holding it; with *if_changed*, the records an edit to
    that one can reopen (#50)."""
    loaded = snapshot.Inputs.found(
        config=config_path, vocabulary=vocabulary_path, activities=activities_path, tags=tags_paths
    ).load()
    settings = loaded.settings
    if not settings.present:
        raise UsageError(
            "qedro rules reads the rules and defaults in qedro.yaml, and none was found here: "
            "name one with --config"
        )
    # Before the events, so a directory that is not there is reported first.
    held = _held(records_dir, settings) if records_dir else None
    events, report = read(source, since=since, until=until)
    record = loaded.build(events, report, since=since, until=until)
    if not record.activities and not report.whole:
        for reason in report.reasons():
            print(f"  {words.plain(reason)}", file=sys.stderr)
        return 1
    found = rules.levels(record, settings)
    changed = rules.find(found, if_changed, settings.origin) if if_changed else None
    origin = settings.origin
    if fmt == "json":
        document = {
            "qedro": render._document("rules"),
            **rules.to_json(found, record, origin=origin, held=held, changed=changed),
        }
        _deliver(json.dumps(document, indent=2, ensure_ascii=False) + "\n", out)
        return 0
    lines = (
        rules.if_changed(changed, origin=origin, held=held)
        if changed is not None
        else rules.text(found, record, origin=origin, held=held)
    )
    _deliver("\n".join(lines) + "\n", out)
    return 0


def _pack(
    directory: str,
    *,
    selector: pack.Selector,
    config_path: str | None,
    out: str,
) -> int:
    """`qedro pack`: the records a directory holds for one scope, in one archive (#44)."""
    if not out.endswith(".zip"):
        raise UsageError(f"--out {out}: a pack is a ZIP archive, so name it with .zip")
    settings = config_module.load(config_module.find(config_path))
    signers = _signers(settings)

    def standing(path: Path, payload: Mapping[str, object]) -> str:
        return signoff.load(signoff.sidecar(path)).standing(payload, signers).describe()

    found = pack.build(directory, selector, standing)
    try:
        summary = ("README.pdf", render._pdf_module().pack_document(found))
    except UsageError:
        # The PDF extra is optional; the summary is then Markdown, and says the same.
        summary = ("README.md", pack.markdown(found).encode("utf-8"))
    found, data = pack.archive(found, Path(directory), summary)
    Path(out).write_bytes(data)
    print(f"  {found.statement}")
    for line in pack.summary_lines(found):
        print(f"    {line}")
    print(f"  {pack.CAVEAT}")
    print(f"  wrote {out}: {words.count(len(found.files) + 1, 'file')}, MANIFEST.json included")
    return 0


def _held(directory: str, settings: config_module.Config) -> list[rules.Held]:
    """Each Art. 30 record under *directory*, its sign-off state as `qedro status`
    reads it, and the jobs it holds: its activities, or a deployer view's use cases,
    and the jobs it lists as left out."""
    root = Path(directory)
    if not root.is_dir():
        raise UsageError(f"no directory at {directory}")
    signers = _signers(settings)
    out: list[rules.Held] = []
    for path in sorted(root.rglob("*.json")):
        if path.name.endswith(".signoff.json") or snapshot.within(path, root):
            continue
        if translation.is_translation(path):
            continue
        try:
            payload = signoff.read_record(path)
        except UsageError:
            continue
        if signoff.kind(payload) not in ("ropa/art30", "ropa/deployer"):
            continue
        entries = [*payload.get("activities", []), *payload.get("use_cases", [])]
        left = (payload.get("scope") or {}).get("left_out", [])
        jobs = {e.get("job") for e in (*entries, *left) if isinstance(e, dict)}
        state = signoff.load(signoff.sidecar(path)).standing(payload, signers).state
        out.append(
            rules.Held(
                str(path.relative_to(root)),
                state,
                frozenset(j for j in jobs if isinstance(j, str)),
            )
        )
    return out


def _due(standing: signoff.Standing, settings: config_module.Config) -> review.Due | None:
    """When a signed record's approval is due for review (#52); none while unsigned."""
    if standing.state not in SIGNED:
        return None
    return review.due(standing.approved, settings.review_every)


def _overdue(items: Sequence[review.Item]) -> int:
    """1 when any review item is overdue, for `--fail-on-overdue`, else 0."""
    return 1 if any(i.status == review.OVERDUE for i in items) else 0


def _print_review(
    items: Sequence[review.Item],
    triggers: review.Triggers,
    *,
    today: date | None,
    note: str = "",
) -> None:
    """The review items (#52), overdue first, each with its trigger and what opened it;
    *note* says which triggers were not applied, when a fresh run was not built."""
    when = f", as of {today.isoformat()}" if today else ""
    print(f"\n  review{when}: {review.summary(items)}")
    width = max((len(i.record) for i in items), default=0)
    for item in review.ordered(items):
        print(f"    {item.status:<8}  {item.record:<{width}}  {item.trigger.says}")
        for line in render._wrap(item.found, 76):
            print(f"              {line}")
    if note and triggers.comparing:
        for line in render._wrap(note, 82):
            print(f"  {line}")


#: The sign-off states a record counts as signed in, for `status --against`.
SIGNED = frozenset({"approved", "published"})


#: The formats besides JSON a document can sit beside, by the suffix `--out` takes.
OTHER_FORMATS = tuple(suffix for suffix in render.BY_SUFFIX if suffix != ".json")


def _not_a_document(path: Path) -> str:
    """Why a JSON file in a directory of records is not one qedro wrote."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return "not JSON"
    except OSError as exc:
        return f"could not be read ({exc.strerror or type(exc).__name__})"
    if not (isinstance(payload, dict) and isinstance(payload.get("qedro"), dict)):
        return "not a document qedro wrote: it has no `qedro` block"
    return "not a document qedro wrote"


def _currency(
    directory: str,
    *,
    source: str | None,
    config_path: str | None = None,
    vocabulary_path: str | None = None,
    activities_path: str | None = None,
    tags_paths: Sequence[str] = (),
    since: datetime | None = None,
    until: datetime | None = None,
    regenerate_as: str | None = None,
    fmt: str = "text",
    out: str | None = None,
    today: date | None = None,
    fail_on_overdue: bool = False,
) -> int:
    """Whether each signed Art. 30 record still describes what runs (#42).

    One fresh record is built from *source*, as `qedro ropa` builds it, and
    every signed record under *directory* is compared with it activity by
    activity. A fresh run that cannot be built blocks every signed record, with
    the reason; it does not stop the command, since *we could not check* is a
    finding a reader needs as much as any other.

    With no *source*, only for `--format json`: every record and where its
    sign-off stands, compared with nothing — what the text `qedro status` prints.

    Every signed record is also given its review items (#52): its review date, and,
    for an Art. 30 record compared with a fresh run, what the run opened.
    """
    root = Path(directory)
    if not root.is_dir():
        raise UsageError(f"no directory at {directory}")
    settings = config_module.load(config_module.find(config_path))
    signers = _signers(settings)
    triggers = review.load(settings.review_triggers or None)
    # The day is in the document only when a review date was counted from it, so
    # a directory without review dates writes the same document every day.
    as_of = today
    today = today or datetime.now(UTC).date()
    items: list[review.Item] = []
    dues: dict[str, review.Due] = {}
    listed: list[tuple[Path, str, dict, signoff.Standing]] = []
    other = 0
    # Every document in the directory, whatever its kind, and every JSON file
    # passed over with why: an index a reader that cannot list a directory, such
    # as the console in a browser, finds them by (qedro-platform#5).
    documents: list[dict] = []
    passed_over: list[dict] = []
    for path in sorted(root.rglob("*.json")):
        if path.name.endswith(".signoff.json") or snapshot.within(path, root):
            continue
        if translation.is_translation(path):
            continue
        name = str(path.relative_to(root))
        try:
            payload = signoff.read_record(path)
        except UsageError:
            passed_over.append({"file": name, "reason": _not_a_document(path)})
            continue
        if payload["qedro"].get("projection") == "status":
            # This command's own output, written into the directory it reads.
            continue
        documents.append(
            {
                "file": name,
                "projection": payload["qedro"].get("projection"),
                "view": payload["qedro"].get("view"),
                # The same document in the other formats qedro writes, beside it
                # under the same name, so a reader links only files that exist.
                "formats": [
                    suffix for suffix in OTHER_FORMATS if path.with_suffix(suffix).is_file()
                ],
            }
        )
        kind = signoff.kind(payload)
        if kind in signoff.COVERED:
            # Any record a person signs can be due for review, whatever its kind.
            standing = signoff.load(signoff.sidecar(path)).standing(payload, signers)
            if (when := _due(standing, settings)) is not None:
                dues[name] = when
            items += review.dated(
                name, when, triggers=triggers, today=today, horizon=settings.review_horizon
            )
        if kind not in signoff.COVERED or (source and kind != "ropa/art30"):
            # Only an Art. 30 record has activities a fresh run can be compared
            # with; the others are counted so the summary does not undersell.
            other += 1
            continue
        listed.append((path, str(path.relative_to(root)), dict(payload), standing))
    signed = [row for row in listed if source and row[3].state in SIGNED]

    fresh: dict | None = None
    fresh_text = ""
    reason = ""
    # The fresh run's record and events, so each change can be given its cause (#49).
    attributor: attribution.Attributor | None = None
    terms: vocabulary.Vocabulary | None = None
    if signed and source:
        try:
            terms = vocabulary.load(vocabulary_path or settings.vocabulary or None)
            uses = declared.load(activities_path, vocabulary=terms) if activities_path else ()
            exported = tagexport.load(tags_paths)
            events, report = read(source, since=since, until=until)
            # An empty or unreadable source is not a platform where every job
            # stopped: compared with it, every activity would read as stale.
            # It is a comparison that could not be made, as `qedro ropa`
            # treats it.
            if not events:
                problems = words.plain("; ".join(report.reasons())) or "no events in it"
                raise UsageError(f"it read no events ({problems})")
            record = ropa.build(
                events,
                config=settings,
                vocabulary=terms,
                report=report,
                since=since,
                until=until,
                declared=uses,
                references=references_module.load(settings.references or None),
                tags=exported,
            )
            fresh_text = render.FORMATS["json"](record)
            fresh = json.loads(fresh_text)
            attributor = attribution.Attributor(record, events)
        except QedroError as exc:
            reason = f"the fresh run from {source} could not be built: {exc}"

    text = fmt != "json"
    totals = dict.fromkeys(staleness.STATES, 0)
    results: dict[str, tuple[staleness.RecordCheck, str | None]] = {}
    for path, origin, payload, standing in signed:
        result = (
            staleness.check(payload, fresh, origin=origin, attributor=attributor)
            if fresh is not None
            else staleness.blocked(origin, payload, reason)
        )
        for state, n in result.counts().items():
            totals[state] += n
        if fresh is not None and terms is not None:
            items += review.compared(
                origin, payload, fresh, result, triggers=triggers, vocabulary=terms
            )
        regenerated = None
        if regenerate_as and fresh is not None:
            regenerated = _regenerate(
                path, result, fresh, record, by=regenerate_as, source=source or "", echo=text
            )
        results[origin] = (result, regenerated)
        if text:
            print(f"  {origin}  {standing.describe()}")
            if result.blocked:
                print(f"    blocked: {result.blocked}")
            for caution in result.cautions:
                print(f"    ! {caution}")
            _print_states(result)
            _print_reapproval(result)

    # Records whose approval no longer covers the fresh run, by the sign-off's own
    # fields, whatever their activities' states say (#97).
    uncovered = sum(1 for result, _ in results.values() if result.covered is False)

    if not text:
        document = {
            "qedro": render._document("status"),
            "directory": directory,
            # The fresh run's own scope rather than a timestamp: what it read,
            # over which window, is what says how current the comparison is.
            "against": None
            if not source
            else {
                "source": source,
                "window": (fresh or {}).get("scope", {}).get("window"),
                "blocked": reason or None,
            },
            "records": [
                {
                    "file": origin,
                    "projection": payload["qedro"].get("projection"),
                    "view": payload["qedro"].get("view"),
                    "complete": bool(payload.get("complete")),
                    "signoff": {
                        "state": standing.state,
                        "describe": standing.describe(),
                        "prepared_by": standing.prepared.by if standing.prepared else None,
                        "approved_by": standing.approved.by if standing.approved else None,
                        # `null` until approved; false when one person did both (#47).
                        "second_person": standing.second_person,
                        # What checking each entry's signature found (#72).
                        "signature": signoff.checked_json(standing.latest_check),
                        "approved_signature": signoff.checked_json(standing.approved_check),
                        "prepared_signature": signoff.checked_json(standing.prepared_check),
                        # When the approval is due for review, and from where (#52).
                        "review_by": dues[origin].to_json() if origin in dues else None,
                    },
                    "check": staleness.check_json(results[origin][0])
                    if origin in results
                    else None,
                    "regenerated": results[origin][1] if origin in results else None,
                }
                for _, origin, payload, standing in listed
            ],
            "counts": totals if source else None,
            "not_covered": uncovered if source else None,
            "not_compared": len(listed) - len(signed) if source else None,
            "other": other,
            "approved_without_second_person": sum(
                1 for *_, standing in listed if standing.second_person is False
            ),
            "documents": documents,
            "passed_over": passed_over,
            "review": {
                # Overdue and upcoming are counted from this day.
                "as_of": today.isoformat() if dues or as_of else None,
                "triggers": {"name": triggers.name, "origin": triggers.origin},
                "every": str(settings.review_every) if settings.review_every else None,
                "horizon": str(settings.review_horizon),
                "counts": review.counts(items),
                "items": [i.to_json() for i in review.ordered(items)],
                # Which triggers were not applied, and why, so an empty list is not
                # read as nothing having changed.
                "not_compared": None
                if fresh is not None
                else review.not_compared(triggers, asked=bool(signed and source)),
            },
        }
        _deliver(json.dumps(document, indent=2, ensure_ascii=False) + "\n", out)
        if out:
            print(f"  wrote {out}")
        return _overdue(items) if fail_on_overdue else 0

    if not signed:
        print(f"  no signed Art. 30 records under {directory}")
    else:
        counts = ", ".join(f"{totals[s]} {s}" for s in staleness.STATES)
        print(f"\n  {words.count(len(signed), 'signed record')}: {counts}")
        if uncovered:
            n = uncovered
            print(
                f"  {n} of them {words.plural(n, 'is', 'are')} no longer covered by "
                f"{words.plural(n, 'its approval', 'their approvals')}"
            )
        if totals[staleness.STALE] or totals[staleness.NEW]:
            print("  the stale and new activities are the ones to send for sign-off again")
        elif uncovered:
            print("  --regenerate sends the fresh record for sign-off, naming what changed")
    unsigned = len(listed) - len(signed)
    if unsigned:
        print(f"  {words.count(unsigned, 'record')} not signed off, so not compared")
    if other:
        print(
            f"  {words.count(other, 'other record')} not compared: only an Art. 30 "
            "record has activities to compare"
        )
    if dues or fresh is not None:
        _print_review(
            items,
            triggers,
            today=today if dues or as_of else None,
            note=""
            if fresh is not None
            else review.not_compared(triggers, asked=bool(signed and source)),
        )
    return _overdue(items) if fail_on_overdue else 0


def _regenerate(
    signed: Path,
    result: staleness.RecordCheck,
    fresh: dict,
    record: ropa.Record,
    *,
    by: str,
    source: str,
    echo: bool = True,
) -> str | None:
    """Write the fresh record beside a signed one that changed, and send it for
    sign-off naming what changed (#55).

    The two writes the sign-off already allows: a record file, and one entry
    appended to the sign-off file. The signed record and its entries are not
    touched; `record.next.json` shares their sign-off file, so the history of
    both versions stays in one place.
    """
    stale = [a.key for a in result.activities if a.state == staleness.STALE]
    new = [a.key for a in result.activities if a.state == staleness.NEW]
    # A covered change outside the activities, such as the verdict's reasons, also
    # leaves the approval not covering the fresh run (#97).
    others = list(result.reapproval.others) if result.covered is False else []
    if result.blocked or not (stale or new or others):
        if echo:
            print("    not regenerated: " + ("blocked" if result.blocked else "up to date"))
        return None
    target = signoff.next_version(signed)
    # Rendered under the name it is written to, so it says which record it would
    # replace (#99); `fresh` stays as compared, without that.
    record.file = target.name
    target.write_text(render.FORMATS["json"](record), encoding="utf-8")
    record.file = None
    already = signoff.load(signoff.sidecar(target)).state(fresh)
    if already != "draft":
        # The same version was sent before, by this command or by hand; a
        # second identical entry would say nothing new.
        if echo:
            print(f"    wrote {target.name}; this version is already {already}")
        return target.name
    parts = []
    if stale:
        n = len(stale)
        parts.append(
            f"{n} {words.plural(n, 'stale activity', 'stale activities')} ({', '.join(stale)})"
        )
    if new:
        parts.append(f"{len(new)} new ({', '.join(new)})")
    parts += others
    note = f"regenerated by qedro status --against {source}: {'; '.join(parts)}"
    signoff.sign(target, state="for sign-off", by=by, at=datetime.now(UTC), note=note)
    if echo:
        print(f"    wrote {target.name}, sent for sign-off by {by}")
    return target.name


def _print_reapproval(result: staleness.RecordCheck) -> None:
    """Whether the approval covers the fresh run (#97): said when it does not, and
    when it does although an activity moved, since the states alone would mislead."""
    listing = result.reapproval
    if listing is None:
        return
    if listing.covered:
        if any(a.state != staleness.UP_TO_DATE for a in result.activities):
            print("    the approval still covers the fresh run: no change needs re-approval")
        return
    for other in listing.others:
        print(f"    outside the activities: {other}")
    for line in render._wrap(render._covered_line(listing), 82):
        print(f"    {line}")


def _print_states(result: staleness.RecordCheck) -> None:
    """Stale, new and blocked activities by name with what changed; up to date as one line."""
    current = [a.key for a in result.activities if a.state == staleness.UP_TO_DATE]
    for a in result.activities:
        if a.state == staleness.UP_TO_DATE:
            continue
        print(f"    {a.state:<10}  {a.key}")
        if a.cause is not None:
            print(f"                  why: {a.cause.says}")
        for i, change in enumerate(a.changes):
            if change.kind == compare.REMOVED:
                print("                  not in the fresh run — it may not have run in the window")
            else:
                said, cost = render._finding(change)
                print(f"                  {change.label}: {said}" + (f" — {cost}" if cost else ""))
            # The cause under the change it explains, as far as the events show it (#49).
            if i < len(a.causes):
                print(f"                    why: {a.causes[i].says}")
    if current:
        print(f"    {staleness.UP_TO_DATE:<10}  {', '.join(current)}")


def _emit(
    record,
    *,
    fmt: str,
    out: str | None,
    symbol: bool,
    signoff_path: str | None = None,
    explain_values: bool = False,
    signers: signoff.Signers | None = None,
) -> int:
    """Render and deliver, the same way for every projection."""
    if out:
        # Only the file says whether this is a regenerated version (#99).
        record.file = Path(out).name
    if signoff_path:
        # Against the record as built from these events, not as somebody saved
        # it: a sign-off covers this version only if nothing it states changed.
        if not Path(signoff_path).is_file():
            raise UsageError(f"no sign-off file at {signoff_path}")
        payload = json.loads(render.FORMATS["json"](record))
        record.signoff = signoff.standing_of(payload, signoff_path, signers)
        if isinstance(record, ropa.Record):
            # Each field against the approvals of single fields (#41), which stand
            # or lapse field by field, whatever the record-level entries say.
            record.field_review = signoff.load(signoff_path).review(payload, signers)
    renderer = render.FORMATS[fmt]
    rendered = renderer(record, symbol=symbol) if fmt == "text" else renderer(record)
    # On request only in text and Markdown, which a person reads top to bottom
    # and which a sentence per value would bury (#48). The other formats always
    # carry them, where they sit apart from the record's own lines.
    if explain_values and fmt in ("text", "markdown"):
        rendered += render.explanations(record, markdown=fmt == "markdown")

    if not _deliver(rendered, out):
        return 0

    mark = record.completeness.suffix(symbol=symbol)
    print(f"  wrote {out}{'  ' + mark if mark else ''}")
    # Reasons go to stderr even when the file was written. The run succeeded;
    # the artefact simply does not claim to be a proof.
    for reason in record.completeness.reasons:
        print(f"  ! {words.plain(reason)}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    # Shared flags go on a parent parser so they are accepted on either side
    # of the subcommand. `qedro events ./ --no-symbol` is how people actually
    # type it, and rejecting that is a papercut nobody reports, they just stop.
    #
    # SUPPRESS as the default matters: without it the subparser's default
    # overwrites a value already set at the top level, and the flag silently
    # does nothing when written before the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--no-symbol",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print [complete] instead of the tombstone, for terminals with no glyph for U+220E",
    )

    parser = argparse.ArgumentParser(
        prog="qedro",
        parents=[common],
        description="Turns emitted evidence into the artefacts an auditor asks for.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"qedro {__version__}")

    sub = parser.add_subparsers(dest="command")
    events = sub.add_parser(
        "events",
        parents=[common],
        help="read OpenLineage events from a directory or an API and summarise them",
    )
    events.add_argument(
        "source",
        help=SOURCE_HELP,
    )
    events.add_argument("--since", type=_instant, help="ignore events before this date")
    events.add_argument("--until", type=_instant, help="ignore events after this date")
    events.add_argument(
        "--for",
        dest="job",
        metavar="JOB",
        help="one job's events, named as a record names its activity, namespace/name: lists its "
        "runs, or with --out writes them",
    )
    events.add_argument(
        "--out",
        help="with --for: write the job's events to this file, .ndjson as the source held them "
        "or .xlsx as a workbook of its runs and events",
    )

    ropa_cmd = sub.add_parser(
        "ropa",
        parents=[common],
        help="produce a GDPR Art. 30 record of processing activities",
    )
    ropa_cmd.add_argument(
        "source",
        help=SOURCE_HELP,
    )
    ropa_cmd.add_argument("--since", type=_instant, help="ignore events before this date")
    ropa_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    ropa_cmd.add_argument(
        "--config",
        help="qedro.yaml (or .json/.toml). Defaults to one beside the working directory",
    )
    ropa_cmd.add_argument(
        "--vocabulary",
        help="a vocabulary document to read terms from, instead of the shipped GDPR baseline",
    )
    ropa_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=sorted(render.names()),
        default=None,
        help="output format. Defaults to the one implied by --out, else text",
    )
    ropa_cmd.add_argument("--out", help="write to this file instead of standard output")
    ropa_cmd.add_argument(
        "--lang",
        choices=(EN, DE),
        default=EN,
        help="de: with --out record.json, also write record.de.json with the record's texts "
        "in German. The record itself stays in English (default: en)",
    )
    ropa_cmd.add_argument(
        "--signoff",
        metavar="FILE",
        help="print where this record stands against a sign-off file `qedro sign` wrote",
    )
    ropa_cmd.add_argument(
        "--view",
        choices=("art30", "deployer"),
        default="art30",
        help="art30: the GDPR Art. 30 record (default). deployer: the same record, "
        "per AI use case, with the model version, inputs and run records a deployer "
        "under the AI Act is asked about",
    )
    ropa_cmd.add_argument(
        "--activities",
        metavar="PATH",
        help="a document of declared activities — processing that emits no lineage. "
        "Marked as declared in the output, and never counted as evidence",
    )
    ropa_cmd.add_argument(
        "--tags",
        metavar="PATH",
        action="append",
        default=[],
        help="a catalog's tag export, as JSON lines in the shape of information_schema's "
        "table_tags and column_tags; a file or a directory, and may be repeated. Classifies "
        "a dataset where no event did, marked as from the export and never counted as evidence",
    )
    ropa_cmd.add_argument(
        "--explain",
        action="store_true",
        help="add where each value came from, in a sentence, and the requirement it answers "
        "to text and markdown output. JSON, PDF and xlsx always carry them",
    )

    quality_cmd = sub.add_parser(
        "quality",
        parents=[common],
        help="what was asserted about each dataset, and what was never checked",
    )
    quality_cmd.add_argument(
        "source",
        help=SOURCE_HELP,
    )
    quality_cmd.add_argument("--since", type=_instant, help="ignore events before this date")
    quality_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    quality_cmd.add_argument(
        "--days",
        type=int,
        help="shorthand for --since N days before --until (or before now)",
    )
    quality_cmd.add_argument(
        "--domain",
        action="append",
        default=[],
        dest="domains",
        metavar="NAME",
        help="only datasets in this domain. Repeatable",
    )
    quality_cmd.add_argument(
        "--config",
        help="qedro.yaml (or .json/.toml). Defaults to one beside the working directory",
    )
    quality_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=sorted(render.names()),
        default=None,
        help="output format. Defaults to the one implied by --out, else text",
    )
    quality_cmd.add_argument("--out", help="write to this file instead of standard output")
    quality_cmd.add_argument(
        "--signoff",
        metavar="FILE",
        help="print where this record stands against a sign-off file `qedro sign` wrote",
    )

    provenance_cmd = sub.add_parser(
        "provenance",
        parents=[common],
        help="the chain from a dataset back to the commits that produced it",
    )
    provenance_cmd.add_argument(
        "source",
        help=SOURCE_HELP,
    )
    provenance_cmd.add_argument(
        "--dataset",
        required=True,
        help="the dataset to trace. A bare name is enough unless it is ambiguous",
    )
    provenance_cmd.add_argument(
        "--depth",
        type=int,
        default=provenance.DEPTH,
        help=f"how many hops upstream to follow (default {provenance.DEPTH})",
    )
    provenance_cmd.add_argument("--since", type=_instant, help="ignore events before this date")
    provenance_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    provenance_cmd.add_argument(
        "--days",
        type=int,
        help="shorthand for --since N days before --until (or before now)",
    )
    provenance_cmd.add_argument(
        "--config",
        help="qedro.yaml (or .json/.toml). Defaults to one beside the working directory",
    )
    provenance_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=sorted(render.names()),
        default=None,
        help="output format. Defaults to the one implied by --out, else text",
    )
    provenance_cmd.add_argument("--out", help="write to this file instead of standard output")
    provenance_cmd.add_argument(
        "--signoff",
        metavar="FILE",
        help="print where this record stands against a sign-off file `qedro sign` wrote",
    )

    erasure_cmd = sub.add_parser(
        "erasure",
        parents=[common],
        help="what descends from an erased dataset, and whether the erasure reached it",
        description=(
            "Walks the lineage graph forwards from a dataset somebody erased and reports "
            "every dataset derived from it, with whether a job rewrote each one "
            "afterwards. It reports datasets and not rows: no lineage event says that a "
            "particular data subject's rows are gone, and this never claims otherwise."
        ),
    )
    erasure_cmd.add_argument(
        "source",
        help=SOURCE_HELP,
    )
    erasure_cmd.add_argument(
        "--dataset",
        required=True,
        help="the dataset that was erased. A bare name is matched where it is unambiguous",
    )
    erasure_cmd.add_argument(
        "--since",
        type=_instant,
        help="when the erasure was requested. Events before it are still read, since "
        "they say what descends from the erased dataset. The first "
        "completed run after it that emitted a lifecycleStateChange drop, truncate or "
        "overwrite supersedes it, as evidence rather than an assertion, with a drop or "
        "truncate preferred over an overwrite",
    )
    erasure_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    erasure_cmd.add_argument(
        "--days",
        type=int,
        help="shorthand for --since N days before --until (or before now)",
    )
    erasure_cmd.add_argument(
        "--depth",
        type=int,
        default=erasure.DEPTH,
        help=f"how many hops downstream to follow (default {erasure.DEPTH})",
    )
    erasure_cmd.add_argument(
        "--config",
        help="qedro.yaml (or .json/.toml). Defaults to one beside the working directory",
    )
    erasure_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=sorted(render.names()),
        default=None,
        help="output format. Defaults to the one implied by --out, else text",
    )
    erasure_cmd.add_argument("--out", help="write to this file instead of standard output")
    erasure_cmd.add_argument(
        "--table-metadata",
        metavar="PATH",
        action="append",
        default=[],
        help="an Iceberg table's current metadata.json, as the catalog's tools give it, or a "
        "directory of them; may be repeated. Says whether a table that keeps history still "
        "keeps a snapshot from before the erasure",
    )
    erasure_cmd.add_argument(
        "--table-history",
        metavar="PATH",
        action="append",
        default=[],
        help="a Delta table's DESCRIBE HISTORY, exported as JSON and named "
        "<catalog>.<schema>.<table>.history.json, or an export of Snowflake's TABLES view "
        "with EXPORTED_AT and STREAMS added by the query in docs/erasure.md, or a "
        "directory of them; may be repeated. "
        "Says whether what a table held before the erasure is gone",
    )
    erasure_cmd.add_argument(
        "--signoff",
        metavar="FILE",
        help="print where this record stands against a sign-off file `qedro sign` wrote",
    )

    diff_cmd = sub.add_parser(
        "diff",
        parents=[common],
        help="what changed between two records, from their JSON output",
        description=(
            "Compares two JSON records this tool produced — a before and an after that "
            "a team keeps in Git, with no database between them. Reports a purpose that "
            "stopped being emitted even when its value did not change, and prints no "
            "mark of its own: it cannot verify either document. Hand one side a "
            "register instead (a YAML, JSON or TOML document with a `register:` mapping) "
            "and it reports where that register and the record disagree."
        ),
    )
    diff_cmd.add_argument(
        "before", help="the earlier record as JSON, or a register (#24) in either position"
    )
    diff_cmd.add_argument("after", help="the later record, as JSON")
    diff_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=sorted(render.names()),
        default=None,
        help="output format. Defaults to the one implied by --out, else text",
    )
    diff_cmd.add_argument("--out", help="write to this file instead of standard output")
    diff_cmd.add_argument(
        "--as",
        dest="view",
        choices=("activities", "changes"),
        default="activities",
        help="activities: the findings under each activity (default). changes: the same "
        "findings grouped by kind and counted, each saying whether it needs re-approval",
    )

    init_cmd = sub.add_parser(
        "init",
        help="write a starter qedro.yaml that groups the jobs in your lineage",
        description=(
            "Reads the events as qedro ropa does and writes a qedro.yaml with one entry for "
            "each group of jobs, saying what they read and write. The controller, every "
            "purpose and every legal basis are left blank, and none is suggested. A file "
            "that is already there is never changed."
        ),
    )
    init_cmd.add_argument("source", help=SOURCE_HELP)
    init_cmd.add_argument("--since", type=_instant, help="ignore events before this date")
    init_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    init_cmd.add_argument(
        "--out", default="qedro.yaml", help="where to write it (default ./qedro.yaml)"
    )

    demo_cmd = sub.add_parser(
        "demo",
        help="write a fictional company's lineage and documents, to run the projections against",
        description=(
            "Writes three weeks of OpenLineage from a company that does not exist, with "
            "the configuration, declared activities and register that go with it, and "
            "prints the commands that show each projection. Nothing is read or sent "
            "anywhere. Refuses a directory that already has anything in it."
        ),
    )
    demo_cmd.add_argument(
        "directory", nargs="?", default="demo", help="where to write it (default ./demo)"
    )

    sign_cmd = sub.add_parser(
        "sign",
        help="record a person's sign-off on a record's JSON, in a file beside it",
        description=(
            "Adds one entry to record.signoff.json beside record.json: the state, who "
            "set it, when, and the SHA-256 of the record it covers. The states are "
            "draft, for sign-off, approved and published, one step forward at a time "
            "or back to draft, and nothing already in the file is changed. A sign-off "
            "is a person's acceptance of the record, not evidence, and never changes "
            "its verdict."
        ),
    )
    sign_cmd.add_argument("record", help="the record's JSON, as --out record.json wrote it")
    sign_cmd.add_argument("--as", dest="by", required=True, help="who is signing, by name")
    sign_cmd.add_argument("--state", choices=list(signoff.STATES), help="the state to move to")
    sign_cmd.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="ACTIVITY:ITEM",
        help="instead of --state: approve one flagged field of an Art. 30 record, named "
        "as qedro ropa --signoff lists it (acme.billing/dunning-weekly:purpose), or every "
        "flagged field with `all`; may be repeated. Each approval holds its field's "
        "SHA-256 and lapses only when that field changes",
    )
    sign_cmd.add_argument("--note", default="", help="a sentence kept with the entry")
    sign_cmd.add_argument(
        "--key",
        help="sign the entry with this SSH key, through ssh-keygen: a private key file, or "
        "the public half of a key in your ssh-agent. The key stays with ssh-keygen; "
        "`signoff: allowed_signers` in qedro.yaml names the file it is checked against",
    )
    sign_cmd.add_argument(
        "--config",
        help="qedro.yaml, for `signoff: {four_eyes: false}`. Defaults to one beside the working "
        "directory; without one, four eyes is on",
    )
    sign_cmd.add_argument(
        "--freeze",
        metavar="SOURCE",
        help="with --state approved: read SOURCE again over the record's window, build the "
        "record again, and when it states the same, keep the events and the documents it was "
        "built from beside it, in record.snapshots/. The events can hold personal data",
    )
    sign_cmd.add_argument(
        "--vocabulary", help="with --freeze: the vocabulary the record was built with"
    )
    sign_cmd.add_argument(
        "--activities",
        metavar="PATH",
        help="with --freeze: the declared activities the record was built with",
    )
    sign_cmd.add_argument(
        "--tags",
        metavar="PATH",
        action="append",
        default=[],
        help="with --freeze: a tag export the record was built with; may be repeated",
    )
    sign_cmd.add_argument(
        "--review-by",
        type=_day,
        metavar="DATE",
        help="with --state approved: the day the approval is to be reviewed by, signed with "
        "it; `qedro status` lists it as upcoming, then overdue. Without it, "
        "`signoff: {review_every: 6 months}` in qedro.yaml sets one",
    )

    reproduce_cmd = sub.add_parser(
        "reproduce",
        help="build a record again from the snapshot its approval froze",
        description=(
            "Finds the latest sign-off entry beside the record that froze a snapshot, "
            "checks the snapshot is the one it froze, builds the record again from it, "
            "and says whether it states what the approval covers: the same hash over the "
            "fields a sign-off covers. Exits 1 when it does not."
        ),
    )
    reproduce_cmd.add_argument("record", help="the record's JSON, as --out record.json wrote it")
    reproduce_cmd.add_argument("--out", help="write the rebuilt record's JSON to this file")

    status_cmd = sub.add_parser(
        "status",
        help="every record in a directory and where its sign-off stands",
        description=(
            "Lists each record qedro wrote under a directory, whether it earned the "
            "mark, and its sign-off, read from the files beside it. A record changed "
            "since it was signed is reported as not signed off, naming the earlier "
            "sign-off."
        ),
    )
    status_cmd.add_argument("directory", nargs="?", default=".", help="where the records are")
    status_cmd.add_argument(
        "--against",
        metavar="SOURCE",
        help="also build a fresh record from this lineage source and say, for each activity "
        "of every signed Art. 30 record, whether it is up to date, stale, new or blocked",
    )
    status_cmd.add_argument(
        "--config",
        help="qedro.yaml: for the fresh run, and for `signoff: allowed_signers`, which signed "
        "sign-off entries are checked against",
    )
    status_cmd.add_argument("--vocabulary", help="a vocabulary document for the fresh run")
    status_cmd.add_argument(
        "--activities", metavar="PATH", help="declared activities for the fresh run"
    )
    status_cmd.add_argument(
        "--tags",
        metavar="PATH",
        action="append",
        default=[],
        help="a catalog's tag export for the fresh run, as for qedro ropa",
    )
    status_cmd.add_argument(
        "--regenerate",
        action="store_true",
        help="with --against: write the fresh record beside each signed one that has a stale "
        "or new activity, as <record>.next.json, and send it for sign-off naming what changed",
    )
    status_cmd.add_argument(
        "--as", dest="by", metavar="NAME", help="who is regenerating, for the sign-off entry"
    )
    status_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=["text", "json"],
        default="text",
        help="json writes every record, its sign-off and, with --against, each activity's "
        "state, for a reader such as the console",
    )
    status_cmd.add_argument("--out", help="write to this file instead of standard output")
    status_cmd.add_argument("--since", type=_instant, help="the fresh run ignores events before")
    status_cmd.add_argument("--until", type=_instant, help="the fresh run ignores events after")
    status_cmd.add_argument(
        "--as-of",
        type=_day,
        metavar="DATE",
        help="count review dates as overdue or upcoming from this day rather than today",
    )
    status_cmd.add_argument(
        "--fail-on-overdue",
        action="store_true",
        help="exit 1 when an approval is overdue for review, so a scheduled CI job fails on it",
    )

    rules_cmd = sub.add_parser(
        "rules",
        help="what each rule and default in qedro.yaml governs, and what an edit would reopen",
        description=(
            "Lists the organisation's default, each domain's and each rule in qedro.yaml, "
            "with the activities of a fresh run each one governs and the fields it supplies "
            "them now. With --records, the records holding those activities and their "
            "sign-off; with --if-changed, the signed records an edit to one can reopen."
        ),
    )
    rules_cmd.add_argument("source", help="the lineage, as for qedro ropa: what runs now")
    rules_cmd.add_argument("--config", help="qedro.yaml, whose rules and defaults are listed")
    rules_cmd.add_argument(
        "--records",
        metavar="DIR",
        help="a directory of records, as qedro status reads it, to name the records holding "
        "each rule's activities and their sign-off state",
    )
    rules_cmd.add_argument(
        "--if-changed",
        metavar="NAME",
        help="one rule by its pattern, a domain's default as domains.NAME, or the "
        "organisation's as defaults: the activities an edit to it can change, and the signed "
        "records it can reopen",
    )
    rules_cmd.add_argument("--vocabulary", help="a vocabulary document, as for qedro ropa")
    rules_cmd.add_argument("--activities", metavar="PATH", help="declared activities")
    rules_cmd.add_argument(
        "--tags", metavar="PATH", action="append", default=[], help="a catalog's tag export"
    )
    rules_cmd.add_argument("--since", type=_instant, help="ignore events before this date")
    rules_cmd.add_argument("--until", type=_instant, help="ignore events after this date")
    rules_cmd.add_argument(
        "--format",
        dest="fmt",
        choices=["text", "json"],
        default="text",
        help="json writes every rule and default with its activities and records, for a "
        "reader such as the console",
    )
    rules_cmd.add_argument("--out", help="write to this file instead of standard output")

    pack_cmd = sub.add_parser(
        "pack",
        help="the records a directory holds for one scope, in one ZIP with a manifest",
        description=(
            "Bundles the records a directory already holds, as qedro status reads it, for "
            "one domain, a job pattern or one AI use case, or for everything: each record "
            "as written and signed, the files rendered beside it, its sign-off file and "
            "its comparisons, with MANIFEST.json listing every file's SHA-256 and each "
            "record's own verdict. Nothing is rebuilt, and the pack has no mark of its own."
        ),
    )
    pack_cmd.add_argument("records", help="a directory of records, as qedro status reads it")
    scope_group = pack_cmd.add_mutually_exclusive_group()
    scope_group.add_argument("--domain", metavar="NAME", help="the activities of one domain")
    scope_group.add_argument(
        "--jobs",
        metavar="PATTERN",
        help="the activities whose job matches PATTERN, as a rule in qedro.yaml matches",
    )
    scope_group.add_argument(
        "--use-case", metavar="JOB", help="one AI use case, as a deployer view names it"
    )
    pack_cmd.add_argument("--config", help="qedro.yaml, for the allowed signers file")
    pack_cmd.add_argument("--out", required=True, help="the archive to write, ending in .zip")

    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    # The env var is for CI logs and containers, where nobody is around to
    # pass a flag and a tofu box reads as a bug in the tool.
    no_symbol = getattr(args, "no_symbol", False) or os.environ.get("QEDRO_NO_SYMBOL") == "1"

    try:
        if args.command == "events":
            return _events(
                args.source,
                symbol=not no_symbol,
                since=args.since,
                until=args.until,
                job=args.job,
                out=args.out,
            )
        if args.command == "quality":
            since, until = _window(args)
            return _quality(
                args.source,
                symbol=not no_symbol,
                since=since,
                until=until,
                domains=args.domains,
                config_path=args.config,
                fmt=args.fmt,
                out=args.out,
                signoff_path=args.signoff,
            )
        if args.command == "provenance":
            since, until = _window(args)
            return _provenance(
                args.source,
                symbol=not no_symbol,
                since=since,
                until=until,
                dataset=args.dataset,
                depth=args.depth,
                config_path=args.config,
                fmt=args.fmt,
                out=args.out,
                signoff_path=args.signoff,
            )
        if args.command == "erasure":
            since, until = _window(args)
            return _erasure(
                args.source,
                symbol=not no_symbol,
                since=since,
                until=until,
                dataset=args.dataset,
                depth=args.depth,
                config_path=args.config,
                fmt=args.fmt,
                out=args.out,
                signoff_path=args.signoff,
                metadata_paths=args.table_metadata,
                history_paths=args.table_history,
            )
        if args.command == "init":
            return _init(args.source, since=args.since, until=args.until, out=args.out)
        if args.command == "demo":
            return _demo(args.directory)
        if args.command == "sign" and args.field:
            if args.state or args.freeze or args.review_by:
                raise UsageError(
                    "--field approves single fields and leaves the record's state as it is; "
                    "use --state, --freeze and --review-by in a sign-off of their own"
                )
            return _approve_fields(
                args.record,
                args.field,
                by=args.by,
                note=args.note,
                config_path=args.config,
                key=args.key,
            )
        if args.command == "sign":
            if not args.state:
                raise UsageError(
                    "qedro sign needs --state, to move the record, or --field, to approve "
                    "single flagged fields of an Art. 30 record"
                )
            return _sign(
                args.record,
                state=args.state,
                by=args.by,
                note=args.note,
                config_path=args.config,
                key=args.key,
                freeze=args.freeze,
                vocabulary_path=args.vocabulary,
                activities_path=args.activities,
                tags_paths=args.tags,
                review_by=args.review_by,
            )
        if args.command == "reproduce":
            return _reproduce(args.record, out=args.out)
        if args.command == "pack":
            if args.domain:
                selector = pack.Selector("domain", args.domain)
            elif args.jobs:
                selector = pack.Selector("jobs", args.jobs)
            elif args.use_case:
                selector = pack.Selector("use_case", args.use_case)
            else:
                selector = pack.Selector("all")
            return _pack(args.records, selector=selector, config_path=args.config, out=args.out)
        if args.command == "rules":
            return _rules(
                args.source,
                records_dir=args.records,
                config_path=args.config,
                vocabulary_path=args.vocabulary,
                activities_path=args.activities,
                tags_paths=args.tags,
                since=args.since,
                until=args.until,
                if_changed=args.if_changed,
                fmt=args.fmt,
                out=args.out,
            )
        if args.command == "status":
            if args.regenerate and not args.against:
                raise UsageError("--regenerate needs --against: a record is rebuilt from a source")
            if args.regenerate and not (args.by or "").strip():
                raise UsageError(
                    "--regenerate sends a new version for sign-off, which names who did it "
                    "— add --as 'Erika Mustermann'"
                )
            if args.against:
                return _currency(
                    args.directory,
                    source=args.against,
                    config_path=args.config,
                    vocabulary_path=args.vocabulary,
                    activities_path=args.activities,
                    tags_paths=args.tags,
                    since=args.since,
                    until=args.until,
                    regenerate_as=args.by.strip() if args.regenerate else None,
                    fmt=args.fmt,
                    out=args.out,
                    today=args.as_of,
                    fail_on_overdue=args.fail_on_overdue,
                )
            if args.fmt == "json":
                return _currency(
                    args.directory,
                    source=None,
                    config_path=args.config,
                    fmt="json",
                    out=args.out,
                    today=args.as_of,
                    fail_on_overdue=args.fail_on_overdue,
                )
            return _status(
                args.directory,
                config_path=args.config,
                today=args.as_of,
                fail_on_overdue=args.fail_on_overdue,
            )
        if args.command == "diff":
            return _diff(args.before, args.after, fmt=args.fmt, out=args.out, view=args.view)
        if args.command == "ropa":
            return _ropa(
                args.source,
                symbol=not no_symbol,
                since=args.since,
                until=args.until,
                config_path=args.config,
                vocabulary_path=args.vocabulary,
                fmt=args.fmt,
                out=args.out,
                view=args.view,
                activities_path=args.activities,
                tags_paths=args.tags,
                signoff_path=args.signoff,
                explain_values=args.explain,
                lang=args.lang,
            )
    except QedroError as exc:
        # What the user wrote, handed back as a sentence rather than a
        # traceback. Evidence never gets here — it is counted, not raised.
        print(f"  {exc}", file=sys.stderr)
        return 2

    parser.print_help(sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
