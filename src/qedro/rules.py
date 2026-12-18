"""What each rule and default in qedro.yaml governs, and what an edit to one reopens (#50).

`qedro rules` lists every level of the mapping file: the organisation's default, each
domain's, and each rule under `jobs:`. For each, the activities of a fresh run it
governs, which fields it supplies for them now, and, given a directory of records,
the records holding those activities and their sign-off state. `--if-changed` takes
one level and names the records an edit to it can reopen.

A level *governs* an activity when it is consulted for it: the first rule that
matches the job, the default of the job's domain, and the organisation's default.
That is wider than the fields it supplies now, deliberately: an edit can add a
field a level does not set today, and that changes the activity as surely as
changing one it does. So the records an edit can reopen are every signed record
holding an activity the level governs, and the answer errs towards naming a record
rather than missing one.

Nothing here reads a file. The CLI reads the source and the records, and hands this
module the built record and each record's file, state and jobs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from . import words
from .config import DEFAULT_KEYS, DOMAIN, ORGANISATION, SYSTEM, Config, Stated
from .errors import UsageError
from .ropa import Record

#: The sign-off states in which a record holds an approval an edit can reopen.
SIGNED = frozenset({"approved", "published"})

#: How a field is named in a sentence.
FIELDS = {
    "purpose": "purpose",
    "legal_basis": "legal basis",
    "recipients": "recipients",
    "security_measures": "security measures",
}


def ident(stated: Stated) -> str:
    """How a level is named on the command line, and in an explanation's links:
    a rule by its pattern, a domain's default as `domains.<name>`, the
    organisation's as `defaults`."""
    if stated.level == SYSTEM:
        return stated.name
    if stated.level == DOMAIN:
        return f"domains.{stated.name}"
    return "defaults"


@dataclass(frozen=True)
class Level:
    """One rule or default and what it governs in a fresh run."""

    stated: Stated
    #: A rule that leaves jobs out of the record (#65) rather than describing them.
    out_of_scope: bool = False
    #: The activities it is consulted for, in the record's order.
    governs: tuple[str, ...] = ()
    #: For each field it supplies now, the activities it supplies it for.
    supplies: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: The jobs it leaves out of the record, for an out-of-scope rule.
    leaves_out: tuple[str, ...] = ()
    #: Activities it matches whose job an earlier rule takes first, with that
    #: rule's pattern: a rule governing nothing for this reason says so.
    shadowed: tuple[tuple[str, str], ...] = ()

    @property
    def id(self) -> str:
        return ident(self.stated)

    @property
    def jobs(self) -> frozenset[str]:
        """Every job an edit to it can change: those it governs or leaves out."""
        return frozenset((*self.governs, *self.leaves_out))


@dataclass(frozen=True)
class Held:
    """A record in the directory, its sign-off state, and the jobs it holds: its
    activities and the jobs it lists as left out."""

    file: str
    state: str
    jobs: frozenset[str]


def levels(record: Record, config: Config) -> tuple[Level, ...]:
    """Every level of *config*, widest first: the organisation's default, each
    domain's in file order, then each rule in file order, with what it governs in
    *record*, a fresh run built with *config*."""
    activities = record.activities
    out: list[Level] = []
    if config.organisation is not None:
        stated = Stated(ORGANISATION, "", config.organisation.line)
        out.append(_level(stated, [a.key for a in activities], activities))
    for name, default in config.domain_defaults.items():
        stated = Stated(DOMAIN, name, default.line)
        out.append(_level(stated, [a.key for a in activities if a.domain == name], activities))
    left = {}
    for entry in record.scope.left_out:
        left.setdefault(entry.pattern, []).append(entry.job)
    for rule in config.rules:
        stated = Stated(SYSTEM, rule.pattern, rule.line)
        governed = [a.key for a in activities if a.rule == rule]
        shadowed = tuple(
            (a.key, a.rule.pattern)
            for a in activities
            if a.rule is not None and a.rule != rule and rule.matches(a.namespace, a.name)
        )
        out.append(
            _level(
                stated,
                governed,
                activities,
                out_of_scope=bool(rule.out_of_scope),
                leaves_out=tuple(left.get(rule.pattern, ())),
                shadowed=shadowed,
            )
        )
    return tuple(out)


def _level(
    stated: Stated,
    governed: Sequence[str],
    activities: Iterable,
    *,
    out_of_scope: bool = False,
    leaves_out: tuple[str, ...] = (),
    shadowed: tuple[tuple[str, str], ...] = (),
) -> Level:
    supplies: dict[str, tuple[str, ...]] = {}
    for key in DEFAULT_KEYS:
        found = tuple(a.key for a in activities if a.stated.get(key) == stated)
        if found:
            supplies[key] = found
    return Level(
        stated,
        out_of_scope=out_of_scope,
        governs=tuple(governed),
        supplies=supplies,
        leaves_out=leaves_out,
        shadowed=shadowed,
    )


def unmatched(record: Record) -> tuple[str, ...]:
    """The activities no rule matches: only defaults, if any, speak for them."""
    return tuple(a.key for a in record.activities if a.rule is None)


def find(found: Sequence[Level], name: str, origin: str = "qedro.yaml") -> Level:
    """The level *name* names, as `ident` writes it; a domain may also be named
    bare. Raises with the names there are, since a typo here would otherwise
    answer *no record reopens*."""
    for level in found:
        if name.strip() in (
            level.id,
            *([level.stated.name] if level.stated.level == DOMAIN else []),
        ):
            return level
    names = ", ".join(f"`{level.id}`" for level in found) or "none: the config has no rules"
    raise UsageError(f"{origin} has no rule or default called `{name}`. There are: {names}")


def holding(level: Level, held: Sequence[Held]) -> tuple[Held, ...]:
    """The records holding a job the level governs or leaves out, in directory order."""
    return tuple(r for r in held if r.jobs & level.jobs)


def _activities(n: int) -> str:
    return f"{n:,} {words.plural(n, 'activity', 'activities')}"


def _states(records: Sequence[Held]) -> str:
    counts: dict[str, int] = {}
    for r in records:
        counts[r.state] = counts.get(r.state, 0) + 1
    return ", ".join(f"{n} {state}" for state, n in counts.items())


def _supplied(level: Level) -> str:
    """`supplies the purpose of 2 and the security measures of 7`."""
    parts = [f"the {FIELDS[k]} of {len(jobs)}" for k, jobs in level.supplies.items()]
    return f"supplies {_joined(parts)}" if parts else "supplies nothing now"


def _named(level: Level) -> str:
    at = f" (line {level.stated.line})" if level.stated.line else ""
    return f"{level.stated}{at}"


def text(
    found: Sequence[Level],
    record: Record,
    *,
    origin: str,
    held: Sequence[Held] | None,
) -> list[str]:
    """The overview: each level, what it governs and supplies, and with *held* the
    records holding its activities."""
    if not found:
        return [f"  {origin} has no rules and no defaults: nothing in it governs an activity"]
    out = [
        f"Rules and defaults in {origin}, over {_activities(len(record.activities))}",
        "",
    ]
    for level in found:
        out.append(f"  {_named(level)}" + (", out of scope" if level.out_of_scope else ""))
        if level.out_of_scope:
            n = len(level.leaves_out)
            out.append(f"    leaves out {words.count(n, 'job')}" if n else "    leaves out no job")
        elif level.governs:
            n = len(level.governs)
            out.append(f"    governs {_activities(n)}; {_supplied(level)}")
        elif level.shadowed:
            first = ", ".join(sorted({f"`{by}`" for _, by in level.shadowed}))
            out.append(
                f"    governs no activity: every job it matches takes an earlier rule first, {first}"
            )
        else:
            out.append("    governs no activity: it matches no job in the source")
        if held is not None and level.jobs:
            records = holding(level, held)
            out.append(
                f"    in {words.count(len(records), 'record')}: {_states(records)}"
                if records
                else "    in no record in the directory"
            )
    alone = unmatched(record)
    if alone:
        out += ["", f"  no rule matches {_activities(len(alone))}: "
                + ", ".join(alone)]  # fmt: skip
    return out


def if_changed(level: Level, *, origin: str, held: Sequence[Held] | None) -> list[str]:
    """What an edit to *level* can change: its activities, what it supplies now,
    and the records an edit can reopen."""
    jobs = sorted(level.jobs)
    if not jobs:
        said = f"An edit to {_named(level)} in {origin} changes no activity in the source"
        return [f"{said}: it governs none."]
    # A rule leaving jobs out changes whether they are activities at all.
    what = words.count(len(jobs), "job") if level.out_of_scope else _activities(len(jobs))
    out = [
        f"An edit to {_named(level)} in {origin} can change {what}:",
        *[f"  {job}" for job in jobs],
    ]
    # The fields it supplies, grouped by the activities they are supplied for, so the
    # same list of activities is named once.
    by_jobs: dict[tuple[str, ...], list[str]] = {}
    for key, supplied in level.supplies.items():
        by_jobs.setdefault(supplied, []).append(f"the {FIELDS[key]}")
    for supplied, fields in by_jobs.items():
        out.append(f"It supplies {_joined(fields)} of {', '.join(supplied)} now.")
    if held is None:
        out.append("Name the records it can reopen with --records DIR.")
        return out
    records = holding(level, held)
    reopens = [r for r in records if r.state in SIGNED]
    rest = [r for r in records if r.state not in SIGNED]
    out.append("")
    if reopens:
        width = max(len(r.file) for r in reopens)
        out.append(
            f"{words.count(len(reopens), 'signed record')} would reopen: an edit that changes "
            "what it states for these activities makes `qedro status --against` report "
            f"{words.plural(len(reopens), 'it', 'them')} stale."
        )
        out += [f"  {r.file:<{width}}  {r.state}" for r in reopens]
    else:
        out.append("No signed record holds them, so no approval reopens.")
    if rest:
        holds = words.plural(len(rest), "holds", "hold")
        out.append(
            f"{words.count(len(rest), 'record')} not yet approved also {holds} them: "
            + ", ".join(f"{r.file} ({r.state})" for r in rest)
        )
    return out


def _joined(parts: Sequence[str]) -> str:
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def to_json(
    found: Sequence[Level],
    record: Record,
    *,
    origin: str,
    held: Sequence[Held] | None,
    changed: Level | None,
) -> dict[str, object]:
    """The same, for a reader such as the console: every level, each with its
    activities and, with a directory, its records."""

    def records(level: Level) -> list[dict[str, str]] | None:
        if held is None:
            return None
        return [{"file": r.file, "state": r.state} for r in holding(level, held)]

    def reopens(level: Level) -> list[str] | None:
        # The signed records an edit to this level can reopen, worked out here so a
        # reader shows it rather than deciding which sign-off states count.
        if held is None:
            return None
        return [r.file for r in holding(level, held) if r.state in SIGNED]

    return {
        "config": origin,
        "activities": len(record.activities),
        "levels": [
            {
                "id": level.id,
                # In the words the explanations and the text use for it.
                "describe": str(level.stated),
                "level": level.stated.level,
                "name": level.stated.name or None,
                "line": level.stated.line,
                "out_of_scope": level.out_of_scope,
                "governs": list(level.governs),
                "supplies": {k: list(v) for k, v in level.supplies.items()},
                "leaves_out": list(level.leaves_out),
                "shadowed": [{"job": job, "by": by} for job, by in level.shadowed],
                # Null without --records: not looked at, rather than none found.
                "records": records(level),
                "reopens": reopens(level),
            }
            for level in found
        ],
        "unmatched": list(unmatched(record)),
        "if_changed": (
            {
                "id": changed.id,
                "reopens": reopens(changed),
            }
            if changed is not None
            else None
        ),
    }
