"""One activity's events, for the auditor who asks to see the runs behind it (#53)."""

from __future__ import annotations

import json
import shutil

import pytest
from openpyxl import load_workbook

from qedro import runs
from qedro.__main__ import main
from qedro.sources import read

DEMO, AIRFLOW = "demo/lineage-declared", "tests/fixtures/airflow-3.3.1"
INVOICES = "acme.billing/invoices-nightly"


def event(namespace, name, run_id, event_type="COMPLETE", time="2026-12-01T04:00:00Z"):
    return {
        "eventType": event_type,
        "eventTime": time,
        "run": {"runId": run_id},
        "job": {"namespace": namespace, "name": name},
        "inputs": [],
        "outputs": [{"namespace": "wh", "name": f"{namespace}.{name}"}],
        "producer": "https://example.com/test",
        "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent",
    }


def source(tmp_path, *events):
    path = tmp_path / "lineage"
    path.mkdir()
    (path / "events.ndjson").write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


class TestNamingTheJob:
    def test_as_the_record_names_its_activity(self, capsys):
        assert main(["events", DEMO, "--for", INVOICES]) == 0
        said = capsys.readouterr().out
        assert said.startswith(f"  {INVOICES}: 42 events from 21 runs, of 218 events read")
        assert said.count("complete, 2 events") == 21

    def test_by_its_name_alone_when_one_job_has_it(self, capsys):
        assert main(["events", DEMO, "--for", "invoices-nightly"]) == 0
        assert capsys.readouterr().out.startswith(f"  {INVOICES}:")

    def test_a_name_two_jobs_share_is_a_question(self, tmp_path, capsys):
        path = source(
            tmp_path, event("acme.crm", "sync", "r1"), event("acme.billing", "sync", "r2")
        )
        assert main(["events", str(path), "--for", "sync"]) == 2
        assert "give one of acme.billing/sync, acme.crm/sync" in capsys.readouterr().err

    def test_a_job_the_source_does_not_have_is_a_sentence(self, capsys):
        assert main(["events", DEMO, "--for", "acme.billing/nope"]) == 2
        assert "no job acme.billing/nope among the 7 jobs" in capsys.readouterr().err


class TestWhatIsExported:
    def test_only_the_jobs_own_events_and_the_run_that_started_each(self):
        events, _ = read(AIRFLOW)
        own = runs.of(events, "default/orders_daily.score_orders")
        assert {e.job.key for e in own} == {"default/orders_daily.score_orders"}
        [run] = runs.runs(own)
        assert run.ended == "COMPLETE" and run.events == 2
        assert run.parent.startswith("default/orders_daily (")

    def test_ndjson_as_the_source_held_them(self, tmp_path):
        out = tmp_path / "invoices.ndjson"
        assert main(["events", DEMO, "--for", INVOICES, "--out", str(out)]) == 0
        lines = out.read_text(encoding="utf-8").splitlines()
        events, _ = read(DEMO)
        held = [dict(e.raw) for e in runs.of(events, INVOICES)]
        assert [json.loads(line) for line in lines] == held
        times = [json.loads(line)["eventTime"] for line in lines]
        assert times == sorted(times)

    def test_a_workbook_of_runs_and_events(self, tmp_path):
        out = tmp_path / "invoices.xlsx"
        assert main(["events", DEMO, "--for", INVOICES, "--out", str(out)]) == 0
        book = load_workbook(out)
        assert book.sheetnames == ["Runs", "Events"]
        runs_sheet, events_sheet = book["Runs"], book["Events"]
        assert runs_sheet["A1"].value == f"Events of {INVOICES}"
        assert runs_sheet["A3"].value == "The read used every record it found."
        assert runs_sheet.max_row == 6 + 21
        assert events_sheet.max_row == 6 + 42
        assert [c.value for c in events_sheet[6]][:3] == ["Event time", "Event type", "Run"]

    def test_from_a_snapshot_after_the_source_is_gone(self, tmp_path, capsys):
        lineage = tmp_path / "lineage"
        shutil.copytree(DEMO, lineage)
        record = tmp_path / "ropa.json"
        main(["ropa", str(lineage), "--config", "demo/qedro.yaml", "--out", str(record)])
        main(["sign", str(record), "--as", "Max", "--state", "for sign-off"])
        args = ["sign", str(record), "--as", "Erika", "--state", "approved"]
        assert main([*args, "--config", "demo/qedro.yaml", "--freeze", str(lineage)]) == 0
        shutil.rmtree(lineage)
        [frozen] = (tmp_path / "ropa.snapshots").iterdir()
        capsys.readouterr()
        assert main(["events", str(frozen / "events.ndjson"), "--for", INVOICES]) == 0
        assert "42 events from 21 runs" in capsys.readouterr().out


class TestWhatTheReadCouldNotUse:
    def test_is_said_beside_the_runs(self, tmp_path, capsys):
        path = source(tmp_path, event("acme", "load", "r1"))
        with (path / "events.ndjson").open("a") as f:
            f.write("not json\n")
        assert main(["events", str(path), "--for", "acme/load"]) == 0
        assert "! 1 records were not usable OpenLineage events" in capsys.readouterr().err

    def test_is_said_in_the_workbook(self, tmp_path):
        path = source(tmp_path, event("acme", "load", "r1"))
        with (path / "events.ndjson").open("a") as f:
            f.write("not json\n")
        out = tmp_path / "load.xlsx"
        assert main(["events", str(path), "--for", "acme/load", "--out", str(out)]) == 0
        said = load_workbook(out)["Runs"]["A3"].value
        assert said.startswith("The read was not complete: 1 records were not usable")

    def test_a_read_that_only_assumed_a_time_zone_is_not_called_incomplete(self, tmp_path):
        # Every record was used; what is qedro's own is the zone, which is still said (#111).
        path = source(tmp_path, event("acme", "load", "r1", time="2026-12-01T04:00:00"))
        out = tmp_path / "load.xlsx"
        assert main(["events", str(path), "--for", "acme/load", "--out", str(out)]) == 0
        book = load_workbook(out)
        for sheet in ("Runs", "Events"):
            assert book[sheet]["A3"].value == (
                "The read used every record it found. The source gave no time zone for "
                "1 event time, so qedro assumed UTC for it"
            )

    def test_an_assumed_time_zone_is_said_beside_what_the_read_lost(self, tmp_path):
        path = source(tmp_path, event("acme", "load", "r1", time="2026-12-01T04:00:00"))
        with (path / "events.ndjson").open("a") as f:
            f.write("not json\n")
        out = tmp_path / "load.xlsx"
        assert main(["events", str(path), "--for", "acme/load", "--out", str(out)]) == 0
        said = load_workbook(out)["Runs"]["A3"].value
        assert said.startswith("The read was not complete: 1 records were not usable")
        assert "the source gave no time zone for 1 event time" in said


class TestRefused:
    def test_out_without_a_job(self, tmp_path, capsys):
        assert main(["events", DEMO, "--out", str(tmp_path / "all.ndjson")]) == 2
        assert "name it with --for JOB" in capsys.readouterr().err

    @pytest.mark.parametrize("name", ["invoices.json", "invoices.csv", "invoices"])
    def test_a_file_that_is_neither_ndjson_nor_a_workbook(self, tmp_path, name, capsys):
        assert main(["events", DEMO, "--for", INVOICES, "--out", str(tmp_path / name)]) == 2
        assert "write the events as .ndjson" in capsys.readouterr().err
        assert not (tmp_path / name).exists()
