"""`qedro rules`: what each rule and default governs, and what an edit reopens (#50).

A rule or default *governs* the activities it is consulted for: the first rule that
matches a job, the default of the job's domain, the organisation's default. An edit
to one can change any of them, so `--if-changed` names every signed record holding
one, and the end-to-end test checks the claim by making the edit and asking
`qedro status --against`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qedro import config, rules, vocabulary
from qedro.__main__ import main
from qedro.errors import UsageError
from qedro.events import parse_event
from qedro.ropa import build

WORDS = vocabulary.load()
CONTROLLER = "controller: ACME GmbH\n"
CONFIG = """\
defaults:
  legal_basis: legitimate-interest
domains:
  billing:
    purpose: invoicing
  crm:
jobs:
  "acme.fraud/scored":
    purpose: fraud-detection
  "acme.fraud/*":
    purpose: fraud-review
  "acme.funds/*":
    out_of_scope: fund prices, no personal data
  "acme.gone/*":
    purpose: nothing runs here
"""
JOBS = (
    "acme.fraud/scored",
    "acme.billing/invoices",
    "acme.crm/customers",
    "acme.funds/prices",
)


def event(job):
    namespace, _, name = job.partition("/")
    parsed = parse_event(
        {
            "eventType": "COMPLETE",
            "eventTime": "2026-03-01T10:00:00Z",
            "run": {"runId": f"{job}-r1"},
            "job": {"namespace": namespace, "name": name, "facets": {}},
            "inputs": [{"namespace": "wh", "name": "raw.x"}],
            "outputs": [{"namespace": "wh", "name": "curated.y"}],
        }
    )
    assert parsed is not None
    return parsed


def built(cfg: str = CONFIG, jobs=JOBS):
    settings = config.parse(CONTROLLER + cfg)
    record = build([event(j) for j in jobs], config=settings, vocabulary=WORDS)
    return record, settings, rules.levels(record, settings)


def level(found, ident):
    [one] = [lv for lv in found if lv.id == ident]
    return one


HELD = (
    rules.Held("billing.json", "approved", frozenset({"acme.billing/invoices"})),
    rules.Held("fraud.json", "published", frozenset({"acme.fraud/scored"})),
    rules.Held("crm.json", "for sign-off", frozenset({"acme.crm/customers"})),
    rules.Held("funds.json", "approved", frozenset({"acme.funds/prices"})),
)


class TestWhatEachLevelGoverns:
    def test_the_widest_first_then_each_domain_then_each_rule_in_file_order(self):
        _, _, found = built()
        assert [lv.id for lv in found] == [
            "defaults",
            "domains.billing",
            "acme.fraud/scored",
            "acme.fraud/*",
            "acme.funds/*",
            "acme.gone/*",
        ]

    def test_a_domain_listed_with_no_defaults_is_not_a_level(self):
        _, _, found = built()
        assert "domains.crm" not in {lv.id for lv in found}

    def test_the_organisation_governs_every_activity_and_a_domain_its_own(self):
        _, _, found = built()
        assert set(level(found, "defaults").governs) == {
            "acme.fraud/scored",
            "acme.billing/invoices",
            "acme.crm/customers",
        }
        assert level(found, "domains.billing").governs == ("acme.billing/invoices",)

    def test_a_rule_governs_the_jobs_it_is_the_first_match_for(self):
        _, _, found = built()
        assert level(found, "acme.fraud/scored").governs == ("acme.fraud/scored",)
        later = level(found, "acme.fraud/*")
        assert later.governs == ()
        assert later.shadowed == (("acme.fraud/scored", "acme.fraud/scored"),)

    def test_it_names_the_fields_each_level_supplies_now(self):
        _, _, found = built()
        assert dict(level(found, "defaults").supplies) == {
            "legal_basis": ("acme.billing/invoices", "acme.crm/customers", "acme.fraud/scored")
        }
        assert dict(level(found, "domains.billing").supplies) == {
            "purpose": ("acme.billing/invoices",)
        }

    def test_an_out_of_scope_rule_names_the_jobs_it_leaves_out(self):
        _, _, found = built()
        funds = level(found, "acme.funds/*")
        assert funds.out_of_scope
        assert funds.leaves_out == ("acme.funds/prices",)
        assert funds.jobs == frozenset({"acme.funds/prices"})

    def test_the_text_says_why_a_rule_governs_nothing(self):
        record, _, found = built()
        out = "\n".join(rules.text(found, record, origin="qedro.yaml", held=None))
        assert (
            "governs no activity: every job it matches takes an earlier rule first, "
            "`acme.fraud/scored`"
        ) in out
        assert "governs no activity: it matches no job in the source" in out
        assert "no rule matches 2 activities: acme.billing/invoices, acme.crm/customers" in out
        assert "leaves out 1 job" in out

    def test_the_text_counts_the_records_by_state_with_records_given(self):
        record, _, found = built()
        out = rules.text(found, record, origin="qedro.yaml", held=HELD)
        at = out.index("  the organisation's default (line 2)")
        assert out[at + 1].startswith("    governs 3 activities; supplies the legal basis of 3")
        assert out[at + 2] == "    in 3 records: 1 approved, 1 published, 1 for sign-off"


class TestNamingOne:
    @pytest.mark.parametrize("name", ["domains.billing", "billing", " billing "])
    def test_a_domain_by_its_key_or_its_bare_name(self, name):
        _, _, found = built()
        assert rules.find(found, name).id == "domains.billing"

    def test_an_unknown_name_is_refused_with_the_names_there_are(self):
        _, _, found = built()
        with pytest.raises(UsageError, match="q.yaml has no rule or default called `x`") as err:
            rules.find(found, "x", "q.yaml")
        assert "`defaults`, `domains.billing`, `acme.fraud/scored`" in str(err.value)


class TestWhatAnEditReopens:
    def test_the_signed_records_holding_a_governed_activity(self):
        _, _, found = built()
        out = rules.if_changed(level(found, "defaults"), origin="qedro.yaml", held=HELD)
        text = "\n".join(out)
        assert "2 signed records would reopen" in text
        assert "  billing.json  approved" in out and "  fraud.json    published" in out
        assert "1 record not yet approved also holds them: crm.json (for sign-off)" in text
        # Left out by a rule, not governed by the organisation's default.
        assert "funds.json" not in text

    def test_an_out_of_scope_rule_reopens_the_records_listing_its_jobs_as_left_out(self):
        _, _, found = built()
        out = rules.if_changed(level(found, "acme.funds/*"), origin="qedro.yaml", held=HELD)
        assert out[0] == "An edit to rule `acme.funds/*` (line 13) in qedro.yaml can change 1 job:"
        assert "  funds.json  approved" in out

    def test_a_level_that_governs_nothing_changes_nothing(self):
        _, _, found = built()
        out = rules.if_changed(level(found, "acme.gone/*"), origin="qedro.yaml", held=HELD)
        said = "An edit to rule `acme.gone/*` (line 15) in qedro.yaml changes no activity"
        assert out == [f"{said} in the source: it governs none."]

    def test_without_records_it_says_how_to_name_them(self):
        _, _, found = built()
        out = rules.if_changed(level(found, "domains.billing"), origin="qedro.yaml", held=None)
        assert out[-1] == "Name the records it can reopen with --records DIR."
        assert "It supplies the purpose of acme.billing/invoices now." in out

    def test_no_signed_record_means_no_approval_reopens(self):
        _, _, found = built()
        held = (rules.Held("crm.json", "draft", frozenset({"acme.crm/customers"})),)
        out = rules.if_changed(level(found, "defaults"), origin="qedro.yaml", held=held)
        assert "No signed record holds them, so no approval reopens." in out


#: The demo company's lineage, as in test_explain.py, with defaults over its rules.
DEMO_CONFIG = """\
controller: ACME Finanz GmbH
defaults:
  legal_basis: legitimate-interest
domains:
  billing:
    purpose: invoicing
    legal_basis: contract
jobs:
  "acme.fraud/transactions-*":
    purpose: fraud-detection
"""


def run(capsys, *args: str) -> tuple[int, str]:
    code = main(list(args))
    return code, capsys.readouterr().out


@pytest.fixture
def signed(tmp_path: Path, capsys) -> tuple[Path, Path]:
    """An approved record of the demo lineage and a draft beside it."""
    cfg = tmp_path / "qedro.yaml"
    cfg.write_text(DEMO_CONFIG)
    records = tmp_path / "records"
    records.mkdir()
    for name in ("approved", "draft"):
        main(["ropa", "demo/lineage", "--config", str(cfg), "--out", str(records / f"{name}.json")])
    approved = str(records / "approved.json")
    main(["sign", approved, "--as", "Max Mustermann", "--state", "for sign-off"])
    main(["sign", approved, "--as", "Erika Mustermann", "--state", "approved"])
    capsys.readouterr()
    return cfg, records


class TestTheCommand:
    def test_the_record_it_names_is_the_one_status_reports_stale_after_the_edit(
        self, signed, capsys
    ):
        cfg, records = signed
        code, out = run(
            capsys, "rules", "demo/lineage", "--config", str(cfg), "--records", str(records),
            "--if-changed", "domains.billing",
        )  # fmt: skip
        assert code == 0
        assert "1 signed record would reopen" in out
        assert "  approved.json  approved" in out
        assert "draft.json (draft)" in out
        # Make the edit, and the approval it named no longer covers the fresh run.
        cfg.write_text(DEMO_CONFIG.replace("purpose: invoicing", "purpose: billing-run"))
        code, out = run(
            capsys, "status", str(records), "--against", "demo/lineage", "--config", str(cfg)
        )
        assert "purpose: invoicing → billing-run" in out
        assert "An approval of approved.json does not cover the fresh run" in out

    def test_the_json_is_the_same_bytes_on_every_run(self, signed, capsys):
        cfg, records = signed
        args = ["rules", "demo/lineage", "--config", str(cfg), "--format", "json"]
        _, first = run(capsys, *args, "--records", str(records), "--if-changed", "defaults")
        _, again = run(capsys, *args, "--records", str(records), "--if-changed", "defaults")
        assert first == again
        document = json.loads(first)
        assert document["qedro"]["projection"] == "rules"
        assert document["if_changed"] == {"id": "defaults", "reopens": ["approved.json"]}
        _, alone = run(capsys, *args)
        # Not looked at, which is not the same as none found.
        assert {lv["records"] is None for lv in json.loads(alone)["levels"]} == {True}
        assert {lv["reopens"] is None for lv in json.loads(alone)["levels"]} == {True}

    def test_the_json_says_for_every_level_what_it_is_and_which_signed_records_it_reopens(
        self, signed, capsys
    ):
        cfg, records = signed
        _, out = run(
            capsys, "rules", "demo/lineage", "--config", str(cfg), "--records", str(records),
            "--format", "json",
        )  # fmt: skip
        levels = {lv["id"]: lv for lv in json.loads(out)["levels"]}
        # A reader shows qedro's words for a level, and does not decide which
        # sign-off states an edit reopens: the draft holds the jobs and is not listed.
        assert levels["defaults"]["describe"] == "the organisation's default"
        assert levels["defaults"]["reopens"] == ["approved.json"]
        assert {r["file"] for r in levels["defaults"]["records"]} == {"approved.json", "draft.json"}
        rule = next(lv for lv in levels.values() if lv["level"] == "system")
        assert rule["describe"] == f"rule `{rule['id']}`"

    def test_a_rule_leaving_a_job_out_reopens_the_signed_record_listing_it(self, tmp_path, capsys):
        cfg = tmp_path / "qedro.yaml"
        cfg.write_text(DEMO_CONFIG + '  "acme.crm/consent-sync":\n    out_of_scope: a test\n')
        record = tmp_path / "records" / "left.json"
        record.parent.mkdir()
        main(["ropa", "demo/lineage", "--config", str(cfg), "--out", str(record)])
        main(["sign", str(record), "--as", "Max Mustermann", "--state", "for sign-off"])
        main(["sign", str(record), "--as", "Erika Mustermann", "--state", "approved"])
        capsys.readouterr()
        code, out = run(
            capsys, "rules", "demo/lineage", "--config", str(cfg), "--records",
            str(record.parent), "--if-changed", "acme.crm/consent-sync",
        )  # fmt: skip
        assert code == 0
        # The job is not an activity of the record, only in its list of left-out jobs.
        assert "can change 1 job:" in out
        assert "  left.json  approved" in out

    def test_without_a_config_it_says_it_needs_one(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        code = main(["rules", str(Path.cwd() / "missing")])
        assert code != 0
        assert "name one with --config" in capsys.readouterr().err

    def test_an_unknown_name_fails_before_saying_nothing_reopens(self, signed, capsys):
        cfg, _ = signed
        code = main(["rules", "demo/lineage", "--config", str(cfg), "--if-changed", "domains.typo"])
        assert code != 0
        assert "has no rule or default called `domains.typo`" in capsys.readouterr().err
