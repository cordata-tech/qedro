"""The Art. 30 projection.

Turns a stream of OpenLineage events into a record of processing activities:
one activity per job, with the purpose and lawful basis that job declared, the
datasets it read and wrote, and — the part that distinguishes this from every
register maintained by hand — **where each field came from**.

That last part is the whole design. A purpose emitted as a facet by the pipeline
that ran is evidence. The same string typed into `qedro.yaml` is an assertion.
Both are useful and they are not the same thing, so :class:`Sourced` carries the
value and its :class:`Provenance` together and nothing downstream can print one
without the other being available. The tombstone falls out of that rather than
being decided separately.

Two things this module is careful not to do:

**It does not reject evidence.** A legal basis outside the vocabulary is
reported and flagged, never dropped. Refusing to read what an emitter actually
sent would hide the finding that matters.

**It does not claim to be the whole record.** Art. 30 covers every processing
activity a controller runs, and pipelines are a subset of that. :class:`Scope`
exists to say so on every run — see cordata-tech/qedro#3.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from . import german, scope, words
from . import references as references_module
from . import stack as stack_module
from .config import DEFAULT_KEYS, SYSTEM, Config, Controller, Rule, Stated
from .events import Event
from .german import DE, EN, say
from .mark import Completeness
from .references import References
from .signoff import Standing
from .sources import ReadReport, in_order, read_facts
from .stack import Stack
from .tagexport import ExportedTag, TagExport
from .vocabulary import Vocabulary

if TYPE_CHECKING:  # declared.py builds on Provenance and Sourced from here
    from .declared import Declared

#: The job facet the Art. 30 fields travel in. Published as a spec in
#: `schemas/openlineage-art30-processing-facet.json`.
FACET = "processing"

#: The items Art. 30(1) GDPR lists for a controller's record, in its order, and
#: the ones this record has a field for. Data rather than a sentence, so v0.3
#: changes which letters are covered instead of rewriting the scope line. The
#: legal basis the record also prints is not one of the seven. See
#: cordata-tech/qedro#12.
ART30_ITEMS: tuple[tuple[str, str], ...] = (
    ("a", "the controller"),
    ("b", "the purposes"),
    ("c", "categories of data subjects and of personal data"),
    ("d", "categories of recipients"),
    ("e", "transfers to third countries"),
    ("f", "time limits for erasure"),
    ("g", "security measures"),
)
ART30_COVERED = frozenset({"a", "b", "c", "d", "e", "f", "g"})

#: What a count on the scope's `reported` line stands for, where that is
#: narrower than the item it is counted under. Residency is counted under (e):
#: it says where the data sits, which bears on a transfer to a third country
#: without saying whether one happened, and naming the item bare read as if it did.
ART30_REPORTED_AS: Mapping[str, str] = {
    "e": "residency reported, not whether data went to a third country",
}

#: The same items in the regulation's own German words, as the scope statement names them
#: after "Felder für" (#107), and :data:`ART30_REPORTED_AS` in German.
ART30_ITEMS_DE: Mapping[str, str] = {
    "a": "den Verantwortlichen",
    "b": "die Zwecke",
    "c": "Kategorien betroffener Personen und personenbezogener Daten",
    "d": "Kategorien von Empfängern",
    "e": "Übermittlungen an Drittländer",
    "f": "Fristen für die Löschung",
    "g": "technische und organisatorische Maßnahmen",
}
ART30_REPORTED_AS_DE: Mapping[str, str] = {
    "e": "Speicherort erfasst, nicht aber, ob Daten in ein Drittland gelangt sind",
}

#: Items no lineage carries, so the record can only ever hold what somebody
#: asserted about them. Named in the coverage line, because a field that can
#: never be evidenced is a different offer from one that can.
ART30_ASSERTED_ONLY = frozenset({"d", "g"})

#: Tag keys the record reads from the standard `tags` dataset facet, and which
#: Art. 30(1) item each answers. Keys a vocabulary may define that Art. 30 does
#: not ask for — `sensitivity`, `domain` — are deliberately absent: a level is
#: not a category, and a domain is a scoping key rather than a record field.
#: See cordata-tech/qedro#13.
ART30_TAG_KEYS: Mapping[str, str] = {
    "data_category": "c",
    "special_category": "c",
    "subject_type": "c",
    "residency": "e",
    "retention": "f",
}


class Provenance(StrEnum):
    """Where a field's value came from. Ordered worst-last on purpose.

    ``FACET`` is the pipeline saying what it does, in the same event that proves
    it ran. ``HISTORY`` is the table's own record of an operation, read from an
    export of its history (#82): only an erasure's instant has it. ``MAPPING`` is a human saying what a pipeline does, in a file that
    nothing verifies. ``CATALOG`` is a catalog's tag on a dataset, read from an
    export of it (#71): what the catalog held when the export was made, not what
    a run carried. Only a classification has it. ``DECLARED`` is a human saying
    what processing with no lineage at all does — weaker than a mapping, because
    a mapped job at least emitted events proving it ran. ``ABSENT`` is nobody
    having said.
    """

    FACET = "facet"
    HISTORY = "history"
    CATALOG = "catalog"
    MAPPING = "mapping"
    DECLARED = "declared"
    ABSENT = "absent"

    @property
    def evidenced(self) -> bool:
        return self is Provenance.FACET


@dataclass(frozen=True)
class Sourced:
    """A value and where it came from, kept together so neither can be used
    without the other being at hand."""

    value: str = ""
    provenance: Provenance = Provenance.ABSENT
    unrecognised: bool = False
    #: What the value rests on, so an explanation can name it and a reader can
    #: follow it there (#48): the run whose event carried the facet, or the
    #: mapping rule's pattern, or the file and line of a rule or declaration.
    #: Not part of the value's identity — the same purpose from another run is
    #: the same purpose.
    run: str = field(default="", compare=False)
    rule: str = field(default="", compare=False)
    file: str = field(default="", compare=False)
    line: int | None = field(default=None, compare=False)
    #: For a value a job no longer emits but emitted earlier in the window, the
    #: last run that did (#66), so the explanation does not say it never emitted
    #: one. Not in the JSON, so not in what a sign-off covers.
    last_emitted: str = field(default="", compare=False)
    #: For a mapped value, the level that states it: a rule, a domain's default or
    #: the organisation's (#50). `None` for every other provenance.
    stated: Stated | None = field(default=None, compare=False)

    def __bool__(self) -> bool:
        return bool(self.value)

    @property
    def evidenced(self) -> bool:
        return self.provenance.evidenced and bool(self.value)


@dataclass(frozen=True)
class Classification:
    """One classification value, and the datasets that carried it.

    Which side carried it is kept, because *reads health data* and *writes
    health data* are different claims about the same activity. See
    cordata-tech/qedro#13.
    """

    key: str
    value: str
    provenance: Provenance = Provenance.FACET
    unrecognised: bool = False
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    #: Jobs whose events declared this value on a dataset this activity touched,
    #: when none of this activity's own events carried it. Empty when the
    #: activity's own events say it. Named in the output, so a value that is in
    #: the record because another job tagged the dataset reads as exactly that
    #: (#32).
    declared_by: tuple[str, ...] = ()
    #: The tag export the value was read from, when its provenance is
    #: ``CATALOG``; empty otherwise (#71).
    source: str = ""

    @property
    def item(self) -> str:
        """The Art. 30(1) item this answers."""
        return ART30_TAG_KEYS.get(self.key, "")


@dataclass(frozen=True)
class Activity:
    """One processing activity — one job, across every event that named it."""

    namespace: str
    name: str
    domain: str
    purpose: Sourced
    legal_basis: Sourced
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    runs: int = 0
    events: int = 0
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    #: False when a mapping rule's `domain:` named the domain. See #9.
    domain_guessed: bool = True
    #: Classification the datasets this activity touched carried, and the
    #: datasets that carried none. Unclassified is kept because *nobody
    #: classified this table* and *this table holds no personal data* are
    #: different answers, and only the first is what an absent facet means.
    classification: tuple[Classification, ...] = ()
    unclassified: tuple[str, ...] = ()
    #: Art. 30(1)(d) and (g), from a mapping rule. Never evidenced, because
    #: nothing emits either.
    recipients: tuple[str, ...] = ()
    security_measures: tuple[str, ...] = ()
    #: What ran the job and where what it writes lives, as its events say (#39).
    stack: Stack = field(default_factory=Stack)
    #: The mapping rule that matched the job, if one did, and the file it is
    #: in: what the recipients and security measures rest on (#48).
    rule: Rule | None = field(default=None, compare=False)
    mapping: str = field(default="", compare=False)
    #: Where the mapping file states each field it supplies, `purpose`,
    #: `legal_basis`, `recipients` and `security_measures`: the job's rule, its
    #: domain's default or the organisation's (#50). A field it does not supply
    #: is not a key.
    stated: Mapping[str, Stated] = field(default_factory=dict, compare=False)
    #: Every level of the mapping file that applies to the job, lowest first,
    #: whether or not it sets anything, so an explanation names what it consulted.
    levels: tuple[Stated, ...] = field(default=(), compare=False)

    @property
    def key(self) -> str:
        return f"{self.namespace}/{self.name}"

    @property
    def evidenced(self) -> bool:
        """Both Art. 30 fields came from an emitted facet."""
        return self.purpose.evidenced and self.legal_basis.evidenced

    def classified(self, item: str) -> tuple[Classification, ...]:
        """Everything this activity reports for one Art. 30(1) item."""
        return tuple(c for c in self.classification if c.item == item)

    def values_for(self, key: str) -> tuple[str, ...]:
        return tuple(c.value for c in self.classification if c.key == key)

    def gaps(self, lang: str = EN) -> list[str]:
        """Why this activity is not fully evidenced, in a reviewer's words."""
        out = []
        # In German with the articles and pronouns each noun takes.
        fields = (
            ("purpose", self.purpose, "kein Zweck", "der Zweck", "den"),
            (
                "legal basis",
                self.legal_basis,
                "keine Rechtsgrundlage",
                "die Rechtsgrundlage",
                "die",
            ),
        )
        for label, sourced, kein, der, den in fields:
            if not sourced.value:
                out.append(say(lang, f"no {label} declared", f"{kein} deklariert"))
            elif sourced.provenance is Provenance.MAPPING:
                out.append(
                    say(
                        lang,
                        f"{label} came from the mapping file, not from an emitted facet",
                        f"{der} stammt aus der Zuordnungsdatei, nicht aus einem gesendeten Facet",
                    )
                )
            if sourced.unrecognised:
                out.append(
                    say(
                        lang,
                        f"{sourced.value!r} is not a {label} the vocabulary defines",
                        f"„{sourced.value}“ ist {kein}, {den} das Vokabular definiert",
                    )
                )
        return out


@dataclass(frozen=True)
class LeftOut:
    """A job a mapping rule left out of the record as processing no personal data (#65)."""

    job: str
    #: The rule's own words for why.
    reason: str
    #: The rule's pattern, so a reader can find it in the mapping file.
    pattern: str
    #: Classifications on datasets the job read or wrote that answer Art. 30(1)(c)
    #: and that the vocabulary does not flag `personal: false`, as
    #: `(dataset, key, value)`. Each contradicts the rule, and withholds the mark.
    personal_data: tuple[tuple[str, str, str], ...] = ()

    def contradiction(self, lang: str = EN) -> str:
        """The job and what contradicts its rule, one clause per dataset."""
        by_dataset: dict[str, list[str]] = {}
        for dataset, key, value in self.personal_data:
            by_dataset.setdefault(dataset, []).append(f"{key} {value}")
        touched = "; ".join(
            f"{words.code(dataset)} ({', '.join(tags)})" for dataset, tags in by_dataset.items()
        )
        return say(
            lang,
            f"{words.code(self.job)}, which touches {touched}",
            f"{words.code(self.job)} verwendet {touched}",
        )


@dataclass(frozen=True)
class ExportScope:
    """What a run read from a tag export, for the scope statement (#71)."""

    origin: str
    tags: int
    tables: int
    #: Tables the export names that no dataset in the events is: their tags are
    #: attached to nothing, and named so that a misspelt export is visible.
    unmatched: tuple[str, ...] = ()
    no_value: int = 0
    #: Snowflake rows passed over (#86): a table's tag repeated on each column, and
    #: tags on a table that no longer exists.
    repeated: int = 0
    gone: int = 0

    def line(self, lang: str = EN) -> str:
        """The scope's `tag export` row; `aus` builds the same sentence in German."""
        out = (
            f"{words.code(self.origin)}: {self.tags} {words.plural(self.tags, 'tag', 'tags')} on "
            f"{self.tables} {words.plural(self.tables, 'table', 'tables')}, read as what the "
            "catalog held when it was exported, not as evidence from a run"
        )
        aus = (
            f"{words.code(self.origin)}: {german.count(self.tags, 'Tag', 'Tags')} zu "
            f"{german.count(self.tables, 'Tabelle', 'Tabellen')}, gelesen als Stand des Katalogs "
            "zum Zeitpunkt des Exports, nicht als Beleg aus einem Lauf"
        )
        if self.unmatched:
            n = len(self.unmatched)
            out += (
                f"; {n} {words.plural(n, 'table names', 'tables name')} no dataset in the "
                f"events, so {words.plural(n, 'its tags are', 'their tags are')} attached to "
                f"nothing: {words.codes(self.unmatched)}"
            )
            aus += (
                f"; {german.count(n, 'Tabellenname entspricht', 'Tabellennamen entsprechen')} "
                "keinem Datensatz in den Ereignissen, daher sind "
                f"{words.plural(n, 'seine', 'ihre')} Tags keinem Datensatz zugeordnet: "
                f"{words.codes(self.unmatched)}"
            )
        if self.no_value:
            out += (
                f"; {self.no_value} {words.plural(self.no_value, 'tag has', 'tags have')} "
                "no value and cannot be matched to a term"
            )
            n = self.no_value
            aus += (
                f"; {german.count(n, 'Tag hat', 'Tags haben')} keinen Wert und "
                f"{words.plural(n, 'kann', 'können')} keinem Begriff zugeordnet werden"
            )
        if self.repeated:
            out += (
                f"; {self.repeated} {words.plural(self.repeated, 'row repeats', 'rows repeat')} "
                "a table's tag on one of its columns (`INHERITED`), so "
                f"{words.plural(self.repeated, 'it is', 'they are')} not counted again"
            )
            n = self.repeated
            aus += (
                f"; {german.count(n, 'Zeile wiederholt', 'Zeilen wiederholen')} das Tag einer "
                "Tabelle bei einer ihrer Spalten (`INHERITED`) und "
                f"{words.plural(n, 'wird', 'werden')} daher nicht noch einmal gezählt"
            )
        if self.gone:
            out += (
                f"; {self.gone} {words.plural(self.gone, 'tag is', 'tags are')} on a table that "
                "no longer exists (`OBJECT_DELETED`), so not used"
            )
            n = self.gone
            aus += (
                f"; {german.count(n, 'Tag gehört', 'Tags gehören')} zu einer Tabelle, die nicht "
                f"mehr existiert (`OBJECT_DELETED`), und {words.plural(n, 'wird', 'werden')} "
                "daher nicht verwendet"
            )
        return say(lang, out, aus)


@dataclass(frozen=True)
class Scope(scope.Scope):
    """What the Art. 30 run looked at.

    The window, the source and the domains live in the base; what is added
    here is what *coverage* means for this projection — how many jobs, how
    many datasets, and how the provenance of their fields divided up.
    """

    jobs: int = 0
    datasets: int = 0
    namespaces: tuple[str, ...] = ()
    evidenced: int = 0
    from_mapping: int = 0
    undeclared: int = 0
    #: Activities declared with no lineage. Counted apart from everything above,
    #: which describes what was looked at — a declared activity was written
    #: down, not looked at. See cordata-tech/qedro#6.
    declared: int = 0
    #: How many activities report a value for each Art. 30(1) item the record
    #: has a field for, out of `activities`. *Has a field* and *has an answer*
    #: are different, and a scope statement that showed only the first would
    #: invite the second to be assumed. See cordata-tech/qedro#13.
    activities: int = 0
    reported: Mapping[str, int] = field(default_factory=dict)
    #: Datasets in view carrying no classification the record can use. Named,
    #: because *nobody classified it* is not *it holds no personal data*.
    unclassified: tuple[str, ...] = ()
    #: Jobs that were looked at and not listed as activities, because they are
    #: orchestration parents — see `_parents`. Named rather than counted, so the
    #: omission is itself visible. See cordata-tech/qedro#8.
    parents: tuple[str, ...] = ()
    #: Activities that read datasets and wrote none. Listed rather than dropped:
    #: Spark's schema inference and a genuine read-only job look the same in the
    #: events, and which of them is a processing activity is the reader's call.
    #: See cordata-tech/qedro#22.
    read_only: tuple[str, ...] = ()
    #: Jobs that read and wrote no datasets in the window, are no parent, and
    #: carry no processing facet or rule saying what they are — `_no_datasets`.
    #: Named rather than listed, and the mark is withheld until a rule says (#70).
    no_datasets: tuple[str, ...] = ()
    #: The tag export `--tags` named, and what of it found no dataset (#71).
    #: `None` when no export was given, so the line is not printed.
    tag_export: ExportScope | None = None
    #: Jobs a mapping rule left out as processing no personal data, with the
    #: rule's reason. Listed, as `parents` are, so the omission is visible (#65).
    left_out: tuple[LeftOut, ...] = ()

    #: Unconditional, per #3, and worded to be true whether or not anything is
    #: declared. Printing it only when nothing was declared would make it
    #: conditional; keeping the earlier wording beside declared entries would
    #: make it false. See the decision on cordata-tech/qedro#6.
    OUT_OF_VIEW = (
        "This record covers processing performed by pipelines that emit lineage, and any "
        "activities declared with no lineage. Systems that do not emit lineage — CRM, HR, "
        "ticketing, marketing tools, anything on paper — are not represented here unless "
        "they are declared, a declared activity is an assertion rather than evidence, and "
        "the absence of anything else from this record is not evidence of its absence "
        "from the organisation."
    )
    #: The same sentence in German, which is also where Lineage is explained (#107).
    OUT_OF_VIEW_DE = (
        "Dieses Verzeichnis umfasst die Verarbeitung durch Pipelines, die Lineage "
        "(Datenherkunft) senden, und alle Verarbeitungstätigkeiten, die ohne Lineage "
        "deklariert sind. Systeme, die keine Lineage senden — CRM, Personalverwaltung, "
        "Ticketsysteme, Marketing-Werkzeuge und alles auf Papier —, sind hier nicht "
        "enthalten, es sei denn, sie sind deklariert. Eine deklarierte "
        "Verarbeitungstätigkeit ist eine Angabe und kein Beleg, und wenn etwas anderes in "
        "diesem Verzeichnis fehlt, ist das kein Beleg dafür, dass es in der Organisation "
        "nicht vorhanden ist."
    )

    def out_of_view(self) -> str:
        """The standing sentence, in the language of the statement."""
        return say(self.lang, self.OUT_OF_VIEW, self.OUT_OF_VIEW_DE)

    def lines(self) -> tuple[tuple[str, str], ...]:
        lang = self.lang
        out = [
            (
                say(lang, "in view", "betrachtet"),
                say(
                    lang,
                    f"{self.jobs} jobs, {self.datasets} datasets, {self.events} events",
                    f"{german.count(self.jobs, 'Job', 'Jobs')}, "
                    f"{german.count(self.datasets, 'Datensatz', 'Datensätze')}, "
                    f"{german.count(self.events, 'Ereignis', 'Ereignisse')}",
                ),
            ),
        ]
        if self.namespaces:
            names = words.codes(self.namespaces)
            out.append((say(lang, "namespaces", "Namensräume"), say(lang, names, names)))
        out.append(
            (
                say(lang, "provenance", "Herkunft"),
                say(
                    lang,
                    f"{self.evidenced} evidenced, {self.from_mapping} from the mapping "
                    f"file, {self.undeclared} undeclared",
                    f"{german.number(self.evidenced)} belegt, {german.number(self.from_mapping)} "
                    f"aus der Zuordnungsdatei, {german.number(self.undeclared)} ohne Angabe",
                ),
            )
        )
        if self.parents:
            n = len(self.parents)
            out.append(
                (
                    say(lang, "parents", "übergeordnet"),
                    say(
                        lang,
                        f"{n} {words.plural(n, 'job', 'jobs')} not listed as "
                        f"{words.plural(n, 'an activity', 'activities')} — "
                        f"{words.plural(n, 'a parent run', 'parent runs')} with no datasets "
                        f"and no processing facet: {words.codes(self.parents)}",
                        f"{_not_listed_de(n)} — "
                        f"{words.plural(n, 'ein übergeordneter Lauf', 'übergeordnete Läufe')} "
                        f"ohne Datensätze und ohne processing-Facet: {words.codes(self.parents)}",
                    ),
                )
            )
        if self.no_datasets:
            n = len(self.no_datasets)
            out.append(
                (
                    say(lang, "no datasets", "ohne Datensätze"),
                    say(
                        lang,
                        f"{n} {words.plural(n, 'job', 'jobs')} not listed as "
                        f"{words.plural(n, 'an activity', 'activities')} — "
                        f"{words.plural(n, 'it', 'they')} read and wrote no datasets in the "
                        f"window and {words.plural(n, 'carries', 'carry')} no processing "
                        "facet or mapping rule: "
                        f"{words.codes(self.no_datasets)}",
                        f"{_not_listed_de(n)} — {words.plural(n, 'er hat', 'sie haben')} im "
                        "Zeitraum keine Datensätze gelesen oder geschrieben, und es gibt für "
                        f"{words.plural(n, 'ihn', 'sie')} weder ein processing-Facet noch eine "
                        f"Regel in der Zuordnungsdatei: {words.codes(self.no_datasets)}",
                    ),
                )
            )
        if self.left_out:
            n = len(self.left_out)
            # One clause per reason, in the rule's own words, each naming its jobs.
            by_reason: dict[str, list[str]] = {}
            for left in self.left_out:
                by_reason.setdefault(left.reason, []).append(left.job)
            out.append(
                (
                    say(lang, "left out", "ausgelassen"),
                    say(
                        lang,
                        f"{n} {words.plural(n, 'job', 'jobs')} not listed as "
                        f"{words.plural(n, 'an activity', 'activities')}, by a rule in the "
                        "mapping file saying "
                        + "; ".join(
                            f"{reason}: {words.codes(jobs)}" for reason, jobs in by_reason.items()
                        ),
                        f"{_not_listed_de(n)}, nach einer Regel in der Zuordnungsdatei mit der "
                        "Begründung "
                        + "; ".join(
                            f"„{reason}“: {words.codes(jobs)}" for reason, jobs in by_reason.items()
                        ),
                    ),
                )
            )
        if self.reported:
            named = {**dict(ART30_ITEMS), **ART30_REPORTED_AS}
            benannt = {**ART30_ITEMS_DE, **ART30_REPORTED_AS_DE}
            out.append(
                (
                    # Thirteen characters is what the label column holds, and
                    # `reported` says what the counts are: how many activities
                    # have a value, not how many could have one.
                    say(lang, "reported", "erfasst"),
                    say(
                        lang,
                        ", ".join(
                            f"({letter}) {named[letter]}: {count} of {self.activities} "
                            f"{words.plural(self.activities, 'activity', 'activities')}"
                            for letter, count in sorted(self.reported.items())
                        ),
                        "; ".join(
                            f"({letter}) {benannt[letter]}: {german.number(count)} von "
                            f"{_activities_de(self.activities)}"
                            for letter, count in sorted(self.reported.items())
                        ),
                    ),
                )
            )
        if self.unclassified:
            n = len(self.unclassified)
            out.append(
                (
                    say(lang, "unclassified", "nicht klassifiziert"),
                    say(
                        lang,
                        f"{n} of {self.datasets} "
                        f"{words.plural(self.datasets, 'dataset', 'datasets')} "
                        f"{words.plural(n, 'carries', 'carry')} "
                        f"no classification the record can use: "
                        f"{words.codes(self.unclassified)}",
                        f"{german.number(n)} von "
                        f"{german.count(self.datasets, 'Datensatz', 'Datensätzen')} "
                        f"{words.plural(n, 'trägt', 'tragen')} keine Klassifizierung, die das "
                        f"Verzeichnis verwenden kann: {words.codes(self.unclassified)}",
                    ),
                )
            )
        if self.read_only:
            n = len(self.read_only)
            out.append(
                (
                    say(lang, "read only", "nur gelesen"),
                    say(
                        lang,
                        f"{n} {words.plural(n, 'activity', 'activities')} read datasets "
                        f"and wrote none: {words.codes(self.read_only)}",
                        f"{_activities_de(n)} {words.plural(n, 'hat', 'haben')} Datensätze gelesen "
                        f"und keine geschrieben: {words.codes(self.read_only)}",
                    ),
                )
            )
        if self.tag_export is not None:
            out.append((say(lang, "tag export", "Tag-Export"), self.tag_export.line(lang)))
        if self.declared:
            out.append(
                (
                    say(lang, "declared", "deklariert"),
                    say(
                        lang,
                        f"{self.declared} {words.plural(self.declared, 'activity', 'activities')} "
                        "declared with no lineage",
                        f"{_activities_de(self.declared)} ohne Lineage deklariert",
                    ),
                )
            )
        # On every run, including one that earns the mark: the mark says the
        # record stands on evidence, and this says what the record has room for.
        # A reason to withhold would fire on every run until v0.3. See #12.
        out.append((say(lang, "Art. 30(1)", "Art. 30 Abs. 1"), art30_coverage(lang)))
        return tuple(out)


def _activities_de(n: int) -> str:
    """`1 Verarbeitungstätigkeit`, `7 Verarbeitungstätigkeiten`, the same in every case."""
    return german.count(n, "Verarbeitungstätigkeit", "Verarbeitungstätigkeiten")


def _not_listed_de(n: int) -> str:
    """How the German rows about jobs that are not listed as activities begin."""
    return (
        f"{german.count(n, 'Job', 'Jobs')} nicht als "
        f"{words.plural(n, 'Verarbeitungstätigkeit', 'Verarbeitungstätigkeiten')} aufgeführt"
    )


def art30_coverage(lang: str = EN) -> str:
    """Which Art. 30(1) items the record has fields for, as a fact about the record.

    Deliberately not a judgement of whether the record is sufficient, and not
    advice on what a controller should add: that would be a legal
    interpretation, which a lawyer signs off and a CLI does not.

    *Has a field* is not *has an answer*, and for two items it is not even *can
    be evidenced*: nothing emits recipients or security measures, so those can
    only carry what somebody asserted. The line says so rather than letting a
    reader assume the whole record stands on the same footing.
    """
    covered = [f"({k}) {what}" for k, what in ART30_ITEMS if k in ART30_COVERED]
    missing = [f"({k}) {what}" for k, what in ART30_ITEMS if k not in ART30_COVERED]
    asserted = [f"({k})" for k, _ in ART30_ITEMS if k in ART30_ASSERTED_ONLY]
    text = f"this record has fields for {_join(covered)}"
    if missing:
        text += f", and none for {_join(missing)}"
    if asserted:
        text += (
            f" — {_join(asserted)} can only be declared, because no lineage carries "
            "either and nothing here evidences them"
        )
    felder = [f"({k}) {was}" for k, was in ART30_ITEMS_DE.items() if k in ART30_COVERED]
    fehlend = [f"({k}) {was}" for k, was in ART30_ITEMS_DE.items() if k not in ART30_COVERED]
    satz = f"dieses Verzeichnis hat Felder für {_join(felder, 'und')}"
    if fehlend:
        satz += f" und keine für {_join(fehlend, 'und')}"
    if asserted:
        satz += (
            f" — {_join(asserted, 'und')} können nur deklariert werden, weil Lineage keines von "
            "beiden enthält und sie hier durch nichts belegt sind"
        )
    return say(lang, text, satz)


def _join(items: list[str], conjunction: str = "and") -> str:
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} {conjunction} {items[-1]}"


@dataclass
class Record:
    """The Art. 30 record: a controller, the activities, and the scope."""

    controller: Controller
    activities: tuple[Activity, ...] = ()
    scope: Scope = field(default_factory=Scope)
    completeness: Completeness = field(default_factory=Completeness)
    vocabulary: str = ""
    #: The document itself, for the JSON-LD, which writes what each value is called in a
    #: shared vocabulary (#94). None for a record built by hand.
    terms: Vocabulary | None = field(default=None, compare=False, repr=False)
    generated_from: str = ""
    #: Processing that emits no lineage, as somebody declared it. Kept out of
    #: `activities` so nothing that iterates over those — counts, domains, the
    #: deployer view's use cases — can take a declared entry for an evidenced one.
    declared: tuple[Declared, ...] = ()
    #: Where each dataset in view lives, as label and kind, "" where nothing
    #: said (#39). For a console drawing a dataset's icon beside its name.
    stores: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    #: A person's sign-off, attached by `--signoff` (#40). Printed beside the
    #: verdict and never read by it: a signature is not evidence.
    signoff: Standing | None = None
    #: The name of the file the record is written to, set by `--out` and by
    #: `qedro status --regenerate`, so its JSON can say which record a regenerated
    #: version would replace (#99). None when it is printed instead.
    file: str | None = None
    #: Each field against the approvals of single fields, attached by `--signoff`
    #: with the sign-off (#41). Never read by the verdict: an approval is not evidence.
    field_review: Any = None
    #: What each field answers in the regulation, for the explanations (#48).
    references: References = field(default_factory=References)
    #: The field checks run on each activity (#51), or `None`. Printed apart from the
    #: verdict and never read by it: a check is not evidence.
    checks: Any = None
    #: The language of the sentences qedro wrote in it: English, or German for the second
    #: build `--lang de` makes to write the German file beside the record (#107).
    lang: str = EN

    @property
    def complete(self) -> bool:
        return self.completeness.complete

    def by_legal_basis(self) -> dict[str, list[Activity]]:
        out: dict[str, list[Activity]] = {}
        for activity in self.activities:
            out.setdefault(activity.legal_basis.value or "not declared", []).append(activity)
        return out


def build(
    events: Iterable[Event],
    *,
    config: Config,
    vocabulary: Vocabulary,
    report: ReadReport | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    declared: Sequence[Declared] = (),
    references: References | None = None,
    tags: TagExport | None = None,
    lang: str = EN,
) -> Record:
    """Project events into an Art. 30 record, with any declared activities beside it.

    *references* says what each field answers; the GDPR's ship as the default.
    *tags* is a catalog's tag export, which classifies a dataset where no event
    did, as an assertion (#71). *lang* is the language of the sentences in the record. It
    changes none of the conditions they depend on, so the record says the same in both and
    earns the mark in both or in neither (#107).
    """
    references = references if references is not None else references_module.load()
    if lang == DE:
        references = references_module.in_german(references)
    events = in_order(events)
    grouped: dict[str, list[Event]] = {}
    for event in events:
        grouped.setdefault(event.job.key, []).append(event)

    parents = _parents(grouped)
    no_datasets = _no_datasets(grouped, config, parents)
    tagged = _tags_in_view(events)
    exported = _exported(grouped, tags)
    labels = stack_module.labels(config.platforms)
    kinds = stack_module.kinds(config.platform_kinds)
    every_job = [
        _activity(
            job_events,
            config=config,
            vocabulary=vocabulary,
            tagged=tagged,
            exported=exported,
            export_origin=tags.origin if tags else "",
            stack=stack_module.of_job(job_events, labels, kinds),
        )
        for key, job_events in sorted(grouped.items())
        if key not in parents and key not in no_datasets
    ]
    # A job a rule leaves out is still built, so what its datasets carry can be
    # checked against the rule's claim, and then kept out of the activities (#65).
    activities = tuple(a for a in every_job if not (a.rule and a.rule.out_of_scope))
    left_out = tuple(_left_out(a, vocabulary) for a in every_job if a.rule and a.rule.out_of_scope)
    every = [e for job_events in grouped.values() for e in job_events]
    in_view = sorted({d for a in activities for d in (*a.inputs, *a.outputs)})
    stores = {
        key: (where, kinds.get(where, ""))
        for key in in_view
        for where in (stack_module.where(every, key, labels),)
    }

    scope = _scope(
        activities,
        config=config,
        report=report,
        since=since,
        until=until,
        declared=len(declared),
        parents={key: grouped[key] for key in (*parents, *no_datasets)},
        left_out={a.key: a for a in every_job if a.rule and a.rule.out_of_scope},
    )
    scope = replace(
        scope,
        lang=lang,
        # Counted and timed with the parents above, and named apart from them.
        parents=parents,
        no_datasets=no_datasets,
        tag_export=_export_scope(grouped, tags),
        left_out=left_out,
        # Left-out jobs included: their domain produced lineage, whatever the
        # record lists.
        read=read_facts(report, every, domains=_domain_events(every_job, config)),
    )
    completeness = _completeness(
        activities,
        controller=config.controller,
        scope=scope,
        report=report,
        declared=len(declared),
    )

    return Record(
        controller=config.controller,
        activities=activities,
        scope=scope,
        completeness=completeness,
        vocabulary=vocabulary.name,
        terms=vocabulary,
        generated_from=report.origin if report else "",
        declared=tuple(declared),
        stores=stores,
        references=references,
        lang=lang,
    )


def _activity(
    events: Sequence[Event],
    *,
    config: Config,
    vocabulary: Vocabulary,
    tagged: Mapping[str, Mapping[tuple[str, str], frozenset[str]]] | None = None,
    exported: Mapping[str, tuple[ExportedTag, ...]] | None = None,
    export_origin: str = "",
    stack: Stack | None = None,
) -> Activity:
    first = events[0]
    rule = config.rule_for(first.job.namespace, first.job.name)
    domain = config.domain_for(first.job.namespace, rule)
    # A rule that leaves the job out says nothing else about it, and no default
    # describes a job that is not an activity of the record (#65).
    mapped = {
        key: found
        for key in DEFAULT_KEYS
        if not (rule and rule.out_of_scope) and (found := config.stated(key, rule, domain))
    }

    facet, carrier, stopped = _declaration(events)
    purpose = _sourced(
        "purpose",
        facet,
        mapped.get("purpose"),
        vocabulary,
        carrier.run.run_id,
        config.origin,
        stopped,
    )
    legal_basis = _sourced(
        "legal_basis",
        facet,
        mapped.get("legal_basis"),
        vocabulary,
        carrier.run.run_id,
        config.origin,
        stopped,
    )
    recipients = mapped.get("recipients")
    security_measures = mapped.get("security_measures")
    # Where each field the mapping file supplies is stated. A purpose or legal
    # basis an emitted facet supplied is not, though a rule states one too.
    stated = {
        key: where for key, (_, where) in mapped.items() if key not in ("purpose", "legal_basis")
    } | {
        key: s.stated for key, s in (("purpose", purpose), ("legal_basis", legal_basis)) if s.stated
    }

    times = [e.event_time for e in events if e.event_time is not None]
    runs = {e.run.run_id for e in events if e.run.run_id}
    inputs = {d.key for e in events for d in e.inputs}
    outputs = {d.key for e in events for d in e.outputs}

    classification, unclassified = _classification(
        events,
        vocabulary,
        tagged=tagged or {},
        job=first.job.key,
        exported=exported or {},
        export_origin=export_origin,
    )

    return Activity(
        namespace=first.job.namespace,
        name=first.job.name,
        classification=classification,
        unclassified=unclassified,
        recipients=tuple(recipients[0]) if recipients else (),
        security_measures=tuple(security_measures[0]) if security_measures else (),
        domain=domain,
        domain_guessed=config.domain_guessed(rule),
        purpose=purpose,
        legal_basis=legal_basis,
        inputs=tuple(sorted(inputs)),
        outputs=tuple(sorted(outputs)),
        runs=len(runs),
        events=len(events),
        first_seen=min(times) if times else None,
        last_seen=max(times) if times else None,
        stack=stack or Stack(),
        rule=rule,
        mapping=config.origin,
        stated=stated,
        levels=config.levels(rule, domain),
    )


def _exported(
    grouped: Mapping[str, Sequence[Event]], tags: TagExport | None
) -> dict[str, tuple[ExportedTag, ...]]:
    """The export's tags for each dataset in the events that it names (#71)."""
    if tags is None:
        return {}
    keys = {d.key for evs in grouped.values() for e in evs for d in (*e.inputs, *e.outputs)}
    return {key: found for key in sorted(keys) if (found := tags.on(key))}


def _export_scope(
    grouped: Mapping[str, Sequence[Event]], tags: TagExport | None
) -> ExportScope | None:
    if tags is None:
        return None
    keys = {d.key for evs in grouped.values() for e in evs for d in (*e.inputs, *e.outputs)}
    return ExportScope(
        origin=tags.origin,
        tags=len(tags.tags),
        tables=len(tags.tables),
        unmatched=tags.unmatched(keys),
        no_value=tags.no_value,
        repeated=tags.repeated,
        gone=tags.gone,
    )


def _tags_in_view(events: Iterable[Event]) -> dict[str, dict[tuple[str, str], frozenset[str]]]:
    """Every Art. 30 tag each dataset carries anywhere in the window, and which jobs said so.

    Built once per record, so that an activity can be told what its datasets
    carry in events other than its own (#32).
    """
    out: dict[str, dict[tuple[str, str], set[str]]] = {}
    for event in events:
        for dataset in (*event.inputs, *event.outputs):
            for tag in dataset.tags():
                if tag.key in ART30_TAG_KEYS:
                    out.setdefault(dataset.key, {}).setdefault((tag.key, tag.value), set()).add(
                        event.job.key
                    )
    return {key: {kv: frozenset(jobs) for kv, jobs in tags.items()} for key, tags in out.items()}


def _classification(
    events: Sequence[Event],
    vocabulary: Vocabulary,
    *,
    tagged: Mapping[str, Mapping[tuple[str, str], frozenset[str]]],
    job: str,
    exported: Mapping[str, tuple[ExportedTag, ...]] | None = None,
    export_origin: str = "",
) -> tuple[tuple[Classification, ...], tuple[str, ...]]:
    """What the datasets an activity touched say about the data, from the facet.

    Only the standard `tags` dataset facet is read, and only the keys Art. 30
    asks for. A dataset carrying tags the record cannot use counts as
    unclassified for this purpose, because *classified as something else* still
    leaves the record without an answer — and saying otherwise would turn a
    `sensitivity` tag into a claim about categories of personal data.

    **A dataset's own tags reach every activity that touched it in the window**
    (#32). `tags` is a dataset facet, true whoever is looking, and an activity
    that reads a customer table processes customer data whether or not its own
    event repeated the tag. Without this, a job's `.validate` step reading the
    output it had just tagged reported that output as unclassified, and the
    scope line called five datasets unclassified while the activity lines said
    three were classified. A value that reaches an activity only from another
    job's event names that job, in `declared_by`.

    **A classification is never carried from one dataset to another.** What an
    activity wrote is the controller's declaration about its own output; a
    source it read belongs to somebody else, and asserting a category for it
    from its output would invent evidence nobody produced. See
    cordata-tech/pipeline-runtime#3. Only tags some event put on the dataset
    itself are used.

    **A tag export answers only what no event did** (#71). For each dataset, a
    key some event tagged it with is the event's to answer; the export's tags
    for every other key arrive as ``CATALOG``, apart from the facet's, naming
    the export they came from.
    """
    found: dict[tuple[str, str], dict[str, set[str]]] = {}
    own: set[tuple[str, str]] = set()
    own_on: dict[str, set[tuple[str, str]]] = {}
    sides_of: dict[str, set[str]] = {}

    for event in events:
        for dataset, side in [(d, "reads") for d in event.inputs] + [
            (d, "writes") for d in event.outputs
        ]:
            sides_of.setdefault(dataset.key, set()).add(side)
            on_this = own_on.setdefault(dataset.key, set())
            for tag in dataset.tags():
                if tag.key not in ART30_TAG_KEYS:
                    continue
                # The column a `field`-level tag names stays out of the record:
                # column names are disclosive on their own, which is why
                # SECURITY.md says the input is more sensitive than the output.
                on_this.add((tag.key, tag.value))
                own.add((tag.key, tag.value))
                sides = found.setdefault((tag.key, tag.value), {"reads": set(), "writes": set()})
                sides[side].add(dataset.key)

    # What the same datasets carry in other jobs' events.
    declared_by: dict[tuple[str, str], set[str]] = {}
    for key, sides_here in sides_of.items():
        for kv, jobs in tagged.get(key, {}).items():
            others = jobs - {job}
            if kv in own_on[key] or not others:
                continue
            own_on[key].add(kv)
            entry = found.setdefault(kv, {"reads": set(), "writes": set()})
            for side in sides_here:
                entry[side].add(key)
            declared_by.setdefault(kv, set()).update(others)

    # What a catalog's tag export says about the same datasets, for the keys no
    # event tagged them with.
    from_export: dict[tuple[str, str], dict[str, set[str]]] = {}
    for key, sides_here in sides_of.items():
        said = {k for k, _ in own_on[key]}
        for tag in (exported or {}).get(key, ()):
            if tag.key not in ART30_TAG_KEYS or tag.key in said:
                continue
            own_on[key].add((tag.key, tag.value))
            entry = from_export.setdefault((tag.key, tag.value), {"reads": set(), "writes": set()})
            for side in sides_here:
                entry[side].add(key)

    classification = tuple(
        Classification(
            key=key,
            value=value,
            provenance=Provenance.FACET,
            unrecognised=vocabulary.unrecognised(key, value),
            reads=tuple(sorted(sides["reads"])),
            writes=tuple(sorted(sides["writes"])),
            # Only when this activity's own events never said it: a value the
            # activity evidences itself is not attributed elsewhere.
            declared_by=() if (key, value) in own else tuple(sorted(declared_by[(key, value)])),
        )
        for (key, value), sides in sorted(found.items())
    ) + tuple(
        Classification(
            key=key,
            value=value,
            provenance=Provenance.CATALOG,
            unrecognised=vocabulary.unrecognised(key, value),
            reads=tuple(sorted(sides["reads"])),
            writes=tuple(sorted(sides["writes"])),
            source=export_origin,
        )
        for (key, value), sides in sorted(from_export.items())
    )
    unclassified = tuple(sorted(key for key, tags in own_on.items() if not tags))
    return classification, unclassified


def _declaration(
    events: Sequence[Event],
) -> tuple[Mapping[str, object], Event, Event | None]:
    """The `processing` facet the job's latest declaring run carried, its event, and
    for a job that has stopped declaring, the last event that carried one.

    The latest, so the record describes the job as it runs now, and a purpose
    emitted later in the window replaces the one before it (#66). A run counts by
    any of its events, since an emitter may attach the facet to COMPLETE and not
    START, and runs are ordered by their event times rather than by where they
    were read. A run that completed after the latest declaring one, carrying no
    facet, means the job stopped declaring: then there is none, and the mapping
    file or nothing supplies the value, as for a job that never declared. A run
    still in progress, or one that failed, without the facet is not taken as
    stopping, since its COMPLETE may be where the facet would have been.
    """
    runs: dict[str, list[Event]] = {}
    for index, event in enumerate(events):
        runs.setdefault(event.run.run_id or f"#{index}", []).append(event)

    def latest(run: list[Event]) -> float:
        times = [e.event_time.timestamp() for e in run if e.event_time is not None]
        return max(times, default=float("-inf"))

    def carried(run: list[Event]) -> Event | None:
        carriers = [e for e in run if e.job_facet(FACET)]
        return max(carriers, key=lambda e: latest([e])) if carriers else None

    # `sorted` is stable, so runs with equal times stay in the order `in_order` gave them.
    ordered = sorted(runs.values(), key=latest, reverse=True)
    for index, run in enumerate(ordered):
        last = carried(run)
        if last is not None:
            return last.job_facet(FACET) or {}, last, None
        if any(e.event_type == "COMPLETE" for e in run):
            earlier = (carried(r) for r in ordered[index + 1 :])
            return {}, events[0], next((e for e in earlier if e is not None), None)
    return {}, events[0], None


def _sourced(
    key: str,
    facet: Mapping[str, object],
    mapped: tuple[str | tuple[str, ...], Stated] | None,
    vocabulary: Vocabulary,
    run: str = "",
    origin: str = "",
    stopped: Event | None = None,
) -> Sourced:
    """Facet first, mapping second, nothing third. The order is the point.

    *mapped* is what the mapping file states for the field and where, from
    `Config.stated`: the job's rule, its domain's default or the organisation's.
    *stopped* is the last event that carried a facet, for a job that has stopped
    declaring; it is named on a mapped or absent value it emitted before."""
    emitted = facet.get(key)
    if isinstance(emitted, str) and emitted.strip():
        value = emitted.strip()
        return Sourced(value, Provenance.FACET, vocabulary.unrecognised(key, value), run=run)

    before = (stopped.job_facet(FACET) or {}).get(key) if stopped else None
    last_emitted = stopped.run.run_id if stopped and isinstance(before, str) and before else ""
    value, where = mapped if mapped is not None else ("", None)
    if where is not None and isinstance(value, str):
        return Sourced(
            value,
            Provenance.MAPPING,
            vocabulary.unrecognised(key, value),
            # The pattern of a rule; a default has none, and `stated` says which.
            rule=where.name if where.level == SYSTEM else "",
            file=origin,
            line=where.line,
            last_emitted=last_emitted,
            stated=where,
        )

    # Nothing to point at but where a rule would have been: the mapping file,
    # if there is one, so the explanation can say no rule in it matched.
    return Sourced("", Provenance.ABSENT, file=origin, last_emitted=last_emitted)


def _parents(grouped: Mapping[str, Sequence[Event]]) -> tuple[str, ...]:
    """Jobs that are orchestration parents rather than processing.

    dbt emits a job for the invocation and one per model, and each model's run
    names the invocation's run in the standard `ParentRunFacet`. Listing the
    invocation as its own Art. 30 activity adds a row that reads and writes
    nothing and can never be evidenced. See cordata-tech/qedro#8.

    A job is a parent only when all three hold:

    - a run in view names one of its runs as parent, matched on
      `ParentRunFacet.run.runId` — the emitter's own statement of the
      relationship, not a guess from the job name;
    - it read and wrote no datasets in the window, so a parent that also
      processes data stays listed;
    - it carries no `processing` facet, so a declaration made on a parent is
      never hidden by tidying the row away.

    Nothing here reads dbt's `jobType` values or its `dbt-run-` naming, so an
    Airflow DAG run or a Spark application run is treated the same way. A
    backend that drops the `parent` facet — Snowflake's external lineage does —
    leaves the invocation a job with no datasets, which `_no_datasets` names
    and which withholds the mark until a rule says what it is (#70).
    """
    parent_runs: set[str] = set()
    for job_events in grouped.values():
        for event in job_events:
            facet = event.run_facet("parent") or {}
            run = facet.get("run")
            if isinstance(run, Mapping) and isinstance(run.get("runId"), str):
                parent_runs.add(run["runId"])

    out = []
    for key, job_events in grouped.items():
        runs = {e.run.run_id for e in job_events if e.run.run_id}
        if not runs & parent_runs:
            continue
        if any(e.inputs or e.outputs for e in job_events):
            continue
        if any(e.job_facet(FACET) for e in job_events):
            continue
        out.append(key)
    return tuple(sorted(out))


def _no_datasets(
    grouped: Mapping[str, Sequence[Event]], config: Config, parents: Sequence[str]
) -> tuple[str, ...]:
    """Jobs that read and wrote nothing, and that nobody has said anything about.

    openlineage-spark sends each command a notebook runs, such as `USE CATALOG`
    or `ALTER TABLE … SET TAGS`, as a job of its own with no inputs and no
    outputs, and an Airflow task that sends mail looks the same. Listed as an
    activity, each is a row with no purpose that can never be evidenced (#70).

    A job is one of these when every event of it in the window names no dataset,
    it is not a parent (`_parents`), it carries no `processing` facet, and no
    rule in the mapping file matches it with a purpose, a legal basis or a reason
    to leave it out. Each of those is somebody saying what the job is, and that
    is never tidied away. What is left is named on the scope's own line, and the
    mark is withheld: no datasets is not evidence of no personal data.
    """
    out = []
    for key, job_events in grouped.items():
        if key in parents:
            continue
        if any(e.inputs or e.outputs for e in job_events):
            continue
        if any(e.job_facet(FACET) for e in job_events):
            continue
        first = job_events[0]
        rule = config.rule_for(first.job.namespace, first.job.name)
        if rule and (rule.purpose or rule.legal_basis or rule.out_of_scope):
            continue
        out.append(key)
    return tuple(sorted(out))


def _left_out(activity: Activity, vocabulary: Vocabulary) -> LeftOut:
    """A job a rule left out, with whatever on its datasets contradicts the rule.

    A contradiction is a classification answering Art. 30(1)(c) — the categories
    of data subjects and of personal data — that the vocabulary does not flag
    `personal: false`. Which values those are is the vocabulary's to say, not
    this function's.
    """
    rule = activity.rule
    assert rule is not None
    personal = {
        (dataset, c.key, c.value)
        for c in activity.classification
        if c.item == "c" and vocabulary.personal(c.key, c.value)
        for dataset in (*c.reads, *c.writes)
    }
    return LeftOut(
        job=activity.key,
        reason=rule.out_of_scope,
        pattern=rule.pattern,
        personal_data=tuple(sorted(personal)),
    )


def _domain_events(activities: Sequence[Activity], config: Config) -> dict[str, int]:
    """Events per domain from the activities, a declared domain that produced none at zero (#57)."""
    counts = dict.fromkeys(config.domains, 0)
    for activity in activities:
        if activity.domain:
            counts[activity.domain] = counts.get(activity.domain, 0) + activity.events
    return counts


def _scope(
    activities: Sequence[Activity],
    *,
    config: Config,
    report: ReadReport | None,
    since: datetime | None,
    until: datetime | None,
    declared: int = 0,
    parents: Mapping[str, Sequence[Event]] | None = None,
    left_out: Mapping[str, Activity] | None = None,
) -> Scope:
    parents = parents or {}
    left_out = left_out or {}
    # A parent's events were looked at, so they count toward the window even
    # though the job is not listed; so were a left-out job's (#65).
    looked_at = [*activities, *left_out.values()]
    times = [t for a in looked_at for t in (a.first_seen, a.last_seen) if t is not None]
    times += [e.event_time for evs in parents.values() for e in evs if e.event_time is not None]
    datasets = {d for a in activities for d in a.inputs + a.outputs}
    # A domain whose only jobs were left out still produced lineage, so it is
    # seen and not silent: the record says why its jobs are not listed.
    seen = [a for a in looked_at if a.domain]

    return Scope(
        source=report.origin if report else "",
        passed_over=report.passed_over if report else (),
        duplicates=report.duplicates if report else 0,
        # The resolved window, not the arguments as typed: with no `--since`,
        # what was actually covered starts at the earliest event that arrived.
        since=since if since is not None else (min(times) if times else None),
        until=until if until is not None else (max(times) if times else None),
        events=report.events if report else sum(a.events for a in activities),
        jobs=len(activities) + len(parents) + len(left_out),
        datasets=len(datasets),
        namespaces=tuple(sorted({a.namespace for a in activities})),
        domains_declared=config.domains,
        domains_seen=tuple(sorted({a.domain for a in seen})),
        domains_guessed=tuple(sorted({a.domain for a in seen if a.domain_guessed})),
        domains_mapped=tuple(sorted({a.domain for a in seen if not a.domain_guessed})),
        evidenced=sum(1 for a in activities if a.evidenced),
        from_mapping=sum(
            1
            for a in activities
            if Provenance.MAPPING in (a.purpose.provenance, a.legal_basis.provenance)
        ),
        undeclared=sum(1 for a in activities if not a.purpose or not a.legal_basis),
        activities=len(activities),
        reported={
            letter: sum(1 for a in activities if a.classified(letter))
            for letter in sorted({item for item in ART30_TAG_KEYS.values()})
            if any(a.classified(letter) for a in activities)
        },
        unclassified=tuple(sorted({d for a in activities for d in a.unclassified})),
        declared=declared,
        parents=tuple(sorted(parents)),
        read_only=tuple(a.key for a in activities if a.inputs and not a.outputs),
    )


def _completeness(
    activities: Sequence[Activity],
    *,
    controller: Controller,
    scope: Scope,
    report: ReadReport | None,
    declared: int = 0,
) -> Completeness:
    """When the artefact may claim to stand on its own evidence.

    Every condition here is a reason the mark is withheld, and each is phrased
    for the reader of the artefact rather than for whoever is debugging it.
    Withholding is the signal; do not make this unconditional.
    """
    completeness = Completeness()
    lang = scope.lang

    if report is not None:
        for reason in report.reasons(lang):
            completeness = completeness.degraded(reason)

    # Art. 30(1)(a). A record that does not name its controller is not an
    # Art. 30 record at all, so this is a hole in the artefact rather than a
    # missing nicety — and it is invisible in the output unless said.
    if not controller:
        completeness = completeness.degraded(
            say(
                lang,
                "no controller is declared, and Art. 30(1)(a) requires one — "
                "set `controller:` in `qedro.yaml`",
                "es ist kein Verantwortlicher benannt, und Art. 30 Abs. 1 lit. a DSGVO verlangt "
                "einen — zu setzen mit `controller:` in `qedro.yaml`",
            )
        )

    # Before the early return below, so a record made only of declared
    # activities still says why it is no proof rather than only that no
    # lineage was found.
    if declared:
        completeness = completeness.degraded(
            say(
                lang,
                f"{declared} {words.plural(declared, 'activity is', 'activities are')} declared "
                f"with no lineage, so {words.plural(declared, 'it is', 'they are')} asserted — "
                "nothing in the events shows that "
                f"{words.plural(declared, 'it', 'they')} happened",
                f"{_activities_de(declared)} {words.plural(declared, 'ist', 'sind')} ohne Lineage "
                f"deklariert, also nur angegeben — nichts in den Ereignissen zeigt, dass sie "
                f"{words.plural(declared, 'stattgefunden hat', 'stattgefunden haben')}",
            )
        )

    # A rule said the job processes no personal data, and a dataset it touched is
    # classified as personal data: one of the two is wrong, and the record cannot
    # tell which (#65). Before the early return, so it is said even when every
    # job was left out.
    contradicted = [left for left in scope.left_out if left.personal_data]
    if contradicted:
        n = len(contradicted)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} {words.plural(n, 'job', 'jobs')} left out of the record as processing no "
                f"personal data {words.plural(n, 'reads or writes', 'read or write')} data "
                "classified as personal: "
                + " — ".join(left.contradiction() for left in contradicted),
                f"{german.count(n, 'Job, der', 'Jobs, die')} aus dem Verzeichnis ausgelassen "
                f"{words.plural(n, 'ist, weil er', 'sind, weil sie')} laut Regel keine "
                f"personenbezogenen Daten {words.plural(n, 'verarbeitet', 'verarbeiten')}, "
                f"{words.plural(n, 'liest oder schreibt', 'lesen oder schreiben')} Daten, die als "
                "personenbezogen klassifiziert sind: "
                + " — ".join(left.contradiction(DE) for left in contradicted),
            )
        )

    if scope.no_datasets:
        n = len(scope.no_datasets)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} {words.plural(n, 'job reads', 'jobs read')} and "
                f"{words.plural(n, 'writes', 'write')} no datasets, and nothing says whether "
                f"{words.plural(n, 'it processes', 'they process')} personal data: "
                f"{words.codes(scope.no_datasets)} — a rule in the mapping file can give a "
                "purpose and legal basis, or leave a job out with `out_of_scope`",
                f"{german.count(n, 'Job liest und schreibt', 'Jobs lesen und schreiben')} keine "
                "Datensätze, und nichts sagt aus, ob "
                f"{words.plural(n, 'er', 'sie')} personenbezogene Daten "
                f"{words.plural(n, 'verarbeitet', 'verarbeiten')}: "
                f"{words.codes(scope.no_datasets)} — eine Regel in der Zuordnungsdatei kann Zweck "
                "und Rechtsgrundlage angeben oder einen Job mit `out_of_scope` auslassen",
            )
        )

    if not activities:
        return completeness.degraded(
            say(
                lang,
                "no processing activities were found — nothing was recorded, "
                "which is not the same as nothing having happened",
                "es wurden keine Verarbeitungstätigkeiten gefunden — nichts wurde aufgezeichnet, "
                "was nicht heißt, dass nichts stattgefunden hat",
            )
        )

    total = len(activities)

    mapped = [a for a in activities if not a.evidenced and (a.purpose or a.legal_basis)]
    if mapped:
        n = len(mapped)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} of {total} {words.plural(total, 'activity', 'activities')} "
                f"{words.plural(n, 'relies', 'rely')} on the mapping file rather than on an "
                f"emitted facet, so {words.plural(n, 'that entry is', 'those entries are')} "
                "asserted rather than proven",
                f"{german.number(n)} von {_activities_de(total)} "
                f"{words.plural(n, 'stützt', 'stützen')} sich auf die Zuordnungsdatei und nicht "
                f"auf ein gesendetes Facet, daher {words.plural(n, 'ist', 'sind')} "
                f"{words.plural(n, 'dieser Eintrag', 'diese Einträge')} angegeben und nicht "
                "nachgewiesen",
            )
        )

    from_export = sorted(
        {
            d
            for a in activities
            for c in a.classification
            if c.provenance is Provenance.CATALOG
            for d in (*c.reads, *c.writes)
        }
    )
    if from_export and scope.tag_export is not None:
        n = len(from_export)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} {words.plural(n, 'dataset is', 'datasets are')} classified from the tag "
                f"export {words.code(scope.tag_export.origin)} rather than by an emitted facet, "
                f"so {words.plural(n, 'that classification is', 'those classifications are')} "
                f"asserted rather than proven: {words.codes(from_export)}",
                f"{german.count(n, 'Datensatz ist', 'Datensätze sind')} nach dem Tag-Export "
                f"{words.code(scope.tag_export.origin)} klassifiziert und nicht durch ein "
                f"gesendetes Facet, daher {words.plural(n, 'ist', 'sind')} "
                f"{words.plural(n, 'diese Klassifizierung', 'diese Klassifizierungen')} "
                f"angegeben und nicht nachgewiesen: {words.codes(from_export)}",
            )
        )

    silent_fields = [a for a in activities if not a.purpose or not a.legal_basis]
    if silent_fields:
        n = len(silent_fields)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} of {total} {words.plural(total, 'activity', 'activities')} "
                f"{words.plural(n, 'has', 'have')} no purpose or no legal basis from any source",
                f"bei {german.number(n)} von {_activities_de(total)} fehlt der Zweck oder die "
                "Rechtsgrundlage in allen Quellen",
            )
        )

    misclassified = [a for a in activities if any(c.unrecognised for c in a.classification)]
    if misclassified:
        n = len(misclassified)
        values = sorted(
            {c.value for a in misclassified for c in a.classification if c.unrecognised}
        )
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} {words.plural(n, 'activity carries', 'activities carry')} a classification "
                f"the vocabulary does not define: {', '.join(values)}",
                f"{_activities_de(n)} {words.plural(n, 'enthält', 'enthalten')} eine Klassifizierung, die "
                f"das Vokabular nicht definiert: {', '.join(values)}",
            )
        )

    unrecognised = [a for a in activities if a.purpose.unrecognised or a.legal_basis.unrecognised]
    if unrecognised:
        n = len(unrecognised)
        completeness = completeness.degraded(
            say(
                lang,
                f"{n} {words.plural(n, 'activity carries', 'activities carry')} "
                "a value the vocabulary does not define",
                f"{_activities_de(n)} {words.plural(n, 'enthält', 'enthalten')} einen Wert, den das "
                "Vokabular nicht definiert",
            )
        )

    if scope.domains_silent:
        completeness = completeness.degraded(scope.silent_reason())

    return completeness
