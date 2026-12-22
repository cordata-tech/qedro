"""The Art. 30 record as linked data, for another privacy tool to read (#94).

JSON-LD is JSON in which every name leads to an address that says what it means, so a
tool that has never heard of qedro can tell that `legitimate-interest` is the GDPR's
Art. 6(1)(f). Which addresses those are is data twice over: the vocabulary document says
what each value is called elsewhere, and ``profiles/dpv.yaml`` which class and property
each part of a record takes. Nothing here knows either.

Three rules keep the format from claiming more than the record does:

- **A value is a node of its own, with its provenance on it.** An activity never points
  straight at a shared concept, because a statement like *this activity has that legal
  basis* would have nowhere to say that somebody typed it.
- **A near match is not called the same thing.** A value takes a shared concept as its
  type only where the vocabulary says the two are the same or the concept is wider. A
  close or partial match is stated on the term, which is where it is true.
- **Only a word the vocabulary document lists gets that document's address.** An
  organisation's own purpose, listed nowhere, is written with no address rather than
  one that leads to a page that does not explain it.

It is written from the record's JSON rather than from the record, so the two cannot
state different facts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from typing import Any
from urllib.parse import quote

from . import TOMBSTONE, document
from .errors import UsageError
from .vocabulary import Vocabulary

DEFAULT = "dpv.yaml"

#: The relations under which a value may be called by the other concept's name.
IS_ONE = frozenset({"exact", "broad"})


@dataclass(frozen=True)
class Part:
    """What one part of a record is, and what leads to it, as addresses."""

    property: str = ""
    type: str = ""
    concept: str = ""


@dataclass(frozen=True)
class Profile:
    prefixes: Mapping[str, str] = field(default_factory=dict)
    parts: Mapping[str, Part] = field(default_factory=dict)
    #: qedro's own names, for what the shared vocabulary has none for.
    own: Mapping[str, str] = field(default_factory=dict)

    def short(self, iri: str) -> str:
        """An address by its prefix, where the profile has one for it."""
        for prefix, base in sorted(self.prefixes.items(), key=lambda p: -len(p[1])):
            if iri.startswith(base) and len(iri) > len(base):
                return f"{prefix}:{iri[len(base) :]}"
        return iri


def refuse(raw: Any, path: object) -> None:
    """Say what a JSON-LD file is to a command that reads records.

    It holds a `@graph` and no `qedro` block, so without this it would be called a
    file qedro did not write.
    """
    if isinstance(raw, Mapping) and "@graph" in raw:
        raise UsageError(
            f"{path} is JSON-LD, which qedro writes for other tools and does not read "
            "back: give the record's own .json"
        )


@cache
def profile() -> Profile:
    """The shipped layout. Ours rather than the user's, so a mistake in it is a bug."""
    source = resources.files(f"{__package__}.profiles").joinpath(DEFAULT)
    raw = document.parse(source.read_text(encoding="utf-8"), origin=DEFAULT) or {}
    prefixes = raw["prefixes"]

    def full(name: str) -> str:
        prefix, _, rest = name.partition(":")
        return prefixes[prefix] + rest

    return Profile(
        prefixes=prefixes,
        parts={
            key: Part(**{k: full(v) for k, v in spec.items()}) for key, spec in raw["parts"].items()
        },
        own=raw["own"],
    )


class _Writer:
    """One record's statements, and the terms its values turned out to be."""

    def __init__(self, words: Vocabulary):
        self.words = words
        self.layout = profile()
        self.terms: dict[tuple[str, str], dict[str, Any]] = {}

    def own(self, name: str) -> str:
        if name not in self.layout.own:
            raise KeyError(f"{DEFAULT} does not explain {name!r}")
        return f"qedro:{name}"

    def node(self, part: str, **says: Any) -> dict[str, Any]:
        """A part of the record, with what it says under qedro's own names."""
        kind = self.layout.parts[part].type
        return {"@type": [self.layout.short(kind)]} | self.said(**says)

    def said(self, **says: Any) -> dict[str, Any]:
        return {self.own(k): v for k, v in says.items() if v not in (None, "", [], ())}

    def put(self, onto: dict[str, Any], part: str, what: Any) -> None:
        onto.setdefault(self.layout.short(self.layout.parts[part].property), []).append(what)

    def term(self, key: str, value: str) -> str:
        """The address of the term a value is, noting the term to be written once."""
        if (key, value) not in self.terms:
            entry = self.words.term(key)
            listed = entry is not None and entry.knows(value)
            if listed and self.words.iri:
                at = f"{self.words.iri}{quote(key, safe='')}/{quote(value, safe='')}"
            else:
                at = f"_:term-{len(self.terms) + 1}"
            written: dict[str, Any] = {
                "@id": self.layout.short(at),
                "@type": "skos:Concept",
                "skos:notation": value,
            }
            if entry is not None and entry.means(value):
                written["skos:definition"] = entry.means(value)
            for match in (entry.matches(value) if entry else None) or ():
                written.setdefault(f"skos:{match.relation}Match", []).append(
                    {"@id": self.layout.short(match.iri)}
                )
            self.terms[key, value] = written
        return self.terms[key, value]["@id"]

    def value(self, onto: dict[str, Any], key: str, value: str, provenance: str, **says) -> None:
        """One value of an activity: what it is, which term it is, and who says so."""
        facts = {"value": value, "provenance": provenance} | says
        facts["term"] = {"@id": self.term(key, value)}
        # A key the layout has no property for, and a value that says the data is about
        # no person: calling the second a data subject would state its opposite.
        if key not in self.layout.parts or not self.words.personal(key, value):
            onto.setdefault(self.own("classification"), []).append(self.said(**facts))
            return
        part = self.layout.parts[key]
        node = self.node(key, **facts)
        entry = self.words.term(key)
        for match in (entry.matches(value) if entry else None) or ():
            if match.relation not in IS_ONE:
                continue
            concept = self.layout.short(match.iri)
            if part.concept:
                node.setdefault(self.layout.short(part.concept), []).append({"@id": concept})
            elif concept not in node["@type"]:
                node["@type"].append(concept)
        self.put(onto, key, node)

    def activity(self, entry: Mapping[str, Any], evidence: str) -> dict[str, Any]:
        out = self.node(
            "activity",
            evidence=evidence,
            job=entry.get("job"),
            domain=entry["domain"],
            runs=entry["runs"],
            firstSeen=entry.get("first_seen"),
            lastSeen=entry.get("last_seen"),
            reads=entry["reads"] if evidence == "lineage" else entry["inputs_declared"],
            writes=entry["writes"],
            unclassified=entry.get("unclassified"),
            gap=entry.get("gaps"),
            note=entry.get("note"),
        )
        out["rdfs:label"] = entry["name"]
        for key in ("purpose", "legal_basis"):
            said = entry[key]
            if said["value"]:
                self.value(
                    out,
                    key,
                    said["value"],
                    said["provenance"],
                    unrecognised=said["unrecognised"] or None,
                )
        for c in entry.get("classification", ()):
            self.value(
                out,
                c["key"],
                c["value"],
                c["provenance"],
                unrecognised=c["unrecognised"] or None,
                reads=c["reads"],
                writes=c["writes"],
                declaredBy=c["declared_by"],
                source=c["source"],
            )
        for key in ("recipients", "security_measures"):
            for named in entry[key]["values"]:
                self.put(out, key, self.node(key, value=named, provenance=entry[key]["provenance"]))
        return out


def ropa(payload: Mapping[str, Any], words: Vocabulary) -> dict[str, Any]:
    """The Art. 30 record's JSON as JSON-LD, its terms read from *words*."""
    w = _Writer(words)
    named = payload.get("record") or {}
    record = w.node(
        "record",
        complete=payload["complete"],
        mark=TOMBSTONE if payload["complete"] else None,
        verdict=payload["earned"] if payload["complete"] else None,
        reason=payload["reasons"],
        scope=[f"{row['label']}: {row['text']}" for row in payload["scope"]["statement"]],
        outOfView=payload["scope"]["out_of_view"],
        vocabulary=payload["vocabulary"],
        version=payload["qedro"]["version"],
        replaces=named.get("replaces"),
        signoff=payload.get("signoff"),
        fieldReview=payload.get("field_review"),
        checks=payload.get("checks"),
    )
    if named.get("title"):
        record["dct:title"] = named["title"]

    controller = payload["controller"]
    if any(controller.values()):
        who = w.node("controller")
        if controller["name"]:
            who["rdfs:label"] = controller["name"]
        if controller["contact"]:
            w.put(who, "contact", controller["contact"])
        for part in ("representative", "dpo"):
            if controller[part]:
                w.put(who, part, w.node(part) | {"rdfs:label": controller[part]})
        w.put(record, "controller", who)

    for entry in payload["activities"]:
        w.put(record, "activity", w.activity(entry, "lineage"))
    for entry in payload["declared"]:
        w.put(record, "activity", w.activity(entry, "declared"))

    # The context is written out rather than linked to, so reading a record needs no
    # network and cannot change with a file somewhere else.
    context: dict[str, Any] = dict(w.layout.prefixes)
    for name in ("firstSeen", "lastSeen"):
        context[w.own(name)] = {"@type": "xsd:dateTime"}
    context[w.own("scope")] = {"@container": "@list"}
    for name in ("signoff", "fieldReview", "checks"):
        context[w.own(name)] = {"@type": "@json"}
    return {"@context": context, "@graph": [record, *w.terms.values()]}
