"""The German of an Art. 30 record's texts, in a file beside the record (#107).

Two things can go wrong without anybody noticing. A text can stay in English without
being listed as untranslated, so a reader takes it for German; and the German record can
say something else than the English one, for example because a condition was written
twice. So these tests walk every string of a record in both languages, over every capture
in `tests/fixtures/` and over records built to hold the sentences no capture gives.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import inspect
import json
import pickle
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

from qedro import references, render, ropa, scope, signoff, sources, translation
from qedro.__main__ import main
from qedro.errors import UsageError
from qedro.german import DE, EN, German, number, say
from qedro.sources import ReadReport, Unreadable, read, read_bucket, read_dir

from .german_records import SCENARIOS, build, busy, event
from .lineage_api import Backend
from .test_kafka import Broker
from .test_unclear_times import SINCE, UNTIL, every_source

FIXTURES = Path("tests/fixtures")

#: The texts #107 gives in German. A record's other texts are listed as untranslated
#: until #123.
IN_SCOPE = (
    "/record/title",
    "/activities/*/gaps/*",
    "/scope/read/unreadable/*",
    "/scope/statement/*/label",
    "/scope/statement/*/text",
    "/scope/out_of_view",
    "/earned",
    "/reasons/*",
    *translation.FROM_REFERENCES,
)

#: Every other string a record holds: a name, a value somebody wrote, a time, or a code a
#: program reads. A new string that is in neither list fails the test, so that whoever
#: adds one decides which it is.
DATA = """
/qedro/projection /qedro/view /qedro/version /record/replaces
/controller/name /controller/contact /controller/representative /controller/dpo
/vocabulary
/activities/*/job /activities/*/namespace /activities/*/name /activities/*/domain
/activities/*/domain_source
/activities/*/classification/*/key /activities/*/classification/*/value
/activities/*/classification/*/art30_item /activities/*/classification/*/provenance
/activities/*/classification/*/reads/* /activities/*/classification/*/writes/*
/activities/*/classification/*/declared_by/* /activities/*/classification/*/source
/activities/*/unclassified/*
/activities/*/recipients/values/* /activities/*/recipients/provenance
/activities/*/security_measures/values/* /activities/*/security_measures/provenance
/activities/*/purpose/value /activities/*/purpose/provenance
/activities/*/legal_basis/value /activities/*/legal_basis/provenance
/activities/*/stated/*/name
/activities/*/reads/* /activities/*/writes/*
/activities/*/first_seen /activities/*/last_seen
/activities/*/ran_on /activities/*/stored_in
/declared/*/name /declared/*/domain /declared/*/evidence /declared/*/model /declared/*/note
/declared/*/purpose/value /declared/*/purpose/provenance
/declared/*/legal_basis/value /declared/*/legal_basis/provenance
/declared/*/inputs_declared/*
/declared/*/recipients/values/* /declared/*/recipients/provenance
/declared/*/security_measures/values/* /declared/*/security_measures/provenance
/datasets/*/key /datasets/*/stored_in
/scope/source /scope/window/since /scope/window/until
/scope/parents/* /scope/read_only/* /scope/no_datasets/* /scope/namespaces/*
/scope/tag_export/source /scope/tag_export/unmatched/*
/scope/left_out/*/job /scope/left_out/*/reason /scope/left_out/*/rule
/scope/left_out/*/personal_data/*/dataset /scope/left_out/*/personal_data/*/key
/scope/left_out/*/personal_data/*/value
/scope/domains_declared/* /scope/domains_seen/* /scope/domains_guessed/*
/scope/domains_mapped/* /scope/domains_silent/*
/scope/art30/covered/* /scope/art30/not_covered/* /scope/art30/asserted_only/*
/scope/unclassified_datasets/* /scope/passed_over/*
/scope/read/source /scope/read/kind /scope/read/passed_over/*
/scope/read/earliest /scope/read/latest /scope/read/retained_from
/explain/record/answers /explain/controller/answers
/explain/controller/rests_on/*/kind /explain/controller/rests_on/*/id
/explain/controller/rests_on/*/file
/explain/activities/*/*/answers /explain/declared/*/*/answers
/explain/activities/*/*/rests_on/*/kind /explain/activities/*/*/rests_on/*/id
/explain/activities/*/*/rests_on/*/file
/explain/declared/*/*/rests_on/*/kind /explain/declared/*/*/rests_on/*/id
/explain/declared/*/*/rests_on/*/file
/explain/classification/*/*/key /explain/classification/*/*/value
/explain/classification/*/*/answers
/explain/classification/*/*/rests_on/*/kind /explain/classification/*/*/rests_on/*/id
/explain/classification/*/*/rests_on/*/file
/explain/unclassified/*/answers
/explain/unclassified/*/rests_on/*/kind /explain/unclassified/*/rests_on/*/id
/explain/unclassified/*/rests_on/*/file
/references/name /references/source
/checks/origin /checks/activities/*/job
/checks/activities/*/results/*/check /checks/activities/*/results/*/requirement/id
/signoff/by /signoff/at /signoff/note /signoff/approved_by /signoff/prepared_by
/signoff/signature/signer /signoff/approved_signature/signer /signoff/prepared_signature/signer
/field_review/approvers/*/by
/field_review/fields/*/field /field_review/fields/*/activity /field_review/fields/*/item
/field_review/fields/*/art30 /field_review/fields/*/value /field_review/fields/*/provenance
/field_review/fields/*/approved_by /field_review/fields/*/approved_at
/field_review/fields/*/note /field_review/fields/*/signature/signer
"""
DATA_PLACES = [tuple(place.split("/")[1:]) for place in re.findall(r"\S+", DATA)]


def is_data(place):
    return any(
        len(keys) == len(place) and all(k in ("*", p) for k, p in zip(keys, place, strict=True))
        for keys in DATA_PLACES
    )


def strings(record):
    return dict(translation.leaves(render.art30_payload(record)))


def codes(text):
    """What a sentence holds in backticks: jobs, datasets, files and names of settings."""
    return Counter(re.findall(r"`[^`]*`", text))


def numbers(text):
    """The numbers of a sentence, `1,284` and `1.284` being the same one."""
    return Counter(re.findall(r"\d+", re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", text)))


def check(english, german):
    """That the record built in German is the same record, and that no text in it is
    English without being listed as untranslated."""
    assert (german.complete, len(german.completeness.reasons)) == (
        english.complete,
        len(english.completeness.reasons),
    )
    en, de = strings(english), strings(german)
    assert list(en) == list(de)
    translated, untranslated = translation.texts(german)
    for place, text in de.items():
        where = translation.pointer(place)
        if isinstance(text, German):
            assert translation.pattern_of(place, text), f"{where} is German and not in TEXTS"
            assert translated[where] == text
            if translation.pattern_of(place, text) not in translation.FROM_REFERENCES:
                # The jobs, datasets, counts and dates of the English sentence, all of them.
                assert codes(text) == codes(en[place]), where
                assert numbers(re.sub(r"Art\. 30 Abs\. 1", "Art. 30(1)", text)) == numbers(
                    en[place]
                ), where
            continue
        assert text == en[place], f"{where} changed and is not marked as German"
        pattern = translation.pattern_of(place, text)
        if pattern is None:
            assert is_data(place) or not text, f"{where} is in neither TEXTS nor DATA: {text!r}"
        elif text:
            assert pattern not in IN_SCOPE, f"{where} has no German: {text!r}"
            assert where in untranslated


def in_both(events, **kwargs):
    return build(events, lang=EN, **kwargs), build(events, lang=DE, **kwargs)


# -- every text is German or listed ----------------------------------------------------


def captures():
    """Every directory in `tests/fixtures/` that a record can be built from."""
    found = {p.parent for s in sources.SUFFIXES for p in FIXTURES.rglob(f"*{s}")}
    return sorted(str(d) for d in found if read_dir(d)[0])


@pytest.mark.parametrize("capture", captures())
@pytest.mark.parametrize("cfg", ["controller: ACME GmbH\n", "{}"], ids=["controller", "none"])
def test_every_text_of_a_capture_s_record_is_german_or_listed(capture, cfg):
    events, report = read_dir(capture)
    check(*in_both(events, report=report, cfg=cfg))


def test_the_captures_are_the_ones_that_give_a_record():
    # `captures()` finding none would leave the test above with nothing to do.
    assert len(captures()) >= 19


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_sentence_no_capture_holds_is_german(scenario):
    make = SCENARIOS[scenario]
    check(make(EN), make(DE))


def test_the_scenarios_reach_every_sentence_that_has_german(monkeypatch):
    # Without this a new sentence could be added in German, reached by no test, and
    # hold a wrong count or a job's name left out.
    modules = (sources, scope, ropa, render)
    reached = set()

    def recorded(lang, english, german=None):
        frame = sys._getframe(1)
        reached.add((Path(frame.f_code.co_filename).name, frame.f_lineno))
        return say(lang, english, german)

    for module in modules:
        monkeypatch.setattr(module, "say", recorded)
    for make in SCENARIOS.values():
        translation.texts(make(DE))
    written = {
        (Path(module.__file__).name, node.lineno)
        for module in modules
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "say"
    }
    assert len(written) > 60
    assert written - reached == set()


def test_a_reason_without_german_is_listed_as_untranslated():
    # What #123 and any later sentence rely on: English is never passed off as German.
    record = busy(DE, n=1, count=1)
    record.completeness = record.completeness.degraded("a reason nobody wrote in German")
    german, untranslated = translation.texts(record)
    place = f"/reasons/{len(record.completeness.reasons) - 1}"
    assert place in untranslated and place not in german


def test_the_texts_of_the_second_part_are_listed_as_untranslated(tmp_path):
    record, _, german = written(tmp_path)
    assert main(["sign", str(record), "--as", "Max Mustermann", "--state", "for sign-off"]) == 0
    _, _, german = written(tmp_path, "--signoff", str(signoff.sidecar(record)))
    left = set(german["untranslated"])
    payload = json.loads(record.read_text(encoding="utf-8"))
    assert payload["signoff"]["state"] == "for sign-off"
    assert {
        "/signoff/state",
        "/signoff/describe",
        "/field_review/describe",
        "/field_review/fields/0/state",
        "/checks/caveat",
        "/checks/activities/0/results/0/result",
        "/activities/0/stated/purpose/level",
        "/explain/controller/text",
    } <= left
    assert not left & set(german["texts"])
    for place in (*left, *german["texts"]):
        assert isinstance(at(payload, place), str)


@every_source
@pytest.mark.parametrize("lost", [0, 1], ids=["unchanged", "lost one"])
@pytest.mark.parametrize("window", [{}, {"since": SINCE, "until": UNTIL}], ids=["all", "window"])
def test_every_kind_of_source_gives_the_same_record_in_both_languages(
    from_source, lost, window, tmp_path, monkeypatch
):
    runs = [raw("a"), raw("b"), raw("c", at="2026-03-08T12:00:00"), raw("d", at="not a time")]
    events, report = from_source(runs[lost:], tmp_path, monkeypatch, **window)
    check(*in_both(events, report=report, **window))


# -- what qedro did not write stays as it was --------------------------------------------


def test_names_and_values_an_organisation_wrote_stay_as_written(tmp_path):
    cfg = (
        "controller: Example of a Purpose Ltd\n"
        'jobs:\n  "*": {purpose: recipients of the record, legal_basis: contract, '
        "recipients: [no controller declared]}\n"
    )
    events = [event("window", writes=("unknown",))]
    en, de = (strings(r) for r in in_both(events, cfg=cfg))
    assert de["controller", "name"] == "Example of a Purpose Ltd"
    assert de["record", "title"].endswith("— Example of a Purpose Ltd, 2026-03-10")
    for place in (
        ("activities", "0", "name"),
        ("activities", "0", "purpose", "value"),
        ("activities", "0", "recipients", "values", "0"),
        ("datasets", "0", "key"),
    ):
        assert de[place] == en[place] and not isinstance(de[place], German)


REFERENCES = """
name: own
regulation: The organisation's own rules
source: https://example.test/rules
references:
  a: {cite: Rule 1, text: Write everything down.}
fields: {record: a, controller: a, purpose: a, legal_basis: a}
"""
CHECKS = """
name: the organisation's own checks
checks:
  basis: {says: a basis is stated, requirement: a, rule: stated, fields: legal_basis}
"""


def test_an_organisations_own_references_and_checks_are_in_neither_list(tmp_path):
    (tmp_path / "references.yaml").write_text(REFERENCES, encoding="utf-8")
    (tmp_path / "checks.yaml").write_text(CHECKS, encoding="utf-8")
    own = f"references: {tmp_path / 'references.yaml'}\nchecks: {tmp_path / 'checks.yaml'}\n"
    record, _, german = written(tmp_path, cfg="controller: ACME GmbH\n" + own)
    payload = json.loads(record.read_text(encoding="utf-8"))
    assert payload["references"]["regulation"] == "The organisation's own rules"
    listed = {*german["texts"], *german["untranslated"]}
    assert not [p for p in listed if p.startswith("/references/") or p.endswith("/cite")]
    assert "/checks/set" not in listed
    assert not [p for p in listed if p.endswith("/says")]
    # qedro's own words about the same check are still listed.
    assert "/checks/activities/0/results/0/result" in german["untranslated"]


# -- German numbers and dates --------------------------------------------------------------


def test_counts_are_written_the_german_way_and_dates_as_in_the_record():
    de = strings(busy(DE, n=2, count=1284))
    texts = [t for t in de.values() if isinstance(t, German)]
    assert "1.284 Ereigniszeiten hatten keine Zeitzone und wurden als UTC gelesen" in texts
    assert not [t for t in texts if re.search(r"\b1,?284\b", t)]
    assert de["record", "title"].endswith("ACME GmbH, 2026-03-10")
    assert [number(n) for n in (0, 999, 1000, 1234567)] == ["0", "999", "1.000", "1.234.567"]


def test_the_wordings_agreed_in_the_review_are_the_ones_written():
    texts = {t for make in SCENARIOS.values() for t in strings(make(DE)).values()}
    for agreed in (
        "Verzeichnis von Verarbeitungstätigkeiten — kein Verantwortlicher benannt",
        "nicht gelesen",
        "hr (im Geltungsbereich, keine Lineage)",
        "2 Verarbeitungstätigkeiten enthalten einen Wert, den das Vokabular nicht definiert",
    ):
        assert agreed in texts, agreed
    whole = "\n".join(texts)
    assert (
        "bei 4 von 5 Verarbeitungstätigkeiten fehlt der Zweck oder die Rechtsgrundlage in allen "
        "Quellen"
    ) in whole
    assert "es ist kein Verantwortlicher benannt, und Art. 30 Abs. 1 lit. a DSGVO" in whole
    assert "als Teil des Geltungsbereichs deklariert, aber ohne Lineage im Zeitraum: hr" in whole
    assert "daher sind ihre Tags keinem Datensatz zugeordnet" in whole


# -- the regulation -------------------------------------------------------------------------


def test_the_german_passages_are_the_official_text_character_for_character():
    official = dict(
        line.split("\t")
        for line in (FIXTURES / "eurlex-gdpr-de/passages.tsv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    german = references.in_german(references.load())
    assert {key: str(r.text) for key, r in german.by_id.items()} == official
    assert len(official) == 9


def test_the_german_document_answers_the_same_fields_under_the_same_ids():
    english, german = references.load(), references.in_german(references.load())
    assert (german.name, german.source, german.fields) == (
        english.name,
        english.source,
        english.fields,
    )
    assert list(german.by_id) == list(english.by_id)
    for key, r in english.by_id.items():
        article, point = re.fullmatch(r"Art\. (\d+\(\d+\))(?:\((\w)\))? GDPR", r.cite).groups()
        n, paragraph = re.fullmatch(r"(\d+)\((\d+)\)", article).groups()
        lit = f" lit. {point}" if point else ""
        assert german.by_id[key].cite == f"Art. {n} Abs. {paragraph}{lit} DSGVO"


# -- what the read says it could not read -----------------------------------------------------


def unreadable(reports):
    return {str(entry): entry.german for report in reports for entry in report.unreadable}


def test_every_reason_a_read_failed_for_has_its_german(tmp_path, serve):
    fsspec = pytest.importorskip("fsspec")
    memory = fsspec.filesystem("memory")
    (tmp_path / "notes.txt").write_text("nothing", encoding="utf-8")
    page = serve(Backend(body="<html>"))
    empty = serve(Backend(body='{"no": "events"}'))
    gone, notes = tmp_path / "gone", tmp_path / "notes.txt"

    class Refused:
        def find(self, *args, **kwargs):
            raise PermissionError

        _strip_protocol = staticmethod(lambda path: path)

    found = unreadable(
        [
            read(str(gone))[1],
            read(str(notes))[1],
            read(page)[1],
            read(empty)[1],
            read_bucket(f"memory://{tmp_path.name}/", filesystem=memory)[1],
            read_bucket("s3://bucket/lineage/", filesystem=Refused())[1],
            sources.read_kafka("kafka://kafka:9092/other", consumer=Broker({0: []}))[1],
        ]
    )
    phrases = [re.sub(r"^.*? \(", "(", german) for german in found.values()]
    assert phrases == [
        "(existiert nicht)",
        (
            "(keine der Endungen .json, .ndjson, .jsonl und auch keine Datei ohne Endung, die "
            "mit JSON beginnt)"
        ),
        "(die Antwort war kein JSON)",
        "(keine Ereignisse in der Antwort)",
        "(keine Objekte unter diesem Präfix)",
        (
            "(PermissionError — die Rolle braucht s3:ListBucket für den Bucket und "
            "s3:GetBucketLocation, sofern AWS_REGION nicht gesetzt ist)"
        ),
        "(kein solches Topic auf kafka:9092)",
    ]


def test_the_kafka_client_s_own_message_is_quoted_and_not_passed_off_as_german(tmp_path):
    message = "Failed to get metadata: Local: Broker transport failure"

    class KafkaError:
        def str(self):
            return message

    class Lost(Broker):
        """A connection that fails after the first event, so there is a record to write."""

        def poll(self, timeout):
            if len(self.queue) == 1:
                raise RuntimeError(KafkaError())
            return super().poll(timeout)

    stamp = 1_772_964_000_000
    body = json.dumps(raw()).encode()
    broker = Lost({0: [(stamp, body), (stamp, body)]})
    events, report = sources.read_kafka("kafka://kafka:9092/openlineage.events", consumer=broker)
    assert len(events) == 1
    english, german = in_both(events, report=report)
    check(english, german)
    texts, _ = translation.texts(german)
    assert strings(english)["scope", "read", "unreadable", "0"] == f"kafka:9092 ({message})"
    assert texts["/scope/read/unreadable/0"] == (
        f"kafka:9092 (Meldung des Kafka-Clients: „{message}“)"
    )
    assert f"nicht lesbar: `kafka:9092` (Meldung des Kafka-Clients: „{message}“)" in texts.values()


def test_a_kafka_failure_named_by_its_type_reads_the_same_in_german():
    class Down(Broker):
        def list_topics(self, topic, timeout):
            raise TimeoutError("timed out")

    _, report = sources.read_kafka("kafka://kafka:9092/openlineage.events", consumer=Down({}))
    assert unreadable([report]) == {"kafka:9092 (TimeoutError)": "kafka:9092 (TimeoutError)"}


def test_a_phrase_about_what_could_not_be_read_never_lacks_its_german():
    # An error's type or an HTTP status is one word and reads the same. Anything else, a
    # phrase or a message handed on from another program, needs its German beside it.
    same = {"type(exc).__name__", "type(body).__name__", "f'HTTP {exc.code}'"}
    calls = [
        node
        for node in ast.walk(ast.parse(inspect.getsource(sources)))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Unreadable"
    ]
    assert len(calls) > 10
    for call in calls:
        assert len(call.args) == 3 or ast.unparse(call.args[1]) in same, ast.unparse(call)


def test_an_unreadable_entry_is_the_same_string_as_before():
    entry = Unreadable("events.ndjson", "does not exist", "existiert nicht")
    assert entry == "events.ndjson (does not exist)"
    assert json.dumps([entry]) == '["events.ndjson (does not exist)"]'


@pytest.mark.parametrize(
    "entry",
    [
        Unreadable("events.ndjson", "does not exist", "existiert nicht"),
        Unreadable("events (1).ndjson", "JSONDecodeError"),
    ],
    ids=["with German", "the same in both"],
)
def test_a_copied_read_report_keeps_its_unreadable_entries_and_their_german(entry):
    report = ReadReport(origin="./lineage", files=1, unreadable=(entry,))
    assert copy.deepcopy(report) == report
    for copied in (
        copy.deepcopy(report).unreadable,
        dataclasses.asdict(report)["unreadable"],
        pickle.loads(pickle.dumps(report)).unreadable,
    ):
        [same] = copied
        assert (type(same), str(same), same.german) == (Unreadable, str(entry), entry.german)


# -- the command --------------------------------------------------------------------------------


def raw(name="score", at="2026-03-08T10:00:00Z", facet=None):
    return {
        "eventType": "COMPLETE",
        "eventTime": at,
        "run": {"runId": f"run-{name}-{at}"},
        "job": {
            "namespace": "acme.fraud",
            "name": name,
            "facets": {"processing": facet} if facet else {},
        },
        "inputs": [{"namespace": "wh", "name": "raw"}],
        "outputs": [{"namespace": "wh", "name": "scores"}],
    }


def at(payload, place):
    """The value a JSON Pointer names."""
    for key in place.split("/")[1:]:
        key = key.replace("~1", "/").replace("~0", "~")
        payload = payload[int(key)] if isinstance(payload, list) else payload[key]
    return payload


CFG = 'controller: ACME GmbH\njobs:\n  "*": {purpose: fraud-detection, legal_basis: consent}\n'


def written(tmp_path, *args, cfg=CFG, raws=None, name="record.json"):
    """`qedro ropa --lang de` over *raws*: both paths, and the German file's content."""
    lineage = tmp_path / "lineage"
    lineage.mkdir(exist_ok=True)
    (lineage / "events.ndjson").write_text(
        "\n".join(map(json.dumps, raws or [raw()])), encoding="utf-8"
    )
    (tmp_path / "qedro.yaml").write_text(cfg, encoding="utf-8")
    record = tmp_path / name
    argv = ["ropa", str(lineage), "--config", str(tmp_path / "qedro.yaml"), "--out", str(record)]
    assert main([*argv, "--lang", "de", *args]) == 0
    german = record.with_name(name.removesuffix(".json") + ".de.json")
    return record, german, json.loads(german.read_text(encoding="utf-8"))


def test_the_record_is_the_same_bytes_with_and_without_german(tmp_path):
    argv = ["ropa", "demo/lineage", "--config", "demo/qedro.yaml"]
    argv += ["--activities", "demo/activities.yaml"]
    for name, more in (("plain", []), ("german", ["--lang", "de"])):
        (tmp_path / name).mkdir()
        assert main([*argv, "--out", str(tmp_path / name / "record.json"), *more]) == 0
    plain, german = (tmp_path / n / "record.json" for n in ("plain", "german"))
    assert plain.read_bytes() == german.read_bytes()
    assert not (tmp_path / "plain" / "record.de.json").exists()


def test_an_approval_given_before_still_stands_after_a_german_run(tmp_path, capsys):
    record, _, _ = written(tmp_path)
    (tmp_path / "record.de.json").unlink()
    for who, state in (("Max Mustermann", "for sign-off"), ("Erika Mustermann", "approved")):
        assert main(["sign", str(record), "--as", who, "--state", state]) == 0
    before = record.read_bytes()
    written(tmp_path)
    assert record.read_bytes() == before
    capsys.readouterr()
    assert main(["status", str(tmp_path)]) == 0
    assert "approved by Erika Mustermann" in capsys.readouterr().out
    standing = signoff.standing_of(signoff.read_record(record), signoff.sidecar(record))
    assert standing.state == "approved"


def test_the_german_file_names_the_record_and_its_bytes(tmp_path):
    record, _, german = written(tmp_path, name="acme.json")
    assert german["record"] == {
        "file": "acme.json",
        "sha256": hashlib.sha256(record.read_bytes()).hexdigest(),
    }
    assert (german["qedro_translation"], german["language"]) == (1, "de")
    assert german["texts"]["/record/title"] == (
        "Verzeichnis von Verarbeitungstätigkeiten — ACME GmbH, 2026-03-08"
    )
    # A job's name holds a slash, which a JSON Pointer writes as ~1.
    assert "/explain/activities/acme.fraud~1score/purpose/cite" in german["texts"]


def test_two_runs_give_the_same_german_file(tmp_path):
    runs = [raw("a"), raw("b"), raw("c", at="not a time"), raw("d", at="2026-03-08T23:00:00")]
    first = written(tmp_path, raws=runs)[1].read_bytes()
    assert written(tmp_path, raws=runs)[1].read_bytes() == first


def test_events_with_an_unclear_time_are_told_in_german(tmp_path):
    runs = [
        raw("a"),
        raw("b", at="not a time"),
        raw("c", at="2026-03-07T23:00:00"),
        raw("d", at="2026-03-08T12:00:00"),
    ]
    _, _, german = written(tmp_path, "--since", "2026-03-08T00:00:00+00:00", raws=runs)
    texts = list(german["texts"].values())
    left_out = (
        "die Ereigniszeit von 1 Ereignis fehlt oder ist nicht lesbar, daher wurde es nicht in "
        "den Zeitraum aufgenommen"
    )
    assumed = (
        "die Quelle nennt für 1 Ereigniszeit keine Zeitzone, daher hat qedro für sie UTC angenommen"
    )
    at_the_edge = (
        "1 Ereignis ohne Zeitzone wurde nicht in den Zeitraum aufgenommen, weil qedro UTC "
        "angenommen hat, und mit einer anderen Zeitzone könnte es darin liegen"
    )
    for sentence in (left_out, assumed, at_the_edge, "Rand des Zeitraums"):
        assert sentence in texts


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--view", "deployer", "--out", "record.json"], "deployer view has no German yet"),
        (["--out", "record.md"], "use --out with a file name that ends in .json"),
        (["--out", "record.pdf"], "use --out with a file name that ends in .json"),
        (["--out", "record.xlsx"], "use --out with a file name that ends in .json"),
        (["--out", "record.jsonld"], "use --out with a file name that ends in .json"),
        (["--format", "json"], "use --out with a file name that ends in .json"),
        ([], "use --out with a file name that ends in .json"),
        (["--format", "json", "--out", "record.txt"], "needs --out with a file name that ends"),
    ],
)
def test_german_is_refused_for_every_other_output_before_an_event_is_read(
    args, why, tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("qedro.__main__.read", lambda *a, **k: pytest.fail("events were read"))
    assert main(["ropa", "lineage", "--lang", "de", *args]) == 2
    assert why in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_record_that_has_the_german_file_s_name_is_not_overwritten(tmp_path, capsys):
    other = tmp_path / "record.de.json"
    other.write_text('{"qedro": {"projection": "ropa"}}', encoding="utf-8")
    argv = ["ropa", "demo/lineage", "--lang", "de", "--out", str(tmp_path / "record.json")]
    assert main(argv) == 2
    assert "is not a file of German texts qedro wrote" in capsys.readouterr().err
    assert not (tmp_path / "record.json").exists()
    assert other.read_text(encoding="utf-8") == '{"qedro": {"projection": "ropa"}}'


# -- no command takes the German file for a record -------------------------------------------------


def directory_views(root, capsys):
    """What each command that lists the records of a directory says about *root*."""
    index, archive = root.parent / "index.json", root.parent / "pack.zip"
    lineage, settings = str(root.parent / "lineage"), str(root.parent / "qedro.yaml")
    out = {}
    for name, argv in {
        "status": ["status", str(root)],
        "index": ["status", str(root), "--format", "json", "--out", str(index)],
        "rules": ["rules", lineage, "--records", str(root), "--config", settings],
        "pack": ["pack", str(root), "--domain", "fraud", "--out", str(archive)],
    }.items():
        capsys.readouterr()
        code = main(argv)
        said = capsys.readouterr()
        out[name] = (code, said.out, said.err)
    out["index file"] = index.read_bytes() if index.exists() else b""
    out["pack file"] = archive.read_bytes() if archive.exists() else b""
    return out


def test_status_rules_pack_and_the_index_say_the_same_with_the_german_file_there(tmp_path, capsys):
    record, german, _ = written(tmp_path)
    records = tmp_path / "records"
    records.mkdir()
    record.rename(records / record.name)
    before = directory_views(records, capsys)
    assert all(before[name][0] == 0 for name in ("status", "index", "rules", "pack")), before
    assert before["index file"] and before["pack file"]
    german.rename(records / german.name)
    assert directory_views(records, capsys) == before


def test_a_record_somebody_named_like_a_german_file_is_still_listed(tmp_path, capsys):
    # Leaving it out by its name alone would hide a record without a word.
    record, german, _ = written(tmp_path)
    german.unlink()
    record.rename(tmp_path / "acme.de.json")
    capsys.readouterr()
    assert main(["status", str(tmp_path)]) == 0
    assert "acme.de.json" in capsys.readouterr().out


def test_the_german_file_is_refused_where_a_record_is_asked_for(tmp_path):
    record, german, _ = written(tmp_path)
    with pytest.raises(UsageError):
        signoff.read_record(german)
    assert main(["sign", str(german), "--as", "Erika Mustermann", "--state", "for sign-off"]) == 2
    assert main(["diff", str(record), str(german)]) == 2


def test_a_file_that_is_not_json_is_no_german_file(tmp_path):
    path = tmp_path / "record.de.json"
    for content in (b"{", b"\xff\xfe", b"[]", b'"qedro_translation"'):
        path.write_bytes(content)
        assert not translation.is_translation(path)
    assert not translation.is_translation(tmp_path / "missing.de.json")
