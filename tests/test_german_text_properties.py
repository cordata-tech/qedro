"""What `ropa --lang de` may and may not do, for any events and any settings — #107.

`test_german_text.py` shows it on the captures and on records built to hold each sentence.
Here the events, their names, the config, the declared activities, the window and what the
read could not use are generated, and everything goes through the command: `record.json`
keeps its bytes, neither a second run nor the order of the events changes a byte of
`record.de.json`, an approval still stands, and every text the German build words
differently is listed by its place in the record that was written.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qedro import render, ropa, signoff, translation
from qedro.__main__ import main
from qedro.german import DE, number
from qedro.sources import ReadReport

from .german_records import SCENARIOS, build, busy

# -- what an organisation and its emitters write --------------------------------

#: Names with what a JSON Pointer escapes (`/`, `~`), with spaces, quotes, braces, letters
#: beyond ASCII and words that read like qedro's own. No backtick, which marks a name.
NAMES = st.one_of(
    st.sampled_from(["load", "a/b", "x~1y", "~0", "no controller declared", "und {n}", "Prüf 7"]),
    st.text(alphabet="abz019 /~._-'\"{}%äß€", min_size=1, max_size=10),
)
NAMESPACES = st.sampled_from(["acme.fraud", "acme.crm", "acme.a/b~c", "bare"])
TABLES = st.sampled_from(["raw", "scores", "a/b~c", "local files", "none stated"])
PURPOSES = st.sampled_from(["fraud-detection", "payroll", "no-such-purpose", "window", "1000 x"])
BASES = st.sampled_from(["consent", "contract", "legitimate-interest", "no-such-basis"])
TAGS = st.lists(
    st.tuples(
        st.sampled_from(["data_category", "special_category", "retention", "residency"]),
        st.sampled_from(["financial", "health", "p10y", "eu", "no-such"]),
    ),
    unique_by=lambda tag: tag[0],
    max_size=3,
)
BASE = datetime(2026, 3, 8, 10, tzinfo=UTC)


@st.composite
def times(draw):
    """An `eventTime` with a zone, without one, unreadable, or missing."""
    at = BASE + timedelta(hours=draw(st.integers(-60, 60)))
    spelled = st.sampled_from([at.isoformat(), at.replace(tzinfo=None).isoformat()])
    return draw(st.one_of(spelled, spelled, st.just("not a time"), st.none()))


@st.composite
def raw_events(draw, names):
    """One event, with each facet there or missing."""

    def datasets():
        out = []
        for name in draw(st.lists(TABLES, unique=True, max_size=2)):
            tags = [{"key": k, "value": v} for k, v in draw(TAGS)]
            out.append(
                {
                    "namespace": draw(st.sampled_from(["wh", "file"])),
                    "name": name,
                    "facets": {"tags": {"tags": tags}} if tags else {},
                }
            )
        return out

    namespace, name = draw(NAMESPACES), draw(st.sampled_from(names))
    facet = draw(
        st.fixed_dictionaries({}, optional={"purpose": PURPOSES, "legal_basis": BASES}),
    )
    run = {"runId": draw(st.sampled_from(["r1", "r2", "r3"]))}
    if draw(st.booleans()) and draw(st.booleans()):
        parent = {"namespace": namespace, "name": draw(st.sampled_from(names))}
        run["facets"] = {"parent": {"run": {"runId": "p"}, "job": parent}}
    raw = {
        "eventType": draw(st.sampled_from(["START", "COMPLETE", "FAIL"])),
        "run": run,
        "job": {
            "namespace": namespace,
            "name": name,
            "facets": {"processing": facet} if facet else {},
        },
        "inputs": datasets(),
        "outputs": datasets(),
    }
    at = draw(times())
    return raw if at is None else {**raw, "eventTime": at}


@st.composite
def cases(draw):
    """A directory's content, `qedro.yaml`, the declared activities and the window."""
    names = draw(st.lists(NAMES, min_size=1, max_size=3, unique=True))
    events = draw(st.lists(raw_events(names), min_size=0, max_size=6))
    # A repeated line is a duplicate, and one with another type a record that conflicts.
    events += draw(st.lists(st.sampled_from(events), max_size=2)) if events else []

    cfg = {}
    if draw(st.booleans()):
        cfg["controller"] = draw(st.sampled_from(["ACME GmbH", "1000 Ltd", "window"]))
    if draw(st.booleans()):
        cfg["domains"] = draw(st.lists(st.sampled_from(["fraud", "crm", "hr"]), unique=True))
    rules = draw(
        st.lists(
            st.one_of(
                st.fixed_dictionaries({}, optional={"purpose": PURPOSES, "legal_basis": BASES}),
                st.fixed_dictionaries({"out_of_scope": st.sampled_from(["fund prices", "und 3"])}),
                st.fixed_dictionaries({"domain": st.sampled_from(["hr", "sales"])}),
            ),
            max_size=2,
        )
    )
    patterns = ["acme.fraud/*", "acme.crm/*"]
    jobs = {p: r for p, r in zip(patterns, rules, strict=False) if r}
    if jobs:
        cfg["jobs"] = jobs
    declared = draw(st.lists(st.sampled_from(["payroll run", "visitor book"]), unique=True))

    return {
        "events": events,
        "cfg": cfg,
        "declared": declared,
        "since": draw(st.none() | st.just("2026-03-07T00:00:00+00:00")),
        "until": draw(st.none() | st.just("2026-03-09T00:00:00+00:00")),
        "broken": draw(st.booleans()),
        "notes": draw(st.sampled_from([0, 1, 5])),
        "junk": draw(st.sampled_from([0, 1, 2])),
    }


# -- the command ----------------------------------------------------------------


def lay_out(root: Path, case, events) -> list[str]:
    """Write *case* under *root* and return the arguments of `qedro ropa` for it."""
    lineage = root / "lineage"
    lineage.mkdir(parents=True)
    lines = [json.dumps(e) for e in events] + ['{"no": "event"}'] * case["junk"]
    (lineage / "events.ndjson").write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")
    if case["broken"]:
        (lineage / "broken.json").write_text("{", encoding="utf-8")
    for i in range(case["notes"]):
        (lineage / f"notes-{i}.txt").write_text("nothing", encoding="utf-8")
    (root / "qedro.yaml").write_text(json.dumps(case["cfg"]), encoding="utf-8")
    argv = ["ropa", str(lineage), "--config", str(root / "qedro.yaml")]
    if case["declared"]:
        entries = {name: {"purpose": "payroll"} for name in case["declared"]}
        document = json.dumps({"activities": entries})
        (root / "activities.yaml").write_text(document, encoding="utf-8")
        argv += ["--activities", str(root / "activities.yaml")]
    for end in ("since", "until"):
        if case[end]:
            argv += [f"--{end}", case[end]]
    return argv


def run(argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def german_run(argv) -> tuple[int, str, str, dict]:
    """The command with `--lang de`, and the German record it built, as its JSON would be."""
    built = {}
    texts = translation.texts

    def spy(record):
        built.update(json.loads(json.dumps(render.art30_payload(record))))
        return texts(record)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(translation, "texts", spy)
        code, out, err = run([*argv, "--lang", "de"])
    return code, out, err, built


def strings(value, place=""):
    """Every string of a document with its JSON Pointer, escaped as RFC 6901 says."""
    if isinstance(value, dict):
        for key, inner in value.items():
            escaped = key.replace("~", "~0").replace("/", "~1")
            yield from strings(inner, f"{place}/{escaped}")
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from strings(inner, f"{place}/{i}")
    elif isinstance(value, str):
        yield place, value


def shape(value):
    """A document with every string blanked: its keys, lists, numbers and verdict."""
    if isinstance(value, dict):
        return {key: shape(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [shape(inner) for inner in value]
    return "" if isinstance(value, str) else value


#: The places the issue's scope names, written here apart from `translation.TEXTS`.
IN_SCOPE = re.compile(
    r"/record/title|/earned|/reasons/\d+|/activities/\d+/gaps/\d+|/scope/out_of_view"
    r"|/scope/statement/\d+/(label|text)|/scope/read/unreadable/\d+"
    r"|/explain/.*/cite|/references/regulation|/references/requirements/[^/]+/(cite|text)"
    r"|/checks/activities/\d+/results/\d+/requirement/cite"
)


def codes(text):
    return Counter(re.findall(r"`[^`]*`", text))


def numbers(text):
    text = text.replace("Art. 30 Abs. 1", "Art. 30(1)")
    return Counter(re.findall(r"\d+", re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", text)))


def check_german_file(record: bytes, german: dict, built: dict) -> None:
    """Every place resolves in the record as written, what the German build words
    differently is listed with its German, and what the issue names is all German."""
    payload = json.loads(record)
    english = dict(strings(payload))
    in_german = dict(strings(built))
    texts, untranslated = german["texts"], german["untranslated"]

    assert shape(built) == shape(payload)
    assert len(set(untranslated)) == len(untranslated)
    assert not set(texts) & set(untranslated)
    assert set(texts) | set(untranslated) <= set(english)
    for place, text in in_german.items():
        if place in texts:
            assert texts[place] == text
            if not place.startswith(("/references/", "/explain/", "/checks/")):
                assert codes(text) == codes(english[place]), place
                assert numbers(text) == numbers(english[place]), place
        else:
            assert text == english[place], f"{place} differs and is not listed: {text!r}"
    for place, text in english.items():
        if IN_SCOPE.fullmatch(place) and text:
            assert place in texts, f"{place} has no German: {text!r}"


@settings(max_examples=60)
@given(case=cases(), data=st.data())
def test_the_record_keeps_its_bytes_and_every_text_it_words_is_listed(case, data):
    shuffled = data.draw(st.permutations(case["events"]))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        argv = lay_out(root / "one", case, case["events"])
        plain, record = root / "one" / "plain" / "record.json", root / "one" / "record.json"
        plain.parent.mkdir()
        without = run([*argv, "--out", str(plain)])
        with_german = german_run([*argv, "--out", str(record)])
        beside = record.with_name("record.de.json")
        if without[0] != 0:
            # Nothing was projected and the read went wrong: no record, so no German.
            assert with_german[0] == without[0] and not beside.exists()
            return
        assert with_german[0] == 0
        assert record.read_bytes() == plain.read_bytes()
        first = beside.read_bytes()
        german = json.loads(first)
        check_german_file(record.read_bytes(), german, with_german[3])

        # A second run over the same events, and one that reads them in another order.
        assert run([*argv, "--out", str(record), "--lang", "de"])[0] == 0
        assert beside.read_bytes() == first
        (root / "one" / "lineage" / "events.ndjson").write_text(
            "".join(f"{json.dumps(e)}\n" for e in shuffled) + '{"no": "event"}\n' * case["junk"],
            encoding="utf-8",
        )
        assert run([*argv, "--out", str(record), "--lang", "de"])[0] == 0
        assert beside.read_bytes() == first


@settings(max_examples=25)
@given(case=cases(), state=st.sampled_from(["for sign-off", "approved"]))
def test_an_approval_stands_and_is_placed_the_same_with_german(case, state):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        argv = lay_out(root, case, case["events"])
        record = root / "record.json"
        if run([*argv, "--out", str(record)])[0] != 0:
            return
        for who, step in (("Max Mustermann", "for sign-off"), ("Erika Mustermann", "approved")):
            assert run(["sign", str(record), "--as", who, "--state", step])[0] == 0
            if step == state:
                break
        sidecar = signoff.sidecar(record)
        signed = ["--signoff", str(sidecar), "--out", str(record)]
        assert run([*argv, *signed])[0] == 0
        before = record.read_bytes()
        code, _, _, built = german_run([*argv, *signed])
        assert code == 0
        assert record.read_bytes() == before
        german = json.loads(record.with_name("record.de.json").read_bytes())
        check_german_file(before, german, built)
        assert json.loads(before)["signoff"]["state"] == state
        assert signoff.standing_of(signoff.read_record(record), sidecar).state == state


def test_two_processes_with_other_hash_seeds_write_the_same_german_file(tmp_path):
    # A set walked into a sentence would put its names in another order in each process.
    record = tmp_path / "record.json"
    argv = [sys.executable, "-m", "qedro", "ropa", "demo/lineage", "--config", "demo/qedro.yaml"]
    argv += ["--activities", "demo/activities.yaml", "--out", str(record), "--lang", "de"]
    written = set()
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        subprocess.run(argv, env=env, check=True, capture_output=True)
        written.add(record.with_name("record.de.json").read_bytes())
    assert len(written) == 1


# -- the wording ----------------------------------------------------------------

#: Every German text the scenarios write, one to a line, sorted. It is what the code wrote
#: when #107 was tested; after an agreed change of wording, write the new sentence here.
PINNED = Path("tests/german_sentences.txt")


def test_a_changed_german_sentence_does_not_go_unnoticed():
    # A person reads the German before it ships. The other tests compare names and
    # numbers, which a changed or newly chosen word leaves as they were.
    written = {
        text for make in SCENARIOS.values() for text in translation.texts(make(DE))[0].values()
    }
    pinned = set(PINNED.read_text(encoding="utf-8").splitlines())
    assert written - pinned == set(), "a German sentence that is not in the list"
    assert pinned - written == set(), "a listed sentence that is no longer written"


# -- counts ---------------------------------------------------------------------

#: A number of four digits or more that German writes with a dot: not part of a name,
#: a date or a time, which keep their hyphens, colons, slashes and letters.
UNGROUPED = re.compile(r"(?<![\w.,:/+~-])\d{4,}(?![\w:/~-]|[.,]\d)")


def german_sentences(record):
    """The German texts qedro composed, without the names in backticks."""
    texts, _ = translation.texts(record)
    return [re.sub(r"`[^`]*`", "", text) for text in texts.values()]


@given(count=st.integers(1000, 10**9))
def test_the_counts_of_a_read_are_grouped_the_german_way(count):
    report = ReadReport(
        origin="./lineage",
        skipped_records=count,
        duplicates=count,
        conflicting=count,
        times_without_zone=count,
        times_unreadable=count,
        times_without_zone_left_out=count,
        passed_over=("a.txt", "b.txt"),
    )
    sentences = german_sentences(build([], report=report, lang=DE))
    assert not [s for s in sentences if UNGROUPED.search(s)]
    assert sum(number(count) in s for s in sentences) >= 6


def test_the_counts_of_a_record_are_grouped_the_german_way():
    # One of everything a record counts from its events, its rules and a tag export,
    # 1,000 times over: enough for every such count to need its dot.
    record = busy(DE, n=1000, count=1000)
    sentences = german_sentences(record)
    assert not [s for s in sentences if UNGROUPED.search(s)]
    assert sum(bool(re.search(r"\b\d\.\d{3}\b", s)) for s in sentences) >= 10
    assert isinstance(record, ropa.Record)


# -- the commands that list a directory's records -------------------------------


def test_status_against_the_lineage_passes_the_german_file_by(tmp_path):
    # `status --against` walks the directory on its own, apart from `status`: it must not
    # list, check or regenerate the German file as a record it cannot read.
    case = {"cfg": {"controller": "ACME GmbH"}, "declared": [], "since": None, "until": None}
    case |= {"broken": False, "notes": 0, "junk": 0}
    event = {
        "eventType": "COMPLETE",
        "eventTime": "2026-03-08T10:00:00Z",
        "run": {"runId": "r"},
        "job": {"namespace": "acme.fraud", "name": "score"},
        "outputs": [{"namespace": "wh", "name": "scores"}],
    }
    argv = lay_out(tmp_path, case, [event])
    records = tmp_path / "records"
    records.mkdir()
    record = records / "record.json"
    assert run([*argv, "--out", str(record), "--lang", "de"])[0] == 0
    german = records / "record.de.json"
    for who, step in (("Max Mustermann", "for sign-off"), ("Erika Mustermann", "approved")):
        assert run(["sign", str(record), "--as", who, "--state", step])[0] == 0
    against = ["status", str(records), "--against", argv[1], "--config", argv[3]]
    index = tmp_path / "index.json"
    as_index = [*against, "--format", "json", "--out", str(index)]

    def both():
        said = run(against), run(as_index)
        # The index says which files of the directory it passed over, which the text
        # does not.
        return said, index.read_bytes()

    with_it = both()
    german.unlink()
    without_it = both()

    assert with_it == without_it
    assert b"record.de" not in with_it[1]
