"""Approving single flagged fields of an Art. 30 record (#41).

The rules under test: an approval lapses when its own field changes and only then;
a reviewer's name never appears against a field they did not approve; and approving
every flagged field changes neither the verdict nor what a record-level sign-off
covers. An approval records who accepted an assertion, and is never evidence.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from qedro import fieldreview, render, signoff
from qedro.__main__ import main
from qedro.errors import UsageError

from .as_text import as_text
from .test_render import PROJECTIONS, formats_for

AT = datetime(2026, 12, 19, 9, 30, tzinfo=UTC)
JOB = "acme.fraud/scored"


def _payload() -> dict:
    """The test record, with its purpose from the mapping file, a classification the
    vocabulary does not define beside an emitted one, and a declared activity."""
    payload = json.loads(render.json(PROJECTIONS["ropa"]()))
    activity = payload["activities"][0]
    activity["purpose"] = {
        "value": "fraud-detection",
        "provenance": "mapping",
        "unrecognised": False,
    }
    activity["classification"] = [
        {
            "key": "data_category",
            "value": "financial",
            "provenance": "facet",
            "unrecognised": False,
        },
        {"key": "data_category", "value": "spending", "provenance": "facet", "unrecognised": True},
    ]
    payload["declared"] = [
        {
            "name": "payroll-run",
            "purpose": {"value": "payroll", "provenance": "declared", "unrecognised": False},
            "legal_basis": {
                "value": "legal-obligation",
                "provenance": "declared",
                "unrecognised": False,
            },
        }
    ]
    return payload


def written(tmp_path, payload=None):
    path = tmp_path / "record.json"
    path.write_text(json.dumps(payload or _payload()), encoding="utf-8")
    return path


def _states(path) -> dict[str, str]:
    review = signoff.load(signoff.sidecar(path)).review(signoff.read_record(path))
    return {r.field.name: r.state for r in review.fields}


class TestWhichFieldsAreFlagged:
    def test_a_field_from_the_mapping_file_is_flagged_and_an_emitted_one_is_not(self):
        flagged = {f.name: f.flagged for f in fieldreview.fields(_payload())}
        assert flagged[f"{JOB}:purpose"] is True
        assert flagged[f"{JOB}:legal_basis"] is False
        assert flagged[f"{JOB}:data_category=financial"] is False

    def test_an_emitted_value_the_vocabulary_does_not_define_is_flagged(self):
        flagged = {f.name: f.flagged for f in fieldreview.fields(_payload())}
        assert flagged[f"{JOB}:data_category=spending"] is True

    def test_a_declared_activity_and_a_field_nobody_filled_are_flagged(self):
        payload = _payload()
        payload["activities"][0]["security_measures"] = {"values": [], "provenance": "absent"}
        flagged = {f.name: f.flagged for f in fieldreview.fields(payload)}
        assert flagged["payroll-run:purpose"] is True
        assert flagged[f"{JOB}:security_measures"] is True


class TestApprovingFields:
    def test_a_named_subset_is_approved_and_the_rest_stays_flagged(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, [f"{JOB}:purpose"], by="Erika Mustermann", at=AT)
        states = _states(path)
        assert states[f"{JOB}:purpose"] == "approved"
        assert states["payroll-run:purpose"] == "flagged"
        assert states[f"{JOB}:legal_basis"] == "evidenced"

    def test_all_approves_every_flagged_field_and_no_evidenced_one(self, tmp_path):
        path = written(tmp_path)
        _, added = signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)
        flagged = {f.name for f in fieldreview.fields(_payload()) if f.flagged}
        assert {a.name for a in added} == flagged
        assert "evidenced" in _states(path).values()
        assert "flagged" not in _states(path).values()

    def test_an_evidenced_field_is_refused(self, tmp_path):
        path = written(tmp_path)
        with pytest.raises(UsageError, match="is evidenced"):
            signoff.approve_fields(path, [f"{JOB}:legal_basis"], by="Erika Mustermann", at=AT)

    def test_a_field_the_record_does_not_have_is_refused_naming_some_that_it_has(self, tmp_path):
        path = written(tmp_path)
        with pytest.raises(UsageError, match=f"for example {JOB}:purpose"):
            signoff.approve_fields(path, [f"{JOB}:porpoise"], by="Erika Mustermann", at=AT)

    def test_approving_again_adds_nothing_for_a_field_that_did_not_change(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)
        with pytest.raises(UsageError, match="already has an approval standing"):
            signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)

    def test_only_a_record_of_processing_activities_has_fields_to_approve(self, tmp_path):
        path = tmp_path / "erasure.json"
        path.write_text(render.json(PROJECTIONS["erasure"]()), encoding="utf-8")
        with pytest.raises(UsageError, match="Art. 30 record"):
            signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)

    def test_the_preparer_of_this_version_cannot_approve_its_fields(self, tmp_path):
        path = written(tmp_path)
        signoff.sign(path, state="for sign-off", by="Erika Mustermann", at=AT)
        with pytest.raises(UsageError, match="four eyes"):
            signoff.approve_fields(path, ["all"], by="erika  mustermann", at=AT)
        signoff.approve_fields(path, ["all"], by="Max Mustermann", at=AT)


class TestWhenAnApprovalLapses:
    def test_it_lapses_when_its_own_field_changes(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)
        payload = _payload()
        payload["activities"][0]["purpose"]["value"] = "marketing"
        path.write_text(json.dumps(payload), encoding="utf-8")
        review = signoff.load(signoff.sidecar(path)).review(payload)
        purpose = next(r for r in review.fields if r.field.name == f"{JOB}:purpose")
        assert purpose.state == "flagged"
        assert "is for an earlier value" in purpose.describe()

    def test_it_stands_when_another_field_or_the_rest_of_the_record_changes(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)
        payload = _payload()
        payload["declared"][0]["purpose"]["value"] = "pensions"
        payload["activities"][0]["runs"] = 99
        payload["activities"][0]["reads"] = ["warehouse/somewhere_else"]
        review = signoff.load(signoff.sidecar(path)).review(payload)
        states = {r.field.name: r.state for r in review.fields}
        assert states[f"{JOB}:purpose"] == "approved"
        assert states["payroll-run:purpose"] == "flagged"

    def test_a_field_that_became_evidenced_needs_no_approval(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, [f"{JOB}:purpose"], by="Erika Mustermann", at=AT)
        payload = _payload()
        payload["activities"][0]["purpose"]["provenance"] = "facet"
        review = signoff.load(signoff.sidecar(path)).review(payload)
        purpose = next(r for r in review.fields if r.field.name == f"{JOB}:purpose")
        assert purpose.state == "evidenced"
        assert purpose.approval is None


class TestNamesOnlyBesideWhatTheyApproved:
    def test_a_reviewer_s_name_never_appears_against_a_field_they_did_not_approve(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, [f"{JOB}:purpose"], by="Erika Mustermann", at=AT)
        signoff.approve_fields(path, ["payroll-run:purpose"], by="Max Mustermann", at=AT)
        review = signoff.load(signoff.sidecar(path)).review(_payload())
        for r in review.fields:
            said = r.describe()
            if r.field.name != f"{JOB}:purpose":
                assert "Erika" not in said, r.field.name
            if r.field.name != "payroll-run:purpose":
                assert "Max" not in said, r.field.name
        assert review.approvers() == [("Erika Mustermann", 1), ("Max Mustermann", 1)]

    def test_the_json_names_an_approver_only_on_the_field_approved(self, tmp_path, capsys):
        base = [*DEMO_ROPA, "--format", "json"]
        record = tmp_path / "record.json"
        assert main([*base, "--out", str(record)]) == 0
        mapped = "acme.billing/dunning-weekly:purpose"
        signoff.approve_fields(record, [mapped], by="Erika Mustermann", at=AT)
        capsys.readouterr()
        sidecar = signoff.sidecar(record)
        assert main([*base, "--signoff", str(sidecar)]) == 0
        fields = json.loads(capsys.readouterr().out)["field_review"]["fields"]
        named = {f["field"] for f in fields if f["approved_by"]}
        assert named == {mapped}
        assert all("Erika" not in f["describe"] for f in fields if f["field"] not in named)


#: The demo's record: its purposes from the mapping file, two declared activities,
#: and the mark withheld.
DEMO_ROPA = [
    "ropa",
    "demo/lineage",
    "--config",
    "demo/qedro.yaml",
    "--activities",
    "demo/activities.yaml",
]


class TestApprovalIsNotEvidence:
    def test_approving_every_field_changes_neither_the_verdict_nor_its_reasons(
        self, tmp_path, capsys
    ):
        base = [*DEMO_ROPA, "--format", "json"]
        record = tmp_path / "record.json"
        assert main([*base, "--out", str(record)]) == 0
        before = json.loads(record.read_text(encoding="utf-8"))
        signoff.approve_fields(record, ["all"], by="Erika Mustermann", at=AT)
        capsys.readouterr()
        assert main([*base, "--signoff", str(signoff.sidecar(record))]) == 0
        after = json.loads(capsys.readouterr().out)
        assert after["field_review"]["counts"]["flagged"] > 20
        assert after["field_review"]["counts"]["not_yet_approved"] == 0
        assert after["complete"] is before["complete"] is False
        assert after["earned"] == before["earned"]
        assert after["reasons"] == before["reasons"]
        assert after["activities"] == before["activities"]
        assert after["declared"] == before["declared"]

    def test_a_record_that_earned_the_mark_still_shows_its_flagged_fields(self, tmp_path, capsys):
        from .test_cli import _estate

        events, config = _estate(tmp_path, facet=True)
        base = ["ropa", str(events), "--config", str(config)]
        record = tmp_path / "record.json"
        assert main([*base, "--out", str(record)]) == 0
        (sidecar := signoff.sidecar(record)).write_text(
            '{"qedro_signoff": 1, "record": "record.json", "entries": []}\n', encoding="utf-8"
        )
        capsys.readouterr()
        assert main([*base, "--signoff", str(sidecar)]) == 0
        out = capsys.readouterr().out
        assert "2 flagged fields: 2 not yet approved" in out
        assert f"{JOB}:recipients" in out

    def test_approving_fields_does_not_touch_what_a_record_level_sign_off_covers(self, tmp_path):
        path = written(tmp_path)
        signoff.sign(path, state="for sign-off", by="Max Mustermann", at=AT)
        signoff.sign(path, state="approved", by="Erika Mustermann", at=AT)
        before = signoff.load(signoff.sidecar(path)).standing(_payload())
        signoff.approve_fields(path, ["all"], by="Anna Beispiel", at=AT)
        after = signoff.load(signoff.sidecar(path)).standing(_payload())
        assert (after.state, after.approved) == (before.state, before.approved)
        assert signoff.COVERAGE == 2


class TestTheSignOffFile:
    def test_a_record_level_entry_keeps_the_field_approvals_already_in_the_file(self, tmp_path):
        path = written(tmp_path)
        signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)
        signoff.sign(path, state="for sign-off", by="Max Mustermann", at=AT)
        kept = signoff.load(signoff.sidecar(path))
        assert len(kept.approvals) == 6 and len(kept.entries) == 1

    def test_a_file_with_no_field_approvals_reads_as_before(self, tmp_path):
        path = written(tmp_path)
        signoff.sign(path, state="for sign-off", by="Max Mustermann", at=AT)
        assert "fields" not in json.loads(signoff.sidecar(path).read_text(encoding="utf-8"))


class TestEveryFormat:
    @pytest.mark.parametrize("fmt", formats_for(type(PROJECTIONS["ropa"]())))
    def test_every_format_shows_who_approved_which_field(self, tmp_path, fmt):
        path = written(tmp_path)
        signoff.approve_fields(path, [f"{JOB}:purpose"], by="Erika Mustermann", at=AT)
        record = PROJECTIONS["ropa"]()
        record.signoff = signoff.load(signoff.sidecar(path)).standing(_payload())
        record.field_review = signoff.load(signoff.sidecar(path)).review(_payload())
        shown = as_text(render.FORMATS[fmt](record))
        assert "approved by Erika Mustermann" in shown
        assert "not yet approved" in shown
        assert "does not make it evidence" in shown

    @pytest.mark.parametrize("fmt", formats_for(type(PROJECTIONS["ropa"]())))
    def test_the_same_review_renders_the_same_bytes(self, tmp_path, fmt):
        path = written(tmp_path)
        signoff.approve_fields(path, ["all"], by="Erika Mustermann", at=AT)

        def rendered():
            record = PROJECTIONS["ropa"]()
            record.field_review = signoff.load(signoff.sidecar(path)).review(_payload())
            out = render.FORMATS[fmt](record)
            # A workbook is a ZIP whose entries carry the time it was written, so
            # two renders a second apart differ in bytes; what its cells say must not.
            return as_text(out) if fmt == "xlsx" else out

        assert rendered() == rendered()


class TestTheCommand:
    def test_sign_field_approves_and_says_what_is_left(self, tmp_path, capsys):
        path = written(tmp_path)
        assert (
            main(["sign", str(path), "--as", "Erika Mustermann", "--field", f"{JOB}:purpose"]) == 0
        )
        out = capsys.readouterr().out
        assert f"approved {JOB}:purpose" in out
        assert "6 flagged fields: 1 approved by Erika Mustermann, 5 not yet approved" in out

    def test_field_and_state_together_are_refused(self, tmp_path, capsys):
        path = written(tmp_path)
        argv = ["sign", str(path), "--as", "E", "--field", "all", "--state", "approved"]
        assert main(argv) == 2
        assert "leaves the record's state as it is" in capsys.readouterr().err

    def test_neither_field_nor_state_is_refused(self, tmp_path, capsys):
        path = written(tmp_path)
        assert main(["sign", str(path), "--as", "E"]) == 2
        assert "needs --state" in capsys.readouterr().err
