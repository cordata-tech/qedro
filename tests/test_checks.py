"""Field checks, each naming its requirement (#51).

The rule under test above the others: a check is not evidence, so the checks never
change whether a record earns the mark, its reasons, or what a sign-off covers.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from openpyxl import load_workbook

from qedro import checks, references, render, signoff, snapshot
from qedro.__main__ import main
from qedro.errors import ConfigError
from qedro.sources import read

DEMO, CONFIG = "demo/lineage", "demo/qedro.yaml"


def built(source=DEMO, config=CONFIG, *, since=None, until=None, loaded=None):
    """The Art. 30 record `qedro ropa` builds, with its checks."""
    loaded = loaded or snapshot.Inputs.found(config=config).load()
    events, report = read(str(source), since=since, until=until)
    return loaded.build(events, report, since=since, until=until)


def results(record, job):
    return {r.check.id: r for j, rs in record.checks.activities if j == job for r in rs}


class TestTheShippedSet:
    def test_names_each_requirement_the_references_document_has(self):
        checklist = checks.load()
        refs = references.load()
        assert [c.id for c in checklist.checks] == [
            "legal-basis", "retention", "categories", "recipients", "window", "vocabulary",
        ]  # fmt: skip
        assert all(c.requirement in refs.by_id for c in checklist.checks)

    def test_runs_every_check_on_every_activity(self):
        record = built()
        assert record.checks.checklist.name == "qedro's Art. 30 field checks"
        assert len(record.checks.activities) == len(record.activities)
        assert all(len(rs) == 6 for _, rs in record.checks.activities)
        assert record.checks.cites["retention"] == "Art. 30(1)(f) GDPR"


class TestEachCheck:
    def test_a_missing_legal_basis_fails(self):
        consent = results(built(), "acme.crm/consent-sync")["legal-basis"]
        assert consent.outcome == checks.FAIL and consent.found == "no legal basis"

    def test_a_stated_value_passes_and_says_what_it_found(self):
        invoices = results(built(), "acme.billing/invoices-nightly")
        assert invoices["legal-basis"].outcome == checks.PASS
        assert invoices["legal-basis"].found == "legal basis: contract"
        assert invoices["categories"].outcome == checks.PASS
        assert invoices["categories"].found.startswith("data category: ")

    def test_a_retention_nobody_stated_fails(self):
        record = built()
        activity = record.activities[0]
        bare = dataclasses.replace(
            activity,
            classification=tuple(c for c in activity.classification if c.key != "retention"),
        )
        result = checks._stated(checks.load().checks[1], bare)
        assert (result.outcome, result.found) == (checks.FAIL, "no retention")

    def test_no_recipient_is_cannot_tell_and_a_declared_one_passes(self):
        record = built()
        assert results(record, "acme.crm/consent-sync")["recipients"].outcome == checks.CANNOT_TELL
        scored = results(record, "acme.fraud/transactions-scored-daily")["recipients"]
        assert scored.outcome == checks.PASS

    def test_a_value_outside_the_vocabulary_fails_and_is_named(self):
        record = built()
        activity = record.activities[0]
        odd = dataclasses.replace(
            activity,
            purpose=dataclasses.replace(activity.purpose, value="vibes", unrecognised=True),
        )
        result = checks._recognised(checks.load().checks[5], odd, "dsgvo")
        assert result.outcome == checks.FAIL
        assert result.found == "not terms of dsgvo: purpose vibes"


def airflow(job, run, at, schedule="@daily"):
    """An Airflow task event whose run facet names its DAG's timetable."""
    return {
        "eventType": "COMPLETE",
        "eventTime": at.isoformat(),
        "run": {"runId": run, "facets": {"airflow": {"dag": {"timetable_summary": schedule}}}},
        "job": {"namespace": "acme", "name": job},
        "inputs": [],
        "outputs": [{"namespace": "wh", "name": f"acme.{job}"}],
        "producer": "https://github.com/apache/airflow",
        "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent",
    }


class TestTheWindow:
    START = datetime(2026, 12, 1, tzinfo=UTC)

    def window(self, tmp_path, days, schedule="@daily"):
        lineage = tmp_path / "lineage"
        lineage.mkdir()
        events = [airflow("load", f"r{d}", self.START + timedelta(days=d, hours=4), schedule)
                  for d in days]  # fmt: skip
        (lineage / "e.ndjson").write_text("".join(json.dumps(e) + "\n" for e in events))
        record = built(lineage, None, since=self.START, until=self.START + timedelta(days=7))
        return results(record, "acme/load")["window"]

    def test_a_daily_job_that_ran_every_day_passes(self, tmp_path):
        result = self.window(tmp_path, range(7))
        assert result.outcome == checks.PASS
        assert result.found == "runs @daily, with no gap longer than that in the window"

    def test_a_missed_day_fails_and_names_the_gap(self, tmp_path):
        result = self.window(tmp_path, [0, 1, 2, 5, 6])
        assert result.outcome == checks.FAIL
        assert "none ran between 2026-12-03T04:00:00+00:00 and 2026-12-06T04:00:00+00:00" in (
            result.found
        )

    def test_the_time_before_the_first_run_is_a_gap(self, tmp_path):
        result = self.window(tmp_path, [2, 3, 4, 5, 6])
        assert result.outcome == checks.FAIL
        assert result.found.endswith(
            "none ran between 2026-12-01T00:00:00+00:00 and 2026-12-03T04:00:00+00:00"
        )

    def test_the_longest_gap_is_the_one_named(self, tmp_path):
        # Three gaps, the longest in the middle: 2 days, then 3, then 2 to the window's end.
        result = self.window(tmp_path, [0, 2, 5])
        assert result.found.endswith(
            "none ran between 2026-12-03T04:00:00+00:00 and 2026-12-06T04:00:00+00:00"
        )

    def test_a_day_and_a_half_between_runs_is_not_a_gap(self, tmp_path):
        assert self.window(tmp_path, [0, 1.5, 3, 4.5, 6]).outcome == checks.PASS

    def test_runs_without_a_time_are_cannot_tell(self, tmp_path):
        lineage = tmp_path / "lineage"
        lineage.mkdir()
        untimed = airflow("load", "r1", self.START)
        del untimed["eventTime"]
        (lineage / "e.ndjson").write_text(json.dumps(untimed) + "\n")
        result = results(built(lineage, None), "acme/load")["window"]
        assert (result.outcome, result.found) == (
            checks.CANNOT_TELL,
            "the events hold no run of it with a time",
        )

    def test_a_schedule_qedro_does_not_read_is_cannot_tell(self, tmp_path):
        result = self.window(tmp_path, range(7), schedule="0 4 * * *")
        assert result.outcome == checks.CANNOT_TELL
        assert result.found == "its schedule, 0 4 * * *, is not one qedro reads"

    def test_no_schedule_is_cannot_tell_never_a_pass(self):
        result = results(built(), "acme.billing/invoices-nightly")["window"]
        assert (result.outcome, result.found) == (
            checks.CANNOT_TELL,
            "the events name no schedule for it",
        )


class TestNotEvidence:
    def test_the_checks_never_change_the_verdict_its_reasons_or_what_a_sign_off_covers(self):
        # Built twice from the same events, with the checks and without them.
        loaded = snapshot.Inputs.found(config=CONFIG).load()
        with_checks = built(loaded=loaded)
        without = built(loaded=dataclasses.replace(loaded, checklist=None))
        assert with_checks.checks.counts()[checks.FAIL] >= 1
        a = json.loads(render.json(with_checks))
        b = json.loads(render.json(without))
        assert (a["complete"], a["reasons"]) == (b["complete"], b["reasons"])
        assert signoff.digest(a) == signoff.digest(b)
        assert "checks" in a and "checks" not in b

    def test_every_format_prints_them_apart_from_the_verdict_with_the_caveat(self):
        record = built()
        text = render.text(record)
        assert text.index("Field checks — qedro's Art. 30 field checks") > text.index("Scope")
        assert checks.Checked.CAVEAT.split(":")[0] in text
        assert "cannot tell" in text and "28 pass, 1 fail, 13 cannot tell, over 7" in text
        assert "## Field checks" in render.markdown(record)
        written = json.loads(render.json(record))["checks"]
        assert written["counts"] == {"pass": 28, "fail": 1, "cannot tell": 13}
        assert written["activities"][0]["results"][0]["requirement"] == {
            "id": "art-6-1",
            "cite": "Art. 6(1) GDPR",
        }

    def test_the_workbook_has_a_row_per_check_per_activity(self, tmp_path):
        out = tmp_path / "ropa.xlsx"
        assert main(["ropa", DEMO, "--config", CONFIG, "--out", str(out)]) == 0
        sheet = load_workbook(out)["Checks"]
        assert [c.value for c in sheet[6]] == [
            "Activity", "Check", "Requirement", "Result", "What it found",
        ]  # fmt: skip
        assert sheet.max_row == 6 + 7 * 6


class TestAnOrganisationsOwnSet:
    def config(self, tmp_path, body):
        doc = tmp_path / "checks.yaml"
        doc.write_text(body, encoding="utf-8")
        config = tmp_path / "qedro.yaml"
        config.write_text(Path(CONFIG).read_text() + f"\nchecks: {doc}\n", encoding="utf-8")
        return config

    def test_replaces_the_shipped_set_and_is_named(self, tmp_path):
        config = self.config(
            tmp_path,
            "name: ACME's own\nchecks:\n  security:\n    says: a security measure is stated\n"
            "    requirement: art-30-1-g\n    rule: stated\n    fields: [security_measures]\n",
        )
        record = built(config=str(config))
        assert record.checks.checklist.name == "ACME's own"
        assert {r.check.id for _, rs in record.checks.activities for r in rs} == {"security"}

    @pytest.mark.parametrize(
        ("body", "said"),
        [
            ("checks:\n  x:\n    says: s\n    requirement: art-6-1\n    rule: guess\n", "rule 'guess'"),
            ("checks:\n  x:\n    says: s\n    requirement: art-99\n    rule: recognised\n",
             "names requirement 'art-99'"),
            ("checks:\n  x:\n    says: s\n    requirement: art-6-1\n    rule: stated\n", "names no fields"),
        ],
    )  # fmt: skip
    def test_a_check_it_cannot_run_is_refused_with_why(self, tmp_path, body, said, capsys):
        config = self.config(tmp_path, body)
        assert main(["ropa", DEMO, "--config", str(config)]) == 2
        assert said in capsys.readouterr().err

    def test_a_snapshot_keeps_it_so_a_rebuild_runs_the_same_checks(self, tmp_path):
        config = self.config(
            tmp_path,
            "checks:\n  legal-basis:\n    says: a legal basis is stated\n"
            "    requirement: art-6-1\n    rule: stated\n    fields: [legal_basis]\n",
        )
        record = tmp_path / "ropa.json"
        main(["ropa", DEMO, "--config", str(config), "--out", str(record)])
        main(["sign", str(record), "--as", "Max", "--state", "for sign-off"])
        args = ["sign", str(record), "--as", "Erika", "--state", "approved"]
        assert main([*args, "--config", str(config), "--freeze", DEMO]) == 0
        [frozen] = (tmp_path / "ropa.snapshots").iterdir()
        manifest = json.loads((frozen / "manifest.json").read_text())
        assert manifest["inputs"]["checks"] == "checks.yaml"
        assert main(["reproduce", str(record)]) == 0


def test_a_config_error_names_the_file(tmp_path):
    bad = tmp_path / "checks.yaml"
    bad.write_text("name: nothing\n")
    with pytest.raises(ConfigError, match="has no `checks:` mapping"):
        checks.load(bad)
