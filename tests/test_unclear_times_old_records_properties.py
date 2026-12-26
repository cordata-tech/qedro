"""What a refused freeze says about a record from before 0.26.0 — #115.

Such a record has no `scope.read`, so nothing in it says whether somebody asked for the
window it states, and a lineage API or a Kafka topic asked for that window holds back the
events whose time cannot be placed. The freeze reads such a source once more to explain its
refusal. Here the events, their copies, the window and what the source loses are generated:
the explanation names unclear times where a directory holding the same events would, gives
true numbers, and its advice works; nothing is frozen from the extra read; a record that has
a `scope.read` does not get one; and an extra read that fails leaves the plain refusal.
"""

from __future__ import annotations

import functools
import re

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from qedro import signoff, snapshot
from qedro.events import parse_event
from qedro.sources import read

from .test_times_properties import raw_events
from .test_unclear_times_count_properties import (
    as_before_0_26,
    built,
    with_copies,
)
from .test_unclear_times_freeze_properties import (
    ONE_UNCLEAR,
    RECORDS,
    TYPED,
    WITH_AN_UNCLEAR_ONE,
    Flow,
    as_an_earlier_qedro_wrote,
    holding,
    quietly,
    same,
    temporary,
)

#: A topic could not be read before 0.26.0, and the freeze treats one as it treats an API.
KINDS = ["directory", "bucket", "api", "api-plain", "kafka"]
UNCLEAR_NAMED = "did not count events with an unclear time"
OPEN = (None, None)
#: Either wording: a record read over its window alone says so first.
NUMBERS = re.compile(r"[Tt]he source gives (\d+) events? and the record counts (\d+)\.")


def as_0_25_wrote(path):
    as_an_earlier_qedro_wrote(path)
    return as_before_0_26(path)


def has_an_unclear_time(records):
    """Whether any of *records* has a time that is unreadable or names no zone."""
    events = [parse_event(r) for r in records]
    return any(e.event_time is None or e.zone_assumed for e in events)


def freezing(flow, patch, spoil=None):
    """Freeze, and give the status, what was said and the bounds each read asked for.
    *spoil*, given the bounds of a read, returns further arguments for it."""
    asked, real = [], snapshot.read

    def spy(address, **kwargs):
        asked.append(kwargs["asked"])
        further = spoil(kwargs["asked"]) if spoil else {}
        return real(address, **kwargs, **further)

    patch.setattr(snapshot, "read", spy)
    status, said = flow.freeze()
    return status, said, asked


def refusal_of(kind, records, left, since, until):
    """What the freeze says of an old record of *records* when the source holds *left*, or
    None where there is no record or nothing is refused."""
    with built(kind, records, since, until) as (flow, put):
        if flow is None:
            return None
        counted = as_0_25_wrote(flow.out)
        put(left)
        status, said = flow.freeze()
        if not status:
            return None
        assert status == 2, said
        flow.wrote_nothing()
        numbers = NUMBERS.search(said)
        if numbers:
            given_, of = map(int, numbers.groups())
            assert given_ < of == counted, said
        return said


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(records=with_copies(WITH_AN_UNCLEAR_ONE))
@example(records=ONE_UNCLEAR)
@example(records=[*ONE_UNCLEAR, ONE_UNCLEAR[2]])
def test_an_older_record_of_an_unchanged_source_is_told_to_build_it_again_and_that_works(
    kind, records
):
    """Built without a window, so it holds its unclear events (round 3, finding 2)."""
    with built(kind, records) as (flow, _):
        assert flow is not None
        unreadable = any(parse_event(r).event_time is None for r in records)
        as_0_25_wrote(flow.out)
        status, said = flow.freeze()
        assert status == 2, said
        flow.wrote_nothing()
        assert unreadable
        assert UNCLEAR_NAMED in said, said
        assert "It may have lost events" not in said, said
        assert "still holds them" not in said, said
        again = Flow(flow.root, flow.address)
        assert again.built == 0
        status, said = again.freeze()
        assert status == 0, said


#: Times that are missing, unreadable, or readable with a zone. Without a zone is left out:
#: a source that applies the window holds those back where the extra read does not count
#: them, and its refusal then says, truly, only that events were lost.
ZONED_OR_UNREADABLE = st.sampled_from(
    [
        "2026-03-07T11:00:00Z",
        "2026-03-08T00:00:00Z",
        "2026-03-08T10:00:00Z",
        "2026-03-08T12:00:00Z",
        "2026-03-09T01:00:00Z",
        "yesterday",
        None,
    ]
)


@pytest.mark.parametrize("kind", ["api", "kafka"])
@settings(deadline=None, max_examples=60)
@given(
    records=with_copies(st.lists(raw_events(ZONED_OR_UNREADABLE), min_size=2, max_size=4)),
    since=TYPED,
    until=TYPED,
    lost=st.sets(st.integers(0, 3), min_size=1),
)
@example(records=ONE_UNCLEAR, since=None, until=None, lost={0})
@example(records=ONE_UNCLEAR, since="2026-03-08", until=None, lost={0})
def test_a_source_that_applies_the_window_explains_a_loss_as_a_directory_does(
    kind, records, since, until, lost
):
    """Both numbers from either, and unclear times named by both or by neither."""
    once = list(dict.fromkeys(map(same, records)))
    gone = {once[i % len(once)] for i in lost}
    left = [r for r in records if same(r) not in gone]
    assume(left)  # a topic with no message left is another matter
    there = refusal_of("directory", records, left, since, until)
    here = refusal_of(kind, records, left, since, until)
    if there is None or here is None or not NUMBERS.search(here):
        return
    assert NUMBERS.search(there), there
    assert NUMBERS.search(there).groups() == NUMBERS.search(here).groups()
    assert (UNCLEAR_NAMED in there) == (UNCLEAR_NAMED in here), f"{there}\n{here}"


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(records=with_copies(), since=TYPED, until=TYPED, left=RECORDS, keep=st.integers(0, 4))
def test_unclear_times_are_named_only_where_the_source_holds_one(
    kind, records, since, until, left, keep
):
    now = [*records[:keep], *left]
    said = refusal_of(kind, records, now, since, until)
    if said is not None and UNCLEAR_NAMED in said:
        assert has_an_unclear_time(now), said


@pytest.mark.parametrize("kind", KINDS)
@settings(deadline=None, max_examples=30)
@given(
    records=with_copies(),
    since=TYPED,
    until=TYPED,
    left=RECORDS,
    lost=st.integers(0, 3),
    older=st.booleans(),
    view=st.sampled_from(["art30", "deployer"]),
)
@example(records=ONE_UNCLEAR, since=None, until=None, left=[], lost=0, older=True, view="art30")
@example(records=ONE_UNCLEAR, since=None, until=None, left=[], lost=1, older=False, view="deployer")
def test_one_more_read_is_made_only_for_an_older_record_and_nothing_is_frozen_from_it(
    kind, records, since, until, left, lost, older, view
):
    with built(kind, records, since, until) as (flow, put), pytest.MonkeyPatch.context() as patch:
        if flow is None:
            return
        if view == "deployer":
            window = [
                a for f, at in (("--since", since), ("--until", until)) if at for a in (f, at)
            ]
            made = ["ropa", flow.address, *window, "--view", view, *flow.using]
            assert quietly([*made, "--out", str(flow.out)])[0] == 0
        if older:
            as_0_25_wrote(flow.out)
        attempts = list(snapshot._asked(signoff.read_record(flow.out)))
        put([*records[lost:], *left])
        status, said, asked = freezing(flow, patch)
        assert status in (0, 2), said
        assert asked[: len(attempts)] == attempts[: len(asked)]
        further = asked[len(attempts) :]
        if older and status == 2:
            assert further in ([], [OPEN]), asked
        else:
            assert further == [], asked
        if status:
            flow.wrote_nothing()


@pytest.mark.parametrize("kind", ["directory", "bucket"])
def test_no_further_read_is_made_where_an_attempt_already_found_the_unclear_event(kind):
    with built(kind, ONE_UNCLEAR) as (flow, _), pytest.MonkeyPatch.context() as patch:
        as_0_25_wrote(flow.out)
        status, said, asked = freezing(flow, patch)
        assert status == 2
        assert UNCLEAR_NAMED in said
        assert len(asked) == 1


# -- an extra read that fails ---------------------------------------------------


def assert_plain(status, said, flow):
    assert status == 2, said
    assert "The source gives 2 events and the record counts 3." in said
    assert "It may have lost events" in said
    assert "unclear time" not in said
    flow.wrote_nothing()


@pytest.mark.parametrize("kind", ["api", "kafka"])
def test_a_source_that_cannot_be_reached_for_the_extra_read_gets_the_plain_refusal(kind):
    with temporary() as (root, patch), holding(kind, ONE_UNCLEAR, root, patch) as (address, held):
        flow = Flow(root, address)
        assert flow.built == 0
        as_0_25_wrote(flow.out)

        def gone_away(asked):
            if asked == OPEN:
                held.stop()
            return {}

        status, said, asked = freezing(flow, patch, gone_away)
        assert asked[-1] == OPEN
        assert_plain(status, said, flow)


def test_an_extra_read_stopped_before_any_unclear_event_gets_the_plain_refusal():
    with temporary() as (root, patch), holding("api", ONE_UNCLEAR, root, patch) as (address, _):
        flow = Flow(root, address)
        as_0_25_wrote(flow.out)
        limited = functools.partial(dict, max_events=1, page_size=1)
        status, said, asked = freezing(
            flow, patch, lambda asked: limited() if asked == OPEN else {}
        )
        assert asked[-1] == OPEN
        assert read(address, max_events=1, page_size=1)[1].truncated
        assert_plain(status, said, flow)
