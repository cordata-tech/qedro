"""A catalog's tag export classifies a dataset where no event did, as an assertion (#71).

Unity Catalog keeps classification as tags and openlineage-spark sends none, so in
`tests/fixtures/databricks-15.4` every dataset is unclassified although the
notebooks tagged three of the four tables and a column. Databricks returns the tags
from `information_schema.table_tags` and `column_tags`;
`tests/fixtures/databricks-15.4-tags` is those views as the capture's last run
exported them, with Spark's JSON writer, unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qedro import config, render, tagexport, vocabulary
from qedro.__main__ import main
from qedro.errors import ConfigError
from qedro.events import parse_event
from qedro.ropa import Provenance, build
from qedro.sources import read_dir

from .as_text import as_text
from .test_render import formats_for

EXPORT = "tests/fixtures/databricks-15.4-tags"
CONFIG = config.parse("controller: ACME GmbH\n")
WORDS = vocabulary.load()

TAGGED = (
    "unity-catalog/qedro_ws.fraud_curated.scores_checked",
    "unity-catalog/qedro_ws.fraud_curated.transactions_scored",
    "unity-catalog/qedro_ws.fraud_raw.transactions",
)
UNTAGGED = "unity-catalog/qedro_ws.fraud_raw.device_events"


def databricks(tags: str | None = EXPORT):
    events, report = read_dir(Path("tests/fixtures/databricks-15.4"))
    exported = tagexport.load([tags]) if tags else None
    return build(events, config=CONFIG, vocabulary=WORDS, report=report, tags=exported)


def on(record, dataset, key):
    """Every value of *key* the record gives *dataset*, and where each came from."""
    return {
        (c.value, c.provenance)
        for a in record.activities
        for c in a.classification
        if c.key == key and dataset in (*c.reads, *c.writes)
    }


def lines(tmp_path, *rows, name="tags.json"):
    path = tmp_path / name
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def row(table="orders", key="data_category", value="financial", **extra):
    return {
        "catalog_name": "main",
        "schema_name": "sales",
        "table_name": table,
        "tag_name": key,
        "tag_value": value,
        **extra,
    }


class TestReadingAnExport:
    def test_a_directory_spark_wrote_is_read_and_its_markers_passed_over(self):
        # Spark writes `part-….json` beside `_SUCCESS` and `_committed_…`.
        exported = tagexport.load([EXPORT])
        assert exported is not None
        assert len(exported.tags) == 13
        assert exported.tables == (
            "qedro_ws.fraud_curated.scores_checked",
            "qedro_ws.fraud_curated.transactions_scored",
            "qedro_ws.fraud_raw.transactions",
        )

    def test_a_marker_file_in_the_directory_is_not_read(self, tmp_path):
        lines(tmp_path, row())
        (tmp_path / "_SUCCESS").write_text("")
        (tmp_path / "_committed_1.json").write_text('{"added": []}\n')
        exported = tagexport.load([str(tmp_path)])
        assert exported is not None and len(exported.tags) == 1

    def test_a_column_tag_keeps_its_column_apart_from_the_table(self):
        exported = tagexport.load([EXPORT])
        assert exported is not None
        [column] = [t for t in exported.tags if t.field]
        assert (column.table, column.field, column.key, column.value) == (
            "qedro_ws.fraud_raw.transactions",
            "iban",
            "data_category",
            "identification",
        )

    def test_a_tag_with_no_value_is_counted_and_left_out(self, tmp_path):
        exported = tagexport.load([str(lines(tmp_path, row(), row(key="pii", value="")))])
        assert exported is not None
        assert (len(exported.tags), exported.no_value) == (1, 1)

    def test_nothing_given_is_no_export(self):
        assert tagexport.load([]) is None

    @pytest.mark.parametrize(
        ("content", "says"),
        [
            ("not json\n", "line 1: not a JSON object"),
            ("[1, 2]\n", "row 1: a row of a tag export is a JSON object"),
            ('{"table_name": "t", "tag_value": "v"}\n', "needs tag_name"),
            ('{"table_name": "t", "tag_name": "k", "tag_value": 3}\n', "tag_value is a string"),
        ],
    )
    def test_a_row_it_cannot_read_is_an_error_naming_the_file_and_line(
        self, tmp_path, content, says
    ):
        # The export is handed to qedro like a config, so it raises; lineage never does.
        path = tmp_path / "tags.json"
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError, match=says):
            tagexport.load([str(path)])

    def test_a_path_that_does_not_exist_is_an_error(self, tmp_path):
        with pytest.raises(ConfigError, match="no such tag export"):
            tagexport.load([str(tmp_path / "missing")])


class TestTheDatabricksRecord:
    def test_the_tagged_tables_carry_what_the_notebooks_set(self):
        record = databricks()
        catalog = Provenance.CATALOG
        raw = "unity-catalog/qedro_ws.fraud_raw.transactions"
        # The column tag on `iban` reaches the table's categories, as a field-level
        # tag in an event does.
        assert on(record, raw, "data_category") == {
            ("financial", catalog),
            ("identification", catalog),
        }
        assert on(record, raw, "subject_type") == {("customer", catalog)}
        assert on(record, raw, "residency") == {("eu", catalog)}
        scores = "unity-catalog/qedro_ws.fraud_curated.scores_checked"
        assert on(record, scores, "retention") == {("1y", catalog)}
        assert not {d for a in record.activities for d in a.unclassified} & set(TAGGED)

    def test_the_table_nobody_tagged_stays_unclassified(self):
        record = databricks()
        assert record.scope.unclassified == (UNTAGGED,)
        assert not on(record, UNTAGGED, "data_category")

    def test_without_the_export_every_table_is_unclassified_as_before(self):
        record = databricks(tags=None)
        assert set(record.scope.unclassified) == {*TAGGED, UNTAGGED}
        assert record.scope.tag_export is None
        assert not any(label == "tag export" for label, _ in record.scope.lines())

    def test_the_mark_is_withheld_naming_the_tables_the_export_classified(self):
        reasons = databricks().completeness.reasons
        [reason] = [r for r in reasons if "tag export" in r]
        assert reason.startswith(f"3 datasets are classified from the tag export `{EXPORT}`")
        assert all(table in reason for table in TAGGED)

    def test_the_scope_names_the_export_once(self):
        [line] = [v for k, v in databricks().scope.lines() if k == "tag export"]
        assert line.startswith(f"`{EXPORT}`: 13 tags on 3 tables, read as what the catalog held")

    @pytest.mark.parametrize("fmt", formats_for(type(databricks(tags=None))))
    def test_every_format_labels_a_value_from_the_export_and_never_names_the_column(self, fmt):
        text = as_text(render.FORMATS[fmt](databricks()))
        assert "tag export" in text
        # Column names are disclosive on their own and stay out of every format.
        assert "iban" not in text

    def test_the_json_says_where_each_value_came_from(self):
        document = json.loads(render.FORMATS["json"](databricks()))
        values = [c for a in document["activities"] for c in a["classification"]]
        assert values and {(c["provenance"], c["source"]) for c in values} == {("catalog", EXPORT)}
        assert document["scope"]["tag_export"] == {
            "source": EXPORT,
            "tags": 13,
            "tables": 3,
            "unmatched": [],
            "no_value": 0,
            "repeated": 0,
            "gone": 0,
        }


def written(dataset_tags=None):
    """One job writing `main.sales.orders`, its event tagged with *dataset_tags*."""
    output: dict = {"namespace": "warehouse", "name": "main.sales.orders"}
    if dataset_tags:
        output["facets"] = {
            "tags": {"tags": [{"key": k, "value": v} for k, v in dataset_tags.items()]}
        }
    parsed = parse_event(
        {
            "eventType": "COMPLETE",
            "eventTime": "2026-03-01T10:00:00Z",
            "run": {"runId": "r1"},
            "job": {"namespace": "sales", "name": "orders"},
            "outputs": [output],
        }
    )
    assert parsed is not None
    return [parsed]


class TestAnExportBesideTheEvents:
    def test_a_tag_an_event_carried_wins_over_the_export(self, tmp_path):
        exported = tagexport.load([str(lines(tmp_path, row(key="retention", value="1y"), row()))])
        record = build(written({"retention": "7y"}), config=CONFIG, vocabulary=WORDS, tags=exported)
        dataset = "warehouse/main.sales.orders"
        # The event answered retention, so the export's 1y is not used; it answered
        # no category, so the export's is.
        assert on(record, dataset, "retention") == {("7y", Provenance.FACET)}
        assert on(record, dataset, "data_category") == {("financial", Provenance.CATALOG)}

    def test_a_table_the_events_never_name_is_reported_and_attached_to_nothing(self, tmp_path):
        exported = tagexport.load([str(lines(tmp_path, row(), row(table="refunds")))])
        record = build(written(), config=CONFIG, vocabulary=WORDS, tags=exported)
        assert record.scope.tag_export is not None
        assert record.scope.tag_export.unmatched == ("main.sales.refunds",)
        assert not any("refunds" in d for a in record.activities for d in a.inputs + a.outputs)
        [line] = [v for k, v in record.scope.lines() if k == "tag export"]
        assert line.endswith(
            "1 table names no dataset in the events, so its tags are attached to "
            "nothing: `main.sales.refunds`"
        )

    def test_a_tag_outside_what_art30_asks_for_classifies_nothing(self, tmp_path):
        exported = tagexport.load([str(lines(tmp_path, row(key="owner", value="sales")))])
        record = build(written(), config=CONFIG, vocabulary=WORDS, tags=exported)
        [activity] = record.activities
        assert activity.classification == ()
        assert activity.unclassified == ("warehouse/main.sales.orders",)
        # Nothing was classified from it, so it is no reason to withhold the mark.
        assert not any("tag export" in r for r in record.completeness.reasons)


class TestTheCommandLine:
    def test_ropa_reads_the_export_given_with_tags(self, tmp_path, capsys):
        cfg = tmp_path / "qedro.yaml"
        cfg.write_text("controller: ACME GmbH\n")
        code = main(
            [
                "ropa",
                "tests/fixtures/databricks-15.4",
                "--config",
                str(cfg),
                "--tags",
                EXPORT,
                "--format",
                "json",
            ]
        )
        assert code == 0
        document = json.loads(capsys.readouterr().out)
        assert document["scope"]["tag_export"]["source"] == EXPORT

    def test_a_broken_export_stops_the_run_before_any_event_is_read(self, tmp_path, capsys):
        broken = tmp_path / "tags.json"
        broken.write_text("not json\n")
        assert main(["ropa", "tests/fixtures/databricks-15.4", "--tags", str(broken)]) == 2
        assert "not a JSON object" in capsys.readouterr().err

    def test_status_rebuilds_the_record_with_the_same_export(self, tmp_path, capsys):
        # A record signed with an export is up to date against the same lineage and
        # export, and stale where the fresh run was not given it.
        from datetime import UTC, datetime

        from qedro import signoff

        cfg = tmp_path / "qedro.yaml"
        cfg.write_text("controller: ACME GmbH\n")
        records = tmp_path / "records"
        records.mkdir()
        source = "tests/fixtures/databricks-15.4"
        ropa = ["ropa", source, "--config", str(cfg), "--tags", EXPORT]
        assert main([*ropa, "--out", str(records / "ropa.json")]) == 0
        at = datetime(2026, 11, 28, 12, tzinfo=UTC)
        signoff.sign(records / "ropa.json", state="for sign-off", by="Max Mustermann", at=at)
        signoff.sign(records / "ropa.json", state="approved", by="Erika Mustermann", at=at)

        def counts(*extra):
            capsys.readouterr()
            status = ["status", str(records), "--against", source, "--config", str(cfg)]
            assert main([*status, *extra, "--format", "json"]) == 0
            [record] = json.loads(capsys.readouterr().out)["records"]
            return record["check"]["counts"]

        assert counts("--tags", EXPORT)["stale"] == 0
        assert counts()["stale"] == 6


def snowflake_row(**fields) -> dict:
    """A row as Snowflake's TAG_REFERENCES returns it (`dbt-snowflake-1.12-account`)."""
    row = {
        "TAG_DATABASE": "ACME", "TAG_SCHEMA": "GOVERNANCE", "TAG_NAME": "DATA_CATEGORY",
        "TAG_VALUE": "contact", "OBJECT_DATABASE": "ACME", "OBJECT_SCHEMA": "CRM",
        "OBJECT_NAME": "CUSTOMERS", "DOMAIN": "TABLE", "COLUMN_NAME": None,
        "APPLY_METHOD": "MANUAL",
    }  # fmt: skip
    return {**row, **fields}


class TestASnowflakeExport:
    """Snowflake's object tags, in the shape Snowflake returns them (#86)."""

    def load(self, tmp_path, *rows):
        path = tmp_path / "tag_references.json"
        path.write_text(json.dumps(list(rows)), encoding="utf-8")
        found = tagexport.load([str(path)])
        assert found is not None
        return found

    def test_a_row_names_its_table_in_full_and_its_tag_as_a_vocabulary_does(self, tmp_path):
        [tag] = self.load(tmp_path, snowflake_row()).tags
        assert (tag.table, tag.key, tag.value, tag.field) == (
            "ACME.CRM.CUSTOMERS", "data_category", "contact", "",
        )  # fmt: skip

    def test_a_quoted_tag_name_keeps_its_case(self, tmp_path):
        [tag] = self.load(tmp_path, snowflake_row(TAG_NAME="DataCategory")).tags
        assert tag.key == "DataCategory"

    def test_a_column_tag_names_its_column(self, tmp_path):
        [tag] = self.load(tmp_path, snowflake_row(DOMAIN="COLUMN", COLUMN_NAME="EMAIL")).tags
        assert tag.field == "EMAIL"

    def test_a_tag_a_column_inherits_from_its_table_is_counted_not_read(self, tmp_path):
        found = self.load(
            tmp_path,
            snowflake_row(),
            snowflake_row(DOMAIN="COLUMN", COLUMN_NAME="NAME", APPLY_METHOD="INHERITED"),
        )
        assert (len(found.tags), found.repeated) == (1, 1)

    def test_a_tag_on_a_table_that_no_longer_exists_is_counted_not_read(self, tmp_path):
        found = self.load(
            tmp_path, snowflake_row(), snowflake_row(OBJECT_DELETED="2026-12-05 18:44:32+00:00")
        )
        assert (len(found.tags), found.gone) == (1, 1)

    def test_it_finds_a_snowflake_dataset_dbt_ol_named_in_another_case(self, tmp_path):
        found = self.load(tmp_path, snowflake_row())
        assert found.on("snowflake://ACME-XY12345/ACME.CRM.CUSTOMERS")
        event = parse_event({
            "eventType": "COMPLETE", "eventTime": "2026-12-05T18:44:00Z", "run": {"runId": "r"},
            "job": {"namespace": "acme", "name": "customers"}, "inputs": [],
            "outputs": [{"namespace": "snowflake://acme-xy12345", "name": "ACME.crm.customers"}],
        })  # fmt: skip
        assert event is not None
        record = build([event], config=CONFIG, vocabulary=WORDS, tags=found)
        [activity] = record.activities
        assert activity.unclassified == ()

    def test_a_row_without_its_table_is_an_error_naming_the_row(self, tmp_path):
        with pytest.raises(ConfigError, match="row 1: a Snowflake tag row needs OBJECT_NAME"):
            self.load(tmp_path, snowflake_row(OBJECT_NAME=None))

    def test_the_json_and_the_scope_line_say_what_was_passed_over(self, tmp_path):
        found = self.load(
            tmp_path,
            snowflake_row(),
            snowflake_row(DOMAIN="COLUMN", COLUMN_NAME="NAME", APPLY_METHOD="INHERITED"),
            snowflake_row(OBJECT_DELETED="2026-12-05 18:44:32+00:00"),
        )
        record = build([], config=CONFIG, vocabulary=WORDS, tags=found)
        exported = json.loads(render.FORMATS["json"](record))["scope"]["tag_export"]
        assert (exported["repeated"], exported["gone"]) == (1, 1)
        line = dict(record.scope.lines())["tag export"]
        assert "1 row repeats a table's tag on one of its columns" in line
        assert "1 tag is on a table that no longer exists" in line


class TestAnExportAsAJsonArray:
    def test_rows_in_the_views_shape_are_read_from_an_array_too(self, tmp_path):
        path = tmp_path / "table_tags.json"
        path.write_text(json.dumps([
            {"catalog_name": "w", "schema_name": "s", "table_name": "t",
             "tag_name": "data_category", "tag_value": "contact"},
        ]), encoding="utf-8")  # fmt: skip
        found = tagexport.load([str(path)])
        assert found is not None
        [tag] = found.tags
        assert tag.table == "w.s.t"
