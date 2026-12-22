"""Proving an Art. 17 erasure reached what was derived from the erased data.

Art. 17 needs three things and this does exactly one of them. **Enumerating** where
a subject's data lives right now is the catalog's job; **erasing** it is an
orchestrator's, and never this tool's — read-only is a property of what the code
can reach. **Proving** it happened, and saying where the proof does not reach, is
this. See cordata-tech/qedro#4.

The third is not a small share of the problem. The failure modes are all lineage
failures: the result cache, the materialised view, the pre-computed monthly
rollup, the vector index that already ingested the row. Each is a dataset
*derived from* the one that was erased, and each is forgotten because nobody held
the descendant list. The transitive downstream closure is exactly what
OpenLineage knows and what a catalog does not, because a catalog sees current
state and derivation is not current state.

**This is `provenance` traversed the other way.** That module indexes events by
what they wrote and walks backwards to a commit; this indexes them by what they
read and walks forwards to everything downstream.

**The limit travels with the feature everywhere, including into the output.**
OpenLineage is dataset-level. This can say *this dataset descends from the erased
one and a job rewrote it afterwards*. It cannot say *this subject's rows are
gone* — that is row-level and no lineage event carries it. A tool that blurred
the two would produce exactly the artefact this project exists to argue against:
a compliance document whose holes are invisible. So the caveat is the scope
statement, printed on every run including one that earns the mark.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from . import scope as scope_module
from . import stack as stack_module
from . import tablehistory, tablemetadata, tableretention, words
from .config import Config, Controller
from .events import Event
from .mark import Completeness
from .ropa import Provenance
from .signoff import Standing
from .sources import ReadReport, in_order, read_facts, utc
from .tablehistory import TableHistory
from .tablemetadata import TableMetadata
from .tableretention import TableRetention
from .words import count, plural

#: How far downstream to walk before stopping and saying so. The same default as
#: `provenance`, and for the same reason: a closure over a real platform can be
#: large, and a truncated list that does not say it was truncated is the failure
#: this repository cares most about.
DEPTH = 5

#: The lifecycle states that are an erasure. `ALTER`, `CREATE` and `RENAME` are
#: the other three the standard facet defines, and a rename is not a deletion —
#: mistaking one for the other would report a proof that never happened.
ERASURES = frozenset({"DROP", "TRUNCATE", "OVERWRITE"})

#: A run's `jobType` when it ran a `DELETE` statement, as warehouse-lineage writes it
#: from a warehouse's own history (#36). Not one of the values OpenLineage's `jobType`
#: facet lists, which are kinds of job; read only with `--since`, because on a table
#: pruned on a schedule the latest `DELETE` is as likely the schedule, as for a Delta
#: history's (#82).
DELETE = "DELETE"

#: What removes data: a drop or truncate removes everything, and a `DELETE` run the
#: rows it matched. An `OVERWRITE` replaces the contents, and Spark reports one on
#: every overwriting write, so it says the table was rewritten rather than that
#: anything was erased. It can still anchor the tombstone, but a removal is preferred
#: over it, and several of them with nothing to choose between withhold the mark.
#: See cordata-tech/qedro#29.
REMOVALS = frozenset({"DROP", "TRUNCATE", DELETE})

#: How an output says a run replaced its contents rather than adding to them
#: (#35). A lifecycle state of the three that remove or replace, from any
#: emitter; or dbt's materialisation, which `openlineage-dbt` sends on each
#: output as the `dbt_model` facet. `table` and `view` replace what was there;
#: `incremental` and `snapshot` keep it, so a run of either adds to a dataset
#: without touching what it held before the erasure. dbt reports no
#: `--full-refresh` in its events, so a full refresh of an incremental model is
#: read as an append — the direction that withholds the mark, never the one
#: that grants it. Anything else does not say how it wrote.
REBUILDS = frozenset({"DROP", "TRUNCATE", "OVERWRITE"})
DBT_REBUILDS = frozenset({"table", "view"})
DBT_APPENDS = frozenset({"incremental", "snapshot"})

#: Where the standard facet lives on a dataset. A dataset facet rather than an
#: output facet: *this table was dropped* is true of the table, not only of one
#: run's use of it.
LIFECYCLE = "lifecycleStateChange"

#: Table formats that keep earlier versions of a table readable, through time travel,
#: until they are expired or vacuumed (#75). An erasure rewrites such a table's current
#: version; the rows stay in the versions before it, and no lineage event shows an
#: expiry, so the record cannot say they are gone. Read from the standard `storage`
#: facet's `storageLayer` and the `catalog` facet's `framework`, so nothing here knows
#: which engine wrote the table; `DEFAULT_FORMAT` is the one place a catalog is named,
#: for a table no event gives a format for.
HISTORY = frozenset({"iceberg", "delta", "hudi"})

#: How a catalog keeps a table's earlier versions when no event names a format (#80),
#: keyed by the start of the key `Dataset.key` gives that catalog's tables. Assumed
#: only to withhold the mark, never to earn it, and the record says it was assumed.
#:
#: - Unity Catalog creates a table as Delta unless told otherwise, and `dbt-ol` 1.55.0
#:   names no format, so a table dbt builds on Databricks would otherwise read as
#:   keeping no history.
#: - Snowflake keeps every table's earlier data readable through Time Travel for the
#:   table's retention period, up to a day on a transient table and up to 90 days on a
#:   permanent one, then seven days of Fail-safe for a permanent table, recoverable by
#:   Snowflake (#87). No event says a table's retention or whether it is transient.
#: - BigQuery keeps a table's changed or deleted data readable through time travel for
#:   the window its dataset or project sets, two to seven days and seven by default,
#:   then seven days of fail-safe that Google can recover (#95). No event says the
#:   window. OpenLineage's namespace for BigQuery is `bigquery`, with no host.
DEFAULT_FORMAT = {
    "unity-catalog/": "delta",
    "snowflake://": "snowflake",
    "bigquery/": "bigquery",
}

#: Why each `DEFAULT_FORMAT` is assumed, finishing "No event …, so …" in the reason.
ASSUMED_BECAUSE = {
    "delta": (
        "named {which}, so {they} counted as Delta, the format Unity Catalog gives a table "
        "unless it is created as another"
    ),
    "snowflake": (
        "says how long Snowflake keeps {versions}, so {they} counted as "
        "keeping them: Time Travel keeps a table's earlier data readable for its retention "
        "period, up to a day on a transient table and up to 90 days on a permanent one, and "
        "Fail-safe keeps a permanent table's for seven days after that"
    ),
    "bigquery": (
        "says how long BigQuery keeps {versions}, so {they} counted as keeping them: "
        "time travel keeps a table's changed or deleted data readable for the window its "
        "dataset or project sets, two to seven days and seven by default, and fail-safe "
        "keeps deleted data for seven days after that"
    ),
}

#: dbt materialisations that store no data of their own, so keep no versions of it.
DBT_STORES_NOTHING = frozenset({"view", "ephemeral"})


def _stores_nothing(facets: Mapping[str, Any]) -> bool:
    """Whether a dataset's facets say it is a view, which stores no rows to keep.

    dbt says so with its materialisation; anything else with the standard `datasetType`
    facet, as warehouse-lineage does for a view in a warehouse's history (#76). A
    `MATERIALIZED` view stores its rows, so it keeps versions as a table does.
    """
    model = facets.get("dbt_model")
    config = model.get("config") if isinstance(model, dict) else None
    if isinstance(config, dict) and config.get("materialized") in DBT_STORES_NOTHING:
        return True
    said = facets.get("datasetType")
    return (
        isinstance(said, dict)
        and said.get("datasetType") == "VIEW"
        and said.get("subType") != "MATERIALIZED"
    )


@dataclass(frozen=True)
class Tombstone:
    """When the erasure happened, and whether anybody proved it.

    `FACET` is an emitted `lifecycleStateChange` naming the dataset as dropped,
    truncated or overwritten, or, at or after `--since`, a run that wrote it and
    reported `jobType` `DELETE` (#36). `HISTORY` is a commit that removed rows, at or after
    `--since`, in the erased table's own record: a `DELETE` in a Delta table's history
    export (#82), or a snapshot in an Iceberg table's metadata (#91). `DECLARED` is a
    date typed on the command line —
    usable everywhere, which is the point, and an assertion, which the record has
    to say.
    """

    dataset: str
    at: datetime | None = None
    provenance: Provenance = Provenance.ABSENT
    state: str = ""
    #: What `--since` said, when an emitted event superseded it. Kept so the
    #: record can print both: a typed date silently overriding evidence, and
    #: evidence silently overriding what the operator asked for, are each worse
    #: than saying the two disagree.
    asserted_at: datetime | None = None
    #: Completed runs that dropped, truncated or overwrote the dataset and could
    #: have been the erasure: all of them in the window, or those from `--since`
    #: on. More than one is reported, since which was taken is then a choice.
    candidates: int = 0
    #: The lifecycle states among those candidates, for saying what they did.
    candidate_states: frozenset[str] = frozenset()
    #: Whether `--since` picked the candidate, as the first at or after it.
    #: Otherwise the latest was taken, which on a table overwritten nightly is
    #: last night's run rather than the erasure.
    chosen_by_since: bool = False
    #: Where a `HISTORY` instant came from: the file, the Delta version or the Iceberg
    #: snapshot and its operation, and what it removed, so the record can point at
    #: the commit (#82, #91).
    history_file: str = ""
    version: int | None = None
    deleted_rows: int = 0
    snapshot: str = ""
    operation: str = ""
    #: The run's job and the event's `producer`, for a `DELETE` run (#36), so the
    #: record says whose word the instant rests on.
    job: str = ""
    producer: str = ""

    @property
    def evidenced(self) -> bool:
        return self.provenance in (Provenance.FACET, Provenance.HISTORY)

    @property
    def from_history(self) -> bool:
        return self.provenance is Provenance.HISTORY

    def _commit(self) -> str:
        """The commit the instant came from, without its file."""
        if self.snapshot:
            return f"the snapshot {self.snapshot}"
        return f"the `DELETE` at version {self.version}"

    def _row(self) -> str:
        if self.snapshot:
            return (
                f"the `{self.operation}` snapshot {self.snapshot} in "
                f"{words.code(self.history_file)}"
            )
        return f"{self._commit()} in {words.code(self.history_file)}"

    @property
    def ambiguous(self) -> bool:
        """Several overwrites, and nothing to say which one was the erasure."""
        return (
            self.evidenced
            and self.state not in REMOVALS
            and self.candidates > 1
            and not self.chosen_by_since
        )

    def describe(self) -> str:
        if self.at is None:
            return "no erasure instant"
        if self.from_history:
            return (
                f"{self.at.isoformat()} — {self._row()}, which removed "
                f"{count(self.deleted_rows, 'row')}"
            )
        if self.evidenced and self.state == DELETE:
            return f"{self.at.isoformat()} — {self._delete()}"
        if self.evidenced and self.state in REMOVALS:
            return f"{self.at.isoformat()} — emitted {self.state.lower()}"
        if self.evidenced:
            # Not called the erasure: the event says the table was replaced.
            return f"{self.at.isoformat()} — emitted overwrite, not a drop or truncate"
        return f"{self.at.isoformat()} — from `--since`, not emitted"

    def earned(self) -> str:
        """The sentence a record that earns the mark ends on.

        Names what the event reported rather than calling it an erasure: the mark
        is earned only on an emitted tombstone, and when that was an overwrite the
        line above already says it was not a drop or truncate, so the verdict
        calling it *an emitted erasure* contradicted it.
        """
        if self.from_history:
            return f"every descendant was written after {self._row()}"
        if self.state == DELETE:
            return f"every descendant was written after {self._delete()}"
        return f"every descendant was written after the emitted {self.state.lower()}"

    def _delete(self) -> str:
        """The `DELETE` run the instant came from, and whose event reported it."""
        by = words.code(self.producer) if self.producer else "a producer the event does not name"
        return f"the `DELETE` run of {words.code(self.job)}, reported by {by}"

    def choice(self) -> str:
        """Which candidate was taken and why, or "" when there was only one."""
        if self.candidates < 2:
            return ""
        if self.from_history:
            commits = "snapshots" if self.snapshot else "`DELETE`s"
            return (
                f"{self.candidates} {commits} in {words.code(self.history_file)} removed rows "
                "from `--since` on; the first was taken"
            )
        verbs = {
            "DROP": "dropped", "TRUNCATE": "truncated", DELETE: "deleted from",
            "OVERWRITE": "overwrote",
        }  # fmt: skip
        did = [verbs[s] for s in verbs if s in self.candidate_states]
        done = did[0] if len(did) == 1 else f"{', '.join(did[:-1])} or {did[-1]}"
        taken = (
            "the first after `--since` was taken"
            if self.chosen_by_since
            else "the latest was taken, as no `--since` says when the erasure was requested"
        )
        removal = "a `DELETE`" if self.state == DELETE else "a drop or truncate"
        preferred = (
            f", {removal} in preference to an overwrite"
            if self.state in REMOVALS and "OVERWRITE" in self.candidate_states
            else ""
        )
        return f"{self.candidates} completed runs {done} it; {taken}{preferred}"


@dataclass(frozen=True)
class Descendant:
    """One dataset derived from the erased one, and what happened to it since."""

    dataset: str
    depth: int
    #: The job whose run derived it from upstream. Named so a reader who has to
    #: go and rewrite this dataset knows what to run.
    through: str = ""
    #: The dataset it was derived from on the walk: the erased one, or another
    #: descendant. What a diagram of the closure draws its edges from (#37).
    parent: str = ""
    #: The most recent completed run that wrote it after the tombstone, of any kind.
    written: datetime | None = None
    #: The most recent of those whose output said it replaced the contents.
    rebuilt: datetime | None = None
    runs_since: int = 0
    #: Completed runs since the tombstone that said they appended, and those
    #: that did not say how they wrote. See `REBUILDS` and #35.
    appends: int = 0
    unreported: int = 0
    #: Runs that started after the tombstone and never reported completion. Not
    #: the same as not written, and not the same as written.
    incomplete: int = 0
    truncated: bool = False
    #: What ran the job that writes it and where it lives, as the events say
    #: (#39). Who has to act on a descendant the erasure did not reach.
    stack: stack_module.Stack = field(default_factory=stack_module.Stack)
    #: The table format, when it is one that keeps earlier versions (`HISTORY`);
    #: empty otherwise (#75).
    history: str = ""
    #: The version of its parent the latest run since the tombstone read, from the
    #: standard `version` facet on that input, when the events give one (#75).
    read_version: str = ""
    #: For a view nothing wrote since the tombstone: what it reads that is the erased
    #: dataset or descends from it, once every one of them is reached (#93). A view
    #: stores no rows, so it no longer shows the erased ones when none of those holds
    #: them. Empty for anything else.
    reached_through: tuple[str, ...] = ()

    @property
    def how(self) -> str:
        """`rebuilt`, `written` (how not reported), `appended`, or "" when nothing wrote it.

        The strongest evidence among the runs since the tombstone decides it: one
        rebuild is enough, and a run that did not say how it wrote might have
        been one, so only a descendant every run of which appended is
        `appended`.
        """
        if self.rebuilt is not None:
            return "rebuilt"
        if self.unreported:
            return "written"
        if self.appends:
            return "appended"
        return ""

    @property
    def reached(self) -> bool:
        """Whether the erasure demonstrably propagated this far.

        A rebuild, or a write that did not say how — as before #35, under wording
        that no longer claims the contents were replaced. Not an append: what
        the dataset held before the erasure is still in it. And a view reached
        through what it reads (#93), which stores nothing to rewrite.
        """
        return self.how in ("rebuilt", "written") or bool(self.reached_through)

    @property
    def unwritten(self) -> bool:
        """Nothing wrote it since the tombstone, and it is not a view reached through
        what it reads: the descendant the record names as not reached."""
        return self.how == "" and not self.reached_through


@dataclass(frozen=True)
class HistoryCheck:
    """What a table's own metadata says its history still holds (#75)."""

    dataset: str
    file: str
    #: The table as of this moment: the metadata's `last-updated-ms`.
    updated: datetime
    #: What the kept snapshots are measured against, and what that moment is: the
    #: start of the run that erased the table or first rewrote the descendant, or
    #: the `--since` instant. A snapshot committed before it is from before.
    boundary: datetime
    boundary_from: str
    #: Snapshots the table still keeps from before that boundary, each with when it
    #: was committed and the branches or tags that reference it.
    kept_before: tuple[tuple[str, datetime, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class DeltaCheck:
    """What a Delta table's history says of the files it used before the erasure (#81)."""

    dataset: str
    file: str
    #: The newest version the export holds, which is when it describes the table.
    updated: datetime
    #: What the files are measured against, as for `HistoryCheck`.
    boundary: datetime
    boundary_from: str
    #: Why the files from before may still be there, or "" when the history shows
    #: them removed; and which versions removed them, said either way.
    held: str = ""
    gone: str = ""


@dataclass(frozen=True)
class RetentionCheck:
    """What a Snowflake export says of the data a table held before the erasure (#88)."""

    dataset: str
    file: str
    #: When Snowflake answered the export, `EXPORTED_AT`.
    updated: datetime
    #: What the data is measured against, as for `HistoryCheck`.
    boundary: datetime
    boundary_from: str
    #: Why that data may still be kept, through Time Travel, Fail-safe or a stream, or
    #: "" when its retention has passed and nothing keeps it; and until when, either way.
    held: str = ""
    gone: str = ""


@dataclass(frozen=True)
class Scope(scope_module.Scope):
    """What the erasure run looked at, and what it could never have looked at."""

    dataset: str = ""
    descendants: int = 0
    rebuilt: int = 0
    written: int = 0
    appended: int = 0
    not_written: int = 0
    #: Views nothing wrote since the tombstone that are reached through what they
    #: read (#93), counted apart from those rewritten, and each with what it reads.
    through_view: int = 0
    views_reached: tuple[tuple[str, tuple[str, ...]], ...] = ()
    incomplete: int = 0
    truncated: int = 0
    depth_limit: int = DEPTH
    tombstone: Tombstone = field(default_factory=lambda: Tombstone(dataset=""))
    #: The erased dataset and the descendants the erasure reached that keep earlier
    #: versions, each with its format, and no metadata to check them against (#75).
    history: tuple[tuple[str, str], ...] = ()
    #: Those among them whose format no event named, taken from their catalog's
    #: default (`DEFAULT_FORMAT`, #80).
    history_assumed: tuple[str, ...] = ()
    #: Those checked against their table's metadata, and the metadata files given
    #: that no dataset in the events is at (#75).
    history_checked: tuple[HistoryCheck, ...] = ()
    metadata_unmatched: tuple[str, ...] = ()
    #: Delta tables checked against their history export, and the exports given that
    #: name a table no dataset in the events is (#81).
    delta_checked: tuple[DeltaCheck, ...] = ()
    #: Snowflake tables checked against an export of the `TABLES` view (#88); an export
    #: that lists no table a dataset in the events is counts as unmatched with the rest.
    retention_checked: tuple[RetentionCheck, ...] = ()
    history_unmatched: tuple[str, ...] = ()
    #: Exports whose name ends the key of more than one Delta dataset, so none is
    #: chosen (#89).
    history_ambiguous: tuple[str, ...] = ()

    OUT_OF_VIEW = (
        "This record covers datasets, not rows. It can show that a dataset descends "
        "from the erased one and that a job wrote it after the erasure; it cannot "
        "show that a particular data subject's rows are gone, because no lineage event "
        "carries that. A write replaced a dataset's contents only where the event says "
        "so — an overwrite, truncate or drop, or a dbt table or view — and an "
        "appending job adds to a dataset without touching what it held before, so a "
        "descendant only appended to since the erasure is not counted as reached. A "
        "write that did not say how is counted, and the record says it did not say: "
        "evidence that the erasure was propagated, not proof that it was complete."
    )

    def lines(self) -> tuple[tuple[str, str], ...]:
        out = [
            ("erased", words.code(self.dataset) if self.dataset else "unknown"),
            ("tombstone", self.tombstone.describe()),
            ("in view", f"{count(self.descendants, 'descendant')}, {self.events} events"),
        ]
        if self.tombstone.choice():
            out.append(("candidates", self.tombstone.choice()))
        if self.tombstone.asserted_at is not None:
            source = (
                ("metadata's snapshot" if self.tombstone.snapshot else "history's `DELETE`")
                if self.tombstone.from_history
                else "emitted event"
            )
            out.append(
                (
                    "superseded",
                    (
                        f"`--since` said {self.tombstone.asserted_at.isoformat()}; the "
                        f"{source} is what the descendants were measured against"
                    ),
                )
            )
        views = self.through_view
        parts = [
            f"{n} {label}"
            for n, label in (
                (self.rebuilt, "rebuilt"),
                (self.written, "written without saying how"),
                (self.appended, "only appended to"),
                (views, (f"{plural(views, 'view', 'views')} reached through what "
                         f"{plural(views, 'it reads', 'they read')}")),
                (self.not_written, "not written"),
            )
            if n
        ]  # fmt: skip
        reached = f"of {count(self.descendants, 'descendant')}: {', '.join(parts)}"
        out.append(("propagation", f"{reached} since the tombstone" if parts else reached))
        unresolved = []
        if self.incomplete:
            unresolved.append(
                f"{count(self.incomplete, 'descendant')} reached through a run that "
                "never reported completion"
            )
        if self.truncated:
            unresolved.append(f"{self.truncated} stopped at the depth limit of {self.depth_limit}")
        if unresolved:
            out.append(("unresolved", "; ".join(unresolved)))
        for view, sources in self.views_reached:
            out.append(
                (
                    "view",
                    (
                        f"{words.code(view)} stores no rows, and is reached because "
                        f"{words.codes(sources)} {plural(len(sources), 'is', 'are')}: nothing "
                        "rewrote it since the tombstone, and nothing had to"
                    ),
                )
            )
        if self.history:
            out.append(
                (
                    "history",
                    _history_text(self.history) + _assumed_text(self.history, self.history_assumed),
                )
            )
        for check in self.history_checked:
            out.append(("table metadata", _check_text(check)))
        for delta in self.delta_checked:
            out.append(("table history", _delta_text(delta)))
        for retention in self.retention_checked:
            out.append(("table history", _retention_text(retention)))
        if self.history_unmatched:
            n = len(self.history_unmatched)
            out.append(
                (
                    "table history",
                    (
                        f"{words.codes(self.history_unmatched)} {plural(n, 'is', 'are')} the "
                        f"history of {plural(n, 'a table', 'tables')} no dataset in the events "
                        "is, so not used"
                    ),
                )
            )
        if self.history_ambiguous:
            n = len(self.history_ambiguous)
            out.append(
                (
                    "table history",
                    (
                        f"{words.codes(self.history_ambiguous)} {plural(n, 'names', 'name')} "
                        "a table more than one dataset in the events ends in, so "
                        f"{plural(n, 'it is', 'they are')} not used for any"
                    ),
                )
            )
        if self.metadata_unmatched:
            n = len(self.metadata_unmatched)
            out.append(
                (
                    "table metadata",
                    (
                        f"{words.codes(self.metadata_unmatched)} {plural(n, 'is', 'are')} the "
                        f"metadata of {plural(n, 'a table', 'tables')} no dataset in the events "
                        "is stored at, so not used"
                    ),
                )
            )
        return tuple(out)


@dataclass
class Record:
    """Everything derived from an erased dataset, and whether the erasure reached it."""

    controller: Controller
    dataset: str = ""
    tombstone: Tombstone = field(default_factory=lambda: Tombstone(dataset=""))
    descendants: tuple[Descendant, ...] = ()
    scope: Scope = field(default_factory=Scope)
    completeness: Completeness = field(default_factory=Completeness)
    generated_from: str = ""
    #: The erased dataset's table format, when it keeps earlier versions (#75).
    history: str = ""
    #: Where the erased dataset lives, as any event naming it says (#39).
    stored_in: str = ""
    stored_in_kind: str = ""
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
    def unreached(self) -> tuple[Descendant, ...]:
        """Descendants the erasure has not demonstrably propagated to.

        The list this projection exists to produce: not a verdict, a work list.
        """
        return tuple(d for d in self.descendants if not d.reached)


def _lifecycle(dataset: Any) -> str:
    """The lifecycle state a dataset facet reports, upper-cased, or "".

    Facets are raw dictionaries, so a value that is not a string, or a facet
    that is a list because some emitter disagreed with the spec, reads as absent
    rather than raising. Parsing never raises — see `events`.
    """
    facet = dataset.facets.get(LIFECYCLE)
    if not isinstance(facet, dict):
        return ""
    state = facet.get(LIFECYCLE)
    return state.upper() if isinstance(state, str) else ""


def _job_type(event: Event) -> str:
    """The standard `jobType` facet's `jobType`, upper-cased, or "". Facets are raw
    dictionaries, so anything not shaped as the spec says reads as none."""
    facet = event.job.facets.get("jobType")
    value = facet.get("jobType") if isinstance(facet, Mapping) else None
    return value.upper() if isinstance(value, str) else ""


def find_tombstone(events: Iterable[Event], dataset: str, *, since: datetime | None) -> Tombstone:
    """When the dataset was erased, from the events if anybody said so.

    A candidate is a **run** whose events name the dataset as an output with a
    `lifecycleStateChange` of `DROP`, `TRUNCATE` or `OVERWRITE`, and which
    reported completion; its instant is the completion. Counted per run because
    Spark carries the facet on every event of one write, and only completed runs
    because a drop that failed erased nothing.

    Which candidate is the erasure (cordata-tech/qedro#29):

    - With `--since`, the first at or after it: the operator has said when the
      erasure was requested, and the first removal after that is the one that
      could have carried it out. Without it, the latest, as before.
    - A drop or truncate is preferred over an overwrite. Spark reports an
      overwrite on every overwriting write, so on a table rewritten nightly the
      latest overwrite is last night's run rather than the erasure.

    With `--since`, a completed run that wrote the dataset and reported the standard
    `jobType` facet as `DELETE` is a candidate too, a removal beside a drop or
    truncate (#36): warehouse-lineage writes one for each `DELETE` a warehouse's
    history records. Without it, such a run is not asked, since a table pruned on a
    schedule has a `DELETE` that is as likely the schedule.
    """
    runs: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.event_time is None:
            continue
        # Naive is UTC, the one assumption `sources` already makes. Refusing to
        # compare would be worse, and inventing a second rule here worse still.
        when = utc(event.event_time)
        run = runs.setdefault(
            event.run.run_id or f"{event.job.key}@{when.isoformat()}",
            {"states": set(), "completed": None, "writes": False, "deletes": False,
             "job": event.job.key, "producer": ""},
        )  # fmt: skip
        if event.event_type == "COMPLETE":
            run["completed"] = when
        if _job_type(event) == DELETE:
            run["deletes"] = True
        run["producer"] = run["producer"] or event.producer or ""
        for output in event.outputs:
            if output.key != dataset:
                continue
            run["writes"] = True
            if (state := _lifecycle(output)) in ERASURES:
                run["states"].add(state)
    if since is not None:
        for run in runs.values():
            if run["writes"] and run["deletes"]:
                run["states"].add(DELETE)

    # A run reporting more than one state is taken at its strongest.
    strongest = ("DROP", "TRUNCATE", DELETE, "OVERWRITE")
    candidates = [
        (run["completed"], next(s for s in strongest if s in run["states"]), run)
        for run in runs.values()
        if run["states"] and run["completed"] is not None
    ]
    if since is not None:
        candidates = [c for c in candidates if c[0] >= utc(since)]

    if candidates:
        removals = [c for c in candidates if c[1] in REMOVALS]
        pool = removals or candidates
        at, state, chosen = (
            min(pool, key=lambda c: c[0]) if since is not None else max(pool, key=lambda c: c[0])
        )
        # `since` is kept rather than dropped, so the record can say the two
        # disagree instead of quietly preferring one.
        superseded = utc(since) if since is not None and utc(since) != at else None
        return Tombstone(
            dataset=dataset,
            at=at,
            provenance=Provenance.FACET,
            state=state,
            asserted_at=superseded,
            candidates=len(candidates),
            candidate_states=frozenset(s for _, s, _ in candidates),
            chosen_by_since=since is not None,
            job=chosen["job"] if state == DELETE else "",
            producer=chosen["producer"] if state == DELETE else "",
        )

    if since is not None:
        return Tombstone(dataset=dataset, at=utc(since), provenance=Provenance.DECLARED)
    return Tombstone(dataset=dataset)


def _from_history(history: TableHistory, typed: Tombstone, since: datetime) -> Tombstone:
    """The erasure's instant from the erased table's own history, or *typed* (#82).

    The first `DELETE` at or after `--since` that removed rows: `--since` says when the
    erasure was asked for, as it picks among emitted drops, and the first removal
    after it is the one that could have carried it out. Without `--since` the history
    is not asked, since a `DELETE` on a table pruned on a schedule is then as likely
    the schedule as the erasure.
    """
    found = tablehistory.deletions(history, utc(since))
    if not found:
        return typed
    first = found[0]
    return replace(
        typed,
        at=first.at,
        provenance=Provenance.HISTORY,
        asserted_at=utc(since) if utc(since) != first.at else None,
        candidates=len(found),
        chosen_by_since=True,
        history_file=history.file,
        version=first.version,
        deleted_rows=first.count("numDeletedRows"),
    )


def _from_metadata(table: TableMetadata, typed: Tombstone, since: datetime) -> Tombstone:
    """The erasure's instant from the erased Iceberg table's metadata, or *typed* (#91).

    The first snapshot at or after `--since` that removed rows on balance, as
    `_from_history` takes the first `DELETE` from a Delta history; see
    `tablemetadata.Snapshot.removed` for what counts, since Spark's `DELETE` commits
    an `overwrite`, as a rewrite does.
    """
    found = tablemetadata.deletions(table, utc(since))
    if not found:
        return typed
    first = found[0]
    return replace(
        typed,
        at=first.committed,
        provenance=Provenance.HISTORY,
        asserted_at=utc(since) if utc(since) != first.committed else None,
        candidates=len(found),
        chosen_by_since=True,
        history_file=table.file,
        snapshot=first.id,
        operation=first.operation,
        deleted_rows=first.removed,
    )


def build(
    events: Iterable[Event],
    *,
    dataset: str,
    config: Config,
    report: ReadReport | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    depth: int = DEPTH,
    tables: Sequence[TableMetadata] = (),
    histories: Sequence[TableHistory | TableRetention] = (),
) -> Record:
    """Walk forwards from *dataset* through everything derived from it.

    *tables* is Iceberg table metadata a user handed qedro (#75), which says whether
    a table that keeps history still keeps a snapshot from before the erasure;
    *histories* is the same for Delta, a table's `DESCRIBE HISTORY` export (#81), and
    for Snowflake an export of its `TABLES` view, which gives each table's retention (#88).
    """
    retentions = [h for h in histories if isinstance(h, TableRetention)]
    histories = [h for h in histories if isinstance(h, TableHistory)]
    events = in_order(events)
    tombstone = find_tombstone(events, dataset, since=since)
    locations = {d.key: d.location for e in events for d in (*e.inputs, *e.outputs)}
    # The datasets a Delta history export can be meant for (#89): an export names its
    # table, and one that ends more than one of these keys is ambiguous.
    delta_keys = (
        {key for key in locations if _history(events, key) == "delta"} if histories else set()
    )
    if since is not None and not tombstone.evidenced and dataset in delta_keys:
        logged = tablehistory.named(histories, dataset, delta_keys)
        tombstone = _from_history(logged, tombstone, since) if logged else tombstone
    if since is not None and not tombstone.evidenced and _history(events, dataset) == "iceberg":
        table = tablemetadata.located(tables, locations.get(dataset, ""))
        tombstone = _from_metadata(table, tombstone, since) if table else tombstone

    # Indexed by what each run read, which is the one difference from
    # `provenance`: that module indexes by what runs wrote.
    consumers: dict[str, list[Event]] = {}
    for event in events:
        for source in event.inputs:
            consumers.setdefault(source.key, []).append(event)

    found: dict[str, Descendant] = {}
    seen = {dataset}
    frontier = [(dataset, 0)]

    while frontier:
        key, level = frontier.pop(0)
        for event in consumers.get(key, []):
            for output in event.outputs:
                if output.key in seen:
                    continue
                seen.add(output.key)
                truncated = level + 1 >= depth
                found[output.key] = Descendant(
                    dataset=output.key,
                    depth=level + 1,
                    through=event.job.key,
                    parent=key,
                    truncated=truncated,
                )
                if not truncated:
                    frontier.append((output.key, level + 1))

    labels = stack_module.labels(config.platforms)
    kinds = stack_module.kinds(config.platform_kinds)
    descendants = tuple(
        sorted(
            (
                replace(
                    measured,
                    history=_history(events, measured.dataset),
                    read_version=_read_version(events, measured, tombstone),
                )
                for d in found.values()
                for measured in [
                    _measure(
                        d, events, tombstone, stack_module.of(events, d.dataset, labels, kinds)
                    )
                ]
            ),
            key=lambda d: (d.depth, d.dataset),
        )
    )
    descendants = _reach_views(descendants, events, dataset, tombstone)
    history = _history(events, dataset)
    scope = _scope(
        descendants,
        dataset=dataset,
        tombstone=tombstone,
        report=report,
        # The read is not cut at --since, which is the erasure instant and has its
        # own line in the scope: the window starts with the earliest event read.
        since=None,
        until=until,
        depth=depth,
    )
    kept = ([(dataset, history)] if history else []) + [
        (d.dataset, d.history) for d in descendants if d.history and d.reached
    ]
    checked: list[HistoryCheck] = []
    delta_checked: list[DeltaCheck] = []
    retention_checked: list[RetentionCheck] = []
    unchecked: list[tuple[str, str]] = []
    for key, fmt in kept:
        table = tablemetadata.located(tables, locations.get(key, "")) if fmt == "iceberg" else None
        logged = tablehistory.named(histories, key, delta_keys) if fmt == "delta" else None
        exported = tableretention.located(retentions, key) if fmt == "snowflake" else None
        if tombstone.at is None or (table is None and logged is None and exported is None):
            unchecked.append((key, fmt))
            continue
        at, what = _boundary(events, key, tombstone, erased=key == dataset)
        if table is not None:
            checked.append(_check(table, key, at, what))
        elif logged is not None:
            examined = tablehistory.examine(logged, at)
            delta_checked.append(
                DeltaCheck(
                    dataset=key, file=logged.file, updated=logged.updated, boundary=at,
                    boundary_from=what, held=examined.held, gone=examined.gone,
                )
            )  # fmt: skip
        elif exported is not None:
            export, row = exported
            examined = tableretention.examine(export, row, _overwritten(events, key, at))
            retention_checked.append(
                RetentionCheck(
                    dataset=key, file=export.file, updated=export.updated, boundary=at,
                    boundary_from=what, held=examined.held, gone=examined.gone,
                )
            )  # fmt: skip
    named = {h.file for key in delta_keys if (h := tablehistory.named(histories, key, delta_keys))}
    named |= {
        match[0].file
        for key in locations
        if _history(events, key) == "snowflake"
        and (match := tableretention.located(retentions, key))
    }
    ambiguous = tablehistory.ambiguous(histories, delta_keys)
    stored = {location.rstrip("/") for location in locations.values()}
    scope = replace(
        scope,
        read=read_facts(report, events),
        history=tuple(unchecked),
        history_assumed=tuple(key for key, _ in unchecked if _history_assumed(events, key)),
        history_checked=tuple(checked),
        metadata_unmatched=tuple(t.file for t in tables if t.location.rstrip("/") not in stored),
        delta_checked=tuple(delta_checked),
        retention_checked=tuple(retention_checked),
        history_unmatched=tuple(
            h.file
            for h in (*histories, *retentions)
            if h.file not in named and h.file not in ambiguous
        ),
        history_ambiguous=ambiguous,
    )
    return Record(
        controller=config.controller,
        dataset=dataset,
        tombstone=tombstone,
        descendants=descendants,
        scope=scope,
        completeness=_completeness(
            descendants, dataset=dataset, tombstone=tombstone, scope=scope, report=report
        ),
        generated_from=report.origin if report else "",
        history=history,
        stored_in=(where := stack_module.where(events, dataset, labels)),
        stored_in_kind=kinds.get(where, ""),
    )


def _is_view(events: Sequence[Event], key: str) -> bool:
    """Whether any event says *key* is a view, which stores no rows (`_stores_nothing`)."""
    return any(
        _stores_nothing(d.facets) for e in events for d in (*e.inputs, *e.outputs) if d.key == key
    )


def _view_sources(events: Sequence[Event], key: str, among: set[str]) -> tuple[str, ...]:
    """What the view *key* reads among *among*: the inputs of the completed runs that
    wrote it, which is how its definition names the datasets under it."""
    return tuple(
        sorted(
            {
                source.key
                for e in events
                if e.event_type == "COMPLETE" and any(o.key == key for o in e.outputs)
                for source in e.inputs
                if source.key in among and source.key != key
            }
        )
    )


def _reach_views(
    descendants: tuple[Descendant, ...], events: Sequence[Event], erased: str, tombstone: Tombstone
) -> tuple[Descendant, ...]:
    """Mark each view nothing wrote since the tombstone as reached when everything it
    reads that is the erased dataset or descends from it is reached (#93).

    A view stores no rows, so once none of those holds the erased rows, neither does
    the view; a view over a view is reached when the chain under it is, which is why
    this repeats until nothing changes. A materialised view stores its rows, so
    `_stores_nothing` does not call it a view, and it needs a rewrite like a table.
    """
    if tombstone.at is None:
        return descendants
    by_key = {d.dataset: d for d in descendants}
    among = {erased, *by_key}
    views = {
        d.dataset: sources
        for d in descendants
        if d.how == "" and _is_view(events, d.dataset)
        and (sources := _view_sources(events, d.dataset, among))
    }  # fmt: skip
    changed = True
    while changed:
        changed = False
        for key, sources in views.items():
            if by_key[key].reached_through:
                continue
            if all(s == erased or by_key[s].reached for s in sources):
                by_key[key] = replace(by_key[key], reached_through=sources)
                changed = True
    return tuple(by_key[d.dataset] for d in descendants)


def _history(events: Sequence[Event], key: str) -> str:
    """The table format of *key* when any event says it keeps history, or ""."""
    return _format(events, key)[0]


def _history_assumed(events: Sequence[Event], key: str) -> bool:
    """Whether *key*'s history format is its catalog's default rather than stated."""
    return _format(events, key)[1]


def _format(events: Sequence[Event], key: str) -> tuple[str, bool]:
    """*key*'s format if it keeps history, and whether it was assumed (`DEFAULT_FORMAT`).

    A format an event states wins, whichever it is: a table an event calls Parquet is
    not assumed to be Delta. With none stated, a table in a catalog that has a default
    takes it, unless an event says it is a view, which stores nothing to keep versions of.
    """
    stated = False
    stores_nothing = False
    for event in events:
        for dataset in (*event.inputs, *event.outputs):
            if dataset.key != key:
                continue
            for facet, field_name in (("storage", "storageLayer"), ("catalog", "framework")):
                said = dataset.facets.get(facet)
                value = said.get(field_name) if isinstance(said, dict) else None
                if isinstance(value, str) and value.lower() in HISTORY:
                    return value.lower(), False
                stated = stated or (facet == "storage" and isinstance(value, str) and bool(value))
            stores_nothing = stores_nothing or _stores_nothing(dataset.facets)
    default = next((f for prefix, f in DEFAULT_FORMAT.items() if key.startswith(prefix)), "")
    if stated or stores_nothing or not default:
        return "", False
    return default, True


def _read_version(events: Sequence[Event], descendant: Descendant, tombstone: Tombstone) -> str:
    """The version of its parent the latest completed run since the tombstone read."""
    if tombstone.at is None:
        return ""
    latest: tuple[datetime, str] | None = None
    for event in events:
        if event.event_type != "COMPLETE" or event.event_time is None:
            continue
        when = utc(event.event_time)
        if when <= tombstone.at or not any(o.key == descendant.dataset for o in event.outputs):
            continue
        for source in event.inputs:
            facet = source.facets.get("version")
            version = facet.get("datasetVersion") if isinstance(facet, dict) else None
            if (
                source.key == descendant.parent
                and isinstance(version, str)
                and version
                and (latest is None or when >= latest[0])
            ):
                latest = (when, version)
    return latest[1] if latest else ""


def _check(table: TableMetadata, key: str, boundary: datetime, boundary_from: str) -> HistoryCheck:
    """Which snapshots *table* keeps from before *boundary*.

    The boundary is a moment, not a snapshot the lineage names: openlineage-spark
    1.55.0 reports, on an `overwrite_by_expression` write, the version the table had
    before the write, so the first version reported after an erasure can be the very
    snapshot from before it. An engine commits a snapshot between its run's start and
    its completion, so every snapshot committed before the run started is from before
    it, whatever any event says.
    """
    return HistoryCheck(
        dataset=key,
        file=table.file,
        updated=table.updated,
        boundary=boundary,
        boundary_from=boundary_from,
        kept_before=tuple(
            (s.id, s.committed, table.refs_to(s.id))
            for s in sorted(table.snapshots, key=lambda s: s.committed)
            if s.committed < boundary
        ),
    )


def _run_start(events: Sequence[Event], run: str) -> datetime | None:
    times = [utc(e.event_time) for e in events if e.run.run_id == run and e.event_time]
    return min(times, default=None)


def _boundary(
    events: Sequence[Event], key: str, tombstone: Tombstone, *, erased: bool
) -> tuple[datetime, str]:
    """The moment *key*'s snapshots are measured against, and what it is.

    The erased table: the start of the run that erased it, or the `--since` instant,
    which is when the erasure was asked for. A descendant: the start of its first
    completed write after the erasure, since a snapshot written between the erasure
    and that rewrite was still built from what the erasure removed.
    """
    assert tombstone.at is not None
    at = tombstone.at
    if erased and not tombstone.evidenced:
        return at, "`--since`"
    if erased and tombstone.from_history:
        return at, tombstone._commit()
    candidates = sorted(
        (utc(e.event_time), e.run.run_id)
        for e in events
        if e.event_type == "COMPLETE"
        and e.event_time is not None
        and any(o.key == key for o in e.outputs)
        and (utc(e.event_time) == at if erased else utc(e.event_time) > at)
    )
    for _, run in candidates:
        started = _run_start(events, run) if run else None
        if started is not None:
            return (
                started,
                "the start of the erasure's run"
                if erased
                else "the start of its first rewrite since",
            )
    return at, "the erasure instant"


def _check_text(check: HistoryCheck) -> str:
    """One checked table, for the scope line and the reason."""
    said = f"{words.code(check.file)}, as of {check.updated.isoformat()}"
    before = f"from before {check.boundary_from}, {check.boundary.isoformat()}"
    if not check.kept_before:
        return f"{said}: {words.code(check.dataset)} keeps no snapshot {before}"
    n = len(check.kept_before)
    snapshots = "; ".join(
        f"{words.code(snapshot)} committed {committed.isoformat()}"
        + (f", kept by {words.codes(refs)}" if refs else "")
        for snapshot, committed, refs in check.kept_before
    )
    return (
        f"{said}: {words.code(check.dataset)} still keeps {n} "
        f"{plural(n, 'snapshot', 'snapshots')} {before}, readable through time travel: "
        f"{snapshots}"
    )


def _delta_text(check: DeltaCheck) -> str:
    """One Delta table checked against its history, for the scope line and the reason."""
    said = f"{words.code(check.file)}, as of {check.updated.isoformat()}"
    before = f"the files {words.code(check.dataset)} used before {check.boundary_from}, "
    before += check.boundary.isoformat()
    if check.held:
        return f"{said}: {before}, may still be there: {check.held}"
    return f"{said}: {before}, are gone: {check.gone}"


def _retention_text(check: RetentionCheck) -> str:
    """One Snowflake table checked against an export, for the scope line and the reason."""
    said = f"{words.code(check.file)}, as of {check.updated.isoformat()}"
    before = f"what {words.code(check.dataset)} held before {check.boundary_from}, "
    before += check.boundary.isoformat()
    if check.held:
        # "Kept", not "readable": in Fail-safe, or held for a stream, the data is past
        # Time Travel and readable by nobody, and still there (#88's capture).
        return f"{said}: {before}, may still be kept: {check.held}"
    return f"{said}: {before}, is no longer kept: {check.gone}"


def _overwritten(events: Sequence[Event], key: str, at: datetime) -> datetime | None:
    """When *key* was first written at or after *at*: the end of the first completed run
    that wrote it, which is when what it held before became an earlier version (#88)."""
    return min(
        (
            utc(e.event_time)
            for e in events
            if e.event_type == "COMPLETE"
            and e.event_time is not None
            and utc(e.event_time) >= at
            and any(o.key == key for o in e.outputs)
        ),
        default=None,
    )


def _history_text(kept: Sequence[tuple[str, str]]) -> str:
    """The datasets that keep earlier versions, for the scope line and the reason."""
    n = len(kept)
    formats = ", ".join(sorted({fmt for _, fmt in kept}))
    return (
        f"{n} {plural(n, 'dataset keeps', 'datasets keep')} earlier versions readable "
        f"({formats}): {words.codes(key for key, _ in kept)} — rewritten in "
        f"{plural(n, 'its', 'their')} current version, and the erased rows may still be in "
        "a version from before the erasure until it is expired"
    )


def _assumed_text(kept: Sequence[tuple[str, str]], assumed: Sequence[str]) -> str:
    """What was assumed of a format no event named (#80, #87), or "", by catalog."""
    formats = dict(kept)
    out = ""
    for fmt, because in ASSUMED_BECAUSE.items():
        these = [key for key in assumed if formats.get(key) == fmt]
        if not these:
            continue
        n = len(these)
        every = len(these) == len(kept)
        which = (
            plural(n, "its format", "their format")
            if every
            else f"the format of {words.codes(these)}"
        )
        versions = (
            f"{plural(n, 'its', 'their')} earlier versions"
            if every
            else f"the earlier versions of {words.codes(these)}"
        )
        they = plural(n, "it is", "they are")
        out += ". No event " + because.format(which=which, versions=versions, they=they)
    return out


def _how_written(output: Any) -> str:
    """`rebuilt`, `appended`, or "" when the output does not say. See `REBUILDS`."""
    if _lifecycle(output) in REBUILDS:
        return "rebuilt"
    model = output.facets.get("dbt_model")
    config = model.get("config") if isinstance(model, dict) else None
    materialized = config.get("materialized") if isinstance(config, dict) else None
    if materialized in DBT_REBUILDS:
        return "rebuilt"
    if materialized in DBT_APPENDS:
        return "appended"
    return ""


def _measure(
    descendant: Descendant,
    events: Sequence[Event],
    tombstone: Tombstone,
    stack: stack_module.Stack,
) -> Descendant:
    """Whether anything wrote this dataset after the erasure, and how.

    A completed run that wrote it counts; a run that started and never reported
    completion is counted apart, because *it may have finished* is not evidence
    and reporting it as a write would be inventing the proof. How a run wrote is
    read from any of its events, since an emitter may put the facet on START and
    not on COMPLETE; one that says it rebuilt the dataset outranks one that says
    it appended (#35).
    """
    if tombstone.at is None:
        return Descendant(
            dataset=descendant.dataset,
            depth=descendant.depth,
            through=descendant.through,
            parent=descendant.parent,
            truncated=descendant.truncated,
            stack=stack,
        )

    completed: dict[str, datetime] = {}
    kinds: dict[str, set[str]] = {}
    started: set[str] = set()
    for event in events:
        if event.event_time is None:
            continue
        when = utc(event.event_time)
        if when <= tombstone.at:
            continue
        output = next((o for o in event.outputs if o.key == descendant.dataset), None)
        if output is None:
            continue
        run = event.run.run_id or f"{event.job.key}@{when.isoformat()}"
        kinds.setdefault(run, set()).add(_how_written(output))
        if event.event_type == "COMPLETE":
            completed[run] = max(when, completed.get(run, when))
        else:
            started.add(run)

    how = {
        run: "rebuilt"
        if "rebuilt" in kinds[run]
        else "appended"
        if "appended" in kinds[run]
        else ""
        for run in completed
    }
    rebuilds = [completed[run] for run in completed if how[run] == "rebuilt"]
    return Descendant(
        dataset=descendant.dataset,
        depth=descendant.depth,
        through=descendant.through,
        parent=descendant.parent,
        written=max(completed.values(), default=None),
        rebuilt=max(rebuilds, default=None),
        runs_since=len(completed),
        appends=sum(1 for run in completed if how[run] == "appended"),
        unreported=sum(1 for run in completed if how[run] == ""),
        incomplete=len(started - completed.keys()),
        truncated=descendant.truncated,
        stack=stack,
    )


def _scope(
    descendants: Sequence[Descendant],
    *,
    dataset: str,
    tombstone: Tombstone,
    report: ReadReport | None,
    since: datetime | None,
    until: datetime | None,
    depth: int,
) -> Scope:
    # No declared domains, as `provenance` also carries none: this record is
    # about one dataset and everything derived from it, so *this domain produced
    # no lineage* is not a claim it is in a position to make. Passing them would
    # report every domain in the config as silent on every run.
    return Scope(
        source=report.origin if report else "",
        passed_over=report.passed_over if report else (),
        duplicates=report.duplicates if report else 0,
        since=since,
        until=until,
        events=report.events if report else 0,
        dataset=dataset,
        descendants=len(descendants),
        rebuilt=sum(1 for d in descendants if d.how == "rebuilt"),
        written=sum(1 for d in descendants if d.how == "written"),
        appended=sum(1 for d in descendants if d.how == "appended"),
        not_written=sum(1 for d in descendants if d.unwritten),
        through_view=sum(1 for d in descendants if d.reached_through),
        views_reached=tuple(
            (d.dataset, d.reached_through) for d in descendants if d.reached_through
        ),
        incomplete=sum(1 for d in descendants if d.incomplete),
        truncated=sum(1 for d in descendants if d.truncated),
        depth_limit=depth,
        tombstone=tombstone,
    )


def _completeness(
    descendants: Sequence[Descendant],
    *,
    dataset: str,
    tombstone: Tombstone,
    scope: Scope,
    report: ReadReport | None,
) -> Completeness:
    """When an erasure record may claim to stand on its own evidence.

    Six ways it cannot, and each names something a reader would have to go and
    do. The list of places the proof does not reach is the output this
    projection exists for, so it is never quietly empty.
    """
    completeness = Completeness()

    if report is not None:
        for reason in report.reasons():
            completeness = completeness.degraded(reason)

    if tombstone.at is None:
        return completeness.degraded(
            f"no erasure instant for {words.code(dataset)} — nothing emitted a lifecycle event for it "
            "and no `--since` was given, so there is nothing to measure a write against"
        )

    if tombstone.ambiguous:
        completeness = completeness.degraded(
            f"{tombstone.candidates} runs overwrote {words.code(dataset)} in the window and nothing says "
            "which one carried out the erasure, so the latest was taken — on a table "
            "rewritten on a schedule that is the last scheduled run; pass `--since` with "
            "the date the erasure was requested"
        )

    if not tombstone.evidenced:
        completeness = completeness.degraded(
            "the erasure instant came from `--since` rather than from an emitted lifecycle "
            "event, so every write below is measured against a date somebody typed"
        )

    # Not a return: the erased table's own history is checked below whether or not
    # anything read it, and a table that still holds the rows says so (#90).
    if not descendants:
        completeness = completeness.degraded(
            f"nothing in the window read {words.code(dataset)} — no descendants were found, which is "
            "not the same as the erased data having none"
        )

    total = len(descendants)
    unwritten = [d for d in descendants if d.unwritten]
    if unwritten:
        n = len(unwritten)
        completeness = completeness.degraded(
            f"{n} of {total} {plural(total, 'descendant', 'descendants')} "
            f"{plural(n, 'has', 'have')} not been written since the tombstone: "
            f"{words.codes(d.dataset for d in unwritten)}"
        )

    appended = [d for d in descendants if d.how == "appended"]
    if appended:
        n = len(appended)
        completeness = completeness.degraded(
            f"{n} of {total} {plural(total, 'descendant', 'descendants')} {plural(n, 'was', 'were')} only "
            f"appended to since the tombstone, so what {plural(n, 'it', 'they')} held "
            f"before the erasure is still there: {words.codes(d.dataset for d in appended)}"
        )

    incomplete = [d for d in descendants if d.incomplete]
    if incomplete:
        n = len(incomplete)
        completeness = completeness.degraded(
            f"{n} {plural(n, 'descendant was', 'descendants were')} written by a run that "
            f"started after the tombstone and never reported completion — "
            f"{plural(n, 'it', 'they')} may or may not have been written"
        )

    for delta in scope.delta_checked:
        if delta.held:
            completeness = completeness.degraded(
                f"{_delta_text(delta)} — the erased rows may be in them until they are removed"
            )

    for retention in scope.retention_checked:
        if retention.held:
            completeness = completeness.degraded(
                f"{_retention_text(retention)} — the erased rows may be in it until then"
            )

    for check in scope.history_checked:
        if check.kept_before:
            completeness = completeness.degraded(
                f"{_check_text(check)} — the erased rows may be in "
                f"{plural(len(check.kept_before), 'it', 'them')} until "
                f"{plural(len(check.kept_before), 'it is', 'they are')} expired"
            )

    if scope.history:
        completeness = completeness.degraded(
            f"{_history_text(scope.history)}; no lineage event shows an expiry, so the "
            "record cannot say the erased rows are gone from them"
            f"{_assumed_text(scope.history, scope.history_assumed)}"
        )

    if scope.truncated:
        n = scope.truncated
        completeness = completeness.degraded(
            f"{n} {plural(n, 'branch', 'branches')} stopped at the depth limit of "
            f"{scope.depth_limit}, so anything derived further downstream was never looked at"
        )

    return completeness
