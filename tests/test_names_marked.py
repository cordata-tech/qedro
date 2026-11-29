"""Every name in a reason or a scope line is marked with backticks (#74).

qedro's explanations mark a name in a sentence — a job, a dataset, a file — with
backticks, which the JSON and Markdown keep, the console shows as code, and the
text, PDF and workbook drop. The reasons the mark is withheld and the scope
statement's lines do the same, so a reader can tell where a name ends: a path such
as `databricks-15.4-tags` otherwise reads as words.

Checked on real output of every projection: the demo's, and the Databricks and
Airflow captures, whose reasons name jobs, datasets and files. The names come from
the events themselves, so a reason added later is held to the same rule.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from qedro.__main__ import main
from qedro.sources import read

DEMO = ["demo/lineage", "--config", "demo/qedro.yaml"]
CASES = {
    "ropa, with declared activities": ["ropa", *DEMO, "--activities", "demo/activities.yaml"],
    "ropa, deployer view": [
        "ropa", *DEMO, "--activities", "demo/activities.yaml", "--view", "deployer",
    ],
    "ropa, a tag export": [
        "ropa", "tests/fixtures/databricks-15.4", "--tags", "tests/fixtures/databricks-15.4-tags",
    ],
    "ropa, a job with no datasets": ["ropa", "tests/fixtures/airflow-3.3.1"],
    "quality": ["quality", *DEMO],
    "provenance": ["provenance", *DEMO, "--dataset", "warehouse/billing_curated.dunning_cases"],
    "erasure": ["erasure", *DEMO, "--dataset", "warehouse/crm_raw.contacts"],
}  # fmt: skip


def names(source: str) -> set[str]:
    """Every job and dataset the source's events name, and the source itself."""
    events, _ = read(source)
    out = {source}
    for event in events:
        out.add(event.job.key)
        for dataset in (*event.inputs, *event.outputs):
            out |= {dataset.key, dataset.location}
    return out


def unmarked(text: str) -> str:
    """*text* with every backticked span removed: what reads as prose."""
    return re.sub(r"`[^`]*`", "", text)


def sentences(document: dict) -> list[str]:
    """The reasons and the scope statement's values of one JSON document."""
    rows = (document.get("scope") or {}).get("statement") or []
    return [*document.get("reasons", []), *(row["text"] for row in rows)]


@pytest.mark.parametrize("case", CASES)
def test_every_name_in_a_reason_or_scope_line_is_marked(case, tmp_path, capsys):
    args = CASES[case]
    if "--config" not in args:
        config = tmp_path / "qedro.yaml"
        config.write_text("controller: ACME GmbH\ndomains: [acme, hr]\n")
        args = [*args, "--config", str(config)]
    main([*args, "--format", "json"])
    document = json.loads(capsys.readouterr().out)
    given = {a for a in args if "/" in a and Path(a).exists()}
    known = names(args[1]) | given
    said = sentences(document)
    assert said, "nothing to check"
    for sentence in said:
        prose = unmarked(sentence)
        found = sorted(n for n in known if len(n) > 3 and n in prose)
        assert not found, f"{case}: unmarked {found} in: {sentence}"
