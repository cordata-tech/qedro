"""The vocabulary, loaded as a document.

The commitment this module exists to keep: **the vocabulary is data the tool
loads, never types the tool is compiled against.** Three separate requirements
land on that one decision — source-neutrality, organisations authoring their own
ontologies later, and shipping recommended starter ontologies. All three are
free if a vocabulary is a document read at runtime. All three need a rewrite of
everything touching a term if `legal_basis` is a Python enum.

So there is no enum here, and there is no list of the six lawful bases in this
file. There is a loader, and a document under ``vocabularies/`` that a user can
replace wholesale. ``tests/test_vocabulary.py`` asserts the shipped document
agrees with the generated facet schema, so the two cannot drift — a test rather
than an import, because an import would be the compiled coupling this module is
here to avoid.

A term is either **closed** or **open**. Closed means a value outside the set is
a finding worth surfacing; ``legal_basis`` is closed because Art. 6(1) enumerates
exactly six bases. Open means the set is illustrative and an unlisted value is
perfectly normal; ``purpose`` is open because an organisation's purposes are its
own. Nothing here rejects a value either way — reporting an unrecognised term is
the projection's business, and refusing to read evidence is nobody's.

A document may also say what a shared vocabulary calls each value, so that another
tool can read a record's terms (#94). That is data as well: the addresses are in the
document, and nothing here knows which shared vocabulary they belong to.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from . import document
from .errors import ConfigError

#: The document loaded when nobody asks for another one.
DEFAULT = "dsgvo.yaml"

#: How a value can relate to a concept elsewhere, in the words of SKOS, the W3C's
#: vocabulary for relating vocabularies. `broad` means the other concept is the
#: wider of the two, and `narrow` that it covers only part of the value.
RELATIONS = ("exact", "close", "broad", "narrow")

#: What a document writes where it looked and the shared vocabulary has no concept.
NO_MATCH = "none"


@dataclass(frozen=True)
class Match:
    """A concept in another vocabulary, and how a value here relates to it."""

    relation: str
    iri: str


@dataclass(frozen=True)
class Term:
    """One key in the vocabulary, and what its values mean."""

    key: str
    description: str = ""
    closed: bool = False
    values: Mapping[str, str] = field(default_factory=dict)
    #: Values the document flags `personal: false`: data said to be about no
    #: person, such as `subject_type: none`. The document decides, never the code.
    not_personal: frozenset[str] = frozenset()
    #: Value to its concepts elsewhere, for the values the document maps.
    mapped: Mapping[str, tuple[Match, ...]] = field(default_factory=dict)

    def knows(self, value: str) -> bool:
        return value in self.values

    def means(self, value: str) -> str | None:
        return self.values.get(value)

    def matches(self, value: str) -> tuple[Match, ...] | None:
        """What a shared vocabulary calls *value*.

        Empty where the document says there is no such concept, and None where it
        says nothing: *nobody looked* is a different answer.
        """
        return self.mapped.get(value)

    def unrecognised(self, value: str) -> bool:
        """Whether this value is worth surfacing to a reviewer.

        Only closed terms can produce one. An unlisted ``purpose`` is the normal
        case and flagging it would train a reader to ignore the flag.
        """
        return self.closed and not self.knows(value)


@dataclass(frozen=True)
class Vocabulary:
    name: str
    description: str = ""
    version: int = 1
    origin: str = ""
    terms: Mapping[str, Term] = field(default_factory=dict)
    #: The address this document's own terms live under; empty if it gives none.
    iri: str = ""
    #: The shared vocabulary its values are mapped to, with the version checked.
    mapped_to: str = ""

    def term(self, key: str) -> Term | None:
        return self.terms.get(key)

    def unrecognised(self, key: str, value: str) -> bool:
        """True when *value* is outside a closed term's set.

        A key the vocabulary has never heard of returns False. Qedro reporting a
        term this vocabulary does not define is not the vocabulary's business,
        and treating silence as rejection would make every ontology that omits a
        key look like it forbade it.
        """
        term = self.terms.get(key)
        return term is not None and term.unrecognised(value)

    def personal(self, key: str, value: str) -> bool:
        """Whether *value* may describe personal data, as far as this document says.

        True unless the document flags the value `personal: false`. Silence is not
        a claim that data is not personal, so a key or value the document does
        not know counts as personal: a projection that leaves processing out of
        a record on the strength of *no personal data* needs someone to have
        said so (#65).
        """
        term = self.terms.get(key)
        return term is None or value not in term.not_personal


def load(path: str | Path | None = None) -> Vocabulary:
    """Load a vocabulary document, or the shipped default.

    Raises :class:`ConfigError` for a document that cannot be read or is not
    shaped like a vocabulary — that is something the user wrote, and the rule
    is that user input raises where evidence is counted.
    """
    if path is None:
        source = resources.files(f"{__package__}.vocabularies").joinpath(DEFAULT)
        return parse(source.read_text(encoding="utf-8"), origin=f"{DEFAULT} (shipped)")

    file = Path(path)
    return _build(document.read(file), origin=str(file))


def parse(text: str, *, origin: str = "") -> Vocabulary:
    """Parse a vocabulary document — YAML, JSON or TOML, per *origin*'s suffix.

    Separate from :func:`load` so tests and a future UI can hand over a string
    without inventing a file.
    """
    return _build(document.parse(text, origin=origin), origin=origin)


def _build(raw: Mapping[str, Any] | None, *, origin: str) -> Vocabulary:
    if raw is None:
        raise ConfigError(f"{origin or 'the vocabulary'} is empty")

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ConfigError(f"{origin or 'the vocabulary'} has no `name`")

    terms_raw = raw.get("terms", {})
    if not isinstance(terms_raw, Mapping):
        raise ConfigError(f"`terms` in {origin or 'the vocabulary'} should be a mapping")

    prefixes = _prefixes(raw.get("prefixes"), origin)
    iri = raw.get("iri", "")
    if iri != "" and not _is_address(iri):
        raise ConfigError(
            f"`iri` in {origin or 'the vocabulary'} should be a web address, not {iri!r}"
        )

    terms = {}
    for key, spec in terms_raw.items():
        if not isinstance(key, str):
            continue
        terms[key] = _term(key, spec, origin, prefixes)

    version = raw.get("version")
    return Vocabulary(
        name=name,
        description=_str(raw.get("description")),
        version=version if isinstance(version, int) else 1,
        origin=origin,
        terms=terms,
        iri=iri,
        mapped_to=_str(raw.get("mapped_to")),
    )


def _is_address(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://"))


def _prefixes(raw: Any, origin: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping) or not all(
        isinstance(k, str) and _is_address(v) for k, v in raw.items()
    ):
        raise ConfigError(
            f"`prefixes` in {origin or 'the vocabulary'} should map short names to web addresses"
        )
    return dict(raw)


def _matches(raw: Any, prefixes: Mapping[str, str], where: str) -> tuple[Match, ...]:
    """The concepts one value is mapped to. A typo raises, since a concept that does
    not exist would be written into a record another tool reads."""
    if raw == NO_MATCH:
        return ()
    if not isinstance(raw, Mapping) or not raw:
        raise ConfigError(
            f"`matches` for {where} should be `none`, or name concepts under {', '.join(RELATIONS)}"
        )
    found = []
    for relation, named in raw.items():
        if relation not in RELATIONS:
            raise ConfigError(
                f"`matches` for {where} says {relation!r}; it can be {', '.join(RELATIONS)}"
            )
        concepts = named if isinstance(named, list) else [named]
        if not concepts:
            raise ConfigError(f"`matches` for {where} names no concept under `{relation}`")
        found += [Match(relation, _address(c, prefixes, where)) for c in concepts]
    return tuple(found)


def _address(concept: Any, prefixes: Mapping[str, str], where: str) -> str:
    if _is_address(concept):
        return concept
    prefix, colon, name = concept.partition(":") if isinstance(concept, str) else ("", "", "")
    if colon and name and prefix in prefixes:
        return prefixes[prefix] + name
    raise ConfigError(
        f"`matches` for {where} names {concept!r}, which is neither a web address nor a "
        "name under one of the document's `prefixes`"
    )


def _term(key: str, spec: Any, origin: str, prefixes: Mapping[str, str]) -> Term:
    if not isinstance(spec, Mapping):
        raise ConfigError(f"term `{key}` in {origin or 'the vocabulary'} should be a mapping")

    values_raw = spec.get("values") or {}
    if not isinstance(values_raw, Mapping):
        raise ConfigError(f"`values` for term `{key}` should be a mapping")

    # A value may be spelled `name: {means: ...}` or bare `name:` with nothing
    # under it. The second is a legitimate way to write a vocabulary whose
    # values need no gloss, and rejecting it would make the format fussier
    # than the thing it describes.
    values = {}
    not_personal = set()
    mapped = {}
    for value, meaning in values_raw.items():
        if not isinstance(value, str):
            continue
        if isinstance(meaning, Mapping):
            values[value] = _str(meaning.get("means"))
            # Anything but true or false is refused: a typo that read as false
            # would let a record leave out processing of personal data.
            flag = meaning.get("personal", True)
            if not isinstance(flag, bool):
                raise ConfigError(
                    f"`personal` for `{key}: {value}` in {origin or 'the vocabulary'} "
                    "should be true or false"
                )
            if not flag:
                not_personal.add(value)
            if "matches" in meaning:
                where = f"`{key}: {value}` in {origin or 'the vocabulary'}"
                mapped[value] = _matches(meaning["matches"], prefixes, where)
        else:
            values[value] = _str(meaning)

    return Term(
        key=key,
        description=_str(spec.get("description")),
        closed=bool(spec.get("closed", False)),
        values=values,
        not_personal=frozenset(not_personal),
        mapped=mapped,
    )


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""
