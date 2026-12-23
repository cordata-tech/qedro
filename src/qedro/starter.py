"""`qedro init`: a first `qedro.yaml`, with the jobs grouped and nothing answered (#105).

A team's first configuration is mostly transcription: listing the jobs and working out
patterns that match them. The events already name the jobs, so this module writes that
part, and leaves every purpose, legal basis and the controller blank for the person who
can answer for them.

**It never suggests an answer.** A job called `newsletter-export` is not evidence of a
marketing purpose, and a suggestion in the file would reach the record as an assertion
nobody made. A blank value reads as undeclared (`config.Config.stated`), so a record
built with the untouched file claims exactly what one built without it does.

Jobs are grouped by what the events say where they say it, and by the shape of the name
only where they do not:

1. a job named after another with one more part, such as `customers.test` beside
   `customers`, goes with the others that end the same way;
2. a job whose `parent` run facet names a job its own name starts with, such as a Spark
   application's steps or an Airflow DAG's tasks, goes with that parent's others;
3. a job whose last part is only an identifier goes with those named alike before it;
4. anything else is a group of its own, unless a namespace has more than `MANY` of
   them: then those that share the first word of their last part go together.

The first match in the file wins, so the groups are written narrowest first, and a
person can put a more specific entry above any of them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence

from . import words
from .config import Rule
from .events import Event
from .ropa import Activity, Record
from .sources import in_order
from .vocabulary import Vocabulary

#: How many single jobs a namespace may have before they are grouped by first word.
MANY = 20
#: How many datasets or jobs a comment names before it counts the rest.
NAMED = 4

#: A last part that identifies a run or a statement rather than naming work: a UUID, a
#: long hexadecimal string or a long number.
_IDENTIFIER = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|[0-9a-f]{16,}|\d{6,}", re.IGNORECASE)
_FIRST_WORD = re.compile(r"([^_-]+[_-])[^_-]")


def _exactly(text: str) -> str:
    """*text* as a pattern that matches only itself. A character YAML cannot hold
    becomes `?`, which matches it."""
    return "".join(f"[{c}]" if c in "*?[" else c if c.isprintable() else "?" for c in text)


def _plain(text: str) -> str:
    """*text* for a comment: on one line, whatever a job or dataset is called."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _parents(events: Iterable[Event]) -> dict[str, str]:
    """Each job's parent, where its own name starts with the parent's."""
    out: dict[str, str] = {}
    for event in in_order(events):
        facet = event.run_facet("parent") or {}
        job = facet.get("job")
        name = job.get("name") if isinstance(job, Mapping) else None
        if isinstance(name, str) and name and event.job.name.startswith(f"{name}."):
            out.setdefault(event.job.key, name)
    return out


def groups(
    events: Iterable[Event], activities: Sequence[Activity]
) -> list[tuple[str, tuple[Activity, ...]]]:
    """The patterns, in file order, each with the activities it is the first to match."""
    parents = _parents(events)
    keys = {a.key for a in activities}
    suffixes, wide, alone = set(), set(), {}
    for a in activities:
        before, dot, last = a.name.rpartition(".")
        space = _exactly(a.namespace)
        if dot and f"{a.namespace}/{before}" in keys:
            suffixes.add(f"{space}/*.{_exactly(last)}")
        elif a.key in parents:
            wide.add(f"{space}/{_exactly(parents[a.key])}.*")
        elif dot and _IDENTIFIER.fullmatch(last):
            wide.add(f"{space}/{_exactly(before)}.*")
        else:
            alone.setdefault(a.namespace, []).append(a.name)

    single = set()
    for namespace, names in alone.items():
        by_word: dict[str, list[str]] = {}
        for name in names:
            before, dot, last = name.rpartition(".")
            word = _FIRST_WORD.match(last)
            start = f"{before}{dot}{word.group(1)}" if word else ""
            by_word.setdefault(start, []).append(name)
        for start, found in by_word.items():
            if start and len(names) > MANY and len(found) > 1:
                wide.add(f"{_exactly(namespace)}/{_exactly(start)}*")
            else:
                single.update(f"{_exactly(namespace)}/{_exactly(name)}" for name in found)

    # Narrowest first, since the first match wins: a name, then the longer of two
    # beginnings. The checks come before both, because a beginning would take them.
    order = [*sorted(suffixes), *sorted(single), *sorted(wide, key=lambda p: (-len(p), p))]
    taken: dict[str, list[Activity]] = {pattern: [] for pattern in order}
    rules = [Rule(pattern=pattern) for pattern in order]
    for a in activities:
        first = next(rule for rule in rules if rule.matches(a.namespace, a.name))
        taken[first.pattern].append(a)
    return [(pattern, tuple(found)) for pattern, found in taken.items() if found]


def _some(items: Iterable[str]) -> str:
    found = sorted(set(items))
    named = ", ".join(_plain(item) for item in found[:NAMED])
    return f"{named} and {len(found) - NAMED} more" if len(found) > NAMED else named or "nothing"


def _group(pattern: str, found: Sequence[Activity]) -> list[str]:
    lines = [f"  # {len(found)} {words.plural(len(found), 'job', 'jobs')}"]
    if len(found) > 1:
        lines[0] += f": {_some(a.name for a in found)}"
    lines += [
        f"  #   reads   {_some(d for a in found for d in a.inputs)}",
        f"  #   writes  {_some(d for a in found for d in a.outputs)}",
    ]
    if all(a.evidenced for a in found):
        lines.append("  #   declares its purpose and legal basis itself: nothing to fill in")
    return [
        *lines,
        f"  {json.dumps(pattern, ensure_ascii=False)}:",
        "    purpose:",
        "    legal_basis:",
        "",
    ]


def text(events: Iterable[Event], record: Record, vocabulary: Vocabulary) -> str:
    """The starter file for *record*, which is built from *events* with no configuration."""
    term = vocabulary.term("legal_basis")
    allowed = ", ".join(term.values) if term else ""
    lines = [
        "# Written by `qedro init` from the jobs in your lineage. Everything a person has to",
        "# answer is blank, and stays undeclared in the record until somebody fills it in.",
        "# What you write here is recorded as stated in this file, not as evidence.",
        "",
        "# Who the record belongs to, Art. 30(1)(a) GDPR. Remove the `#` and fill in.",
        "controller:",
        "  # name:",
        "  # contact:",
        "  # dpo:",
        "",
        "# One entry for each group of jobs. The first entry that matches a job applies, so",
        "# to treat one job differently, put an entry for it above the group.",
        "#   purpose      why this processing happens, in your organisation's words",
        *([f"#   legal_basis  one of: {allowed}"] if allowed else []),
        "# For jobs that process no personal data, replace both lines with",
        "#   out_of_scope: the reason",
        "jobs:",
    ]
    for pattern, found in groups(list(events), record.activities):
        lines += _group(pattern, found)
    return "\n".join(lines).rstrip("\n") + "\n"
