"""Rendering, and the two properties every format has to keep — for every projection.

**The scope statement is unconditional.** A format that prints it only when
something went wrong has taught the reader that its absence means full coverage.

**Provenance survives.** A format that flattens *emitted by the pipeline* into
*typed into a file* has thrown away the only thing that makes this record
different from one a person maintained by hand.

Both are asserted per format **and per projection**, because the renderers
dispatch on the artefact: a `quality` implementation that forgot the scope
statement would be invisible to a test that only ever passed it a `ropa`
record. A renderer added later, or a projection added later, is exactly where
these get dropped.
"""

from __future__ import annotations

import dataclasses
import json as json_lib
from io import BytesIO

import pytest
from openpyxl import load_workbook

from qedro import (
    TOMBSTONE,
    __version__,
    compare,
    config,
    deployer,
    erasure,
    provenance,
    quality,
    render,
    vocabulary,
)
from qedro.ropa import Record, build

from .as_text import as_text
from .test_compare import activity, compared, document
from .test_deployer import a_declared
from .test_deployer import event as deployer_event
from .test_provenance import event as provenance_event
from .test_quality import check
from .test_quality import event as quality_event
from .test_ropa import EVIDENCED, event

WORDS = vocabulary.load()


def formats_for(kind: type) -> list[str]:
    """The formats with a renderer for records of *kind*, rather than a refusal.

    Every format but PDF covers every projection; PDF covers the Art. 30
    record, erasure and provenance so far (#37), and a projection gains it
    here, without a test changing, the day its renderer is registered.
    """
    return [fmt for fmt in sorted(render.FORMATS) if render.supports(fmt, kind)]


#: What the Art. 30 record renders as. Each projection tested by format below
#: uses its own list, so a PDF arrives in its tests the day it is registered.
FORMATS = formats_for(Record)
ERASURE_FORMATS = formats_for(erasure.Record)
QUALITY_FORMATS = formats_for(quality.Record)
PROVENANCE_FORMATS = formats_for(provenance.Record)
DEPLOYER_FORMATS = formats_for(deployer.DeployerRecord)
COMPARISON_FORMATS = formats_for(compare.Comparison)


def record(events, cfg="controller: ACME GmbH\n"):
    return build(events, config=config.parse(cfg), vocabulary=WORDS, report=None)


def ropa_record(cfg="controller: ACME GmbH\n"):
    return record([event(facet=EVIDENCED)], cfg)


def quality_record(cfg="controller: ACME GmbH\n"):
    return quality.build(
        [quality_event(assertions=[check()]), quality_event(reads="wh/unchecked")],
        config=config.parse(cfg),
    )


def provenance_record(cfg="controller: ACME GmbH\n"):
    return provenance.build(
        [provenance_event(writes=["scores"], reads=["raw"])],
        dataset="wh/scores",
        config=config.parse(cfg),
    )


def deployer_record(cfg="controller: ACME GmbH\n"):
    # No processing facet, so the view always withholds the mark and the
    # reasons property has something to check in every format.
    events = [deployer_event(model="2026-06-fraud-v3")]
    record = build(events, config=config.parse(cfg), vocabulary=WORDS, declared=a_declared())
    return deployer.build(record, events)


def erasure_record(cfg="controller: ACME GmbH\n"):
    """An erasure whose instant was typed rather than emitted, so it withholds.

    Not the silent domain the other projections withhold for: this one has no
    domains at all, because a record about one dataset is in no position to say
    that a domain produced nothing. The asserted tombstone is its own reason and
    the shared property holds all the same.
    """
    from .test_erasure import ERASED, at, chain

    return erasure.build(
        chain(day=10),
        dataset=ERASED,
        config=config.parse(cfg),
        since=at(1),
    )


def erasure_earned(cfg="controller: ACME GmbH\n"):
    """The same record with an emitted tombstone, which earns the mark.

    Kept beside the one above because the standing sentence matters most here:
    a renderer that dropped it on a record claiming to be a proof is the failure
    this projection cannot afford.
    """
    from .test_erasure import ERASED, chain
    from .test_erasure import event as erasure_event

    events = [erasure_event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain(day=10)]
    return erasure.build(events, dataset=ERASED, config=config.parse(cfg))


#: Every artefact a renderer can be handed. The properties below hold for all
#: of them or they are not properties.
PROJECTIONS = {
    "ropa": ropa_record,
    "quality": quality_record,
    "provenance": provenance_record,
    "deployer": deployer_record,
    "erasure": erasure_record,
}
CASES = [(p, f) for p in sorted(PROJECTIONS) for f in formats_for(type(PROJECTIONS[p]()))]

#: Projections that make a claim about domain coverage. `provenance` does not
#: — a chain is about one dataset — so it carries no declared domains and can
#: have no silent ones. Neither does the deployer view, which leaves domain
#: coverage to the Art. 30 view it is built from. Excluded from that property
#: rather than exempted from it quietly.
DOMAIN_AWARE = ["ropa", "quality"]
DOMAIN_CASES = [(p, f) for p in DOMAIN_AWARE for f in formats_for(type(PROJECTIONS[p]()))]


def readable(record, fmt):
    """Any format as searchable text, so one property can be asserted of all of them.

    A binary format is where a property like *the scope statement is always
    printed* would quietly stop being checked — so xlsx is read back and
    flattened rather than skipped.
    """
    return as_text(render.FORMATS[fmt](record))


def rendered(events, fmt, cfg="controller: ACME GmbH\n"):
    return readable(record(events, cfg), fmt)


class TestEveryFormatStatesItsScope:
    """cordata-tech/qedro#3."""

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_on_a_run_that_earns_the_tombstone(self, fmt):
        out = rendered([event(facet=EVIDENCED)], fmt)
        assert "not represented here" in out, f"{fmt} dropped the scope statement"

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_on_a_run_that_does_not(self, fmt):
        assert "not represented here" in rendered([event()], fmt)

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_the_window_is_stated(self, fmt):
        assert "2026-03-01" in rendered([event(facet=EVIDENCED)], fmt)

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_the_art30_items_not_covered_are_named_on_a_run_that_earns_the_mark(self, fmt):
        # The case a later simplification would drop first: a complete record
        # still has no field for (c)-(g), and must still say so. See #12.
        built = record([event(facet=EVIDENCED)])
        assert built.complete
        if fmt == "json":
            art30 = json_lib.loads(render.FORMATS[fmt](built))["scope"]["art30"]
            assert art30["covered"] == ["a", "b", "c", "d", "e", "f", "g"]
            assert art30["not_covered"] == []
        else:
            out = rendered([event(facet=EVIDENCED)], fmt)
            assert "(d) categories of recipients" in out
            assert "(d) and (g) can only be declared" in out

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_recipients_and_security_measures_are_marked_as_asserted(self, fmt):
        # Nothing emits either, so an unmarked value would read as evidence the
        # record does not have. See #13, slice 4.
        cfg = (
            "controller: ACME GmbH\n"
            'jobs:\n  "*":\n'
            "    recipients: the group's fraud bureau\n"
            "    security_measures: pseudonymisation at rest\n"
        )
        built = record([event(facet=EVIDENCED)], cfg)
        if fmt == "json":
            [activity] = json_lib.loads(render.FORMATS[fmt](built))["activities"]
            assert activity["recipients"] == {
                "values": ["the group's fraud bureau"],
                "provenance": "mapping",
            }
        else:
            out = readable(built, fmt)
            assert "the group's fraud bureau" in out
            assert "declared" in out

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_classification_and_what_was_not_classified_survive(self, fmt):
        # Both halves: the category an activity reports, and the datasets that
        # carried none, which must never read as *no personal data*. See #13.
        from .test_ropa import tagged

        built = record(
            [
                tagged(
                    reads=[("wh/vendor_feed", {})],
                    writes=[("wh/scores", {"special_category": "health"})],
                )
            ]
        )
        if fmt == "json":
            [activity] = json_lib.loads(render.FORMATS[fmt](built))["activities"]
            assert activity["classification"][0]["value"] == "health"
            assert activity["classification"][0]["art30_item"] == "c"
            assert activity["unclassified"] == ["wh/vendor_feed"]
        else:
            out = readable(built, fmt)
            assert "health" in out
            assert "wh/vendor_feed" in out

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_a_read_only_activity_is_named(self, fmt):
        # See #22. JSON carries the list; the others carry the sentence.
        from .test_ropa import reading

        built = record([reading("monitor")])
        if fmt == "json":
            scope = json_lib.loads(render.FORMATS[fmt](built))["scope"]
            assert scope["read_only"] == ["acme.fraud/monitor"]
        else:
            # Markdown keeps the marks around a name, the other formats drop them (#74).
            assert "1 activity read datasets and wrote none: acme.fraud/monitor" in readable(
                built, fmt
            ).replace("`", "")

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_a_silent_domain_is_named(self, fmt):
        out = rendered(
            [event(facet=EVIDENCED)], fmt, "controller: ACME GmbH\ndomains: [fraud, marketing]\n"
        )
        assert "marketing" in out


class TestProvenanceSurvives:
    @pytest.mark.parametrize("fmt", FORMATS)
    def test_an_asserted_value_is_distinguishable_from_an_evidenced_one(self, fmt):
        mapped = rendered(
            [event()],
            fmt,
            'controller: ACME GmbH\njobs:\n  "*": {purpose: p, legal_basis: consent}\n',
        )
        evidenced = rendered([event(facet=EVIDENCED)], fmt)
        assert "mapping" in mapped.lower(), f"{fmt} hides that the value came from a file"
        assert mapped != evidenced

    def test_json_carries_provenance_per_field_not_per_row(self):
        # A consumer should not have to re-derive which of the two fields was
        # evidenced when only one of them was.
        payload = json_lib.loads(
            rendered(
                [event(facet={"purpose": "fraud-detection"})],
                "json",
                'controller: ACME GmbH\njobs:\n  "*": {legal_basis: consent}\n',
            )
        )
        [activity] = payload["activities"]
        assert activity["purpose"]["provenance"] == "facet"
        assert activity["legal_basis"]["provenance"] == "mapping"


class TestTheMark:
    def test_printed_when_earned(self):
        assert TOMBSTONE in render.text(record([event(facet=EVIDENCED)]))

    def test_withheld_otherwise(self):
        assert TOMBSTONE not in render.text(record([event()]))

    def test_the_reasons_are_printed_not_only_counted(self):
        out = render.text(record([event()]))
        assert "no purpose or no legal basis" in out

    def test_no_symbol_for_terminals_without_the_glyph(self):
        out = render.text(record([event(facet=EVIDENCED)]), symbol=False)
        assert TOMBSTONE not in out and "[complete]" in out

    def test_markdown_says_so_in_words_as_well(self):
        # A mark in a document somebody prints needs a text equivalent; a bare
        # glyph conveying *complete* is not sufficient on its own.
        out = render.markdown(record([event(facet=EVIDENCED)]))
        assert "stands on emitted evidence" in out


class TestTheRecordIsReadable:
    def test_the_controller_is_named(self):
        # Art. 30(1)(a). A record with no controller on it is not an Art. 30
        # record, so its absence has to be visible rather than blank.
        assert "ACME GmbH" in render.text(record([event(facet=EVIDENCED)]))

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_a_missing_controller_is_a_stated_hole_not_a_blank(self, fmt):
        # Art. 30(1)(a). A record that does not name its controller is not an
        # Art. 30 record, so a blank field is not enough — it has to be a
        # reason the artefact gives for not claiming to be a proof.
        out = readable(build([event()], config=config.Config(), vocabulary=WORDS), fmt)
        assert "no controller is declared" in out

    def test_json_is_valid_json(self):
        json_lib.loads(rendered([event(facet=EVIDENCED)], "json"))

    def test_markdown_table_has_a_row_per_activity(self):
        out = render.markdown(record([event(name="a"), event(name="b")]))
        # The record table only. Since #13 a second table follows it, saying
        # what the data each activity touched is.
        record_table = out.split("## What the data is")[0]
        assert record_table.count("| `acme.fraud/") == 2

    def test_an_unrecognised_value_is_flagged_in_text(self):
        out = render.text(record([event(facet={"purpose": "p", "legal_basis": "vibes"})]))
        assert "not in vocabulary" in out


class TestFormatInference:
    """`--out ropa.md` means markdown.

    Filling a `.md` file with terminal text would be a small lie, and this is
    the one artefact that should not contain any.
    """

    def test_a_markdown_suffix(self):
        assert render.infer("ropa.md") == "markdown"
        assert render.infer("ropa.markdown") == "markdown"

    def test_a_json_suffix(self):
        assert render.infer("record.json") == "json"

    def test_an_xlsx_suffix(self):
        assert render.infer("ropa.xlsx") == "xlsx"

    def test_an_unknown_suffix_falls_back(self):
        assert render.infer("ropa.docx") == "text"

    def test_a_pdf_suffix_means_pdf(self):
        # #37. A document with no PDF, such as a comparison, refuses in a sentence;
        # see TestPdfIsRefusedForWhatIsNotARecord.
        assert render.infer("erasure.pdf") == "pdf"

    def test_no_output_file_at_all(self):
        assert render.infer(None) == "text"

    def test_a_path_with_dots_in_the_directory(self):
        # `./out.d/ropa` has a dot but no suffix on the filename.
        assert render.infer("out.d/ropa") == "text"


class TestEveryProjectionKeepsTheProperties:
    """The renderers dispatch on the artefact, so both axes are asserted.

    A `quality` renderer that dropped the scope statement would sail past a
    test that only ever handed it a `ropa` record — which is the failure mode
    `singledispatch` introduces and this class exists to close.
    """

    @pytest.mark.parametrize(("projection", "fmt"), CASES)
    def test_the_scope_statement_is_printed(self, projection, fmt):
        built = PROJECTIONS[projection]()
        out = readable(built, fmt)
        # Its own sentence, not a shared one: each projection's out-of-view
        # paragraph has to be true of that artefact.
        assert " ".join(built.scope.OUT_OF_VIEW.split()) in out

    @pytest.mark.parametrize(("projection", "fmt"), CASES)
    def test_the_window_is_stated(self, projection, fmt):
        assert "2026-03-01" in readable(PROJECTIONS[projection](), fmt)

    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_the_json_says_what_document_it_is(self, projection):
        """#14: a comparison handed two shapes has to refuse, so it must be able
        to name them. Inferring the projection from which keys are present is a
        guess, and a guess is what this block exists to remove."""
        document = json_lib.loads(render.FORMATS["json"](PROJECTIONS[projection]()))["qedro"]
        assert document["schema"] == render.SCHEMA
        assert document["version"] == __version__
        # The deployer view is the same projection as a different document, and
        # the two are not comparable with each other.
        expected = {"ropa": ("ropa", "art30"), "deployer": ("ropa", "deployer")}
        projected, view = expected.get(projection, (projection, None))
        assert document["projection"] == projected
        assert document.get("view") == view

    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_the_json_is_the_same_bytes_twice(self, projection):
        """No generation timestamp anywhere in it.

        Two runs over the same events that differ by a field naming the run would
        make every diff report a change that is not a change in processing.
        """
        built = PROJECTIONS[projection]()
        assert render.FORMATS["json"](built) == render.FORMATS["json"](built)

    @pytest.mark.parametrize(("projection", "fmt"), CASES)
    def test_files_the_read_passed_over_are_named(self, projection, fmt):
        # #28. Through `Scope.statement()`, which every renderer calls, so a
        # projection added later inherits the row rather than reimplementing it.
        built = PROJECTIONS[projection]()
        built = dataclasses.replace(
            built, scope=dataclasses.replace(built.scope, passed_over=("notes/README.md",))
        )
        if fmt == "json":
            scope = json_lib.loads(render.FORMATS[fmt](built))["scope"]
            assert scope["passed_over"] == ["notes/README.md"]
        else:
            assert "1 file not read" in readable(built, fmt)
            assert "notes/README.md" in readable(built, fmt)
        assert built.complete == PROJECTIONS[projection]().complete

    @pytest.mark.parametrize(("projection", "fmt"), DOMAIN_CASES)
    def test_a_silent_domain_is_named(self, projection, fmt):
        cfg = "controller: ACME GmbH\ndomains: [fraud, marketing]\n"
        assert "marketing" in readable(PROJECTIONS[projection](cfg), fmt)

    @pytest.mark.parametrize(("projection", "fmt"), DOMAIN_CASES)
    def test_a_guessed_domain_is_said_to_be_guessed(self, projection, fmt):
        # Otherwise a wrong guess and a silent domain read the same. See #9.
        # JSON carries the lists rather than the sentence, like every scope count.
        cfg = "controller: ACME GmbH\ndomains: [fraud, marketing]\n"
        built = PROJECTIONS[projection](cfg)
        if fmt == "json":
            scope = json_lib.loads(render.FORMATS[fmt](built))["scope"]
            assert (scope["domains_guessed"], scope["domains_mapped"]) == (["fraud"], [])
        else:
            assert "fraud guessed from the job namespace" in readable(built, fmt)

    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_a_wrapped_line_never_ends_with_art(self, projection):
        # `Art.` at the end of one line and `5(1)(e)` at the start of the next
        # reads as two different things, and a reader checking a legal
        # reference is the one who cannot afford that.
        out = render.text(PROJECTIONS[projection]("controller: ACME GmbH\ndomains: [fraud]\n"))
        assert not [line for line in out.splitlines() if line.rstrip().endswith("Art.")]

    @pytest.mark.parametrize(("projection", "fmt"), CASES)
    def test_a_withheld_mark_carries_its_reasons(self, projection, fmt):
        # Every projection withholds here, for its own reasons: ropa and
        # quality for the silent domain, provenance for the unknown signature.
        cfg = "controller: ACME GmbH\ndomains: [fraud, marketing]\n"
        built = PROJECTIONS[projection](cfg)
        assert not built.complete
        out = readable(built, fmt)
        # Compared without the marks: text, PDF and workbook print a name as itself (#74).
        for reason in built.completeness.reasons:
            assert " ".join(reason.replace("`", "").split()) in out.replace("`", ""), (
                f"{projection}/{fmt} dropped a reason"
            )


class TestQualityRendering:
    """What only this projection can get wrong."""

    @pytest.mark.parametrize("fmt", QUALITY_FORMATS)
    def test_the_domain_filter_and_what_it_left_out_are_rendered(self, fmt):
        # A dataset left out by a wrong domain guess is otherwise
        # indistinguishable from one that does not exist. See #11.
        built = quality.build(
            [
                quality_event(assertions=[check()]),
                quality_event(namespace="acme.crm", job="curate", reads="wh/leads"),
            ],
            config=config.parse("controller: ACME GmbH\n"),
            domains=["fraud"],
        )
        if fmt == "json":
            scope = json_lib.loads(render.FORMATS[fmt](built))["scope"]
            assert scope["domains_filter"] == ["fraud"]
            assert scope["left_out"] == [{"domain": "crm", "datasets": 1, "guessed": True}]
        else:
            out = readable(built, fmt).replace("`", "")
            assert (
                "--domain fraud left out 1 dataset: 1 in crm (guessed from the job namespace)"
                in out
            )

    @pytest.mark.parametrize("fmt", QUALITY_FORMATS)
    def test_unchecked_datasets_are_named_not_only_counted(self, fmt):
        # The names are what somebody acts on. A count alone is a fact nobody
        # can do anything with.
        assert "wh/unchecked" in readable(quality_record(), fmt)

    @pytest.mark.parametrize("fmt", QUALITY_FORMATS)
    def test_a_failure_is_distinguishable_from_a_pass(self, fmt):
        failing = quality.build(
            [quality_event(assertions=[check(success=False)])],
            config=config.parse("controller: A\n"),
        )
        holding = quality.build(
            [quality_event(assertions=[check()])], config=config.parse("controller: A\n")
        )
        assert readable(failing, fmt) != readable(holding, fmt)
        assert "fail" in readable(failing, fmt).lower()

    def test_the_text_form_says_not_checked_in_words(self):
        out = render.text(quality_record())
        assert "Not checked" in out

    def test_json_carries_the_unchecked_list_not_a_number(self):
        payload = json_lib.loads(render.json(quality_record()))
        assert payload["unchecked"] == ["wh/unchecked"]
        assert payload["scope"]["checked"] == 1

    def test_a_renderer_refuses_an_artefact_it_does_not_know(self):
        # singledispatch falls back to the base implementation, which must not
        # quietly render something wrong.
        with pytest.raises(TypeError):
            render.text(object())


class TestProvenanceRendering:
    """What only the chain can get wrong."""

    @pytest.mark.parametrize("fmt", PROVENANCE_FORMATS)
    def test_an_unknown_signature_is_never_rendered_as_unsigned(self, fmt):
        out = readable(provenance_record(), fmt).lower()
        assert "unknown" in out
        assert "not signed" not in out

    @pytest.mark.parametrize("fmt", PROVENANCE_FORMATS)
    def test_a_reported_signature_names_what_reported_it(self, fmt):
        built = provenance.build(
            [provenance_event(writes=["scores"], signed=True)],
            dataset="wh/scores",
            config=config.parse("controller: A\n"),
        )
        assert "cordata_provenance" in readable(built, fmt)

    @pytest.mark.parametrize("fmt", PROVENANCE_FORMATS)
    def test_a_chain_that_ended_says_why_in_the_row(self, fmt):
        assert "nothing in the window produced it" in readable(provenance_record(), fmt)

    def test_json_keeps_the_signature_tri_state(self):
        payload = json_lib.loads(render.json(provenance_record()))
        [step] = [s for s in payload["steps"] if s["production"]]
        # null, never false: a consumer reading false would be inventing a
        # finding the chain does not support.
        assert step["production"]["signed"] is None
        assert step["production"]["authorised"] is False

    def test_the_text_form_indents_by_depth(self):
        out = render.text(provenance_record())
        assert "\n  wh/scores" in out
        assert "\n    wh/raw" in out


class TestDeployerRendering:
    """What only the deployer view can get wrong, asserted in every format."""

    @pytest.mark.parametrize("fmt", DEPLOYER_FORMATS)
    def test_the_consolidated_text_is_cited(self, fmt):
        assert "02024R1689-20260727" in readable(deployer_record(), fmt)

    @pytest.mark.parametrize("fmt", DEPLOYER_FORMATS)
    def test_art_26_is_never_shown_without_its_date(self, fmt):
        # The deployer duties apply to Annex III high-risk systems from
        # 2 December 2027. A format that cited Art. 26 without that would
        # imply they apply today.
        out = readable(deployer_record(), fmt)
        assert "Art. 26" in out or "article_26" in out
        assert "2 December 2027" in out or "2027-12-02" in out

    @pytest.mark.parametrize("fmt", DEPLOYER_FORMATS)
    def test_a_declared_use_case_is_marked_as_declared(self, fmt):
        out = readable(deployer_record(), fmt)
        assert "support-reply-drafts" in out
        assert "declared" in out

    @pytest.mark.parametrize("fmt", DEPLOYER_FORMATS)
    def test_the_model_version_is_named(self, fmt):
        assert "2026-06-fraud-v3" in readable(deployer_record(), fmt)

    def test_json_says_what_is_evidence_and_what_is_declared(self):
        payload = json_lib.loads(render.json(deployer_record()))
        assert payload["use_cases"][0]["evidence"] == "lineage"
        assert payload["declared"][0]["evidence"] == "declared"
        assert payload["declared"][0]["purpose"]["provenance"] == "declared"
        assert payload["declared"][0]["run_records"] is None

    def test_json_never_carries_a_retention_policy(self):
        payload = json_lib.loads(render.json(deployer_record()))
        assert payload["use_cases"][0]["run_records"]["retention_policy"] is None

    def test_json_does_not_decide_the_risk_tier(self):
        payload = json_lib.loads(render.json(deployer_record()))
        assert payload["references"]["high_risk_decided"] is False


def declared_art30_record():
    """An Art. 30 record with one evidenced activity and one declared one."""
    return build(
        [event(facet=EVIDENCED)],
        config=config.parse("controller: ACME GmbH\n"),
        vocabulary=WORDS,
        declared=a_declared(model=""),
    )


class TestDeclaredActivitiesInTheArt30View:
    """cordata-tech/qedro#6, asserted in every format."""

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_a_declared_activity_is_named_and_marked(self, fmt):
        out = readable(declared_art30_record(), fmt)
        assert "support-reply-drafts" in out
        assert "declared" in out

    @pytest.mark.parametrize("fmt", [f for f in FORMATS if f != "json"])
    def test_what_the_events_would_have_said_is_no_lineage_not_blank(self, fmt):
        # An empty Reads cell reads as *touches no data* and 0 runs as *ran
        # zero times*. Neither is known.
        assert "no lineage" in readable(declared_art30_record(), fmt)

    def test_json_uses_null_rather_than_an_empty_list(self):
        payload = json_lib.loads(render.json(declared_art30_record()))
        [entry] = payload["declared"]
        assert entry["reads"] is None and entry["runs"] is None
        assert entry["purpose"]["provenance"] == "declared"
        assert payload["scope"]["declared"] == 1

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_the_scope_statement_is_still_printed_and_still_true(self, fmt):
        built = declared_art30_record()
        out = readable(built, fmt)
        assert " ".join(built.scope.OUT_OF_VIEW.split()) in out
        assert "unless they are declared" in out

    def test_the_mark_is_withheld_with_its_reason_in_text(self):
        out = render.text(declared_art30_record())
        assert TOMBSTONE not in out
        assert "declared with no lineage" in out


class TestArt26ReferencesAreContextNotEvidence:
    """From the platform-side review of #7: an article number beside a list of
    inputs read as if the view had checked representativeness. It had not."""

    @pytest.mark.parametrize("fmt", [f for f in DEPLOYER_FORMATS if f != "json"])
    def test_the_inputs_are_context_for_art_26_4(self, fmt):
        assert "context for Art. 26(4)" in readable(deployer_record(), fmt)

    @pytest.mark.parametrize("fmt", [f for f in DEPLOYER_FORMATS if f != "json"])
    def test_the_records_are_context_for_art_26_6(self, fmt):
        assert "context for Art. 26(6)" in readable(deployer_record(), fmt)

    def test_the_text_form_says_what_they_are_not(self):
        # Whitespace-normalised: the sentence wraps under the value it explains.
        out = " ".join(render.text(deployer_record()).split())
        assert "not a check of relevance or representativeness" in out
        assert "not a retention policy or a compliance finding" in out


class TestOrchestrationParentsAreNamedInEveryFormat:
    """cordata-tech/qedro#8: a job left out of the activities is named in the scope."""

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_the_parent_is_named(self, fmt):
        from .test_ropa import orchestrated

        built = build(orchestrated(), config=config.parse("controller: A\n"), vocabulary=WORDS)
        out = readable(built, fmt)
        assert "dbt/dbt-run-project" in out

    def test_json_lists_the_parents(self):
        from .test_ropa import orchestrated

        built = build(orchestrated(), config=config.parse("controller: A\n"), vocabulary=WORDS)
        payload = json_lib.loads(render.json(built))
        assert payload["scope"]["parents"] == ["dbt/dbt-run-project"]
        assert [a["job"] for a in payload["activities"]] == ["dbt/model.orders"]


class TestTheComparisonRendersInEveryFormat:
    """#14. A comparison is an artefact like any other, with one difference.

    **It prints no mark in any format.** ∎ means *this artefact stands on its own
    evidence*, and a comparison's evidence is two documents it cannot verify.
    What every format prints instead is each record's own verdict — so nothing
    here can be read as a mark this artefact earned.

    Where a property reads differently for a machine, the JSON case is asserted
    separately rather than skipped: a consumer wants `"loses_evidence": true` and
    a reader wants *evidence lost*, and neither should be made to take the other.
    """

    @staticmethod
    def built(before=None, after=None, **kw):
        return compared(
            document(before if before is not None else [activity()]),
            document(after if after is not None else [activity()], **kw),
        )

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_no_format_prints_the_mark(self, fmt):
        # Two identical records: the case where a renderer that borrowed the
        # record's verdict would most plausibly print one.
        assert TOMBSTONE not in readable(self.built(), fmt)

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_every_format_states_what_a_comparison_cannot_verify(self, fmt):
        assert "verifies neither" in readable(self.built(), fmt)

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_every_format_reports_a_regression_with_the_value_unchanged(self, fmt):
        built = self.built(after=[activity(provenance="mapping")])
        out = readable(built, fmt)
        assert "fraud-detection" in out
        if fmt == "json":
            [finding] = [
                f for f in json_lib.loads(render.json(built))["findings"] if f["field"] == "purpose"
            ]
            assert finding["loses_evidence"] is True
            assert finding["before"]["provenance"] == "facet"
            # And the words the text prints, so a console shows qedro's sentence
            # rather than composing its own from the fields.
            assert finding["says"] == "fraud-detection, unchanged"
            assert finding["costs"] == "evidence lost: emitted facet → mapping file"
        else:
            # The words, not the enum: a reader has not read `Provenance`.
            assert "emitted facet" in out
            assert "mapping file" in out

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_every_format_carries_both_verdicts(self, fmt):
        built = self.built(complete=False)
        if fmt == "json":
            scope = json_lib.loads(render.json(built))["scope"]
            assert (scope["before"]["complete"], scope["after"]["complete"]) == (True, False)
        else:
            out = readable(built, fmt)
            assert "stands on its own evidence" in out
            assert "does not claim to be a proof" in out

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_every_format_carries_the_cautions(self, fmt):
        assert "different sources" in readable(self.built(source="s3://exports"), fmt)

    @pytest.mark.parametrize("fmt", COMPARISON_FORMATS)
    def test_a_comparison_with_no_findings_says_so_rather_than_printing_nothing(self, fmt):
        built = self.built()
        assert not built.changes
        assert "unchanged" in readable(built, fmt)

    def test_the_json_names_its_own_shape(self):
        payload = json_lib.loads(render.json(self.built()))
        assert payload["qedro"]["projection"] == "diff"
        assert payload["qedro"]["schema"] == render.SCHEMA

    def test_the_json_uses_null_for_a_side_that_was_not_there(self):
        built = compared(document(), document([activity()]))
        [finding] = json_lib.loads(render.json(built))["findings"]
        # `null` rather than an empty value: a dataset that was not there is not
        # a dataset with an empty name, and a consumer should not have to tell
        # them apart by guessing.
        assert finding["before"] is None and finding["after"] is None
        assert finding["change"] == "added"

    def test_the_workbook_names_what_was_lost_rather_than_printing_true(self):
        built = self.built(after=[activity(provenance="mapping")])
        book = load_workbook(BytesIO(render.xlsx(built)))
        assert book.sheetnames == ["Findings", "Scope"]
        # The column a reader filters on to find lost evidence has to say what
        # was lost; `TRUE` in that cell says nothing.
        assert any(
            cell.value == "evidence lost" for row in book["Findings"].iter_rows() for cell in row
        )


class TestTheErasureRecordRendersInEveryFormat:
    """#4. One rule outranks the rest here: **it reports datasets, not rows.**

    The standing sentence is the only thing standing between this artefact and
    the claim it must never make, so it is asserted per format on a record that
    *earns* the mark — the case where a renderer could most plausibly drop it
    and nothing else would look wrong.
    """

    @staticmethod
    def unreached():
        """A descendant nothing rewrote since the erasure — the work list."""
        from .test_erasure import ERASED, at, chain
        from .test_erasure import event as erasure_event

        events = [
            *chain(day=3),
            erasure_event("stale", reads=[ERASED], writes=["wh/old"], day=3),
        ]
        return erasure.build(
            events,
            dataset=ERASED,
            config=config.parse("controller: ACME GmbH\n"),
            since=at(5),
        )

    @pytest.mark.parametrize("fmt", ERASURE_FORMATS)
    def test_every_format_says_it_reports_datasets_and_not_rows(self, fmt):
        out = readable(erasure_record(), fmt)
        assert "covers datasets, not rows" in out
        assert "no lineage event carries that" in out

    @pytest.mark.parametrize("fmt", ERASURE_FORMATS)
    def test_including_on_a_record_that_earns_the_mark(self, fmt):
        built = erasure_earned()
        assert built.complete
        assert "not proof that it was complete" in readable(built, fmt)

    @pytest.mark.parametrize("fmt", ERASURE_FORMATS)
    def test_every_format_states_where_the_tombstone_came_from(self, fmt):
        # An instant somebody typed and an instant somebody emitted are the
        # same date and a different claim, which is the provenance rule
        # applied to this projection.
        if fmt == "json":
            emitted = json_lib.loads(render.json(erasure_earned()))["tombstone"]
            typed = json_lib.loads(render.json(erasure_record()))["tombstone"]
            assert (emitted["evidenced"], emitted["lifecycle_state"]) == (True, "DROP")
            assert (typed["evidenced"], typed["provenance"]) == (False, "declared")
        else:
            assert "emitted drop" in readable(erasure_earned(), fmt)
            assert "not emitted" in readable(erasure_record(), fmt)

    @pytest.mark.parametrize("fmt", ERASURE_FORMATS)
    def test_every_format_names_a_descendant_the_erasure_did_not_reach(self, fmt):
        built = self.unreached()
        out = readable(built, fmt)
        assert "wh/old" in out
        if fmt == "json":
            # A consumer gets the field, not the phrasing.
            payload = json_lib.loads(render.json(built))
            assert all(d["reached"] is False for d in payload["descendants"])
        else:
            assert "not written" in out

    def test_the_json_uses_null_for_a_descendant_nothing_rewrote(self):
        payload = json_lib.loads(render.json(self.unreached()))
        [unreached] = [d for d in payload["descendants"] if d["dataset"] == "wh/old"]
        # `null` rather than a date or `false`: *nothing rewrote it* and *we
        # could not tell* are different answers, and `incomplete_runs` is the
        # second one.
        assert unreached["written"] == ""
        assert unreached["reached"] is False

    def test_the_workbook_tints_what_the_erasure_did_not_reach_and_says_so(self):
        book = load_workbook(BytesIO(render.xlsx(self.unreached())))
        assert book.sheetnames == ["Descendants", "Scope"]
        values = [c.value for row in book["Descendants"].iter_rows() for c in row if c.value]
        assert "not written since the erasure" in values
        # No column headed *erased*: that would read as the row-level claim.
        assert not any(isinstance(v, str) and v.strip() == "Erased" for v in values)


class TestThePdf:
    """#37: the erasure record as a document somebody files, prints and signs."""

    def test_the_same_record_gives_the_same_bytes(self):
        # No creation date and no random document id, so a PDF is reproducible
        # from its events, as the JSON is.
        assert render.pdf(erasure_record()) == render.pdf(erasure_record())

    def test_the_diagram_labels_every_state_in_words(self):
        # The tint marks what the proof does not reach; the label says it too,
        # so the page reads in grey print.
        text = as_text(render.pdf(erasure_record()))
        assert "erased —" in text
        assert "not written since the erasure" in text or "written, how not reported" in text

    def test_the_verdict_comes_before_the_findings(self):
        text = as_text(render.pdf(erasure_record()))
        assert text.index("does not claim to be a proof") < text.index("Descendants")

    def test_an_earned_record_states_the_sentence_the_mark_finishes(self):
        text = as_text(render.pdf(erasure_earned()))
        assert "Every descendant was written after the emitted drop." in text


def provenance_signed(cfg="controller: ACME GmbH\n"):
    return provenance.build(
        [provenance_event(writes=["scores"], signed=True)],
        dataset="wh/scores",
        config=config.parse(cfg),
    )


class TestTheProvenancePdf:
    """#37: the chain from a published dataset back to the commits that made it."""

    def test_the_same_record_gives_the_same_bytes(self):
        assert render.pdf(provenance_record()) == render.pdf(provenance_record())

    def test_each_step_says_its_signature_in_words(self):
        assert "signature unknown" in as_text(render.pdf(provenance_record()))
        signed = as_text(render.pdf(provenance_signed()))
        assert "signed" in signed
        assert "not signed" not in signed and "signature unknown" not in signed

    def test_the_tint_is_explained_only_where_a_box_is_tinted(self):
        # A chain whose ending is a source still has no tinted box: an ending is
        # where the window stops, not a step the proof failed to reach.
        assert "Tinted boxes" in as_text(render.pdf(provenance_record()))
        assert "Tinted boxes" not in as_text(render.pdf(provenance_signed()))

    def test_an_earned_chain_states_the_sentence_the_mark_finishes(self):
        text = as_text(render.pdf(provenance_signed()))
        assert "Every step ran under a signed commit." in text

    def test_the_caption_says_what_a_line_joins_in_a_whole_sentence(self):
        # It read "to one its producing run read", with the "that" missing.
        text = " ".join(as_text(render.pdf(provenance_record())).split())
        assert "Each line joins a dataset to one that its producing run read." in text


class TestTheArt30Pdf:
    """#37: the record a DPO signs and a supervisory authority asks to see."""

    def test_the_same_record_gives_the_same_bytes(self):
        assert render.pdf(ropa_record()) == render.pdf(ropa_record())

    def test_an_earned_record_states_the_sentence_the_mark_finishes(self):
        text = as_text(render.pdf(record([event(facet=EVIDENCED)])))
        assert "Every activity stands on emitted evidence." in text

    def test_a_withheld_record_gives_its_reasons_before_the_activities(self):
        text = as_text(render.pdf(record([event()])))
        assert text.index("does not claim to be a proof") < text.index("The activities")
        assert "no purpose or no legal basis" in text

    def test_the_tint_is_explained_only_where_a_row_is_tinted(self):
        assert "Tinted rows" in as_text(render.pdf(record([event()])))
        assert "Tinted rows" not in as_text(render.pdf(record([event(facet=EVIDENCED)])))

    def test_every_item_says_where_its_value_came_from(self):
        text = as_text(render.pdf(record([event(facet=EVIDENCED)])))
        for item in "bcdefg":
            assert f"Art. 30(1)({item})" in text
        assert "emitted facet" in text

    def test_an_item_nothing_reported_says_so_rather_than_staying_blank(self):
        # A dash alone would read as *no special categories here*.
        assert "nothing reported" in as_text(render.pdf(record([event(facet=EVIDENCED)])))

    def test_a_missing_controller_is_said_not_left_blank(self):
        assert "No controller is declared" in as_text(render.pdf(ropa_record(cfg="")))


def quality_failing(cfg="controller: ACME GmbH\n"):
    """Every dataset in view checked, so the history earns the mark, and one of its
    expectations failed: the mark says the account is complete, not that the data
    is good."""
    failed = check("expect_column_values_to_be_unique", success=False)
    return quality.build([quality_event(assertions=[check(), failed])], config=config.parse(cfg))


class TestTheQualityPdf:
    """#56: the assertion history as a document somebody files beside the record."""

    def test_the_same_record_gives_the_same_bytes(self):
        assert render.pdf(quality_record()) == render.pdf(quality_record())

    def test_a_withheld_history_gives_its_reasons_before_the_assertions(self):
        text = as_text(render.pdf(quality_record()))
        assert text.index("This history does not claim to be a proof") < text.index("wh/scores")
        assert "carry no assertions at all" in text

    def test_an_earned_history_states_the_sentence_the_mark_finishes(self):
        text = as_text(render.pdf(quality_failing()))
        assert "This history accounts for every dataset in view." in text

    def test_a_failed_expectation_says_so_in_words_and_only_then_is_a_tint_explained(self):
        failing = as_text(render.pdf(quality_failing()))
        # In its own row, not only in the note under the table, which names the word.
        assert "expect_column_values_to_be_unique on tx_id FAILED" in failing
        assert "expect_column_values_to_not_be_null on tx_id held" in failing
        assert "Tinted rows" in failing
        assert "Tinted rows" not in as_text(render.pdf(quality_record()))

    def test_every_dataset_with_no_assertions_is_named_not_only_counted(self):
        # The list somebody works through, as the workbook's sheet is: a truncated
        # work list reads as a finished one.
        unchecked = [quality_event(reads=f"wh/unchecked_{i:02}", run=f"u{i}") for i in range(30)]
        history = quality.build(
            [quality_event(assertions=[check()]), *unchecked],
            config=config.parse("controller: ACME GmbH\n"),
        )
        text = as_text(render.pdf(history))
        assert "Not checked is not the same as passed." in text
        assert all(f"wh/unchecked_{i:02}" in text for i in range(30))


def deployer_earned(cfg="controller: ACME GmbH\n"):
    """One use case whose purpose and legal basis were emitted, so the view earns the mark."""
    events = [deployer_event(model="2026-06-fraud-v3", facet=EVIDENCED)]
    record = build(events, config=config.parse(cfg), vocabulary=WORDS)
    return deployer.build(record, events)


class TestTheDeployerPdf:
    """#56: the deployer view as a document beside the Art. 30 record it is a view of."""

    def test_the_same_record_gives_the_same_bytes(self):
        assert render.pdf(deployer_record()) == render.pdf(deployer_record())

    def test_a_withheld_view_gives_its_reasons_before_the_use_cases(self):
        text = as_text(render.pdf(deployer_record()))
        assert text.index("This view does not claim to be a proof") < text.index(
            "acme.fraud/scored"
        )

    def test_an_earned_view_states_the_sentence_the_mark_finishes(self):
        text = as_text(render.pdf(deployer_earned()))
        assert "Every AI use case in view stands on emitted evidence." in text

    def test_it_says_when_art_26_applies_and_that_it_decides_nothing(self):
        text = as_text(render.pdf(deployer_record()))
        assert deployer.APPLIES_FROM in text
        assert deployer.NOT_DECIDED in text

    def test_each_use_case_gives_its_model_and_its_latest_inputs_as_context_only(self):
        text = as_text(render.pdf(deployer_earned()))
        # The model's own line, with its runs and dates: the version alone also
        # appears in the latest run's row, so would pass without it.
        assert "2026-06-fraud-v3: 1 run, 2026-03-01 to 2026-03-01" in text
        assert "raw.transactions" in text
        # What a list of inputs and a span of records are for, and what they are not.
        assert "not a check of relevance or representativeness" in text
        assert "not a retention policy or a compliance finding" in text

    def test_a_declared_use_says_it_has_no_lineage(self):
        text = as_text(render.pdf(deployer_record()))
        assert "support-reply-drafts (crm) — declared, no lineage" in text
        assert "vendor assistant" in text and "pasted into the vendor UI" in text


class TestTheWordmark:
    """QEDR and its square head every PDF, the square filled only when earned."""

    @pytest.mark.parametrize("projection", ["ropa", "provenance", "erasure"])
    def test_every_pdf_starts_with_it(self, projection):
        # Past the footer, which is drawn on the page before its content.
        text = as_text(render.pdf(PROJECTIONS[projection]()))
        assert text.split("page 1", 1)[1].lstrip().startswith("QEDR")

    @pytest.mark.parametrize("projection", ["ropa", "provenance", "erasure"])
    def test_every_pdf_declares_its_language_so_a_screen_reader_need_not_guess(self, projection):
        # #92: without /Lang a screen reader picks a voice by guessing, and reads an
        # English record in whatever language the reader's system is set to.
        from pypdf import PdfReader

        catalog = PdfReader(BytesIO(render.pdf(PROJECTIONS[projection]()))).trailer["/Root"]
        assert catalog["/Lang"] == "en"

    def test_the_square_is_filled_only_on_a_record_that_earns_the_mark(self):
        from qedro.pdf import _Wordmark

        class Canvas:
            def __init__(self):
                self.rects = []

            def rect(self, *args, stroke, fill):
                self.rects.append(fill)

            def __getattr__(self, name):
                return lambda *args, **kwargs: None

        for complete, filled in ((True, 1), (False, 0)):
            mark = _Wordmark(complete)
            mark.canv = Canvas()
            mark.draw()
            assert mark.canv.rects == [filled]


class TestALongKeyIsKeptWhole:
    """A dataset key breaks after a `/`, never inside a name (#37)."""

    def test_a_key_that_fits_is_left_alone(self):
        from reportlab.lib.units import mm

        from qedro.pdf import _key

        assert "<br/>" not in _key("wh/scores", 60 * mm).text

    def test_a_key_too_wide_breaks_after_its_last_slash_that_fits(self):
        from reportlab.lib.units import mm

        from qedro.pdf import _key

        name = "fraud_curated.transactions_scored_" * 2
        assert _key(f"cordata://fraud/{name}", 60 * mm).text.endswith(f"<br/>{name}")


class TestPdfIsRefusedForWhatIsNotARecord:
    """Every record has a PDF since #56; a comparison has none, and says so in a
    sentence that offers the formats it does have rather than promising one."""

    def test_a_comparison_is_named_and_its_other_formats_offered(self):
        from qedro.errors import UsageError

        with pytest.raises(UsageError) as caught:
            render.pdf(compared(document([activity()]), document([activity()])))
        said = str(caught.value)
        assert "not for a comparison" in said and ".xlsx" in said
        assert "not yet" not in said and "meanwhile" not in said

    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_every_record_has_one(self, projection):
        assert render.pdf(PROJECTIONS[projection]()).startswith(b"%PDF")

    def test_without_the_extra_the_command_is_named(self, monkeypatch):
        # `qedro.pdf` imports reportlab at module scope, so a missing extra is an
        # ImportError on importing it — which `None` in sys.modules reproduces.
        import sys

        import qedro
        from qedro.errors import UsageError

        monkeypatch.setitem(sys.modules, "qedro.pdf", None)
        monkeypatch.delattr(qedro, "pdf", raising=False)
        with pytest.raises(UsageError, match=r"pip install 'qedro\[pdf\]'"):
            render.pdf(erasure_record())


class TestTheJsonCarriesTheVerdictsSentence:
    """`earned` in the JSON is the sentence the text prints beside the mark, so a
    consumer shows the same words instead of composing its own."""

    @pytest.mark.parametrize("projection", sorted(PROJECTIONS))
    def test_it_is_the_texts_sentence(self, projection):
        record = PROJECTIONS[projection]()
        earned = json_lib.loads(render.json(record))["earned"]
        assert earned
        complete = dataclasses.replace(
            record, completeness=dataclasses.replace(record.completeness, reasons=())
        )
        assert earned in render.text(complete)

    def test_the_erasure_tombstone_carries_its_line(self):
        payload = json_lib.loads(render.json(erasure_earned()))
        assert payload["tombstone"]["describe"].endswith("— emitted drop")
        assert payload["earned"] == "every descendant was written after the emitted drop"

    def test_each_provenance_step_carries_the_lines_the_text_prints(self):
        record = PROJECTIONS["provenance"]()
        text = render.text(record)
        steps = json_lib.loads(render.json(record))["steps"]
        described = [s["production"]["describe"] for s in steps if s["production"]]
        assert described
        for lines in described:
            assert set(lines) == {"code", "signature", "source", "platform"}
            for key in ("code", "signature"):
                assert lines[key] in text


@pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
def test_every_format_states_the_checks_a_steps_inputs_carried(fmt):
    # #64: the failed check on the prices, and the reference data nothing checked.
    from qedro import config as config_module
    from qedro.provenance import build

    from .test_provenance import fund_feed

    record = build(
        fund_feed(),
        dataset="wh/charges",
        config=config_module.parse("controller: ACME GmbH\n"),
    )
    rendered = render.FORMATS[fmt](record)
    if fmt == "xlsx":
        from io import BytesIO

        from openpyxl import load_workbook

        book = load_workbook(BytesIO(rendered))
        text = " ".join(str(c.value) for row in book["Chain"].iter_rows() for c in row if c.value)
    else:
        text = as_text(rendered)
    text = " ".join(text.split())
    assert "every share class has a price" in text
    assert "no checks reported" in text
