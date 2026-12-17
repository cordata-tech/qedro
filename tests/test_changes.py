"""`qedro diff --as changes`: a reviewer's change list (#43).

Two rules under test above the others: the list reports exactly the findings the
activity view reports, and a change needs re-approval exactly when it alters what a
sign-off covers, checked here against the sign-off's own hash for every kind of change.
"""

from __future__ import annotations

import copy
import json
from collections import Counter

import pytest
from openpyxl import load_workbook

from qedro import changes, compare, signoff
from qedro.__main__ import main
from qedro.errors import UsageError

CONFIG = "demo/qedro.yaml"


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    """The demo built twice: with the `processing` facets, then without them."""
    where = tmp_path_factory.mktemp("records")
    for name, source in (("before.json", "demo/lineage-declared"), ("after.json", "demo/lineage")):
        args = ["ropa", source, "--config", CONFIG, "--activities", "demo/activities.yaml"]
        assert main([*args, "--out", str(where / name)]) == 0
    return where / "before.json", where / "after.json"


@pytest.fixture(scope="module")
def payload(pair):
    return json.loads(pair[0].read_text(encoding="utf-8"))


def listing_of(before, after):
    return changes.build(
        compare.compare(compare.side(before, origin="a.json"), compare.side(after, origin="b.json"))
    )


def classified(payload):
    return next(a for a in payload["activities"] if a["classification"])


def mutated(payload, change):
    after = copy.deepcopy(payload)
    change(after)
    return after


class TestTheSameFindings:
    def test_as_the_activity_view(self, pair):
        comparison = compare.compare(compare.read(str(pair[0])), compare.read(str(pair[1])))
        listing = changes.build(comparison)
        listed = [item.change for group in listing.groups for item in group.listed]
        assert Counter(listed) == Counter(comparison.changes)
        assert listing.count == len(comparison.changes) + len(listing.others)
        # Without the facets, the verdict's reasons differ: covered, and not a finding.
        assert listing.others == ("the verdict or its reasons changed",)

    def test_in_the_json_of_both_views(self, pair, tmp_path):
        main(["diff", str(pair[0]), str(pair[1]), "--out", str(tmp_path / "a.json")])
        main(["diff", *map(str, pair), "--as", "changes", "--out", str(tmp_path / "c.json")])
        activities = json.loads((tmp_path / "a.json").read_text())["findings"]
        kinds = json.loads((tmp_path / "c.json").read_text())["kinds"]

        def key(f):
            return (f["activity"], f["field"], f["change"], f["says"], f["costs"])

        assert Counter(map(key, activities)) == Counter(
            key(c) for kind in kinds for c in kind["changes"]
        )


#: One change of each kind `qedro diff` finds, made to an Art. 30 record.
KINDS = {
    "purpose changed": lambda p: classified(p)["purpose"].update(value="marketing"),
    "legal basis changed": lambda p: classified(p)["legal_basis"].update(value="consent"),
    "evidence lost, value unchanged": lambda p: classified(p)["purpose"].update(
        provenance="mapping"
    ),
    "domain changed": lambda p: classified(p).update(domain="elsewhere"),
    "dataset newly read": lambda p: classified(p)["reads"].append("wh/new_input"),
    "dataset no longer written": lambda p: classified(p)["writes"].pop(),
    "recipient added": lambda p: classified(p)["recipients"]["values"].append("a bureau"),
    "security measure added": lambda p: classified(p)["security_measures"]["values"].append(
        "tokenised"
    ),
    "classification added": lambda p: classified(p)["classification"].append(
        {**classified(p)["classification"][0], "value": "health"}
    ),
    "activity removed": lambda p: p["activities"].remove(classified(p)),
}


class TestTheRuleIsTheSignOffs:
    @pytest.mark.parametrize("kind", sorted(KINDS))
    def test_a_change_needs_re_approval_exactly_when_the_sign_off_hash_moves(self, payload, kind):
        after = mutated(payload, KINDS[kind])
        listing = listing_of(payload, after)
        [group] = [g for g in listing.groups if g.kind == kind]
        moved = signoff.digest(after) != signoff.digest(payload)
        assert all(item.reapprove == moved for item in group.listed)
        assert listing.covered == (not moved)

    def test_a_domain_decided_another_way_is_outside_it(self, payload):
        activity = classified(payload)
        source = "namespace" if activity["domain_source"] == "mapping" else "mapping"
        after = mutated(payload, lambda p: classified(p).update(domain_source=source))
        listing = listing_of(payload, after)
        [item] = [i for g in listing.groups for i in g.listed]
        assert item.change.field == "domain" and not item.reapprove
        assert signoff.digest(after) == signoff.digest(payload)
        assert listing.covered and listing.needing == 0

    @pytest.mark.parametrize(
        ("change", "said"),
        [
            (lambda p: p["controller"].update(name="Another GmbH"), "the controller changed"),
            (lambda p: p.update(complete=not p["complete"]), "the verdict or its reasons"),
            (lambda p: classified(p).update(unclassified=["wh/x"]), "without a usable"),
            (
                lambda p: classified(p)["purpose"].update(unrecognised=True),
                "whether the vocabulary recognises",
            ),
        ],
    )
    def test_a_covered_field_diff_does_not_compare_is_listed_too(self, payload, change, said):
        after = mutated(payload, change)
        assert signoff.digest(after) != signoff.digest(payload)
        listing = listing_of(payload, after)
        assert any(said in other for other in listing.others)
        assert not listing.covered and listing.needing >= 1

    def test_any_other_covered_change_is_still_said(self, payload):
        # A declared activity's note is covered, and neither diff nor the list names it.
        after = mutated(payload, lambda p: p["declared"][0].update(note="reworded"))
        assert signoff.digest(after) != signoff.digest(payload)
        listing = listing_of(payload, after)
        assert listing.others == ("something else a sign-off covers changed",)
        assert not listing.covered


class TestGroupedAndCounted:
    def test_most_consequential_kind_first(self, pair, capsys):
        assert main(["diff", *map(str, pair), "--as", "changes"]) == 0
        said = " ".join(capsys.readouterr().out.split())
        assert "all 15 changes need a person to look again" in said
        assert said.index("legal basis changed: 1") < said.index(
            "evidence lost, value unchanged: 12"
        )
        assert "purpose: invoicing, unchanged (evidence lost: emitted facet → mapping file)" in said
        assert changes.RULE in said
        assert "covered, and not among what qedro diff compares: 1" in said

    def test_the_same_record_is_covered(self, pair, capsys):
        assert main(["diff", str(pair[0]), str(pair[0]), "--as", "changes"]) == 0
        assert "also covers before.json: nothing a sign-off covers changed" in (
            capsys.readouterr().out
        )

    def test_markdown_a_row_per_change(self, pair, tmp_path):
        out = tmp_path / "changes.md"
        assert main(["diff", *map(str, pair), "--as", "changes", "--out", str(out)]) == 0
        rows = [line for line in out.read_text().splitlines() if line.startswith("| ")]
        assert len(rows) == 1 + 14

    def test_a_workbook_a_row_per_change(self, pair, tmp_path):
        out = tmp_path / "changes.xlsx"
        assert main(["diff", *map(str, pair), "--as", "changes", "--out", str(out)]) == 0
        sheet = load_workbook(out)["Changes"]
        header = [c.value for c in sheet[6]]
        assert header[0] == "Kind" and header[-1] == "Needs re-approval"
        needs = [sheet.cell(row=r, column=7).value for r in range(7, 7 + 15)]
        assert sheet.cell(row=7 + 14, column=6).value == "the verdict or its reasons changed"
        assert needs == ["yes"] * 15

    def test_the_summary_when_written(self, pair, tmp_path, capsys):
        out = tmp_path / "changes.json"
        assert main(["diff", *map(str, pair), "--as", "changes", "--out", str(out)]) == 0
        assert "15 changes, 15 need re-approval" in capsys.readouterr().out
        written = json.loads(out.read_text())
        assert written["qedro"]["view"] == "changes"
        assert written["reapproval"] == {
            "covered": False,
            "needed": 15,
            "of": 15,
            "rule": changes.RULE,
            "says": "An approval of before.json does not cover after.json: all 15 changes need "
            "a person to look again.",
        }


class TestRefused:
    def test_a_register(self, pair):
        register = compare.register_side({}, origin="register.yaml")
        comparison = compare.compare(register, compare.read(str(pair[1])))
        with pytest.raises(UsageError, match="a register is not signed off"):
            changes.build(comparison)

    def test_the_deployer_view(self, tmp_path, capsys):
        for name in ("a.json", "b.json"):
            args = ["ropa", "demo/lineage-declared", "--config", CONFIG, "--view", "deployer"]
            main([*args, "--out", str(tmp_path / name)])
        args = ["diff", str(tmp_path / "a.json"), str(tmp_path / "b.json"), "--as", "changes"]
        assert main(args) == 2
        assert "is for two Art. 30 records" in capsys.readouterr().err
