"""Review dates and triggers: what `qedro status` lists as overdue, upcoming or open (#52)."""

from __future__ import annotations

import copy
import json
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from qedro import config, review, signing, signoff, staleness
from qedro import vocabulary as vocabulary_module
from qedro.__main__ import main
from qedro.errors import ConfigError, UsageError

from .test_signoff import written
from .test_staleness import payload

AT = datetime(2026, 12, 5, 9, 30, tzinfo=UTC)
DEMO_CONFIG = Path("demo/qedro.yaml")


@pytest.fixture(scope="module")
def three_weeks() -> dict:
    """The demo's record over its first three weeks, as a reviewer signed it."""
    return payload("demo/lineage-declared")


@pytest.fixture(scope="module")
def four_weeks() -> dict:
    """The same pipelines a week later: a new job, and the scoring job reading its output."""
    return payload("demo/lineage-later")


def signed_record(tmp_path, record: dict, *, review_by: date | None = None) -> Path:
    folder = tmp_path / "records"
    folder.mkdir(exist_ok=True)
    path = folder / "art30.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    signoff.sign(path, state="for sign-off", by="Max Mustermann", at=AT)
    signoff.sign(path, state="approved", by="Erika Mustermann", at=AT, review_by=review_by)
    return path


def with_signoff(tmp_path, **settings) -> Path:
    """The demo's qedro.yaml with a `signoff:` section added."""
    path = tmp_path / "qedro.yaml"
    lines = "".join(f"  {key}: {value}\n" for key, value in settings.items())
    path.write_text(DEMO_CONFIG.read_text() + f"\nsignoff:\n{lines}", encoding="utf-8")
    return path


def status_json(capsys, *args) -> tuple[int, dict]:
    capsys.readouterr()
    code = main(["status", *map(str, args), "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def fired(document: dict) -> dict[str, str]:
    return {i["trigger"]: i["status"] for i in document["review"]["items"]}


class TestAReviewDateOnTheApproval:
    def test_the_date_is_kept_with_the_approval_and_named_beside_it(self, tmp_path):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT)
        signoff.sign(record, state="approved", by="Erika", at=AT, review_by=date(2027, 6, 1))
        raw = json.loads(signoff.sidecar(record).read_text())
        assert raw["entries"][1]["review_by"] == "2027-06-01"
        entry = signoff.load(signoff.sidecar(record)).entries[1]
        assert entry.review_by == date(2027, 6, 1)
        assert "to be reviewed by 2027-06-01" in entry.describe()

    def test_setting_a_date_reopens_nothing_the_approval_covers(self, tmp_path):
        """The date is outside the record's hash: the version stays approved."""
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT)
        signoff.sign(record, state="approved", by="Erika", at=AT, review_by=date(2027, 6, 1))
        entry = signoff.load(signoff.sidecar(record)).entries[1]
        assert entry.record_sha256 == signoff.digest(signoff.read_record(record))
        payload_ = signoff.read_record(record)
        assert signoff.load(signoff.sidecar(record)).state(payload_) == "approved"

    def test_the_date_is_in_what_a_signature_signs_and_absent_when_unset(self):
        """So moving it after signing fails the signature, and an entry signed
        before review dates existed still verifies."""
        bare = signoff.Entry("ab" * 32, "approved", "Erika", AT, coverage=2)
        dated = signoff.Entry("ab" * 32, "approved", "Erika", AT, coverage=2,
                              review_by=date(2027, 6, 1))  # fmt: skip
        assert b"review_by" not in bare.message()
        assert bare.message() == signing.message(
            record_sha256="ab" * 32, state="approved", by="Erika", at=AT, note="", coverage=2
        )
        assert b'"review_by":"2027-06-01"' in dated.message()

    @pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH")
    def test_a_date_moved_after_signing_no_longer_verifies(self, tmp_path):
        from .test_signing import allowed, keypair

        keys = tmp_path / "keys"
        keys.mkdir()
        erika = keypair(keys, "erika")
        signers = signoff.Signers(allowed(keys, ("erika@acme.example", erika, "")))
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT)
        signoff.sign(record, state="approved", by="Erika", at=AT, key=erika,
                     review_by=date(2027, 6, 1))  # fmt: skip
        entry = signoff.load(signoff.sidecar(record)).entries[1]
        assert signers.check(entry).state == signing.VERIFIED
        moved = signoff.Entry(**{**entry.__dict__, "review_by": date(2028, 6, 1)})
        assert signers.check(moved).state == signing.DOES_NOT_VERIFY

    def test_only_an_approval_takes_a_date(self, tmp_path):
        record = written(tmp_path)
        with pytest.raises(UsageError, match="use it with --state approved"):
            signoff.sign(record, state="for sign-off", by="Max", at=AT, review_by=date(2027, 6, 1))

    def test_a_date_on_or_before_the_approval_is_refused(self, tmp_path):
        record = written(tmp_path)
        signoff.sign(record, state="for sign-off", by="Max Mustermann", at=AT)
        with pytest.raises(UsageError, match="is not after the day of the approval"):
            signoff.sign(record, state="approved", by="Erika", at=AT, review_by=AT.date())

    def test_qedro_sign_takes_review_by(self, tmp_path, capsys):
        record = written(tmp_path)
        assert main(["sign", str(record), "--as", "Max Mustermann", "--state", "for sign-off"]) == 0
        argv = ["sign", str(record), "--as", "Erika", "--state", "approved"]
        assert main([*argv, "--review-by", "2099-01-01"]) == 0
        assert "to be reviewed by 2099-01-01" in capsys.readouterr().out


class TestACycleInQedroYaml:
    @pytest.mark.parametrize(
        ("text", "start", "end"),
        [
            ("6 months", date(2026, 8, 31), date(2027, 2, 28)),
            ("1 year", date(2028, 2, 29), date(2029, 2, 28)),
            ("30 days", date(2026, 12, 5), date(2027, 1, 4)),
            ("2 weeks", date(2026, 12, 5), date(2026, 12, 19)),
            ("12 month", date(2026, 1, 15), date(2027, 1, 15)),
        ],
    )
    def test_months_and_years_count_on_the_calendar(self, text, start, end):
        assert config.period(text, "x").after(start) == end

    @pytest.mark.parametrize("text", ["six months", "0 days", "6 fortnights", "", "-1 year"])
    def test_anything_else_is_refused_in_a_sentence(self, text):
        with pytest.raises(ConfigError, match="should be a length of time"):
            config.period(text, "`signoff: review_every` in qedro.yaml")

    def test_qedro_yaml_sets_the_cycle_the_horizon_and_the_triggers(self, tmp_path):
        settings = config.parse(
            "signoff:\n  review_every: 6 months\n  review_horizon: 2 weeks\n"
            "  review_triggers: mine.yaml\n"
        )
        assert str(settings.review_every) == "6 months"
        assert str(settings.review_horizon) == "2 weeks"
        assert settings.review_triggers.endswith("mine.yaml")
        assert config.parse("controller: {name: ACME}").review_every is None
        assert str(config.parse("controller: {name: ACME}").review_horizon) == "30 days"

    def test_a_misspelt_key_is_still_refused(self):
        with pytest.raises(ConfigError, match="unknown keys: review_evry"):
            config.parse("signoff:\n  review_evry: 6 months\n")

    def test_the_cycle_counts_from_the_approval_and_a_set_date_wins(self):
        every = config.period("6 months", "x")
        approval = signoff.Entry("ab", "approved", "Erika", AT)
        due = review.due(approval, every)
        assert due is not None and due.day == date(2027, 6, 5) and not due.set_by_approver
        assert "6 months after the approval" in due.source
        chosen = signoff.Entry("ab", "approved", "Erika", AT, review_by=date(2027, 1, 31))
        due = review.due(chosen, every)
        assert due is not None and due.day == date(2027, 1, 31) and due.set_by_approver
        assert review.due(approval, None) is None
        assert review.due(None, every) is None


class TestOverdueAndUpcoming:
    TRIGGERS = review.load()
    HORIZON = config.period("30 days", "x")

    def status(self, due_on: date, today: date) -> str | None:
        items = review.dated(
            "r.json",
            review.Due(due_on, "set when it was approved", True),
            triggers=self.TRIGGERS,
            today=today,
            horizon=self.HORIZON,
        )
        return items[0].status if items else None

    def test_a_date_that_has_passed_is_overdue(self):
        assert self.status(date(2027, 1, 10), date(2027, 1, 11)) == review.OVERDUE

    def test_the_day_itself_and_the_horizon_are_upcoming(self):
        assert self.status(date(2027, 1, 10), date(2027, 1, 10)) == review.UPCOMING
        assert self.status(date(2027, 1, 10), date(2026, 12, 11)) == review.UPCOMING

    def test_a_date_beyond_the_horizon_is_not_listed(self):
        assert self.status(date(2027, 1, 10), date(2026, 12, 10)) is None

    def test_overdue_come_first_then_upcoming_by_date_then_open(self):
        t = self.TRIGGERS.triggers
        items = [
            review.Item("c", t[3], review.OPEN, "x"),
            review.Item("b", t[0], review.UPCOMING, "x", date(2027, 2, 1)),
            review.Item("a", t[0], review.UPCOMING, "x", date(2027, 1, 20)),
            review.Item("d", t[0], review.OVERDUE, "x", date(2026, 1, 1)),
        ]
        assert [i.record for i in review.ordered(items)] == ["d", "a", "b", "c"]


class TestTheTriggersAreData:
    def test_the_shipped_set_names_each_rule_once(self):
        shipped = review.load()
        assert {t.rule for t in shipped.triggers} == review.RULES
        assert shipped.origin == "review.yaml (shipped)"
        assert all(t.says for t in shipped.triggers)

    def test_a_document_of_its_own_replaces_the_shipped_one(self, tmp_path):
        mine = tmp_path / "mine.yaml"
        mine.write_text("triggers:\n  due:\n    says: Prüfung fällig\n    rule: review-date\n")
        triggers = review.load(mine)
        assert [(t.id, t.says) for t in triggers.triggers] == [("due", "Prüfung fällig")]
        assert triggers.comparing == ()

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("triggers:\n  x:\n    says: y\n    rule: everything\n", "has rule 'everything'"),
            ("triggers:\n  x:\n    rule: changed\n", "has no `says`"),
            ("name: empty\n", "has no `triggers:` mapping"),
        ],
    )
    def test_a_trigger_document_that_cannot_work_is_refused(self, tmp_path, text, message):
        mine = tmp_path / "mine.yaml"
        mine.write_text(text)
        with pytest.raises(ConfigError, match=message):
            review.load(mine)


class TestAgainstTheDemo:
    """The demo's fourth week ships a job that writes device profiles, classified as
    personal data, from the card transactions the record already classifies, and the
    scoring job starts reading the profiles: each trigger has something to find."""

    def test_each_trigger_opens_its_item(self, tmp_path, capsys, three_weeks):
        signed_record(tmp_path, three_weeks, review_by=date(2027, 1, 10))
        code, document = status_json(
            capsys, tmp_path / "records", "--config", DEMO_CONFIG,
            "--against", "demo/lineage-later", "--as-of", "2027-01-11",
        )  # fmt: skip
        assert code == 0
        assert fired(document) == {
            "review-date": review.OVERDUE,
            "personal-data-unmentioned": review.OPEN,
            "new-reader": review.OPEN,
            "changed": review.OPEN,
        }
        found = {i["trigger"]: i["found"] for i in document["review"]["items"]}
        assert found["personal-data-unmentioned"].startswith(
            "warehouse/fraud_curated.device_profiles, read or written by "
            "acme.fraud/device-profiles-daily"
        )
        assert found["new-reader"] == (
            "acme.fraud/device-profiles-daily reads warehouse/fraud_raw.transactions"
        )
        assert "new: acme.fraud/device-profiles-daily" in found["changed"]
        assert document["review"]["counts"] == {"overdue": 1, "upcoming": 0, "open": 3}
        assert document["review"]["not_compared"] is None
        assert document["records"][0]["signoff"]["review_by"] == {
            "date": "2027-01-10", "from": "approval", "says": "set when it was approved"
        }  # fmt: skip

    def test_the_same_run_opens_nothing(self, tmp_path, capsys, three_weeks):
        signed_record(tmp_path, three_weeks)
        _, document = status_json(
            capsys, tmp_path / "records", "--config", DEMO_CONFIG,
            "--against", "demo/lineage-declared",
        )  # fmt: skip
        assert document["review"]["items"] == []
        assert document["review"]["not_compared"] is None

    def test_a_reader_of_data_nobody_classified_opens_no_new_reader_item(
        self, three_weeks, four_weeks
    ):
        """`fraud_raw.device_events` is the vendor feed nobody classified: reading it
        is not reading personal data the record names, so only the classified
        transactions open the item."""
        fresh = copy.deepcopy(four_weeks)
        job = next(a for a in fresh["activities"] if a["job"].endswith("device-profiles-daily"))
        job["reads"] = ["warehouse/fraud_raw.device_events"]
        items = self.compared(three_weeks, fresh)
        assert "new-reader" not in {i.trigger.id for i in items}

    def test_data_the_vocabulary_says_is_about_no_one_is_not_personal(
        self, three_weeks, four_weeks
    ):
        vocabulary = vocabulary_module.load()
        none = dict(vocabulary.terms)
        for key in ("data_category", "subject_type"):
            term = none[key]
            none[key] = type(term)(**{**term.__dict__, "not_personal": frozenset(term.values)})
        items = self.compared(three_weeks, four_weeks, type(vocabulary)(**{
            **vocabulary.__dict__, "terms": none
        }))  # fmt: skip
        assert {i.trigger.id for i in items} == {"changed"}

    def test_a_trigger_left_out_of_the_document_opens_nothing(self, three_weeks, four_weeks):
        triggers = review.load()
        only = review.Triggers("mine", triggers.using(review.CHANGED), "mine.yaml")
        items = self.compared(three_weeks, four_weeks, triggers=only)
        assert [i.trigger.id for i in items] == ["changed"]

    def test_a_blocked_comparison_opens_nothing(self, three_weeks, four_weeks):
        result = staleness.blocked("r.json", three_weeks, "no events")
        items = review.compared(
            "r.json", three_weeks, four_weeks, result,
            triggers=review.load(), vocabulary=vocabulary_module.load(),
        )  # fmt: skip
        assert items == []

    @staticmethod
    def compared(signed, fresh, vocabulary=None, triggers=None):
        result = staleness.check(signed, fresh, origin="r.json")
        return review.compared(
            "r.json", signed, fresh, result,
            triggers=triggers or review.load(),
            vocabulary=vocabulary or vocabulary_module.load(),
        )  # fmt: skip


class TestQedroStatus:
    def test_without_review_dates_the_text_is_unchanged(self, tmp_path, capsys, three_weeks):
        signed_record(tmp_path, three_weeks)
        capsys.readouterr()
        assert main(["status", str(tmp_path / "records"), "--config", str(DEMO_CONFIG)]) == 0
        assert "review" not in capsys.readouterr().out

    def test_without_review_dates_the_document_names_no_day(self, tmp_path, capsys, three_weeks):
        """So it stays the same from one day to the next, as every document qedro
        writes does; the day is there only when a review date was counted from it."""
        signed_record(tmp_path, three_weeks)
        records = tmp_path / "records"
        _, plain = status_json(capsys, records, "--config", DEMO_CONFIG)
        _, compared = status_json(
            capsys, records, "--config", DEMO_CONFIG, "--against", "demo/lineage-later"
        )
        assert plain["review"]["as_of"] is None and compared["review"]["as_of"] is None
        _, asked = status_json(capsys, records, "--config", DEMO_CONFIG, "--as-of", "2027-01-01")
        assert asked["review"]["as_of"] == "2027-01-01"

    def test_the_text_lists_items_and_says_which_triggers_need_a_fresh_run(
        self, tmp_path, capsys, three_weeks
    ):
        signed_record(tmp_path, three_weeks, review_by=date(2027, 1, 10))
        capsys.readouterr()
        argv = ["status", str(tmp_path / "records"), "--config", str(DEMO_CONFIG)]
        assert main([*argv, "--as-of", "2026-12-20"]) == 0
        out = capsys.readouterr().out
        assert "review, as of 2026-12-20: 0 overdue, 1 upcoming, 0 open" in out
        assert "upcoming  art30.json  the approval is due for review" in out
        assert "due on 2027-01-10, set when it was approved" in out
        assert "need --against SOURCE" in out

    def test_a_cycle_dates_every_approval_without_one(self, tmp_path, capsys, three_weeks):
        signed_record(tmp_path, three_weeks)
        cfg = with_signoff(tmp_path, review_every="1 month")
        _, document = status_json(
            capsys, tmp_path / "records", "--config", cfg, "--as-of", "2027-01-06"
        )
        [item] = document["review"]["items"]
        assert (item["status"], item["due"]) == (review.OVERDUE, "2027-01-05")
        assert "1 month after the approval" in item["found"]
        assert document["review"]["every"] == "1 month"

    def test_a_record_returned_to_draft_is_not_due_for_review(self, tmp_path, capsys, three_weeks):
        """Its approval no longer stands, so neither does the date set with it."""
        path = signed_record(tmp_path, three_weeks, review_by=date(2027, 1, 10))
        signoff.sign(path, state="draft", by="Max Mustermann", at=AT)
        _, document = status_json(
            capsys, path.parent, "--config", DEMO_CONFIG, "--as-of", "2027-02-01"
        )
        assert document["review"]["items"] == []
        assert document["records"][0]["signoff"]["review_by"] is None

    def test_fail_on_overdue_exits_1_only_when_something_is_overdue(
        self, tmp_path, capsys, three_weeks
    ):
        signed_record(tmp_path, three_weeks, review_by=date(2027, 1, 10))
        argv = ["status", str(tmp_path / "records"), "--config", str(DEMO_CONFIG)]
        assert main([*argv, "--as-of", "2027-01-11"]) == 0
        assert main([*argv, "--as-of", "2027-01-11", "--fail-on-overdue"]) == 1
        assert main([*argv, "--as-of", "2027-01-10", "--fail-on-overdue"]) == 0
        code, _ = status_json(capsys, *argv[1:], "--as-of", "2027-01-11", "--fail-on-overdue")
        assert code == 1

    def test_an_item_writes_nothing_and_changes_no_verdict(self, tmp_path, capsys, three_weeks):
        path = signed_record(tmp_path, three_weeks, review_by=date(2027, 1, 10))
        before = {p: p.read_bytes() for p in path.parent.iterdir()}
        _, document = status_json(
            capsys, path.parent, "--config", DEMO_CONFIG,
            "--against", "demo/lineage-later", "--as-of", "2027-02-01",
        )  # fmt: skip
        assert {p: p.read_bytes() for p in path.parent.iterdir()} == before
        assert document["records"][0]["complete"] == three_weeks["complete"]
        assert document["records"][0]["signoff"]["state"] == "approved"

    def test_a_fresh_run_that_cannot_be_built_says_the_triggers_were_not_applied(
        self, tmp_path, capsys, three_weeks
    ):
        signed_record(tmp_path, three_weeks)
        empty = tmp_path / "empty"
        empty.mkdir()
        _, document = status_json(
            capsys, tmp_path / "records", "--config", DEMO_CONFIG, "--against", empty
        )
        assert document["review"]["items"] == []
        assert "not applied: the fresh run could not be built" in document["review"]["not_compared"]
