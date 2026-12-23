"""`qedro init`: a starter qedro.yaml that groups the jobs and answers nothing (#105).

The file is the first thing a data protection officer is asked to fill in, so two
things matter most: every activity of the record is in exactly one group, and nothing
in the file is a purpose, a legal basis or a controller that nobody stated.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from qedro import config, ropa, starter, vocabulary
from qedro.__main__ import main
from qedro.events import parse_event
from qedro.sources import read_dir

WORDS = vocabulary.load()
FIXTURES = Path(__file__).parent / "fixtures"
CAPTURES = sorted(d for d in FIXTURES.iterdir() if d.is_dir() and read_dir(d)[0])


def event(job, *, parent=None, reads=("raw.x",), writes=("curated.y",), facets=None):
    namespace, _, name = job.rpartition("/")
    run = {"runId": f"{job}-r1", "facets": {}}
    if parent:
        run["facets"]["parent"] = {
            "run": {"runId": f"{namespace}/{parent}-r1"},
            "job": {"namespace": namespace, "name": parent},
        }
    return parse_event(
        {
            "eventType": "COMPLETE",
            "eventTime": "2026-03-01T10:00:00Z",
            "run": run,
            "job": {"namespace": namespace, "name": name, "facets": facets or {}},
            "inputs": [{"namespace": "wh", "name": n} for n in reads],
            "outputs": [{"namespace": "wh", "name": n} for n in writes],
        }
    )


def record(events, settings=None):
    return ropa.build(events, config=settings or config.Config(), vocabulary=WORDS)


def written(events):
    text = starter.text(events, record(events), WORDS)
    return text, config.parse(text)


def patterns(events):
    return [rule.pattern for rule in written(events)[1].rules]


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda d: d.name)
def test_every_activity_of_a_real_capture_has_a_group_and_no_answer(capture):
    events, _ = read_dir(capture)
    before = record(events)
    text, settings = written(events)
    used = set()
    for activity in before.activities:
        rule = settings.rule_for(activity.namespace, activity.name)
        assert rule is not None, activity.key
        used.add(rule.pattern)
    assert used == {rule.pattern for rule in settings.rules}, "a group that covers nothing"
    after = record(events, settings)
    assert [a.key for a in after.activities] == [a.key for a in before.activities]
    for was, now in zip(before.activities, after.activities, strict=True):
        assert (now.purpose.value, now.purpose.provenance) == (
            was.purpose.value,
            was.purpose.provenance,
        )
        assert (now.legal_basis.value, now.legal_basis.provenance) == (
            was.legal_basis.value,
            was.legal_basis.provenance,
        )
    assert after.complete == before.complete
    shuffled = list(events)
    random.Random(5).shuffle(shuffled)
    assert written(shuffled)[0] == text, "the order the events were read in changed the file"


def test_nothing_is_answered_even_where_a_name_suggests_it():
    _, settings = written([event("acme.marketing/newsletter-consent-invoicing")])
    assert settings.controller.name == ""
    assert settings.domains == ()
    assert settings.organisation is None
    for rule in settings.rules:
        assert (rule.purpose, rule.legal_basis, rule.out_of_scope, rule.domain) == ("",) * 4


def test_the_steps_of_one_application_are_one_group_by_the_parent_they_report():
    steps = [
        event("acme/orders.collect_limit", parent="orders"),
        event("acme/orders.append_data.lake", parent="orders"),
        event("acme/orders_archive"),
    ]
    assert patterns(steps) == ["acme/orders_archive", "acme/orders.*"]


def test_models_that_share_a_database_are_not_one_group():
    models = [
        event("acme/db.marts.crm_customers", parent="dbt-run"),
        event("acme/db.marts.billing_invoices", parent="dbt-run"),
    ]
    assert patterns(models) == ["acme/db.marts.billing_invoices", "acme/db.marts.crm_customers"]


def test_the_checks_on_several_jobs_are_one_group_and_come_first():
    jobs = [
        event("acme/crm.customers"),
        event("acme/crm.customers.test"),
        event("acme/billing.invoices"),
        event("acme/billing.invoices.test"),
    ]
    assert patterns(jobs) == [
        "acme/*.test",
        "acme/billing.invoices",
        "acme/crm.customers",
    ]


def test_statements_named_only_by_an_id_are_one_group():
    ids = ("2d3ffc23-9455-4bd6-91b4-d0fdf3116faa", "38f37631-b1bd-4a1f-b50d-04ce8468bbb7")
    assert patterns([event(f"wh/warehouse.job.{i}") for i in ids]) == ["wh/warehouse.job.*"]


def test_many_jobs_are_grouped_by_the_first_word_of_their_names_and_few_are_not():
    many = [event(f"acme/db.{area}_{n}") for area in ("crm", "billing") for n in range(15)]
    assert patterns([*many, event("acme/db.ledger")]) == [
        "acme/db.ledger",
        "acme/db.billing_*",
        "acme/db.crm_*",
    ]
    assert len(patterns(many[:4])) == 4


def test_a_name_holding_pattern_characters_matches_itself():
    odd = event('acme/load[1]*"x": #y')
    _, settings = written([odd, event("acme/load1")])
    assert settings.rule_for("acme", 'load[1]*"x": #y') is not None
    assert settings.rule_for("acme", "load1").pattern == "acme/load1"
    assert settings.rule_for("acme", 'load1zz"x": #y') is None


def test_a_name_with_a_line_break_cannot_add_a_line_to_the_file():
    _, settings = written(
        [event("acme/job\n  purpose: invented", reads=("raw\n    purpose: marketing",))]
    )
    assert len(settings.rules) == 1
    assert settings.rules[0].purpose == ""
    assert settings.rule_for("acme", "job\n  purpose: invented") is not None


def test_a_name_holding_a_character_yaml_refuses_still_gives_a_file_that_loads():
    _, settings = written([event("acme/job\x80one")])
    assert settings.rule_for("acme", "job\x80one") is not None


def test_a_check_whose_job_is_not_in_view_leaves_no_entry_that_can_never_match():
    jobs = [event("acme/x"), event("acme/x.test"), event("acme/y.test")]
    assert patterns(jobs) == ["acme/*.test", "acme/x"]


def test_a_job_two_parents_name_is_grouped_the_same_way_in_either_order():
    both = [event("acme/a.b.c", parent="a"), event("acme/a.b.c", parent="a.b")]
    assert written(both)[0] == written(both[::-1])[0]


def test_a_group_says_what_it_reads_and_writes():
    text, _ = written([event("acme/a", reads=("raw.customers",), writes=("crm.customers",))])
    assert "wh/raw.customers" in text
    assert "wh/crm.customers" in text


def test_a_group_whose_jobs_declare_both_fields_says_there_is_nothing_to_fill_in():
    declared = {"processing": {"purpose": "invoicing", "legal_basis": "contract"}}
    text, _ = written([event("acme/declares", facets=declared), event("acme/silent")])
    assert text.count("nothing to fill in") == 1


def test_the_allowed_legal_bases_are_the_vocabularys():
    text, _ = written([event("acme/a")])
    for value in WORDS.term("legal_basis").values:
        assert value in text


@pytest.fixture
def events_dir(tmp_path):
    at = tmp_path / "events"
    at.mkdir()
    raw = {
        "eventType": "COMPLETE",
        "eventTime": "2026-03-01T10:00:00Z",
        "run": {"runId": "r1"},
        "job": {"namespace": "acme.crm", "name": "customers"},
        "inputs": [{"namespace": "wh", "name": "raw.customers"}],
        "outputs": [{"namespace": "wh", "name": "crm.customers"}],
    }
    (at / "e.json").write_text(json.dumps(raw))
    return at


def test_the_command_writes_the_file_and_names_the_next_one(events_dir, tmp_path, capsys):
    out = tmp_path / "qedro.yaml"
    assert main(["init", str(events_dir), "--out", str(out)]) == 0
    assert config.load(out).rules[0].pattern == "acme.crm/customers"
    said = capsys.readouterr().out
    assert "qedro ropa" in said and str(out) in said


def test_a_file_that_is_there_is_left_alone(events_dir, tmp_path, capsys):
    out = tmp_path / "qedro.yaml"
    out.write_text("controller: ACME GmbH\n")
    assert main(["init", str(events_dir), "--out", str(out)]) != 0
    assert out.read_text() == "controller: ACME GmbH\n"
    assert str(out) in capsys.readouterr().err


def test_a_configuration_in_another_format_beside_it_is_not_shadowed(events_dir, tmp_path):
    (tmp_path / "qedro.toml").write_text('controller = "ACME GmbH"\n')
    assert main(["init", str(events_dir), "--out", str(tmp_path / "qedro.yaml")]) != 0
    assert not (tmp_path / "qedro.yaml").exists()


def test_events_with_no_activity_write_no_file(tmp_path):
    (tmp_path / "events").mkdir()
    out = tmp_path / "qedro.yaml"
    assert main(["init", str(tmp_path / "events"), "--out", str(out)]) != 0
    assert not out.exists()


def test_the_output_the_pilot_guide_shows_is_what_the_command_prints(tmp_path, monkeypatch, capsys):
    root = Path(__file__).parent.parent
    source = "tests/fixtures/snowflake-sql-warehouse"
    guide = (root / "docs" / "pilot.md").read_text()
    shown = guide.split(f"$ qedro init {source}\n")[1].split("\n```")[0]
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").symlink_to(root / "tests")
    assert main(["init", source]) == 0
    assert capsys.readouterr().out.rstrip("\n") == shown
