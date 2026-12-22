"""Proving an erasure reached what was derived from it — cordata-tech/qedro#4.

Two things carry the weight. **The tombstone is evidence or an assertion, never
just a date**: an emitted `lifecycleStateChange` is the instant somebody proved,
`--since` is the instant somebody typed, and a record built on the second does not
claim to be a proof. And **the list of places the proof does not reach is the
output**, so it is never quietly empty — a descendant nothing rewrote since the
erasure is named, and withholds the mark.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from qedro import config, erasure
from qedro.events import parse_event
from qedro.ropa import Provenance

from .as_text import as_text

CONTROLLER = "controller: ACME GmbH\n"
ERASED = "wh/crm_raw.contacts"


def at(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 3, day, hour, tzinfo=UTC)


def event(
    name="job",
    *,
    reads=(),
    writes=(),
    day=1,
    hour=10,
    state="COMPLETE",
    run="",
    lifecycle="",
    materialized="",
    job_type="",
    producer=None,
):
    """One event. `lifecycle` puts the standard facet on every dataset it names,
    and `materialized` puts dbt's `dbt_model` facet there, as openlineage-dbt
    sends it on each output. `job_type` puts the standard `jobType` facet on the
    job, as warehouse-lineage does with a statement's type (#36)."""

    def side(keys):
        out = []
        for key in keys:
            namespace, _, table = key.partition("/")
            dataset = {"namespace": namespace, "name": table}
            facets = {}
            if lifecycle:
                facets["lifecycleStateChange"] = {
                    "_producer": "https://example.test",
                    "lifecycleStateChange": lifecycle,
                }
            if materialized:
                facets["dbt_model"] = {"config": {"materialized": materialized}}
            if facets:
                dataset["facets"] = facets
            out.append(dataset)
        return out

    job_facets = (
        {"jobType": {"processingType": "BATCH", "integration": "SNOWFLAKE", "jobType": job_type}}
        if job_type
        else {}
    )
    parsed = parse_event(
        {
            "eventType": state,
            "eventTime": at(day, hour).isoformat(),
            "run": {"runId": run or f"{name}-{day}-{hour}"},
            "job": {"namespace": "acme", "name": name, "facets": job_facets},
            "inputs": side(reads),
            "outputs": side(writes),
            **({"producer": producer} if producer else {}),
        }
    )
    assert parsed is not None
    return parsed


def record(events, *, since=None, depth=erasure.DEPTH, dataset=ERASED):
    return erasure.build(
        events,
        dataset=dataset,
        config=config.parse(CONTROLLER),
        since=since,
        depth=depth,
    )


#: One hop down from the erased dataset, written on the 10th.
def chain(day=10):
    return [
        event("curate", reads=[ERASED], writes=["wh/crm_curated.contacts"], day=day),
    ]


class TestTheTombstone:
    def test_an_emitted_lifecycle_event_is_evidence(self):
        events = [event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain()]
        out = record(events)
        assert out.tombstone.provenance is Provenance.FACET
        assert out.tombstone.at == at(5)
        assert out.tombstone.state == "DROP"
        assert out.tombstone.evidenced

    @pytest.mark.parametrize("state", ["DROP", "TRUNCATE", "OVERWRITE"])
    def test_three_of_the_six_lifecycle_states_are_erasures(self, state):
        events = [event("erase", writes=[ERASED], day=5, lifecycle=state), *chain()]
        assert record(events).tombstone.evidenced

    @pytest.mark.parametrize("state", ["ALTER", "CREATE", "RENAME"])
    def test_and_the_other_three_are_not(self, state):
        # A rename is not a deletion, and reporting one as the other would claim
        # a proof that never happened.
        events = [event("touch", writes=[ERASED], day=5, lifecycle=state), *chain()]
        assert record(events, since=at(1)).tombstone.provenance is Provenance.DECLARED

    def test_since_is_an_assertion(self):
        out = record(chain(), since=at(5))
        assert out.tombstone.provenance is Provenance.DECLARED
        assert out.tombstone.at == at(5)
        assert not out.tombstone.evidenced

    def test_the_latest_erasure_wins(self):
        # An estate that truncates nightly has many; the one being proved is the
        # most recent.
        events = [
            event("drop", writes=[ERASED], day=3, lifecycle="TRUNCATE"),
            event("drop", writes=[ERASED], day=7, lifecycle="TRUNCATE"),
            *chain(),
        ]
        assert record(events).tombstone.at == at(7)

    def test_an_emitted_event_supersedes_since_and_both_are_printed(self):
        events = [event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain()]
        out = record(events, since=at(1))
        assert out.tombstone.at == at(5)
        assert out.tombstone.asserted_at == at(1)
        # Saying the two disagree beats either silently winning.
        assert any("superseded" == label for label, _ in out.scope.lines())

    def test_a_facet_that_is_not_a_mapping_is_absent_rather_than_a_crash(self):
        raw = {
            "eventType": "COMPLETE",
            "eventTime": at(5).isoformat(),
            "run": {"runId": "r"},
            "job": {"namespace": "acme", "name": "drop", "facets": {}},
            "inputs": [],
            "outputs": [
                {
                    "namespace": "wh",
                    "name": "crm_raw.contacts",
                    "facets": {"lifecycleStateChange": []},
                }
            ],
        }
        parsed = parse_event(raw)
        assert parsed is not None
        assert record([parsed, *chain()], since=at(1)).tombstone.provenance is Provenance.DECLARED

    def test_with_neither_there_is_nothing_to_measure_against(self):
        out = record(chain())
        assert out.tombstone.at is None
        assert not out.complete
        assert any("nothing to measure" in r for r in out.completeness.reasons)


def spark_write(day, *, lifecycle="OVERWRITE", finished=True):
    """One Spark overwrite, as `openlineage-spark` reports it.

    The facet is on every event of the run — START, three RUNNING, COMPLETE —
    which is the shape `tests/fixtures/spark-4.2.0` has.
    """
    run = f"nightly-{day}"
    states = ["START", "RUNNING", "RUNNING", "RUNNING"] + (["COMPLETE"] if finished else ["FAIL"])
    return [
        event(
            "nightly", writes=[ERASED], day=day, hour=2 + i, state=s, run=run, lifecycle=lifecycle
        )
        for i, s in enumerate(states)
    ]


class TestChoosingTheErasureAmongSeveral:
    """cordata-tech/qedro#29: a routine Spark overwrite is not the erasure.

    Spark reports `OVERWRITE` on every overwriting write. On a table rewritten
    nightly, taking the latest one measured every descendant against last
    night's run rather than the erasure somebody asked about.
    """

    def nightly(self, days=(3, 4, 5, 6, 7)):
        return [e for day in days for e in spark_write(day)]

    def test_candidates_are_counted_per_run_not_per_event(self):
        out = record(self.nightly())
        assert out.tombstone.candidates == 5

    def test_with_since_the_first_overwrite_after_it_is_taken(self):
        # Requested on the 4th at noon: the 5th's run is the first that could
        # have carried it out, and the 7th's is merely the most recent.
        out = record([*self.nightly(), *chain(day=10)], since=at(4, 12))
        assert out.tombstone.at == at(5, 6)  # the run's COMPLETE
        assert out.tombstone.chosen_by_since
        assert out.tombstone.candidates == 3  # the 5th, 6th and 7th
        rows = dict(out.scope.lines())
        assert rows["candidates"] == (
            "3 completed runs overwrote it; the first after `--since` was taken"
        )

    def test_without_since_several_overwrites_withhold_the_mark(self):
        out = record([*self.nightly(), *chain(day=10)])
        assert out.tombstone.at == at(7, 6)
        assert out.tombstone.ambiguous
        assert not out.complete
        [reason] = out.completeness.reasons
        assert "5 runs overwrote" in reason and "pass `--since`" in reason

    def test_with_since_the_same_estate_can_earn_it(self):
        out = record([*self.nightly(), *chain(day=10)], since=at(4, 12))
        assert not out.tombstone.ambiguous
        assert out.complete

    @pytest.mark.parametrize(("state", "said"), [("OVERWRITE", "overwrite"), ("DROP", "drop")])
    def test_the_verdict_names_what_was_emitted_in_every_format(self, state, said):
        # The tombstone line calls an overwrite "not a drop or truncate", and the
        # verdict below it used to call the same event "an emitted erasure".
        from qedro import render

        out = record([*spark_write(5, lifecycle=state), *chain(day=10)])
        assert out.complete
        expected = f"written after the emitted {said}"
        for fmt, renderer in render.FORMATS.items():
            if not render.supports(fmt, type(out)):
                continue
            if fmt == "json":
                continue  # carries the verdict as fields, not as a sentence
            rendered = as_text(renderer(out))
            assert expected in rendered, fmt
            assert "emitted erasure" not in rendered, fmt

    def test_a_single_overwrite_is_not_ambiguous(self):
        # The demo's erasure job, and any estate that overwrites only to erase.
        out = record([*spark_write(5), *chain(day=10)])
        assert out.tombstone.evidenced and not out.tombstone.ambiguous
        assert out.complete

    def test_an_overwrite_is_not_called_the_erasure(self):
        rows = dict(record([*spark_write(5), *chain(day=10)]).scope.lines())
        assert "emitted overwrite, not a drop or truncate" in rows["tombstone"]

    def test_a_drop_is_preferred_over_an_earlier_overwrite(self):
        events = [
            *spark_write(5),
            event("erase", writes=[ERASED], day=6, lifecycle="DROP"),
            *chain(day=10),
        ]
        out = record(events, since=at(4))
        assert (out.tombstone.state, out.tombstone.at) == ("DROP", at(6))
        assert dict(out.scope.lines())["candidates"] == (
            "2 completed runs dropped or overwrote it; the first after `--since` was "
            "taken, a drop or truncate in preference to an overwrite"
        )

    def test_and_over_a_later_one_without_since(self):
        events = [
            event("erase", writes=[ERASED], day=4, lifecycle="TRUNCATE"),
            *self.nightly(days=(5, 6)),
            *chain(day=10),
        ]
        out = record(events)
        assert (out.tombstone.state, out.tombstone.at) == ("TRUNCATE", at(4))
        # A removal was there to take, so nothing is ambiguous about it.
        assert not out.tombstone.ambiguous

    def test_several_removals_without_since_are_not_ambiguous(self):
        # A drop or truncate removes everything, so the latest is the erasure
        # that last held, which is what the rule always said.
        events = [*spark_write(3, lifecycle="TRUNCATE"), *spark_write(7, lifecycle="TRUNCATE")]
        out = record([*events, *chain(day=10)])
        assert out.tombstone.at == at(7, 6) and not out.tombstone.ambiguous

    def test_a_run_that_never_completed_is_not_a_candidate(self):
        # A drop that failed erased nothing.
        events = [*spark_write(5, lifecycle="DROP", finished=False), *chain(day=10)]
        out = record(events, since=at(1))
        assert out.tombstone.provenance is Provenance.DECLARED
        assert out.tombstone.candidates == 0

    def test_a_run_reporting_two_states_is_taken_at_its_strongest(self):
        events = [
            event("erase", writes=[ERASED], day=5, state="START", run="r", lifecycle="TRUNCATE"),
            event("erase", writes=[ERASED], day=5, hour=11, run="r", lifecycle="OVERWRITE"),
        ]
        assert record(events).tombstone.state == "TRUNCATE"

    def test_against_the_real_spark_capture(self):
        # Five events of one overwriting write, one candidate.
        from pathlib import Path

        from qedro.sources import read_dir

        events, _ = read_dir(Path("tests/fixtures/spark-4.2.0"))
        out = record(events, dataset="file:///probe/out/orders_enriched")
        assert out.tombstone.state == "OVERWRITE"
        assert out.tombstone.candidates == 1
        assert not out.tombstone.ambiguous

    def test_the_json_says_how_it_was_chosen(self):
        import json

        from qedro import render

        out = record([*self.nightly(), *chain(day=10)], since=at(4, 12))
        tombstone = json.loads(render.FORMATS["json"](out))["tombstone"]
        assert (tombstone["candidates"], tombstone["chosen_by_since"]) == (3, True)


WAREHOUSE_LINEAGE = "https://github.com/cordata-tech/warehouse-lineage/tree/v0.2.0"


def delete_run(day, *, hour=10, dataset=ERASED, run=""):
    """A `DELETE` statement, as warehouse-lineage writes it from a warehouse's history."""
    return event("erasure", writes=[dataset], day=day, hour=hour, run=run or f"delete-{day}",
                 job_type="DELETE", producer=WAREHOUSE_LINEAGE)  # fmt: skip


class TestADeleteRunAsTheErasure:
    """#36: with `--since`, a run that wrote the erased dataset and reported `jobType`
    `DELETE` is a removal, so the instant rests on what a producer reported rather than
    on a typed date."""

    def test_with_since_the_first_delete_after_it_is_the_erasure(self):
        out = record([delete_run(3), delete_run(5), delete_run(7), *chain()], since=at(4))
        assert out.tombstone.at == at(5)
        assert out.tombstone.provenance is Provenance.FACET and out.tombstone.evidenced
        assert out.tombstone.state == "DELETE"
        assert (out.tombstone.job, out.tombstone.producer) == ("acme/erasure", WAREHOUSE_LINEAGE)

    def test_it_earns_the_mark_when_everything_was_rewritten_after_it(self):
        out = record([delete_run(5), *chain(day=10)], since=at(4))
        assert out.complete
        assert "the `DELETE` run of `acme/erasure`, reported by" in out.tombstone.earned()

    def test_without_since_a_delete_is_not_asked(self):
        # On a table pruned on a schedule the latest DELETE is as likely the schedule.
        out = record([delete_run(5), *chain()])
        assert out.tombstone.at is None and out.tombstone.candidates == 0

    def test_a_delete_from_another_dataset_is_not_the_erasure(self):
        out = record([delete_run(5, dataset="wh/crm_raw.other"), *chain()], since=at(4))
        assert out.tombstone.provenance is Provenance.DECLARED

    def test_a_job_type_on_another_event_of_the_run_counts(self):
        events = [
            event("erasure", day=5, state="START", run="r", job_type="DELETE"),
            event("erasure", writes=[ERASED], day=5, hour=11, run="r"),
        ]
        assert record(events, since=at(4)).tombstone.state == "DELETE"

    def test_a_delete_is_a_removal_preferred_over_an_overwrite(self):
        events = [*spark_write(5), delete_run(6), *chain()]
        out = record(events, since=at(4))
        assert (out.tombstone.state, out.tombstone.at) == ("DELETE", at(6))
        assert "a `DELETE` in preference to an overwrite" in out.tombstone.choice()

    def test_a_drop_in_the_same_run_is_taken_over_the_delete(self):
        events = [
            event("erasure", writes=[ERASED], day=5, run="r", lifecycle="DROP", job_type="DELETE")
        ]
        assert record(events, since=at(4)).tombstone.state == "DROP"

    def test_every_format_names_the_run_and_its_producer(self):
        import json

        from qedro import render

        out = record([delete_run(5), *chain()], since=at(4))
        tombstone = json.loads(render.FORMATS["json"](out))["tombstone"]
        assert tombstone["provenance"] == "facet" and tombstone["lifecycle_state"] == ""
        assert tombstone["run"] == {
            "job_type": "DELETE", "job": "acme/erasure", "producer": WAREHOUSE_LINEAGE,
        }  # fmt: skip
        for fmt, renderer in render.FORMATS.items():
            if not render.supports(fmt, type(out)):
                continue
            if fmt == "json":
                continue
            assert "the `DELETE` run of" in as_text(renderer(out)).replace("'", "`"), fmt


VIEW = {"datasetType": {"datasetType": "VIEW"}}
MATERIALIZED_VIEW = {"datasetType": {"datasetType": "VIEW", "subType": "MATERIALIZED"}}
DBT_VIEW = {"dbt_model": {"config": {"materialized": "view"}}}


def run(name, *, reads=(), writes=(), day=1, facets=None):
    """A completed run with *facets* on its outputs only, as a view's creation has them."""

    def named(key, f=None):
        namespace, _, table = key.partition("/")
        return {"namespace": namespace, "name": table, "facets": f or {}}

    parsed = parse_event({
        "eventType": "COMPLETE", "eventTime": at(day).isoformat(),
        "run": {"runId": f"{name}-{day}"}, "job": {"namespace": "acme", "name": name},
        "inputs": [named(r) for r in reads], "outputs": [named(w, facets) for w in writes],
    })  # fmt: skip
    assert parsed is not None
    return parsed


class TestAViewReachedThroughWhatItReads:
    """#93: a view stores no rows, so once what it reads no longer holds the erased
    rows, neither does the view, and nothing has to rewrite it."""

    TABLE = "wh/bi.revenue"
    VIEWED = "wh/bi.top"

    def base(self, view_facets=VIEW, table_day=10):
        # The table built from the erased dataset, the view over it made before the
        # erasure, and the table rebuilt after it on *table_day*.
        return [
            run("build", reads=[ERASED], writes=[self.TABLE], day=1),
            run("view", reads=[self.TABLE], writes=[self.VIEWED], day=2, facets=view_facets),
            run("build", reads=[ERASED], writes=[self.TABLE], day=table_day),
        ]

    def view(self, out, key=None):
        [found] = [d for d in out.descendants if d.dataset == (key or self.VIEWED)]
        return found

    def test_a_view_over_a_rebuilt_table_is_reached_through_it(self):
        out = record(self.base(), since=at(5))
        view = self.view(out)
        assert view.how == "" and view.reached
        assert view.reached_through == (self.TABLE,)
        assert out.complete is False  # since is typed; reach is what changed
        assert not any("not been written" in r for r in out.completeness.reasons)

    def test_a_view_over_a_table_not_rebuilt_is_not_reached(self):
        out = record(self.base(table_day=3), since=at(5))
        assert not self.view(out).reached
        assert out.scope.not_written == 2

    def test_a_dbt_view_is_reached_the_same_way(self):
        assert self.view(record(self.base(view_facets=DBT_VIEW), since=at(5))).reached

    def test_a_materialised_view_stores_rows_and_needs_a_rewrite(self):
        assert not self.view(record(self.base(view_facets=MATERIALIZED_VIEW), since=at(5))).reached

    def test_a_view_on_the_erased_dataset_itself_is_reached(self):
        events = [run("view", reads=[ERASED], writes=[self.VIEWED], day=2, facets=VIEW)]
        assert self.view(record(events, since=at(5))).reached_through == (ERASED,)

    def test_a_view_over_a_view_is_reached_when_the_chain_under_it_is(self):
        top = "wh/bi.top_of_top"
        events = [*self.base(), run("view2", reads=[self.VIEWED], writes=[top], day=3, facets=VIEW)]
        out = record(events, since=at(5))
        assert self.view(out, top).reached_through == (self.VIEWED,)
        stale = [*self.base(table_day=3),
                 run("view2", reads=[self.VIEWED], writes=[top], day=3, facets=VIEW)]  # fmt: skip
        assert not self.view(record(stale, since=at(5)), top).reached

    def test_a_view_over_several_needs_every_one_that_descends_from_the_erasure(self):
        other = "wh/bi.costs"
        joined = "wh/bi.margin"
        events = [
            *self.base(),
            run("costs", reads=[ERASED], writes=[other], day=1),
            run("margin", reads=[self.TABLE, other, "wh/ref.fx_rates"], writes=[joined],
                day=2, facets=VIEW),
        ]  # fmt: skip
        out = record(events, since=at(5))
        # bi.costs was never rebuilt after the erasure, so the view still shows its rows;
        # fx_rates does not descend from the erasure and does not count either way.
        assert not self.view(out, joined).reached
        rebuilt = [*events, run("costs", reads=[ERASED], writes=[other], day=11)]
        assert self.view(record(rebuilt, since=at(5)), joined).reached_through == (
            other, self.TABLE,
        )  # fmt: skip

    def test_the_scope_names_each_view_and_what_it_was_reached_through(self):
        import json

        from qedro import render

        out = record(self.base(), since=at(5))
        lines = dict(out.scope.lines())
        assert "1 view reached through what it reads" in lines["propagation"]
        assert (
            "`wh/bi.top` stores no rows, and is reached because `wh/bi.revenue` is"
            in (lines["view"])
        )
        document = json.loads(render.FORMATS["json"](out))
        [entry] = [d for d in document["descendants"] if d["dataset"] == self.VIEWED]
        assert (entry["how"], entry["reached"], entry["reached_through"]) == (
            None, True, [self.TABLE],
        )  # fmt: skip
        assert document["scope"]["through_view"] == 1
        for fmt, renderer in render.FORMATS.items():
            if not render.supports(fmt, type(out)):
                continue
            if fmt != "json":
                assert "reached through" in as_text(renderer(out)), fmt


class TestTheWalk:
    def test_a_direct_consumer_is_a_descendant(self):
        out = record(chain(), since=at(5))
        [descendant] = out.descendants
        assert descendant.dataset == "wh/crm_curated.contacts"
        assert descendant.depth == 1
        assert descendant.through == "acme/curate"

    def test_it_is_transitive(self):
        events = [
            *chain(),
            event("rollup", reads=["wh/crm_curated.contacts"], writes=["wh/marts.monthly"], day=11),
        ]
        out = record(events, since=at(5))
        assert [d.dataset for d in out.descendants] == [
            "wh/crm_curated.contacts",
            "wh/marts.monthly",
        ]
        assert [d.depth for d in out.descendants] == [1, 2]

    def test_a_cycle_does_not_walk_for_ever(self):
        events = [
            *chain(),
            event("back", reads=["wh/crm_curated.contacts"], writes=[ERASED], day=11),
        ]
        assert [d.dataset for d in record(events, since=at(5)).descendants] == [
            "wh/crm_curated.contacts"
        ]

    def test_a_dataset_nothing_reads_has_no_descendants(self):
        out = record([event("other", reads=["wh/unrelated"], writes=["wh/x"])], since=at(5))
        assert out.descendants == ()
        assert any("no descendants were found" in r for r in out.completeness.reasons)
        # *Not the same as the erased data having none* — the reason says so.
        assert any("not the same as" in r for r in out.completeness.reasons)

    def test_the_walk_stops_at_the_depth_limit_and_says_so(self):
        events = list(chain())
        previous = "wh/crm_curated.contacts"
        for step in range(2, 8):
            nxt = f"wh/level_{step}"
            events.append(event(f"j{step}", reads=[previous], writes=[nxt], day=10 + step))
            previous = nxt
        out = record(events, since=at(5), depth=3)
        assert max(d.depth for d in out.descendants) == 3
        assert any(d.truncated for d in out.descendants)
        assert any("depth limit of 3" in r for r in out.completeness.reasons)


class TestHowADescendantWasWritten:
    """cordata-tech/qedro#35: an append is not a rebuild.

    An incremental model's run after the erasure writes the dataset and leaves
    the partitions written before it, which still hold the erased person's
    data. Counting it as reached let the record earn the mark while its scope
    statement said the contents had been replaced.
    """

    CURATED = "wh/crm_curated.contacts"
    TOMBSTONE = (event("drop", writes=[ERASED], day=5, lifecycle="DROP"),)

    def written(self, *writes):
        return record([*self.TOMBSTONE, *writes])

    def one(self, out):
        [descendant] = out.descendants
        return descendant

    def curate(self, day=10, run="", **kw):
        return event("curate", reads=[ERASED], writes=[self.CURATED], day=day, run=run, **kw)

    @pytest.mark.parametrize(
        ("kw", "how"),
        [
            ({"lifecycle": "OVERWRITE"}, "rebuilt"),
            ({"lifecycle": "TRUNCATE"}, "rebuilt"),
            ({"materialized": "table"}, "rebuilt"),
            ({"materialized": "view"}, "rebuilt"),
            ({"materialized": "incremental"}, "appended"),
            ({"materialized": "snapshot"}, "appended"),
            ({}, "written"),
        ],
    )
    def test_each_signal(self, kw, how):
        assert self.one(self.written(self.curate(**kw))).how == how

    def test_a_descendant_only_appended_to_withholds_the_mark_and_is_named(self):
        out = self.written(self.curate(materialized="incremental"))
        descendant = self.one(out)
        assert not descendant.reached
        assert not out.complete
        [reason] = out.completeness.reasons
        assert "only appended to since the tombstone" in reason
        assert "still there" in reason and self.CURATED in reason

    def test_a_rebuild_earns_it_and_so_does_a_write_that_does_not_say_how(self):
        # The second keeps the behaviour from before #35, under wording that no
        # longer claims the contents were replaced.
        assert self.written(self.curate(materialized="table")).complete
        assert self.written(self.curate()).complete

    def test_one_rebuild_among_appends_is_enough(self):
        out = self.written(
            self.curate(day=10, materialized="incremental"),
            self.curate(day=11, materialized="table"),
        )
        assert self.one(out).how == "rebuilt" and self.one(out).rebuilt == at(11)

    def test_a_write_that_does_not_say_how_might_have_been_a_rebuild(self):
        out = self.written(self.curate(day=10, materialized="incremental"), self.curate(day=11))
        assert self.one(out).how == "written"
        assert self.one(out).reached

    def test_how_is_read_from_any_event_of_the_run(self):
        # openlineage-dbt sends `dbt_model` on START and COMPLETE alike, but an
        # emitter that put it on START alone still says how the run wrote.
        out = self.written(
            self.curate(state="START", run="r", materialized="incremental"),
            self.curate(run="r"),
        )
        assert self.one(out).how == "appended"

    def test_the_output_says_how_in_every_format(self):
        import json as json_lib

        from qedro import render

        out = self.written(self.curate(materialized="incremental"))
        for fmt, renderer in render.FORMATS.items():
            if not render.supports(fmt, type(out)):
                continue
            rendered = renderer(out)
            if fmt == "json":
                [d] = json_lib.loads(rendered)["descendants"]
                assert (d["how"], d["reached"]) == ("appended", False)
                continue
            assert "only appended to" in as_text(rendered), fmt

    def test_against_the_dbt_capture(self):
        # openlineage-dbt 1.53.0 reports `materialized: table` for both models
        # built from `raw_customers`, so both are rebuilt, not merely written.
        from pathlib import Path

        from qedro.sources import read_dir

        events, _ = read_dir(Path("tests/fixtures/dbt-1.53"))
        source = next(d.key for e in events for d in e.outputs if d.key.endswith("raw_customers"))
        out = erasure.build(
            events,
            dataset=source,
            config=config.parse(CONTROLLER),
            since=datetime(2026, 9, 8, 10, 52, 43, 595000, tzinfo=UTC),
        )
        assert [d.how for d in out.descendants] == ["rebuilt", "rebuilt"]


class TestWhetherTheErasureReached:
    def test_a_completed_run_after_the_tombstone_is_a_rewrite(self):
        out = record(chain(day=10), since=at(5))
        [descendant] = out.descendants
        assert descendant.reached
        assert descendant.written == at(10)
        assert descendant.runs_since == 1

    def test_a_run_before_the_tombstone_is_not(self):
        out = record(chain(day=3), since=at(5))
        [descendant] = out.descendants
        assert not descendant.reached
        assert descendant.written is None

    def test_a_descendant_nothing_rewrote_is_named_and_withholds_the_mark(self):
        out = record(chain(day=3), since=at(5))
        assert not out.complete
        assert [d.dataset for d in out.unreached] == ["wh/crm_curated.contacts"]
        [reason] = [r for r in out.completeness.reasons if "not been written" in r]
        # Named, not counted: this list is the output, not a statistic.
        assert "wh/crm_curated.contacts" in reason

    def test_a_run_that_started_and_never_finished_is_neither(self):
        events = [
            *chain(day=3),
            event(
                "curate",
                reads=[ERASED],
                writes=["wh/crm_curated.contacts"],
                day=10,
                state="START",
                run="r-open",
            ),
        ]
        out = record(events, since=at(5))
        [descendant] = out.descendants
        assert not descendant.reached
        assert descendant.incomplete == 1
        assert any("never reported completion" in r for r in out.completeness.reasons)

    def test_a_run_that_started_and_finished_counts_once(self):
        events = [
            event("curate", reads=[ERASED], writes=["wh/c"], day=10, state="START", run="r1"),
            event(
                "curate",
                reads=[ERASED],
                writes=["wh/c"],
                day=10,
                hour=11,
                state="COMPLETE",
                run="r1",
            ),
        ]
        [descendant] = record(events, since=at(5)).descendants
        assert descendant.runs_since == 1
        assert descendant.incomplete == 0

    def test_the_latest_rewrite_is_the_one_reported(self):
        events = [
            *chain(day=10),
            event("curate", reads=[ERASED], writes=["wh/crm_curated.contacts"], day=14, run="r2"),
        ]
        [descendant] = record(events, since=at(5)).descendants
        assert descendant.written == at(14)
        assert descendant.runs_since == 2


class TestTheMark:
    def test_everything_rewritten_after_an_emitted_tombstone_earns_it(self):
        events = [event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain(day=10)]
        out = record(events)
        assert out.complete, out.completeness.reasons

    def test_an_asserted_tombstone_withholds_it_even_when_everything_was_rewritten(self):
        out = record(chain(day=10), since=at(5))
        assert not out.complete
        assert any("`--since` rather than from an emitted" in r for r in out.completeness.reasons)

    def test_all_four_reasons_can_appear_at_once(self):
        events = list(chain(day=3))
        previous = "wh/crm_curated.contacts"
        for step in range(2, 6):
            nxt = f"wh/level_{step}"
            events.append(event(f"j{step}", reads=[previous], writes=[nxt], day=3))
            previous = nxt
        events.append(
            event("late", reads=[ERASED], writes=["wh/open"], day=10, state="START", run="open")
        )
        out = record(events, since=at(5), depth=3)
        assert not out.complete
        assert len(out.completeness.reasons) >= 4


class TestTheScopeStatement:
    """#3: unconditional, and this one carries the limit the whole feature has."""

    def test_the_dataset_not_rows_limit_is_the_standing_sentence(self):
        out = record(chain(day=10), since=at(5))
        assert "covers datasets, not rows" in out.scope.OUT_OF_VIEW
        assert "no lineage event carries that" in out.scope.OUT_OF_VIEW
        # Propagated is not complete, and the sentence says which one this is.
        assert "not proof that it was complete" in out.scope.OUT_OF_VIEW

    def test_it_is_the_same_sentence_on_a_run_that_earns_the_mark(self):
        events = [event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain(day=10)]
        out = record(events)
        assert out.complete
        assert "covers datasets, not rows" in out.scope.OUT_OF_VIEW

    def test_the_lines_name_the_tombstone_and_its_provenance(self):
        rows = dict(record(chain(day=10), since=at(5)).scope.lines())
        assert rows["erased"] == f"`{ERASED}`"
        assert "not emitted" in rows["tombstone"]

    def test_and_say_so_when_it_was_emitted(self):
        events = [event("drop", writes=[ERASED], day=5, lifecycle="DROP"), *chain(day=10)]
        rows = dict(record(events).scope.lines())
        assert "emitted drop" in rows["tombstone"]

    def test_propagation_is_counted_both_ways(self):
        events = [*chain(day=10), event("stale", reads=[ERASED], writes=["wh/old"], day=3)]
        rows = dict(record(events, since=at(5)).scope.lines())
        assert rows["propagation"] == (
            "of 2 descendants: 1 written without saying how, 1 not written since the tombstone"
        )


class TestTheDemoEstate:
    """The whole thing against committed events, and the only evidenced tier.

    Every other test here builds its events in memory. This one runs against
    `demo/lineage-declared`, where the erasure job emits the standard lifecycle
    facet — so the evidenced path is exercised by something a reader can open
    rather than only by a fixture written beside the assertion.
    """

    @staticmethod
    def built(**kw):
        from pathlib import Path

        from qedro.sources import read_dir

        events, report = read_dir(Path("demo/lineage-declared"))
        return erasure.build(
            events,
            dataset="warehouse/crm_raw.contacts",
            config=config.parse(CONTROLLER),
            report=report,
            **kw,
        )

    def test_the_tombstone_is_evidence_rather_than_a_typed_date(self):
        out = self.built()
        assert out.tombstone.evidenced
        assert out.tombstone.state == "OVERWRITE"
        assert out.tombstone.at == datetime(2026, 7, 22, 9, 18, tzinfo=UTC)

    def test_the_closure_is_transitive_through_three_levels(self):
        out = self.built()
        assert [(d.depth, d.dataset) for d in out.descendants] == [
            (1, "warehouse/crm_curated.customers"),
            (2, "warehouse/billing_curated.invoices"),
            (3, "warehouse/billing_curated.dunning_cases"),
        ]

    def test_the_weekly_job_is_the_hole_the_erasure_did_not_reach(self):
        # Dunning runs on Mondays and the erasure landed on a Wednesday, so the
        # window ends before it runs again. An estate where everything was
        # rewritten in time is not one anybody has.
        out = self.built()
        assert [d.dataset for d in out.unreached] == ["warehouse/billing_curated.dunning_cases"]
        assert out.scope.written == 2
        assert out.scope.not_written == 1

    def test_so_the_record_does_not_claim_to_be_a_proof(self):
        out = self.built()
        assert not out.complete
        # Named, and the tombstone is *not* among the reasons: it was emitted.
        [reason] = out.completeness.reasons
        assert "warehouse/billing_curated.dunning_cases" in reason
        assert "--since" not in reason

    def test_the_erasure_job_is_itself_in_the_art30_record(self):
        # It processes personal data to honour a right, which is processing. A
        # demo where the erasure job was invisible to `ropa` would be arguing
        # that erasure is somehow outside the record.
        from pathlib import Path

        from qedro import ropa, vocabulary
        from qedro.sources import read_dir

        events, report = read_dir(Path("demo/lineage-declared"))
        record = ropa.build(
            events,
            config=config.parse(CONTROLLER),
            vocabulary=vocabulary.load(),
            report=report,
        )
        [job] = [a for a in record.activities if a.key == "acme.crm/subject-erasure"]
        assert job.purpose.value == "subject-rights-handling"
        assert job.legal_basis.value == "legal-obligation"


class TestARealEmitterSaysItRebuilt:
    """#38: pipeline-runtime 0.2.10 marks each output it replaces whole.

    Every lifecycle value is covered above against built events. This reads the
    facet off a real emitter's capture, the first in the tree that says a
    descendant was rebuilt rather than only written.
    """

    def test_both_descendants_read_as_rebuilt(self):
        from qedro.sources import read_dir

        events, _ = read_dir(Path("tests/fixtures/pipeline-runtime-0.2.10"))
        out = erasure.build(
            events,
            dataset="cordata://fraud/fraud_raw.transactions",
            config=config.parse(CONTROLLER),
            since=datetime(2026, 11, 14, tzinfo=UTC),
        )
        assert {d.dataset: d.how for d in out.descendants} == {
            "cordata://fraud/fraud_curated.transactions_scored": "rebuilt",
            "cordata://finance/finance_curated.merchant_settlement_daily": "rebuilt",
        }

    def test_the_capture_before_it_said_nothing_either_way(self):
        # The same pipelines from 0.2.4, kept beside it: written, how not reported.
        from qedro.sources import read_dir

        events, _ = read_dir(Path("tests/fixtures/pipeline-runtime-0.2.4"))
        out = erasure.build(
            events,
            dataset="cordata://fraud/fraud_raw.transactions",
            config=config.parse(CONTROLLER),
            since=datetime(2026, 10, 1, tzinfo=UTC),
        )
        assert {d.how for d in out.descendants} == {"written"}


def kept(
    name, *, reads=(), writes=(), day=1, layer="iceberg", via="storage", lifecycle="", version=""
):
    """An event whose datasets say, through a standard facet, that they keep history.

    `via` names the facet: `storage` (`storageLayer`) or `catalog` (`framework`).
    `version` puts the standard `version` facet, the snapshot read, on each input.
    """

    def side(keys, *, inputs):
        out = []
        for key in keys:
            namespace, _, table = key.partition("/")
            facets: dict = {}
            if layer:
                facets["storage" if via == "storage" else "catalog"] = (
                    {"storageLayer": layer, "fileFormat": "parquet"}
                    if via == "storage"
                    else {"framework": layer, "type": "rest", "name": "lake"}
                )
            if lifecycle and not inputs:
                facets["lifecycleStateChange"] = {"lifecycleStateChange": lifecycle}
            if version and inputs:
                facets["version"] = {"datasetVersion": version}
            out.append({"namespace": namespace, "name": table, "facets": facets})
        return out

    parsed = parse_event(
        {
            "eventType": "COMPLETE",
            "eventTime": at(day).isoformat(),
            "run": {"runId": f"{name}-{day}"},
            "job": {"namespace": "spark", "name": name},
            "inputs": side(reads, inputs=True),
            "outputs": side(writes, inputs=False),
        }
    )
    assert parsed is not None
    return parsed


class TestATableThatKeepsItsHistory:
    """cordata-tech/qedro#75: an Iceberg, Delta or Hudi table keeps earlier versions
    readable until they are expired, and no lineage event shows an expiry.

    So a dataset whose standard `storage` or `catalog` facet says it keeps history is
    rewritten only in its current version as far as the events can show, and the
    mark is withheld with a reason naming it, the erased table and each descendant
    alike. Whether its older versions still hold the erased rows needs the table's
    own metadata, which is the next step of #75.
    """

    DAILY = "wh/crm_curated.contacts"

    def test_a_descendant_that_keeps_history_withholds_the_mark(self):
        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE"),
        ]
        out = record(events)
        [daily] = out.descendants
        # Rewritten in its current version: reached, as far as the events show.
        assert (daily.reached, daily.history) == (True, "iceberg")
        assert not out.complete
        [reason] = [r for r in out.completeness.reasons if "earlier versions" in r]
        assert f"`{self.DAILY}`" in reason
        assert "no lineage event shows" in reason

    def test_the_erased_table_itself_keeps_its_history_too(self):
        events = [
            kept("drop", writes=[ERASED], day=5, lifecycle="OVERWRITE"),
            *chain(),
            event("curate", reads=[ERASED], writes=["wh/crm_curated.contacts"], day=10,
                  lifecycle="OVERWRITE"),
        ]  # fmt: skip
        out = record(events)
        assert out.history == "iceberg"
        [reason] = [r for r in out.completeness.reasons if "earlier versions" in r]
        assert f"`{ERASED}`" in reason

    def test_without_history_the_mark_stands_as_before(self):
        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            event("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE"),
        ]
        out = record(events)
        assert out.complete
        assert out.history == "" and out.descendants[0].history == ""

    @pytest.mark.parametrize(("layer", "via"), [("delta", "catalog"), ("hudi", "storage"),
                                                ("Iceberg", "storage")])  # fmt: skip
    def test_delta_and_hudi_and_either_facet_count(self, layer, via):
        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, layer=layer, via=via,
                 lifecycle="OVERWRITE"),
        ]  # fmt: skip
        assert record(events).descendants[0].history == layer.lower()

    def test_a_format_that_keeps_no_history_does_not_count(self):
        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, layer="parquet",
                 lifecycle="OVERWRITE"),
        ]  # fmt: skip
        assert record(events).complete

    def test_the_json_carries_the_format_and_the_version_read(self):
        import json

        from qedro import render

        events = [
            kept("drop", writes=[ERASED], day=5, lifecycle="OVERWRITE"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE",
                 version="42"),
        ]  # fmt: skip
        document = json.loads(render.FORMATS["json"](record(events)))
        assert document["history"] == "iceberg"
        [daily] = document["descendants"]
        assert (daily["history"], daily["read_version"], daily["reached"]) == (
            "iceberg",
            "42",
            True,
        )
        assert document["scope"]["history"] == [
            {"dataset": ERASED, "format": "iceberg", "assumed": False},
            {"dataset": self.DAILY, "format": "iceberg", "assumed": False},
        ]

    def test_the_version_a_rebuild_read_is_kept(self):
        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE",
                 version="6102581018655028889"),
        ]  # fmt: skip
        assert record(events).descendants[0].read_version == "6102581018655028889"

    @pytest.mark.parametrize("fmt", ["text", "markdown", "json", "pdf", "xlsx"])
    def test_every_format_says_so(self, fmt):
        from qedro import render

        events = [
            event("drop", writes=[ERASED], day=5, lifecycle="DROP"),
            kept("curate", reads=[ERASED], writes=[self.DAILY], day=10, lifecycle="OVERWRITE"),
        ]
        out = as_text(render.FORMATS[fmt](record(events))).replace("`", "")
        assert "keep earlier versions" in out or "keeps earlier versions" in out


class TestAnErasureOnARealIcebergTable:
    """`tests/fixtures/spark-iceberg-erasure`: a `DELETE` on an Iceberg table, the
    descendant rebuilt from it, and the older snapshots expired (#75)."""

    ORDERS = "http://iceberg-rest:8181/acme.orders"
    DAILY = "http://iceberg-rest:8181/acme.orders_daily"

    def built(self):
        from qedro.sources import read_dir

        events, report = read_dir(Path("tests/fixtures/spark-iceberg-erasure"))
        assert report.clean, report.reasons()
        # The DELETE carries no lifecycle facet, so its instant is given, as a
        # partner would give it: the delete's own completion.
        [deleted] = [e for e in events if e.job.name.endswith("replace_data.lake_acme_orders")
                     and e.event_type == "COMPLETE"]  # fmt: skip
        return erasure.build(events, dataset=self.ORDERS, config=config.parse(CONTROLLER),
                             since=deleted.event_time, report=report)  # fmt: skip

    def test_both_tables_are_recognised_as_keeping_history(self):
        out = self.built()
        assert out.history == "iceberg"
        assert [(d.dataset, d.history) for d in out.descendants] == [(self.DAILY, "iceberg")]

    def test_the_mark_is_withheld_naming_both(self):
        out = self.built()
        [reason] = [r for r in out.completeness.reasons if "earlier versions" in r]
        assert f"`{self.ORDERS}`" in reason and f"`{self.DAILY}`" in reason

    def test_the_rebuild_read_the_post_delete_snapshot(self):
        out = self.built()
        [daily] = out.descendants
        assert daily.reached
        assert daily.read_version  # the snapshot the rebuild read, from the input's facet
