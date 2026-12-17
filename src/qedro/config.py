"""`qedro.yaml` — the controller, the scope, and the mapping fallback.

Five things live here, and only the first is required:

    controller:            # who the record belongs to. Art. 30(1)(a).
      name: ACME GmbH
      contact: dpo@acme.example

    domains:               # what should be in the record, whether or not
      - fraud              # anything was emitted for it. Naming a domain that
      - marketing          # produced no lineage is how the silence becomes
                           # visible instead of invisible.

    defaults:              # what every job gets that nothing lower sets (#50);
      legal_basis: legitimate-interest  # `domains:` written as a mapping, each
                           # name to its own, sets a domain's

    jobs:                  # the fallback, for pipelines that emit no facet
      "cordata.fraud/*":
        purpose: fraud-detection
        legal_basis: legitimate-interest
      "cordata.funds/*":   # or: not an activity of this record at all (#65)
        out_of_scope: fund prices and figures, no personal data

    platforms:             # what a diagram box prints for an integration or a
      lakehouse: Corp lake # namespace scheme it does not know (#39), and
      glue:                # optionally its kind, for the icon; see
        label: AWS Glue    # `qedro.stack` for the defaults and the kinds
        kind: database

`vocabulary:` and `references:` name other documents to load in place of the shipped
ones: the terms a value may take, and what each field answers in the regulation (#48).

**The mapping is a fallback and is treated as one.** A purpose read from this
file is an assertion by whoever wrote the file; a purpose read from an emitted
facet is evidence produced by the thing that ran. The projection keeps the two
apart all the way to the output, and any use of this file withholds the
tombstone. That is not a limitation to be engineered away — it is the file
being honest about what it is.

A field comes from the lowest level that sets it: a job's rule, then its
domain's default, then the organisation's. Each is an assertion all the same,
and the record names the level, so a reviewer sees how general it was.

Patterns are fnmatch, tried against ``namespace/name`` first and then the bare
name, with **first match in file order winning**. Order in the document is the
order in the file, because every format :mod:`qedro.document` reads preserves
it; that is deliberate, so a reader can resolve a job by reading down the page
rather than by working out a specificity rule.

The file is called `qedro.yaml` throughout the documentation, but **YAML, JSON
and TOML are all read** — see :mod:`qedro.document`. Nothing here depends on
which was chosen.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from . import document
from .errors import ConfigError

#: Looked for in the working directory when `--config` is not given, with any
#: suffix :mod:`qedro.document` understands. Absent is not an error: a run
#: against pipelines that all emit the facet needs no mapping at all, and that
#: is the case worth making easy.
STEM = "qedro"

#: What a `jobs:` entry may declare. Anything else is a typo the user wants to
#: hear about rather than a silently ignored key.
RULE_KEYS = frozenset(
    {"purpose", "legal_basis", "domain", "recipients", "security_measures", "out_of_scope"}
)

#: What an out-of-scope rule may not also say: each describes the job as an
#: activity of this record, which the rule says it is not.
NOT_WITH_OUT_OF_SCOPE = ("purpose", "legal_basis", "recipients", "security_measures")

#: What the organisation (`defaults:`) and a domain (`domains: {name: …}`) may set
#: for the jobs below them (#50). Not `domain`, which is what places a job under a
#: domain's defaults, and not `out_of_scope`, which is said of a job, never of all.
DEFAULT_KEYS = ("purpose", "legal_basis", "recipients", "security_measures")

#: The levels a mapped value can be stated at, lowest first: a rule for a system's
#: jobs, a domain's default, the organisation's default. The lowest that sets a
#: field supplies it (#50).
SYSTEM, DOMAIN, ORGANISATION = "system", "domain", "organisation"
LEVELS = (SYSTEM, DOMAIN, ORGANISATION)


#: The units a period in qedro.yaml is written in, such as `6 months` (#52).
PERIOD_UNITS = ("day", "week", "month", "year")
_PERIOD = re.compile(r"^\s*(\d+)\s*(day|week|month|year)s?\s*$")


@dataclass(frozen=True)
class Period:
    """A length of time as qedro.yaml writes it: `30 days`, `6 months`, `1 year`.

    Months and years count on the calendar, so six months after 31 August is the
    last day of February, the way a person setting a review cycle means it."""

    count: int
    unit: str

    def after(self, day: date) -> date:
        if self.unit == "day":
            return day + timedelta(days=self.count)
        if self.unit == "week":
            return day + timedelta(weeks=self.count)
        months = self.count * (12 if self.unit == "year" else 1)
        year, month = divmod(day.month - 1 + months, 12)
        year, month = day.year + year, month + 1
        return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))

    def __str__(self) -> str:
        return f"{self.count} {self.unit}{'' if self.count == 1 else 's'}"


def period(text: str, what: str) -> Period:
    """`6 months` → `Period(6, "month")`; anything else is refused, naming *what*."""
    found = _PERIOD.match(text) if isinstance(text, str) else None
    if found is None or int(found.group(1)) == 0:
        raise ConfigError(
            f"{what} should be a length of time such as `30 days`, `12 weeks`, `6 months` "
            f"or `1 year`, not {text!r}"
        )
    return Period(int(found.group(1)), found.group(2))


#: How far ahead `qedro status` lists a review date as upcoming, unless qedro.yaml
#: sets `signoff: {review_horizon: …}` (#52).
REVIEW_HORIZON = Period(30, "day")


@dataclass(frozen=True)
class Controller:
    """Art. 30(1)(a) — the controller's identity, as written by the controller.

    Not derived from anything and not guessable. A record with no controller on
    it is not an Art. 30 record, which is why this is the one required section.
    """

    name: str
    contact: str = ""
    representative: str = ""
    dpo: str = ""
    #: Where it is written, for the explanation (#48): the config file and the
    #: line `controller:` is on, `None` where the format keeps no positions.
    #: Not part of who the controller is.
    file: str = field(default="", compare=False)
    line: int | None = field(default=None, compare=False)

    def __bool__(self) -> bool:
        return bool(self.name)


@dataclass(frozen=True)
class Rule:
    """One `jobs:` entry."""

    pattern: str
    purpose: str = ""
    legal_basis: str = ""
    domain: str = ""
    #: Art. 30(1)(d) and (g). Lineage carries neither — a recipient is who
    #: receives data outside the platform, and a security measure is an
    #: arrangement rather than an event — so these can only ever be asserted,
    #: and the record says so wherever it prints them. See cordata-tech/qedro#13.
    recipients: tuple[str, ...] = ()
    security_measures: tuple[str, ...] = ()
    #: Why a job processes no personal data, when the rule leaves it out of the
    #: record (#65). The record lists it with this reason rather than dropping
    #: it silently; empty for every other rule.
    out_of_scope: str = ""
    #: Where the rule is written, so an explanation can point at it (#48).
    #: `None` for a TOML file, whose parser keeps no positions. Not part of the
    #: rule's identity: moving a rule down a line does not change what it says.
    line: int | None = field(default=None, compare=False)

    def matches(self, namespace: str, name: str) -> bool:
        return fnmatchcase(f"{namespace}/{name}", self.pattern) or fnmatchcase(name, self.pattern)


@dataclass(frozen=True)
class Default:
    """What the organisation or one domain states for every job below it (#50).

    An assertion like any rule, whatever level states it: a value from here is
    `mapping`, never earns the mark, and is no better evidenced for being stated
    once for many jobs.
    """

    level: str
    #: The domain's name; empty for the organisation.
    name: str = ""
    purpose: str = ""
    legal_basis: str = ""
    recipients: tuple[str, ...] = ()
    security_measures: tuple[str, ...] = ()
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Stated:
    """Where in the mapping file a value is stated: the level, the rule's pattern
    or the domain's name, and the line (#50)."""

    level: str
    name: str = ""
    line: int | None = None

    def __str__(self) -> str:
        if self.level == SYSTEM:
            return f"rule `{self.name}`"
        if self.level == DOMAIN:
            return f"the `{self.name}` domain's default"
        return "the organisation's default"


@dataclass(frozen=True)
class Config:
    controller: Controller = field(default_factory=lambda: Controller(""))
    domains: tuple[str, ...] = ()
    rules: tuple[Rule, ...] = ()
    #: The organisation's defaults, `defaults:`, and each domain's, from
    #: `domains:` written as a mapping (#50). Below the rules: a rule that sets a
    #: field overrides a domain's default for it, and that one the organisation's.
    organisation: Default | None = None
    domain_defaults: Mapping[str, Default] = field(default_factory=dict)
    vocabulary: str = ""
    #: The references document: what each field answers in the regulation
    #: (#48). Empty for the shipped GDPR one.
    references: str = ""
    #: The field checks to run on each activity (#51), as a document. Empty for the
    #: set qedro ships.
    checks: str = ""
    #: Whether the person who sends a version for sign-off may also approve it
    #: (#47). On unless `signoff: {four_eyes: false}` says one person does both.
    four_eyes: bool = True
    #: The allowed-signers file a signed sign-off entry is checked against, and the
    #: revocation list beside it (#72), as `signoff:` names them, relative to this
    #: file. Empty when not set: a signed entry is then reported as not checked.
    allowed_signers: str = ""
    revoked_signers: str = ""
    #: How long an approval stands before it is due for review, when the approval
    #: sets no date of its own (#52): `signoff: {review_every: 6 months}`.
    review_every: Period | None = None
    #: How far ahead a review date is listed as upcoming.
    review_horizon: Period = REVIEW_HORIZON
    #: The review triggers to apply, as a document (#52). Empty for the set qedro ships.
    review_triggers: str = ""
    #: Labels for integrations and namespace schemes, merged over
    #: `stack.LABELS`. A label says what the events already named; it never
    #: supplies a platform the events did not.
    platforms: Mapping[str, str] = field(default_factory=dict)
    #: Kinds for those labels, keyed by label, merged over `stack.KINDS`.
    platform_kinds: Mapping[str, str] = field(default_factory=dict)
    origin: str = ""

    @property
    def present(self) -> bool:
        """Whether a config was actually found, as opposed to defaulted."""
        return bool(self.origin)

    def rule_for(self, namespace: str, name: str) -> Rule | None:
        """First match in file order, or None."""
        for rule in self.rules:
            if rule.matches(namespace, name):
                return rule
        return None

    def stated(
        self, key: str, rule: Rule | None, domain: str
    ) -> tuple[str | tuple[str, ...], Stated] | None:
        """The value of *key* the mapping file states for a job, and where: its
        rule first, then its domain's default, then the organisation's; `None`
        when none of them sets it (#50). *domain* is the job's domain as the record
        gives it, from `domain_for`.

        Field by field, so a rule that sets only a purpose leaves the legal basis
        to the domain. A list is replaced rather than added to: a rule that names
        recipients names all of them.
        """
        for source, where in self._levels(rule, domain):
            value = getattr(source, key)
            if value:
                return value, where
        return None

    def levels(self, rule: Rule | None, domain: str) -> tuple[Stated, ...]:
        """Every level that applies to a job, lowest first, whether or not it sets
        anything: so an explanation can name each one it consulted."""
        return tuple(where for _, where in self._levels(rule, domain))

    def _levels(self, rule: Rule | None, domain: str) -> list[tuple[Rule | Default, Stated]]:
        out: list[tuple[Rule | Default, Stated]] = []
        if rule is not None:
            out.append((rule, Stated(SYSTEM, rule.pattern, rule.line)))
        if (default := self.domain_defaults.get(domain)) is not None:
            out.append((default, Stated(DOMAIN, default.name, default.line)))
        if self.organisation is not None:
            out.append((self.organisation, Stated(ORGANISATION, "", self.organisation.line)))
        return out

    def domain_for(self, namespace: str, rule: Rule | None = None) -> str:
        """Which domain a job in *namespace* belongs to.

        A heuristic — the last segment, so `acme.fraud` reads as `fraud` — and
        a mapping rule's `domain:` overrides it. Kept simple and overridable
        rather than clever, because a wrong guess here silently changes which
        domains look silent.

        Lives on `Config` because more than one projection needs the same
        answer, and two projections disagreeing about which domain a job is in
        would be a bug nobody would think to look for.
        """
        if rule is not None and rule.domain:
            return rule.domain
        for separator in ("/", "."):
            if separator in namespace:
                return namespace.rsplit(separator, 1)[-1]
        return namespace

    @staticmethod
    def domain_guessed(rule: Rule | None) -> bool:
        """Whether `domain_for` guessed, rather than read a rule's `domain:`.

        An integration that names its namespace after itself — openlineage-dbt
        defaults to `dbt` — puts every job in one guessed domain, and a declared
        domain then looks silent although its jobs emitted lineage. The guess is
        not improved here; it is made visible. See cordata-tech/qedro#9.
        """
        return not (rule is not None and rule.domain)


def find(explicit: str | Path | None, *, start: Path | None = None) -> Path | None:
    """Locate a config file.

    An explicit path that does not exist is an error — the user named a file and
    meant it. An absent default is simply absent.
    """
    if explicit is not None:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"no config file at {path}")
        return path

    return document.alongside(start or Path.cwd(), STEM)


def load(path: str | Path | None) -> Config:
    """Load a config, or return an empty one when there is nothing to load."""
    if path is None:
        return Config()

    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {file}: {exc}") from None
    return parse(text, origin=str(file))


def parse(text: str, *, origin: str = "qedro.yaml") -> Config:
    """Parse a config from text. Format follows *origin*'s suffix — see
    :mod:`qedro.document`."""
    return _build(
        document.parse(text, origin=origin),
        origin=origin,
        lines=document.lines(text, origin=origin, key="jobs"),
        top=document.lines(text, origin=origin, key=None),
        domain_lines=document.lines(text, origin=origin, key="domains"),
    )


def _build(
    raw: Mapping[str, Any] | None,
    *,
    origin: str,
    lines: Mapping[str, int] | None = None,
    top: Mapping[str, int] | None = None,
    domain_lines: Mapping[str, int] | None = None,
) -> Config:
    # An empty file is a legitimate thing to commit — a placeholder somebody
    # will fill in — and is not worth an error.
    if raw is None:
        return Config(controller=Controller("", file=origin), origin=origin)

    domains, domain_defaults = _domains(raw.get("domains"), origin, domain_lines or {})
    return Config(
        controller=replace(
            _controller(raw.get("controller"), origin),
            file=origin,
            line=(top or {}).get("controller"),
        ),
        domains=domains,
        rules=_rules(raw.get("jobs"), origin, lines or {}),
        organisation=_default(
            raw.get("defaults"), ORGANISATION, "", "`defaults`", origin, (top or {}).get("defaults")
        )
        if raw.get("defaults") is not None
        else None,
        domain_defaults=domain_defaults,
        vocabulary=_str(raw.get("vocabulary")),
        references=_str(raw.get("references")),
        checks=_str(raw.get("checks")),
        four_eyes=_four_eyes(raw.get("signoff"), origin),
        allowed_signers=_signoff_file(raw.get("signoff"), "allowed_signers", origin),
        revoked_signers=_signoff_file(raw.get("signoff"), "revoked", origin),
        review_every=_signoff_period(raw.get("signoff"), "review_every", origin),
        review_horizon=_signoff_period(raw.get("signoff"), "review_horizon", origin)
        or REVIEW_HORIZON,
        review_triggers=_signoff_file(raw.get("signoff"), "review_triggers", origin),
        platforms=(platforms := _platforms(raw.get("platforms"), origin))[0],
        platform_kinds=platforms[1],
        origin=origin,
    )


def _platforms(raw: Any, origin: str) -> tuple[dict[str, str], dict[str, str]]:
    """Labels by key, and kinds by label. An entry is a label, or a mapping
    with `label` and an optional `kind` from `stack.STORAGE_KINDS` or
    `stack.RUNNER_KINDS`."""
    from .stack import RUNNER_KINDS, STORAGE_KINDS

    if raw is None:
        return {}, {}
    if not isinstance(raw, Mapping):
        raise ConfigError(
            f"`platforms` in {origin} should be a mapping of integration or scheme to a label"
        )
    labels: dict[str, str] = {}
    kinds: dict[str, str] = {}
    for key, entry in raw.items():
        label, kind = (
            (entry, None)
            if not isinstance(entry, Mapping)
            else (
                entry.get("label"),
                entry.get("kind"),
            )
        )
        if not (isinstance(key, str) and isinstance(label, str) and label.strip()):
            raise ConfigError(f"`platforms: {key}` in {origin} should be a label in words")
        labels[key.strip().lower()] = label.strip()
        if kind is not None:
            if kind not in STORAGE_KINDS + RUNNER_KINDS:
                raise ConfigError(
                    f"`platforms: {key}` in {origin} has kind {kind!r}. Allowed: "
                    f"{', '.join(STORAGE_KINDS + RUNNER_KINDS)}"
                )
            kinds[label.strip()] = kind
    return labels, kinds


def _controller(raw: Any, origin: str) -> Controller:
    if raw is None:
        return Controller("")
    if isinstance(raw, str):
        # `controller: ACME GmbH` is what people write first, and reading it as
        # the name costs nothing.
        return Controller(raw.strip())
    if not isinstance(raw, Mapping):
        raise ConfigError(f"`controller` in {origin} should be a name or a mapping")

    name = _str(raw.get("name"))
    if not name:
        raise ConfigError(f"`controller` in {origin} has no `name`")
    return Controller(
        name=name,
        contact=_str(raw.get("contact")),
        representative=_str(raw.get("representative")),
        dpo=_str(raw.get("dpo")),
    )


def _domains(
    raw: Any, origin: str, lines: Mapping[str, int]
) -> tuple[tuple[str, ...], dict[str, Default]]:
    """The domains in scope, and the defaults any of them sets (#50).

    A list names the domains; a mapping names them as its keys, each with the
    defaults for its jobs, or nothing (`marketing:`) for a domain that sets none.
    """
    if raw is None:
        return (), {}
    if isinstance(raw, str):
        return (raw.strip(),), {}
    if isinstance(raw, list):
        return tuple(d.strip() for d in raw if isinstance(d, str) and d.strip()), {}
    if not isinstance(raw, Mapping):
        raise ConfigError(
            f"`domains` in {origin} should be a list of names, or a mapping of each "
            "name to its defaults"
        )
    names: list[str] = []
    defaults: dict[str, Default] = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"`domains` in {origin} has an entry with no name")
        names.append(name.strip())
        if spec is not None:
            defaults[name.strip()] = _default(
                spec, DOMAIN, name.strip(), f"`domains: {name}`", origin, lines.get(name)
            )
    return tuple(names), defaults


def _default(raw: Any, level: str, name: str, what: str, origin: str, line: int | None) -> Default:
    """`defaults:` or one domain's entry: the fields every job below it gets."""
    if not isinstance(raw, Mapping):
        raise ConfigError(
            f"{what} in {origin} should be a mapping of {', '.join(DEFAULT_KEYS)} to values"
        )
    unknown = sorted(set(raw) - set(DEFAULT_KEYS))
    if unknown:
        said = {
            "domain": "a job's domain is set by its rule under `jobs:`",
            "out_of_scope": "leaving a job out is said of that job, under `jobs:`",
        }
        why = "; ".join(said[k] for k in unknown if k in said)
        raise ConfigError(
            f"{what} in {origin} has unknown keys: {', '.join(unknown)}. "
            f"Allowed: {', '.join(DEFAULT_KEYS)}" + (f" ({why})" if why else "")
        )
    return Default(
        level=level,
        name=name,
        purpose=_str(raw.get("purpose")),
        legal_basis=_str(raw.get("legal_basis")),
        recipients=_list(raw.get("recipients"), f"`recipients` in {what} in {origin}"),
        security_measures=_list(
            raw.get("security_measures"), f"`security_measures` in {what} in {origin}"
        ),
        line=line,
    )


def _rules(raw: Any, origin: str, lines: Mapping[str, int]) -> tuple[Rule, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise ConfigError(f"`jobs` in {origin} should be a mapping of pattern to fields")

    rules = []
    for pattern, spec in raw.items():
        if not isinstance(pattern, str):
            continue
        if not isinstance(spec, Mapping):
            raise ConfigError(f"`jobs: {pattern}` in {origin} should be a mapping")

        unknown = sorted(set(spec) - RULE_KEYS)
        if unknown:
            raise ConfigError(
                f"`jobs: {pattern}` in {origin} has unknown keys: {', '.join(unknown)}. "
                f"Allowed: {', '.join(sorted(RULE_KEYS))}"
            )

        out_of_scope = spec.get("out_of_scope")
        if "out_of_scope" in spec:
            if not isinstance(out_of_scope, str) or not out_of_scope.strip():
                raise ConfigError(
                    f"`out_of_scope` for `jobs: {pattern}` in {origin} should say why the "
                    "job processes no personal data, such as `fund prices, no personal data`"
                )
            also = [key for key in NOT_WITH_OUT_OF_SCOPE if key in spec]
            if also:
                raise ConfigError(
                    f"`out_of_scope` cannot also have {', '.join(also)} in `jobs: {pattern}` "
                    f"in {origin}: the rule leaves the job out of the record, where those "
                    "would describe it as an activity"
                )

        rules.append(
            Rule(
                pattern=pattern,
                out_of_scope=out_of_scope.strip() if isinstance(out_of_scope, str) else "",
                purpose=_str(spec.get("purpose")),
                legal_basis=_str(spec.get("legal_basis")),
                domain=_str(spec.get("domain")),
                recipients=_list(spec.get("recipients"), f"`recipients` in {origin}"),
                security_measures=_list(
                    spec.get("security_measures"), f"`security_measures` in {origin}"
                ),
                line=lines.get(pattern),
            )
        )
    return tuple(rules)


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value: Any, what: str) -> tuple[str, ...]:
    """One string or a list of them. A mapping is a mistake worth saying aloud."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(item.strip() for item in value if item.strip())
    raise ConfigError(f"{what} should be a string or a list of strings")


#: What `signoff:` may set.
SIGNOFF_KEYS = frozenset(
    {
        "four_eyes",
        "allowed_signers",
        "revoked",
        "review_every",
        "review_horizon",
        "review_triggers",
    }
)


def _four_eyes(raw: Any, origin: str) -> bool:
    """`signoff: {four_eyes: false}`, for a team where one person prepares and
    approves. Anything but a true or false is refused: a typo that silently left
    four eyes off would be the mistake this setting exists to prevent."""
    if raw is None:
        return True
    if not isinstance(raw, Mapping):
        raise ConfigError(f"`signoff` in {origin} should be a mapping, such as {{four_eyes: true}}")
    unknown = sorted(set(raw) - SIGNOFF_KEYS)
    if unknown:
        raise ConfigError(f"`signoff` in {origin} has unknown keys: {', '.join(unknown)}")
    value = raw.get("four_eyes", True)
    if not isinstance(value, bool):
        raise ConfigError(f"`signoff: four_eyes` in {origin} should be true or false")
    return value


def _signoff_file(raw: Any, key: str, origin: str) -> str:
    """`signoff: {allowed_signers: …}` or `{revoked: …}` (#72): a path, relative to
    the qedro.yaml naming it. Whether the file exists is reported where an entry is
    checked, so a record still reads when it is missing."""
    if not isinstance(raw, Mapping) or raw.get(key) is None:
        return ""
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"`signoff: {key}` in {origin} should be the path of a file")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute() and origin and Path(origin).is_file():
        path = Path(origin).parent / path
    return str(path)


def _signoff_period(raw: Any, key: str, origin: str) -> Period | None:
    """`signoff: {review_every: 6 months}` or `{review_horizon: 30 days}` (#52)."""
    if not isinstance(raw, Mapping) or raw.get(key) is None:
        return None
    return period(raw[key], f"`signoff: {key}` in {origin}")
