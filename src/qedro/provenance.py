"""The provenance projection.

Answers the question a published number provokes: *where did this come from,
and who authorised it?* Given a dataset, walk backwards — the run that produced
it, the code that run executed, the commit that code was at, whether that commit
was signed — and then do the same for everything that run read, and everything
those runs read, until the chain reaches data nothing in the window produced.

`quality` walks nothing; `ropa` groups by job. This is the only projection that
follows the graph, which is where its two failure modes come from.

**A chain that ends is not the same as a chain that is complete.** Walking
upstream stops for three different reasons — the dataset is a genuine source
that nothing produces, its producing run fell outside the window, or the depth
cap was reached. Those look identical in the output unless the output says
which, so each is counted separately and named.

**Absence of a signature is not absence of authorisation.** OpenLineage has a
standard place for the code identity — ``sourceCodeLocation``, carrying the
repository and the commit — and no standard place at all for whether that
commit was signed. So an unknown signature is reported as unknown and withholds
the mark; it is never rendered as unsigned. Saying *this ran under an unsigned
commit* when nobody reported either way would be inventing evidence, which is
the one thing this repository exists to argue against.

Nothing here reaches for a forge API to resolve a commit. Read-only is a
property of what the code can touch, and a projection that phoned GitHub would
have acquired a network dependency and a credential to go with it. Resolving
commits belongs to the integration the architecture notes place at v0.6, not to
a CLI that reads a directory.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from . import scope as scope_module
from . import stack as stack_module
from . import words
from .config import Config, Controller
from .events import Event, snowflake
from .mark import Completeness
from .quality import Check, once_per_run, reported_checks
from .signoff import Standing
from .sources import ReadReport, in_order, read_facts, utc
from .words import count, plural

#: The standard OpenLineage job facet naming the code that ran. dbt, Airflow
#: and Spark all emit it, which is why the chain works without anything of ours.
CODE = "sourceCodeLocation"

#: Run facets asked, in order, whether the commit was signed. There is no
#: standard spelling for this — `sourceCodeLocation` stops at the commit — so
#: this is a short list of the ones that exist rather than a vocabulary. An
#: emitter using any of these keys is understood; anything else reports
#: unknown, which withholds the mark rather than guessing. Tracked in #5.
SIGNATURE_FACETS = ("cordata_provenance", "gitProvenance", "provenance")
SIGNATURE_KEYS = ("descriptor_git_commit_signed", "commit_signed", "signed")

#: Where the commit is read when `sourceCodeLocation` does not name one.
#: `pipeline-runtime` reports it here and not in the standard facet, so without
#: this a chain run from a git checkout said *no code location* about a commit
#: the event carried (#33). One spelling, as for the publisher: a second gets
#: added when a second emitter exists. The standard facet is preferred, and
#: neither is required — pipeline-runtime#13 may move it there and drop this.
COMMIT_FACETS = ("cordata_provenance",)
COMMIT_KEYS = ("descriptor_git_commit",)

#: Where the application release behind the data a run *read* is reported. The
#: chain otherwise stops at the pipeline: this run, this commit, signed or not.
#: A published number usually depends on data somebody else's application wrote,
#: and this is the first evidence of that hop that arrives without asking anyone.
#:
#: One spelling, for the same reason as the signature list above: there is no
#: standard facet for it. `datasetVersion` says *which* version a run read and
#: never who published it; `ownership` names owners of the dataset — its own
#: example value is `application:app_name` — but that is a standing fact about
#: the dataset rather than evidence about the version one run consumed, and it
#: carries no release. Merging the two would be exactly the dataset-facet versus
#: input-facet confusion this repository keeps apart everywhere else. A second
#: spelling gets added when a second emitter exists. Tracked in #5.
PUBLISHER_FACETS = ("cordata_provenance",)
PUBLISHER_KEYS = ("source_published_by",)
RELEASE_KEYS = ("source_published_release",)
#: What was published, where the same facet says so. Read because *published by
#: catalog-loader release R* invites *published what?* — and the answer is one
#: more lookup in a facet already open.
VERSION_KEYS = ("source_schema_version",)
TABLE_KEYS = ("source_table",)

#: How far upstream to walk before stopping. Deep enough for any real pipeline
#: graph, and bounded because a cycle in emitted lineage is not hypothetical.
#: Reaching it is stated in the output — a chain that stopped silently looks
#: like a chain that ended.
DEPTH = 10


@dataclass(frozen=True)
class Code:
    """Where the code that ran lived, as the emitter reported it."""

    repository: str = ""
    commit: str = ""
    branch: str = ""
    path: str = ""
    #: Which facet named the commit, when it was not the standard one. Said in
    #: the output, so a reader can tell a commit the code facet reported from
    #: one an emitter's own facet did.
    commit_from: str = ""

    def __bool__(self) -> bool:
        return bool(self.commit or self.repository)

    @property
    def short(self) -> str:
        return self.commit[:12] if self.commit else ""

    def describe(self) -> str:
        if not self:
            return "no code location was emitted"
        where = self.repository or "an unnamed repository"
        at = f" at {self.short}" if self.commit else " at an unreported commit"
        via = f" (commit reported by {self.commit_from})" if self.commit_from else ""
        return f"{where}{at}{via}"


@dataclass(frozen=True)
class Signature:
    """Whether the commit was signed, including *nobody said*.

    Three states, and the third is the common one. `unknown` withholds the mark
    exactly as `False` does, because a chain that cannot show authorisation is
    not a chain that shows it — but the two are never rendered alike.
    """

    signed: bool | None = None
    reported_by: str = ""
    #: A facet that sent a verdict while nothing named a commit. The verdict is
    #: not used — *signed* or *not signed* is a claim about a commit, and with
    #: none named it is a claim about nothing (#33) — but it is said, because
    #: *nobody reported it* would then be untrue.
    without_commit: str = ""

    @property
    def known(self) -> bool:
        return self.signed is not None

    def describe(self) -> str:
        if self.signed is True:
            return f"signed (reported by {self.reported_by})"
        if self.signed is False:
            return f"not signed (reported by {self.reported_by})"
        if self.without_commit:
            return f"signature unknown — {self.without_commit} gave a verdict but named no commit"
        return "signature unknown — nothing reported it"


@dataclass(frozen=True)
class Published:
    """The application release behind the data this run read.

    Three states, as the signature has, and for a related reason: an unset field
    means the catalog recorded no producer for that version — a table a crawler
    wrote, or a job that set no parameters — or that the run read nothing. The
    client drops a `None`-valued field on the way out, so **an absent key is the
    wire spelling of *nobody recorded it***.

    Unlike the signature it does not withhold the mark. The chain claims
    authorisation, and a missing publisher says nothing about that; it says the
    chain reaches one hop less far than it could, which is coverage and is
    counted in the scope statement. See cordata-tech/qedro#25.
    """

    by: str = ""
    release: str = ""
    #: What was published, where the same facet says so.
    version: str = ""
    table: str = ""

    @property
    def known(self) -> bool:
        return bool(self.by)

    def describe(self) -> str:
        if not self.known:
            return "publisher unknown — nothing reported it"
        what = ""
        if self.version and self.table:
            what = f"version {self.version} of {self.table}, "
        elif self.version:
            what = f"version {self.version}, "
        elif self.table:
            what = f"{self.table}, "
        at = f" release {self.release}" if self.release else " at an unreported release"
        return f"{what}published by {self.by}{at}"


@dataclass(frozen=True)
class InputChecks:
    """The checks reported on one input of a run, as it was when the run read it.

    Those reported after the input was last written and up to the end of the run,
    one result per check: the latest. A check running as its own job before the
    step, as a pipeline's data checks often do, counts as much as one the step ran
    itself. A failed check is stated and never withholds the mark, for the reason
    the assertion history gives: a failure is a finding, and the mark says the
    account is complete, not that the data is good (#64).
    """

    dataset: str
    checks: tuple[Check, ...] = ()

    @property
    def failed(self) -> tuple[Check, ...]:
        return tuple(c for c in self.checks if not c.success)

    def describe(self) -> str:
        if not self.checks:
            return "no checks reported"
        failed = self.failed
        held = len(self.checks) - len(failed)
        text = f"{count(len(self.checks), 'check')}, {held} held"
        if failed:
            text += f", {len(failed)} failed: " + "; ".join(
                f"{c.assertion} on {c.column}" if c.column else c.assertion for c in failed
            )
        return text


@dataclass(frozen=True)
class Production:
    """One run that wrote one dataset."""

    job: str
    run_id: str
    event_type: str
    when: datetime | None
    code: Code
    signature: Signature
    reads: tuple[str, ...] = ()
    published: Published = field(default_factory=Published)
    #: What ran the job and where its output lives, as the events say (#39).
    stack: stack_module.Stack = field(default_factory=stack_module.Stack)
    #: What was checked on each input when this run read it, in `reads` order (#64).
    checks: tuple[InputChecks, ...] = ()

    @property
    def authorised(self) -> bool:
        """Evidenced end to end: a commit, and a signature saying it held."""
        return bool(self.code.commit) and self.signature.signed is True


@dataclass(frozen=True)
class Step:
    """One dataset in the chain, and what produced it."""

    dataset: str
    depth: int
    production: Production | None = None
    #: Other runs that also wrote this dataset in the window. The chain follows
    #: the most recent; the count is reported so *the latest* never reads as
    #: *the only*.
    also_produced_by: int = 0
    #: Why the walk stopped here, if it did.
    ended: str = ""

    @property
    def known(self) -> bool:
        return self.production is not None


@dataclass(frozen=True)
class Scope(scope_module.Scope):
    """What the provenance run looked at."""

    dataset: str = ""
    steps: int = 0
    with_commit: int = 0
    with_signature: int = 0
    #: Steps naming the application release behind what they read. Counted
    #: rather than a withholding reason: the chain claims authorisation, and a
    #: missing publisher is coverage. See cordata-tech/qedro#25.
    with_publisher: int = 0
    ends_unproduced: int = 0
    ends_at_depth: int = 0
    depth_limit: int = DEPTH
    #: Inputs the steps read, those with any check reported on them as read, and
    #: those with a check that failed (#64). Stated, never a withholding reason.
    inputs: int = 0
    inputs_checked: int = 0
    inputs_failed: int = 0

    OUT_OF_VIEW = (
        "This chain is built from lineage emitted inside the window. A step whose "
        "producing run ran before the window looks exactly like a source dataset that "
        "nothing produces, and neither is distinguishable here from a job that emits no "
        "lineage at all. The chain shows what was reported, not everything that happened."
    )

    def lines(self) -> tuple[tuple[str, str], ...]:
        out = [
            ("dataset", words.code(self.dataset) if self.dataset else "unknown"),
            ("in view", f"{self.steps} steps, {self.events} events"),
            (
                "evidence",
                (
                    f"{self.with_commit} of {self.steps} steps name a commit, "
                    f"{self.with_signature} report a signature, "
                    f"{self.with_publisher} name the application that published what they read"
                ),
            ),
        ]
        ends = []
        if self.ends_unproduced:
            ends.append(f"{self.ends_unproduced} at datasets nothing in the window produced")
        if self.ends_at_depth:
            ends.append(f"{self.ends_at_depth} at the depth limit of {self.depth_limit}")
        if ends:
            out.append(("chain ends", "; ".join(ends)))
        if self.inputs:
            checked = f"{self.inputs_checked} of {count(self.inputs, 'input')} read carried checks"
            if self.inputs_failed:
                checked += f", {self.inputs_failed} with a check that failed"
            out.append(("checks", checked))
        return tuple(out)


@dataclass
class Record:
    """The chain from one dataset back to the commits that produced it."""

    controller: Controller
    dataset: str = ""
    steps: tuple[Step, ...] = ()
    scope: Scope = field(default_factory=Scope)
    completeness: Completeness = field(default_factory=Completeness)
    generated_from: str = ""
    #: A person's sign-off, attached by `--signoff` (#40). Printed beside the
    #: verdict and never read by it: a signature is not evidence.
    signoff: Standing | None = None
    #: The name of the file the record is written to, set by `--out` and by
    #: `qedro status --regenerate`, so its JSON can say which record a regenerated
    #: version would replace (#99). None when it is printed instead.
    file: str | None = None

    @property
    def complete(self) -> bool:
        return self.completeness.complete

    @property
    def unauthorised(self) -> tuple[Step, ...]:
        """Steps that cannot show a signed commit, for whatever reason."""
        return tuple(s for s in self.steps if not (s.production and s.production.authorised))


def resolve(events: Iterable[Event], wanted: str) -> list[str]:
    """Dataset keys matching what the user typed.

    An exact `namespace/name` wins outright. Otherwise the bare name is matched,
    because nobody types the namespace and a tool that insisted would be
    tiresome — and every candidate is returned rather than one picked, so an
    ambiguous name is a question rather than a silently wrong answer.
    """
    datasets = [d for e in events for d in e.datasets]
    keys = {d.key for d in datasets}
    if wanted in keys:
        return [wanted]
    # A Snowflake key is in Snowflake's case (#85), so a full key typed in another
    # case is folded the same way before it is looked up.
    scheme, sep, rest = wanted.partition("://")
    if sep and f"{scheme}://".lower() == "snowflake://":
        account, _, name = rest.partition("/")
        folded = "/".join(snowflake(f"snowflake://{account}", name))
        if folded in keys:
            return [folded]

    # The spelling before #23, `file//data/x`, was never published; it still
    # finds its dataset so a note of it does not read as *nothing produced it*.
    legacy = sorted({d.key for d in datasets if d.legacy_key == wanted})
    if legacy:
        return legacy

    # A dataset named by its catalog table (#67) is still found by where it is
    # stored, which is the path a storage console or a bucket listing shows.
    stored = sorted({d.key for d in datasets if d.location == wanted})
    if stored:
        return stored

    def typed(key: str) -> str:
        """*wanted* as *key*'s platform would resolve it: Snowflake's case (#85)."""
        if key.startswith("snowflake://"):
            return snowflake("snowflake://", wanted)[1]
        return wanted

    by_name = sorted(k for k in keys if k.rsplit("/", 1)[-1] == typed(k))
    if by_name:
        return by_name

    # Real emitters qualify the name: dbt writes `probe.main.orders_explicit` and
    # Unity Catalog `main.sales.orders`, so what somebody types is the end of it,
    # `orders` or `sales.orders`, matched at a dot. Tried last, so a fully
    # qualified name still wins outright.
    return sorted(k for k in keys if k.rsplit("/", 1)[-1].endswith("." + typed(k)))


def build(
    events: Iterable[Event],
    *,
    dataset: str,
    config: Config,
    report: ReadReport | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    depth: int = DEPTH,
) -> Record:
    """Walk backwards from *dataset* through the runs that produced it."""
    events = in_order(events)
    producers: dict[str, list[Event]] = {}
    for event in events:
        for output in event.outputs:
            producers.setdefault(output.key, []).append(event)
    asserted = _asserted(events)
    runs: dict[str, list[Event]] = {}
    for event in events:
        if event.run.run_id:
            runs.setdefault(event.run.run_id, []).append(event)

    labels = stack_module.labels(config.platforms)
    kinds = stack_module.kinds(config.platform_kinds)
    steps: list[Step] = []
    seen = {dataset}
    frontier = [(dataset, 0)]

    while frontier:
        key, level = frontier.pop(0)
        found = producers.get(key, [])
        if not found:
            steps.append(Step(dataset=key, depth=level, ended="nothing in the window produced it"))
            continue

        # The most recent run, with the rest counted rather than dropped.
        # Partitioned rather than sorted with a fallback key: two events with
        # no time at all would compare None against None and raise.
        timed = [e for e in found if e.event_time is not None]
        ordered = sorted(timed, key=lambda e: e.event_time, reverse=True) + [
            e for e in found if e.event_time is None
        ]
        # Read from every run that wrote it, newest first, because an emitter
        # may name its integration on one event of a run and not another.
        production = _production(ordered[0], stack_module.of(ordered, key, labels, kinds))
        production = replace(
            production,
            checks=tuple(
                _input_checks(upstream, production, runs, producers, asserted)
                for upstream in production.reads
            ),
        )
        # Distinct runs, not events. Emitters routinely declare the outputs on
        # START *and* on COMPLETE — dbt does — so counting events reported one
        # run as two and printed "1 other run wrote this" about a run that had
        # written it once. A false sentence in the artefact, found against a
        # real dbt export.
        others = max(len({e.run.run_id for e in found if e.run.run_id}) - 1, 0)
        if level >= depth:
            steps.append(
                Step(
                    dataset=key,
                    depth=level,
                    production=production,
                    also_produced_by=others,
                    ended=f"the walk stopped at the depth limit of {depth}",
                )
            )
            continue

        steps.append(
            Step(
                dataset=key,
                depth=level,
                production=production,
                also_produced_by=others,
            )
        )
        for upstream in production.reads:
            if upstream not in seen:
                seen.add(upstream)
                frontier.append((upstream, level + 1))

    ordered_steps = tuple(sorted(steps, key=lambda s: (s.depth, s.dataset)))
    scope = _scope(
        ordered_steps,
        dataset=dataset,
        config=config,
        report=report,
        since=since,
        until=until,
        depth=depth,
    )
    scope = replace(scope, read=read_facts(report, events))

    return Record(
        controller=config.controller,
        dataset=dataset,
        steps=ordered_steps,
        scope=scope,
        completeness=_completeness(ordered_steps, dataset=dataset, scope=scope, report=report),
        generated_from=report.origin if report else "",
    )


def _asserted(events: Sequence[Event]) -> dict[str, list[tuple[datetime | None, Check]]]:
    """Every check any event reported, by the dataset it was reported on."""
    out: dict[str, list[tuple[datetime | None, Check]]] = {}
    for event in events:
        when = utc(event.event_time) if event.event_time else None
        for dataset in event.datasets:
            for check in reported_checks(dataset, event):
                out.setdefault(dataset.key, []).append((when, check))
    return out


def _input_checks(
    dataset: str,
    production: Production,
    runs: Mapping[str, Sequence[Event]],
    producers: Mapping[str, Sequence[Event]],
    asserted: Mapping[str, Sequence[tuple[datetime | None, Check]]],
) -> InputChecks:
    """The checks on *dataset* as *production*'s run read it: reported after the
    dataset was last written before that run started, and up to the run's end."""
    own = [e.event_time for e in runs.get(production.run_id, ()) if e.event_time]
    start = utc(min(own)) if own else None
    end = utc(production.when) if production.when else None
    writes = [
        utc(e.event_time)
        for e in producers.get(dataset, ())
        if e.event_time and (start is None or utc(e.event_time) <= start)
    ]
    written = max(writes) if writes else None
    found = [
        check
        for when, check in asserted.get(dataset, ())
        if (written is None or (when is not None and when >= written))
        and (end is None or (when is not None and when <= end))
    ]
    latest: dict[tuple[str, str], Check] = {}
    for check in once_per_run(found):
        held = latest.get(check.key)
        if held is None or _later(check, held):
            latest[check.key] = check
    return InputChecks(dataset=dataset, checks=tuple(latest[k] for k in sorted(latest)))


def _later(a: Check, b: Check) -> bool:
    return (utc(a.when).timestamp() if a.when else float("-inf")) >= (
        utc(b.when).timestamp() if b.when else float("-inf")
    )


def _production(event: Event, stack: stack_module.Stack) -> Production:
    code = _code(event)
    signature = _signature(event)
    if signature.known and not code.commit:
        # The rule pipeline-runtime's schema states as `dependentRequired` since
        # 0.2.5: a verdict only with a commit. Applied here as well, so that an
        # emitter defaulting the flag to `false` does not produce *ran under a
        # commit that was reported as not signed* about no commit at all.
        signature = Signature(without_commit=signature.reported_by)
    return Production(
        job=event.job.key,
        run_id=event.run.run_id,
        event_type=event.event_type,
        when=event.event_time,
        code=code,
        signature=signature,
        reads=tuple(sorted({d.key for d in event.inputs})),
        published=_published(event),
        stack=stack,
    )


def _scalar(facet: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    """The first of *keys* the facet reports, as text, or "".

    A number counts. `source_schema_version` arrives as an integer, and refusing
    to read it because it is not a string would report *nobody said* about
    something somebody said. A boolean does not: `True` is not a version.
    """
    for key in keys:
        value = facet.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
    return ""


def _published(event: Event) -> Published:
    """The application release behind what this run read, if anything said."""
    for name in PUBLISHER_FACETS:
        facet = event.run_facet(name)
        if not facet:
            continue
        by = _scalar(facet, PUBLISHER_KEYS)
        if by:
            return Published(
                by=by,
                release=_scalar(facet, RELEASE_KEYS),
                version=_scalar(facet, VERSION_KEYS),
                table=_scalar(facet, TABLE_KEYS),
            )
    return Published()


def without_credentials(url: str) -> str:
    """*url* with any credentials it carries removed, and otherwise unchanged.

    A git remote can hold a token in its userinfo — a CI checkout commonly
    leaves `https://x-access-token:<token>@github.com/org/repo` configured — and
    an emitter that sends `git remote get-url` raw puts it on the wire. Removed
    where the URL is read, so no record, workbook or JSON document qedro writes
    can carry it to whoever receives the artefact (#34).

    An http or https URL loses its userinfo entirely, because a token is often
    sent as the user part alone. Any other URL with a scheme keeps its user name
    and loses its password, so `ssh://git:secret@host/repo` reads
    `ssh://git@host/repo`. scp-style `git@host:org/repo` has no scheme, names a
    user and carries no secret, and is returned as it is.
    """
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    userinfo, _, host = parts.netloc.rpartition("@")
    if parts.scheme.lower() in ("http", "https"):
        netloc = host
    else:
        user = userinfo.split(":", 1)[0]
        netloc = f"{user}@{host}" if user else host
    return urlunsplit(parts._replace(netloc=netloc))


def _code(event: Event) -> Code:
    facet = event.job_facet(CODE) or {}

    def text(*names: str) -> str:
        for name in names:
            value = facet.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    commit, commit_from = text("version"), ""
    if not commit:
        for name in COMMIT_FACETS:
            reported = _scalar(event.run_facet(name) or {}, COMMIT_KEYS)
            if reported:
                commit, commit_from = reported, name
                break

    return Code(
        # `repoUrl` is the spec's spelling; `url` is what several emitters send.
        repository=without_credentials(text("repoUrl", "url")),
        commit=commit,
        branch=text("branch", "tag"),
        path=text("path"),
        commit_from=commit_from,
    )


def _signature(event: Event) -> Signature:
    """Whether the commit was signed, from whichever facet reported it."""
    for name in SIGNATURE_FACETS:
        facet = event.run_facet(name)
        if not facet:
            continue
        for key in SIGNATURE_KEYS:
            value = facet.get(key)
            if isinstance(value, bool):
                return Signature(signed=value, reported_by=name)
    return Signature()


def _scope(
    steps: Sequence[Step],
    *,
    dataset: str,
    config: Config,
    report: ReadReport | None,
    since: datetime | None,
    until: datetime | None,
    depth: int,
) -> Scope:
    times = [s.production.when for s in steps if s.production and s.production.when is not None]
    return Scope(
        source=report.origin if report else "",
        passed_over=report.passed_over if report else (),
        duplicates=report.duplicates if report else 0,
        since=since if since is not None else (min(times) if times else None),
        until=until if until is not None else (max(times) if times else None),
        events=report.events if report else 0,
        # A chain is about one dataset and makes no claim about domain coverage,
        # so the declared domains are deliberately not carried into it. Passing
        # them through would report every domain as silent, which is a
        # different artefact's finding and would be false in this one.
        domains_declared=(),
        domains_seen=(),
        dataset=dataset,
        steps=len(steps),
        with_commit=sum(1 for s in steps if s.production and s.production.code.commit),
        with_signature=sum(1 for s in steps if s.production and s.production.signature.known),
        with_publisher=sum(1 for s in steps if s.production and s.production.published.known),
        ends_unproduced=sum(1 for s in steps if s.ended and not s.production),
        ends_at_depth=sum(1 for s in steps if s.ended and s.production),
        depth_limit=depth,
        inputs=sum(len(s.production.checks) for s in steps if s.production),
        inputs_checked=sum(
            1 for s in steps if s.production for c in s.production.checks if c.checks
        ),
        inputs_failed=sum(
            1 for s in steps if s.production for c in s.production.checks if c.failed
        ),
    )


def _completeness(
    steps: Sequence[Step],
    *,
    dataset: str,
    scope: Scope,
    report: ReadReport | None,
) -> Completeness:
    """When a chain may claim to stand on its own evidence.

    The bar is high on purpose. *This number was produced by code at a signed
    commit* is the strongest claim any of the three projections makes, and it
    is only true when every step in the chain can show one.
    """
    completeness = Completeness()

    if report is not None:
        for reason in report.reasons():
            completeness = completeness.degraded(reason)

    produced = [s for s in steps if s.production]
    if not produced:
        return completeness.degraded(
            f"nothing in the window produced {words.code(dataset)} — there is no chain to follow, "
            "which is not the same as the dataset having no origin"
        )

    missing_commit = [s for s in produced if not s.production.code.commit]  # type: ignore[union-attr]
    if missing_commit:
        n, total = len(missing_commit), len(produced)
        completeness = completeness.degraded(
            f"{n} of {total} {plural(total, 'step', 'steps')} named no commit, "
            f"so the code that produced {plural(n, 'it', 'them')} cannot be identified"
        )

    unsigned = [
        s
        for s in produced
        if s.production.signature.signed is False  # type: ignore[union-attr]
    ]
    if unsigned:
        completeness = completeness.degraded(
            f"{count(len(unsigned), 'step')} ran under a commit that was reported as not signed"
        )

    discarded = [
        s
        for s in produced
        if s.production.signature.without_commit  # type: ignore[union-attr]
    ]
    if discarded:
        n = len(discarded)
        completeness = completeness.degraded(
            f"{count(n, 'step')} reported a signature verdict without naming a commit, "
            f"so the verdict is not counted — it is about no commit in particular"
        )

    unknown = [
        s
        for s in produced
        if not s.production.signature.known  # type: ignore[union-attr]
        and not s.production.signature.without_commit  # type: ignore[union-attr]
    ]
    if unknown:
        n, total = len(unknown), len(produced)
        completeness = completeness.degraded(
            f"{n} of {total} {plural(total, 'step', 'steps')} "
            f"{plural(n, 'reports', 'report')} no signature either way — unknown is not "
            "the same as unsigned, and neither shows authorisation"
        )

    if scope.ends_unproduced:
        n = scope.ends_unproduced
        completeness = completeness.degraded(
            f"{n} {plural(n, 'branch', 'branches')} {plural(n, 'ends', 'end')} at "
            f"{plural(n, 'a dataset', 'datasets')} nothing in the window produced — "
            f"{plural(n, 'it may be a source', 'they may be sources')}, or the "
            "producing runs may be outside the window"
        )

    if scope.ends_at_depth:
        n = scope.ends_at_depth
        completeness = completeness.degraded(
            f"{n} {plural(n, 'branch', 'branches')} stopped at the depth limit of "
            f"{scope.depth_limit} rather than at {plural(n, 'its', 'their')} origin"
        )

    return completeness
