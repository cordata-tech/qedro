"""Purposes and legal bases stated once for the organisation or a domain (#50).

`qedro.yaml` can state a purpose, a legal basis, recipients and security measures
under `defaults:` for every job, or under a domain in `domains:` for the jobs in
it, beside the rules under `jobs:`. The lowest level that sets a field supplies
it, and the record names that level. A value from any level is an assertion, so
it withholds the mark exactly as a rule's does.
"""

from __future__ import annotations

import json
import re
from io import BytesIO

import pytest

from qedro import config, explain, render, signoff, staleness, vocabulary
from qedro.attribution import MAPPING, Attributor
from qedro.config import DOMAIN, ORGANISATION, SYSTEM, Stated
from qedro.errors import ConfigError
from qedro.events import parse_event
from qedro.ropa import Provenance, Record, build

WORDS = vocabulary.load()
CONTROLLER = "controller: ACME GmbH\n"

#: Words that would turn an explanation into a judgement, as in test_explain.py.
JUDGEMENT = re.compile(
    r"\b(lawful|unlawful|valid|invalid|correct|incorrect|compliant|compliance|"
    r"verified|proves?|proven|approved|sufficient|adequate)\b",
    re.IGNORECASE,
)

#: Every level at once: the organisation sets a legal basis and a security
#: measure, `billing` a purpose and its own legal basis, `crm` only a purpose, and
#: a rule for the fraud scorer only a purpose and its recipients.
LEVELS = """\
defaults:
  legal_basis: legitimate-interest
  security_measures:
    - single sign-on
domains:
  fraud:
  billing:
    purpose: invoicing
    legal_basis: contract
  crm:
    purpose: customer-administration
jobs:
  "acme.fraud/scored":
    purpose: fraud-detection
    recipients:
      - the fraud bureau
"""


def event(job, run="r1", *, reads=("wh/raw.x",), writes=("wh/curated.y",), facet=None):
    namespace, _, name = job.partition("/")
    raw = {
        "eventType": "COMPLETE",
        "eventTime": "2026-03-01T10:00:00Z",
        "run": {"runId": f"{job}-{run}"},
        "job": {"namespace": namespace, "name": name, "facets": {}},
        "inputs": [{"namespace": "wh", "name": k.partition("/")[2]} for k in reads],
        "outputs": [{"namespace": "wh", "name": k.partition("/")[2]} for k in writes],
    }
    if facet:
        raw["job"]["facets"]["processing"] = facet
    parsed = parse_event(raw)
    assert parsed is not None
    return parsed


JOBS = ("acme.fraud/scored", "acme.billing/invoices", "acme.crm/customers", "acme.fraud/other")


def record(cfg: str = LEVELS, jobs=JOBS, *, events=None) -> Record:
    return build(
        events if events is not None else [event(j) for j in jobs],
        config=config.parse(CONTROLLER + cfg),
        vocabulary=WORDS,
    )


def activity(out: Record, job: str):
    [found] = [a for a in out.activities if a.key == job]
    return found


class TestTheLevelsInQedroYaml:
    def test_domains_listed_by_name_read_as_they_did(self):
        cfg = config.parse(CONTROLLER + "domains:\n  - fraud\n  - crm\n")
        assert cfg.domains == ("fraud", "crm")
        assert cfg.domain_defaults == {}
        assert cfg.organisation is None

    def test_a_mapping_of_domains_names_them_in_order_and_keeps_their_defaults(self):
        cfg = config.parse(CONTROLLER + LEVELS)
        assert cfg.domains == ("fraud", "billing", "crm")
        assert set(cfg.domain_defaults) == {"billing", "crm"}
        assert cfg.domain_defaults["billing"].legal_basis == "contract"
        assert cfg.organisation is not None
        assert cfg.organisation.security_measures == ("single sign-on",)

    def test_a_domain_with_nothing_under_it_sets_no_defaults(self):
        assert "fraud" not in config.parse(CONTROLLER + LEVELS).domain_defaults

    def test_an_empty_defaults_section_sets_none(self):
        assert config.parse(CONTROLLER + "defaults:\n").organisation is None

    def test_each_default_keeps_the_line_it_is_on(self):
        cfg = config.parse(CONTROLLER + LEVELS)
        assert cfg.organisation is not None and cfg.organisation.line == 2
        assert cfg.domain_defaults["billing"].line == 8

    @pytest.mark.parametrize(
        ("key", "why"),
        [
            ("domain", "a job's domain is set by its rule"),
            ("out_of_scope", "leaving a job out is said of that job"),
        ],
    )
    def test_a_default_cannot_place_a_job_in_a_domain_or_leave_it_out(self, key, why):
        with pytest.raises(ConfigError, match=why):
            config.parse(CONTROLLER + f"defaults:\n  {key}: x\n")
        with pytest.raises(ConfigError, match=rf"`domains: crm`.*{why}"):
            config.parse(CONTROLLER + f"domains:\n  crm:\n    {key}: x\n")

    def test_a_default_that_is_not_a_mapping_is_refused(self):
        with pytest.raises(ConfigError, match="`defaults` in qedro.yaml should be a mapping"):
            config.parse(CONTROLLER + "defaults: contract\n")


class TestTheLowestLevelSupplies:
    def test_a_rule_then_the_domain_then_the_organisation_field_by_field(self):
        out = record()
        scored = activity(out, "acme.fraud/scored")
        assert (scored.purpose.value, scored.purpose.stated.level) == ("fraud-detection", SYSTEM)
        # The rule sets no legal basis, `fraud` sets nothing, so the organisation's.
        assert scored.legal_basis.value == "legitimate-interest"
        assert scored.legal_basis.stated.level == ORGANISATION
        invoices = activity(out, "acme.billing/invoices")
        assert (invoices.purpose.value, invoices.legal_basis.value) == ("invoicing", "contract")
        assert invoices.legal_basis.stated == Stated(DOMAIN, "billing", 8)
        customers = activity(out, "acme.crm/customers")
        assert customers.purpose.stated == Stated(DOMAIN, "crm", 11)
        assert customers.legal_basis.stated.level == ORGANISATION

    def test_nothing_at_any_level_leaves_the_field_absent(self):
        other = activity(record(), "acme.fraud/other")
        assert other.purpose.provenance is Provenance.ABSENT
        assert other.purpose.stated is None
        assert "purpose" not in other.stated

    def test_a_rule_naming_recipients_names_all_of_them(self):
        cfg = LEVELS.replace("legal_basis: legitimate-interest", "recipients: [the auditor]")
        scored = activity(record(cfg), "acme.fraud/scored")
        assert scored.recipients == ("the fraud bureau",)
        assert scored.stated["recipients"].level == SYSTEM
        customers = activity(record(cfg), "acme.crm/customers")
        assert customers.recipients == ("the auditor",)
        assert customers.stated["recipients"].level == ORGANISATION

    def test_a_rule_placing_a_job_in_a_domain_gives_it_that_domains_defaults(self):
        cfg = LEVELS + '  "acme.fraud/other":\n    domain: billing\n'
        other = activity(record(cfg), "acme.fraud/other")
        assert other.domain == "billing"
        assert (other.purpose.value, other.purpose.stated.level) == ("invoicing", DOMAIN)

    def test_an_emitted_facet_wins_over_every_level(self):
        facet = {"purpose": "scoring", "legal_basis": "consent"}
        out = record(events=[event("acme.crm/customers", facet=facet)])
        customers = activity(out, "acme.crm/customers")
        assert customers.purpose.provenance is Provenance.FACET
        assert customers.legal_basis.value == "consent"
        assert "purpose" not in customers.stated and "legal_basis" not in customers.stated
        # Security measures come from the mapping file or nowhere.
        assert customers.stated["security_measures"].level == ORGANISATION

    def test_a_job_a_rule_leaves_out_takes_no_default_and_stays_out(self):
        cfg = LEVELS + '  "acme.crm/*":\n    out_of_scope: reference data only\n'
        out = record(cfg)
        assert "acme.crm/customers" not in {a.key for a in out.activities}
        assert [left.job for left in out.scope.left_out] == ["acme.crm/customers"]


class TestAnInheritedValueIsAnAssertion:
    def test_it_withholds_the_mark_exactly_as_a_rule_does(self):
        jobs = ("acme.crm/customers",)
        by_rule = record(
            'jobs:\n  "acme.crm/*":\n    purpose: p\n    legal_basis: contract\n', jobs
        )
        by_domain = record("domains:\n  crm:\n    purpose: p\n    legal_basis: contract\n", jobs)
        by_organisation = record("defaults:\n  purpose: p\n  legal_basis: contract\n", jobs)
        for out in (by_rule, by_domain, by_organisation):
            customers = activity(out, "acme.crm/customers")
            assert customers.purpose.provenance is Provenance.MAPPING
            assert not customers.evidenced
            assert not out.complete
            assert out.completeness.reasons == by_rule.completeness.reasons
        assert "relies on the mapping file" in by_domain.completeness.reasons[0]

    def test_a_default_does_not_hide_a_job_that_reads_and_writes_nothing(self):
        # Only a rule for the job itself says what it is (#70); a default says
        # nothing about any job in particular.
        command = event("spark/set_catalog", reads=(), writes=())
        out = record(
            "defaults:\n  purpose: p\n  legal_basis: contract\n",
            events=[event("acme.crm/customers"), command],
        )
        assert out.scope.no_datasets == ("spark/set_catalog",)


def payload(out: Record) -> dict:
    return json.loads(render.json(out))


class TestTheRecordNamesTheLevel:
    def test_the_json_names_it_beside_the_fields_a_sign_off_covers(self):
        stated = {a["job"]: a["stated"] for a in payload(record())["activities"]}
        assert stated["acme.fraud/scored"] == {
            "purpose": {"level": "system", "name": "acme.fraud/scored", "line": 14},
            "legal_basis": {"level": "organisation", "name": None, "line": 2},
            "recipients": {"level": "system", "name": "acme.fraud/scored", "line": 14},
            "security_measures": {"level": "organisation", "name": None, "line": 2},
        }
        assert stated["acme.billing/invoices"]["purpose"]["name"] == "billing"
        assert stated["acme.fraud/other"]["purpose"] is None

    def test_a_value_moved_from_a_rule_to_a_default_unchanged_reopens_no_approval(self):
        jobs = ("acme.crm/customers",)
        by_rule = record('jobs:\n  "acme.crm/*":\n    purpose: p\n', jobs)
        by_domain = record("domains:\n  crm:\n    purpose: p\n", jobs)
        assert signoff.statements(payload(by_rule)) == signoff.statements(payload(by_domain))
        assert payload(by_rule) != payload(by_domain)

    def test_a_domains_default_says_which_domain_and_that_no_rule_matches(self):
        invoices = activity(record(), "acme.billing/invoices")
        said = explain.activity_value(
            invoices,
            "purpose",
            invoices.purpose,
            references=record().references,
            vocabulary="gdpr",
        )
        assert said.text == (
            "Asserted in qedro.yaml (line 8), the `billing` domain's default, because "
            "`acme.billing/invoices` emitted no purpose in a `processing` facet, and no rule "
            "matches it."
        )
        assert [(link.kind, link.id, link.line) for link in said.rests_on] == [
            ("file", "domains.billing", 8)
        ]

    def test_the_organisations_default_names_each_level_below_it_that_sets_none(self):
        out = record()
        scored = activity(out, "acme.fraud/scored")
        said = explain.activity_value(
            scored,
            "legal_basis",
            scored.legal_basis,
            references=out.references,
            vocabulary="gdpr",
        )
        assert said.text.startswith(
            "Asserted in qedro.yaml (line 2), the organisation's default, because "
            "`acme.fraud/scored` emitted no legal basis in a `processing` facet, and rule "
            "`acme.fraud/scored` sets none."
        )
        assert said.rests_on[0].id == "defaults"

    def test_a_value_nothing_states_names_every_default_it_consulted(self):
        cfg = "defaults:\n  legal_basis: contract\ndomains:\n  fraud:\n    legal_basis: x\n"
        out = record(cfg, ("acme.fraud/other",))
        other = activity(out, "acme.fraud/other")
        said = explain.activity_value(
            other, "purpose", other.purpose, references=out.references, vocabulary="gdpr"
        )
        assert said.text == (
            "Nothing states a purpose: `acme.fraud/other` emitted none in a `processing` "
            "facet, no rule in qedro.yaml matches it, the `fraud` domain's default sets none, "
            "and the organisation's default sets none."
        )
        assert [link.id for link in said.rests_on] == ["domains.fraud", "defaults"]

    def test_a_list_from_a_default_says_which_and_what_below_it_named_none(self):
        out = record()
        scored = activity(out, "acme.fraud/scored")
        said = explain.activity_list(
            scored, "security_measures", scored.security_measures, references=out.references
        )
        assert said.text.startswith(
            "Asserted in qedro.yaml (line 2), the organisation's default, since rule "
            "`acme.fraud/scored` sets none."
        )
        none = explain.activity_list(
            activity(out, "acme.billing/invoices"), "recipients", (), references=out.references
        )
        assert none.text == (
            "Nothing names recipients for `acme.billing/invoices`: lineage carries none, no "
            "rule in qedro.yaml matches it, the `billing` domain's default sets none, and the "
            "organisation's default sets none."
        )

    def test_no_explanation_of_a_level_judges_the_value(self):
        for item in explain.every(record()):
            assert not JUDGEMENT.search(item.explanation.text), item.explanation.text

    def test_every_format_names_it(self):
        from openpyxl import load_workbook

        from qedro import pdf, xlsx

        out = record()
        said = "the `billing` domain's default"
        assert said in json.dumps(payload(out)["explain"])
        assert said in render.explanations(out, markdown=True)
        assert "the billing domain's default" in render.explanations(out)
        book = load_workbook(BytesIO(xlsx.workbook(out)))
        rows = list(book["Explanations"].iter_rows(min_row=2, values_only=True))
        assert any("the billing domain's default" in str(row[3]) for row in rows)
        invoices = activity(out, "acme.billing/invoices")
        rows = pdf._explained(pdf._activity_rows(invoices), pdf._activity_whys(out, invoices))
        purpose = next(r for r in rows if r.label == "Purpose")
        assert "the billing domain's default" in purpose.why[0]


class TestAChangeTracedToADefault:
    def test_names_the_default_that_now_supplies_it_and_its_line(self):
        events = [event("acme.billing/invoices")]
        signed = record("domains:\n  billing:\n    purpose: invoicing\n", events=events)
        fresh = record("domains:\n  billing:\n    purpose: billing-run\n", events=events)
        result = staleness.check(
            payload(signed),
            payload(fresh),
            origin="ropa.json",
            attributor=Attributor(fresh, events),
        )
        [state] = [a for a in result.activities if a.key == "acme.billing/invoices"]
        [cause] = [
            c for ch, c in zip(state.changes, state.causes, strict=True) if ch.label == "purpose"
        ]
        assert cause.cause == MAPPING
        assert (cause.rule, cause.file, cause.line) == ("", "qedro.yaml", 3)
        assert cause.says.startswith(
            "supplied by the `billing` domain's default in qedro.yaml line 3"
        )
