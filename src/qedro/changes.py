"""`qedro diff --as changes`: a reviewer's change list (#43).

`qedro diff` groups its findings by activity, which suits an engineer checking one
pipeline. A reviewer re-approving a record asks something else: which kinds of
change are there, how many of each, and which need a person to look again. This is
a second view of the same findings, never a second comparison: every line is a
`compare.Change` the activity view also prints, grouped by kind and counted, the
most consequential kind first.

**Whether a change needs re-approval is the sign-off's own rule.** A sign-off
covers an explicit list of fields, `signoff.COVERED`, and an approval stops covering
a new version exactly when one of them changes. A change here needs re-approval
when it alters one of those fields, so this list, the sign-off and `qedro status`
cannot disagree about it; `tests/test_changes.py` builds each kind of change and
checks the rule against the sign-off's hash. Some covered fields are not among what
`qedro diff` compares, such as the controller, the verdict and whether the
vocabulary recognises a value; a change to one of those is listed on its own, so
the list never says a new version is covered when the sign-off would say it is not.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import compare
from .errors import UsageError

#: The rule, as the outputs state it.
RULE = (
    "A change needs re-approval when it alters a field a sign-off covers: the "
    "controller; each activity's job, domain, purpose and legal basis with what each "
    "rests on; its classification with what that rests on; the datasets it reads and "
    "writes; its recipients and security measures; the declared activities; and the "
    "verdict with its reasons. Run counts, times, the window, where a dataset is "
    "stored, and whether a domain was mapped or guessed when it is the same domain "
    "are outside it."
)

#: The kinds, most consequential first. A kind not listed goes after these.
ORDER = (
    "legal basis changed",
    "evidence lost, value unchanged",
    "purpose changed",
    "classification added",
    "classification removed",
    "recipient added",
    "recipient removed",
    "dataset newly read",
    "dataset newly written",
    "dataset no longer read",
    "dataset no longer written",
    "activity added",
    "activity removed",
    "declared activity added",
    "declared activity removed",
    "security measure added",
    "security measure removed",
    "domain changed",
    "model changed",
    "declared input added",
    "declared input removed",
    "evidence gained, value unchanged",
)

_SETS = {
    "reads": ("dataset newly read", "dataset no longer read"),
    "writes": ("dataset newly written", "dataset no longer written"),
    "recipients": ("recipient added", "recipient removed"),
    "security measures": ("security measure added", "security measure removed"),
    "inputs": ("declared input added", "declared input removed"),
}


def kind_of(change: compare.Change) -> str:
    """The kind a change is listed under."""
    declared = "declared activity" if change.entry_kind == "declared" else "activity"
    if change.kind == compare.ADDED:
        return f"{declared} added"
    if change.kind == compare.REMOVED:
        return f"{declared} removed"
    if change.kind == compare.REGRESSED:
        return "evidence lost, value unchanged"
    if change.kind == compare.REPAIRED:
        return "evidence gained, value unchanged"
    if change.kind == compare.CHANGED:
        return f"{change.field} changed"
    gained = change.kind == compare.GAINED
    if change.field.startswith("classification."):
        return "classification added" if gained else "classification removed"
    added, removed = _SETS.get(change.field, (f"{change.field} added", f"{change.field} removed"))
    return added if gained else removed


def reapprove(change: compare.Change) -> bool:
    """Whether *change* alters a field a sign-off covers (`RULE`).

    Every field `qedro diff` compares is covered, with what it rests on, but for one:
    a domain's provenance says whether a mapping rule decided it or the namespace
    did, and the sign-off covers the domain, not how it was decided."""
    return not (change.field == "domain" and change.kind in (compare.REGRESSED, compare.REPAIRED))


@dataclass(frozen=True)
class Listed:
    change: compare.Change
    reapprove: bool


@dataclass(frozen=True)
class Group:
    kind: str
    listed: tuple[Listed, ...]

    @property
    def needing(self) -> int:
        return sum(1 for item in self.listed if item.reapprove)


@dataclass(frozen=True)
class ChangeList:
    """The findings of a comparison, by kind, each saying whether it needs
    re-approval, and the covered changes `qedro diff` does not compare."""

    comparison: compare.Comparison
    groups: tuple[Group, ...]
    #: Covered changes outside what `qedro diff` compares, as sentences.
    others: tuple[str, ...]

    @property
    def covered(self) -> bool:
        """Whether an approval of the earlier record also covers the later one."""
        return self.comparison.before.covered == self.comparison.after.covered

    @property
    def needing(self) -> int:
        return sum(g.needing for g in self.groups) + len(self.others)

    @property
    def count(self) -> int:
        return sum(len(g.listed) for g in self.groups) + len(self.others)


def build(comparison: compare.Comparison) -> ChangeList:
    """*comparison*'s findings as a change list."""
    if comparison.drift:
        raise UsageError(
            "--as changes lists what needs re-approval between two versions of a record; "
            "a register is not signed off, so compare it with the activity view"
        )
    for side in (comparison.before, comparison.after):
        if side.shape != "ropa/art30" or not side.covered:
            raise UsageError(
                f"--as changes is for two Art. 30 records qedro wrote, and {side.origin} is "
                f"{side.shape or 'not one'}"
            )
    grouped: dict[str, list[Listed]] = {}
    for change in comparison.changes:
        grouped.setdefault(kind_of(change), []).append(Listed(change, reapprove(change)))
    rank = {kind: i for i, kind in enumerate(ORDER)}
    kinds = sorted(grouped, key=lambda k: (rank.get(k, len(ORDER)), k))
    groups = tuple(Group(kind, tuple(grouped[kind])) for kind in kinds)
    listed = ChangeList(comparison=comparison, groups=groups, others=())
    others = _others(comparison.before.statements, comparison.after.statements)
    if not listed.covered and not others and not listed.needing:
        others = ("something else a sign-off covers changed",)
    return ChangeList(comparison=comparison, groups=groups, others=others)


def _others(before: Any, after: Any) -> tuple[str, ...]:
    """Covered changes `qedro diff` does not compare, in sentences."""
    out = []
    if before.get("controller") != after.get("controller"):
        out.append("the controller changed")
    if (before.get("complete"), before.get("reasons")) != (
        after.get("complete"),
        after.get("reasons"),
    ):
        out.append("the verdict or its reasons changed")
    old = {a.get("job"): a for a in before.get("activities") or ()}
    new = {a.get("job"): a for a in after.get("activities") or ()}
    for job in sorted(set(old) & set(new), key=str):
        if old[job].get("unclassified") != new[job].get("unclassified"):
            out.append(f"{job}: which datasets it touched without a usable classification changed")
        if not _recognised(old[job], new[job]):
            out.append(f"{job}: whether the vocabulary recognises one of its values changed")
    return tuple(out)


def _recognised(old: Any, new: Any) -> bool:
    """Whether the vocabulary recognises the same of the values both versions hold.
    A value one version lacks is a classification added or removed, listed already."""
    for field in ("purpose", "legal_basis"):
        was, now = old.get(field) or {}, new.get(field) or {}
        if was.get("value") == now.get("value") and was.get("unrecognised") != now.get(
            "unrecognised"
        ):
            return False
    was = {
        (c.get("key"), c.get("value")): c.get("unrecognised")
        for c in old.get("classification") or ()
    }
    now = {
        (c.get("key"), c.get("value")): c.get("unrecognised")
        for c in new.get("classification") or ()
    }
    return all(was[k] == now[k] for k in set(was) & set(now))
