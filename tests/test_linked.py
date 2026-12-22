"""The Art. 30 record as linked data (#94).

Read back with rdflib, which reads JSON-LD as other tools do, because JSON that looks right and
drops half its statements when another tool reads it is the failure this format invites.
Nothing is fetched: a record has to be readable without a network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rdflib import BNode
from rdflib import Graph as Statements

from qedro import TOMBSTONE, config, declared, linked, render, vocabulary
from qedro.__main__ import main
from qedro.errors import UsageError
from qedro.ropa import build

from .test_cli import _estate
from .test_render import PROJECTIONS
from .test_ropa import EVIDENCED, event, tagged

DPV = "https://w3id.org/dpv#"
PD = "https://w3id.org/dpv/pd#"
GDPR = "https://w3id.org/dpv/legal/eu/gdpr#"
NS = "https://cordata.tech/qedro/ns#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
CONCEPTS = {
    line.split("\t")[0]
    for line in (Path(__file__).parent / "fixtures/dpv-2.3/concepts.tsv")
    .read_text(encoding="utf-8")
    .splitlines()
}
MAPPED = 'controller: ACME GmbH\njobs:\n  "*": {purpose: p, legal_basis: legitimate-interest}\n'


def written(events, cfg="controller: ACME GmbH\n", words=None, uses=()):
    return render.FORMATS["jsonld"](
        build(
            events,
            config=config.parse(cfg),
            vocabulary=words or vocabulary.load(),
            declared=uses,
        )
    )


class Graph:
    """The statements a standard processor reads out of a record."""

    def __init__(self, text: str):
        def plain(node):
            return f"_:{node}" if isinstance(node, BNode) else str(node)

        read = Statements().parse(data=text, format="json-ld")
        self.triples = [tuple(plain(x) for x in t) for t in read]

    def of(self, subject, predicate):
        return [o for s, p, o in self.triples if s == subject and p == predicate]

    def typed(self, kind):
        return [s for s, p, o in self.triples if p == TYPE and o == kind]

    def one(self, predicate):
        (value,) = [o for _, p, o in self.triples if p == predicate]
        return value


class TestAnotherToolCanReadIt:
    def test_the_record_is_dpvs_record_of_processing_with_its_controller(self):
        g = Graph(written([event(facet=EVIDENCED)]))
        (record,) = g.typed(DPV + "ROPA")
        (controller,) = g.of(record, DPV + "hasDataController")
        assert g.of(controller, "http://www.w3.org/2000/01/rdf-schema#label") == ["ACME GmbH"]
        assert len(g.of(record, DPV + "hasProcess")) == 1

    def test_a_lawful_basis_is_the_gdprs_own(self):
        g = Graph(written([event(facet={"purpose": "p", "legal_basis": "legitimate-interest"})]))
        (basis,) = g.typed(GDPR + "A6-1-f")
        assert g.of(basis, NS + "value") == ["legitimate-interest"]
        assert g.of(basis, NS + "provenance") == ["facet"]

    def test_every_statement_survives_a_standard_processor(self):
        # A processor drops a key it cannot resolve, silently.
        text = written([event()], MAPPED)
        prefixes = {k for k, v in json.loads(text)["@context"].items() if isinstance(v, str)}

        def keys(node):
            if isinstance(node, list):
                return [k for item in node for k in keys(item)]
            if not isinstance(node, dict):
                return []
            return [k for key, v in node.items() if key != "@context" for k in [key, *keys(v)]]

        for key in keys(json.loads(text)):
            assert key.startswith("@") or key.split(":")[0] in prefixes, key

    def test_every_dpv_address_written_exists(self):
        tags = {
            "special_category": "biometric",
            "data_category": "financial",
            "residency": "eu",
            "retention": "10y",
            "subject_type": "customer",
        }
        g = Graph(written([tagged(writes=[("wh/t", tags)])], MAPPED))
        named = {x for t in g.triples for x in t if x.startswith("https://w3id.org/")}
        assert len(named) > 15
        assert named <= CONCEPTS

    def test_every_part_of_the_layout_is_a_name_dpv_publishes(self):
        for part in linked.profile().parts.values():
            for iri in (part.property, part.type, part.concept):
                assert not iri or iri in CONCEPTS, iri

    def test_every_name_of_qedros_own_is_explained(self):
        own = linked.profile().own
        g = Graph(written([event()], MAPPED))
        used = {p.removeprefix(NS) for _, p, _ in g.triples if p.startswith(NS)}
        assert used and used <= set(own)
        assert all(own.values())

    def test_reading_it_needs_no_network(self):
        # A context given by address would be fetched, and could change after the fact.
        context = json.loads(written([event()], MAPPED))["@context"]
        assert isinstance(context, dict)
        assert "@import" not in context

    def test_a_sign_off_is_carried_whole(self, tmp_path):
        events, cfg = _estate(tmp_path, facet=True)
        record, out = tmp_path / "record.json", tmp_path / "record.jsonld"
        base = ["ropa", str(events), "--config", str(cfg), "--out"]
        assert main([*base, str(record)]) == 0
        for by, state in (("Max", "for sign-off"), ("Erika", "approved")):
            assert main(["sign", str(record), "--as", by, "--state", state]) == 0
        ledger = tmp_path / "record.signoff.json"
        assert main([*base, str(out), "--signoff", str(ledger)]) == 0
        said = json.loads(out.read_text(encoding="utf-8"))["@graph"][0]["qedro:signoff"]
        assert said["approved_by"] == "Erika"
        assert "Erika" in Graph(out.read_text(encoding="utf-8")).one(NS + "signoff")

    def test_the_same_events_give_the_same_bytes(self):
        assert written([event()], MAPPED) == written([event()], MAPPED)


class TestAnAssertionNeverReadsAsEvidence:
    def test_each_value_says_where_it_came_from(self):
        g = Graph(written([event(facet={"purpose": "fraud-detection"})], MAPPED))
        (basis,) = g.typed(DPV + "LegalBasis")
        (purpose,) = g.typed(DPV + "Purpose")
        assert g.of(basis, NS + "provenance") == ["mapping"]
        assert g.of(purpose, NS + "provenance") == ["facet"]

    def test_no_activity_points_straight_at_a_dpv_concept(self):
        # `activity hasLegalBasis A6-1-f` would leave the provenance nowhere to stand.
        g = Graph(written([event()], MAPPED))
        (activity,) = g.typed(DPV + "Process")
        for s, p, o in g.triples:
            if s == activity and p.startswith(DPV):
                assert g.of(o, NS + "provenance"), f"{p} says nothing about where it came from"

    def test_the_mark_is_there_only_when_the_record_earned_it(self):
        earned, withheld = written([event(facet=EVIDENCED)]), written([event()], MAPPED)
        assert Graph(earned).one(NS + "mark") == TOMBSTONE
        assert Graph(earned).one(NS + "complete") == "true"
        assert TOMBSTONE not in withheld
        g = Graph(withheld)
        assert g.one(NS + "complete") == "false"
        assert [o for _, p, o in g.triples if p == NS + "reason"]
        assert not [o for _, p, o in g.triples if p == NS + "verdict"]

    def test_a_value_nobody_gave_is_a_gap_and_not_a_statement(self):
        g = Graph(written([event()]))
        assert not g.typed(DPV + "Purpose") and not g.typed(DPV + "LegalBasis")
        assert "no purpose declared" in [o for _, p, o in g.triples if p == NS + "gap"]

    def test_a_declared_activity_says_nothing_ran(self):
        words = vocabulary.load()
        uses = declared.parse(
            {"activities": {"hiring": {"purpose": "recruitment", "legal_basis": "contract"}}},
            origin="activities.yaml",
            vocabulary=words,
        )
        g = Graph(written([event(facet=EVIDENCED)], uses=uses))
        kinds = {tuple(g.of(a, NS + "evidence")) for a in g.typed(DPV + "Process")}
        assert kinds == {("lineage",), ("declared",)}
        (contract,) = g.typed(GDPR + "A6-1-b")
        assert g.of(contract, NS + "provenance") == ["declared"]


class TestAMappingClaimsNoMoreThanItSays:
    def test_a_wider_concept_is_what_the_value_is_and_a_near_one_is_not(self):
        tags = {"special_category": "biometric", "data_category": "financial"}
        g = Graph(written([tagged(writes=[("wh/t", tags)])]))
        assert len(g.typed(PD + "Biometric")) == 1
        # Close is not the same: the term says so, and the data is not called that.
        assert g.typed(PD + "Financial") == []
        assert g.of(NS + "data_category/financial", SKOS + "closeMatch") == [PD + "Financial"]
        assert g.of(NS + "special_category/biometric", SKOS + "broadMatch") == [PD + "Biometric"]

    def test_a_place_is_the_location_of_the_storage_and_not_its_kind(self):
        g = Graph(written([tagged(writes=[("wh/t", {"residency": "eu"})])]))
        (storage,) = g.typed(DPV + "StorageLocation")
        assert g.of(storage, DPV + "hasLocation") == ["https://w3id.org/dpv/loc#EU"]

    def test_no_personal_data_is_never_a_data_subject(self):
        g = Graph(written([tagged(writes=[("wh/t", {"subject_type": "none"})])]))
        assert g.typed(DPV + "DataSubject") == []
        assert not [t for t in g.triples if t[1] == DPV + "hasDataSubject"]
        (said,) = [o for _, p, o in g.triples if p == NS + "classification"]
        assert g.of(said, NS + "value") == ["none"]

    def test_a_term_the_layout_has_no_place_for_is_written_and_not_dropped(self):
        words = vocabulary.parse(
            "name: house\nterms:\n  residency:\n    values: {mars: {matches: none}}\n"
        )
        g = Graph(written([tagged(writes=[("wh/t", {"residency": "mars"})])], words=words))
        assert "mars" in [o for _, p, o in g.triples if p == NS + "value"]


class TestWhoseTermsTheyAre:
    def test_an_organisations_own_word_is_not_given_qedros_address(self):
        # `debt-collection` is in no vocabulary, so no page of qedro's explains it.
        g = Graph(written([event(facet={"purpose": "debt-collection", "legal_basis": "contract"})]))
        assert not [x for t in g.triples for x in t if x.startswith(NS) and "debt" in x]
        assert "debt-collection" in [o for _, p, o in g.triples if p == SKOS + "notation"]

    def test_an_organisations_vocabulary_gives_its_own_address_and_mapping(self):
        words = vocabulary.parse(
            "name: house\niri: https://house.example/terms#\nterms:\n  purpose:\n    values:\n"
            "      dunning run: {means: Collecting., matches: {exact: 'https://a.example/Debt'}}\n"
        )
        g = Graph(written([event(facet={"purpose": "dunning run"})], words=words))
        term = "https://house.example/terms#purpose/dunning%20run"
        assert g.of(term, SKOS + "exactMatch") == ["https://a.example/Debt"]
        assert len(g.typed("https://a.example/Debt")) == 1
        assert not [x for t in g.triples for x in t if x.startswith(NS + "purpose")]

    def test_a_vocabulary_with_no_address_claims_none(self):
        words = vocabulary.parse("name: v\nterms:\n  purpose:\n    values: {x: {means: X.}}\n")
        g = Graph(written([event(facet={"purpose": "x"})], words=words))
        (term,) = [s for s, p, o in g.triples if p == SKOS + "notation" and o == "x"]
        assert term.startswith("_:")


class TestFromTheCommandLine:
    def test_the_file_name_chooses_it(self, tmp_path):
        events, cfg = _estate(tmp_path, facet=True)
        out = tmp_path / "record.jsonld"
        assert main(["ropa", str(events), "--config", str(cfg), "--out", str(out)]) == 0
        assert Graph(out.read_text(encoding="utf-8")).typed(DPV + "ROPA")

    @pytest.mark.parametrize("projection", sorted(set(PROJECTIONS) - {"ropa"}))
    def test_a_record_with_no_layout_refuses_and_says_what_has_one(self, projection):
        with pytest.raises(UsageError, match="Art. 30 record"):
            render.FORMATS["jsonld"](PROJECTIONS[projection]())

    @pytest.mark.parametrize("command", ["sign", "diff"])
    def test_a_command_that_reads_records_asks_for_the_json(self, tmp_path, capsys, command):
        events, cfg = _estate(tmp_path, facet=True)
        out = tmp_path / "record.jsonld"
        main(["ropa", str(events), "--config", str(cfg), "--out", str(out)])
        capsys.readouterr()
        extra = [str(out)] if command == "diff" else ["--as", "Erika", "--state", "approved"]
        assert main([command, str(out), *extra]) == 2
        assert "give the record's own .json" in capsys.readouterr().err
