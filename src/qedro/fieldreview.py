"""Approving only the fields that need a person (#41).

A reviewer who signs a whole record vouches for every field in it equally, although
the fields are not equally in doubt. A purpose read from the `processing` facet a job
emitted is the pipeline's own statement, in the event that proves it ran. A purpose
from the mapping file, a declared activity, a field nobody filled, or a value the
vocabulary does not define is somebody's assertion, and that is where a reviewer's
attention belongs. This module divides an Art. 30 record's fields by the provenance
qedro already carries, and keeps a person's approval of each flagged field.

**An approval names one field and hashes it.** It holds the SHA-256 of that field's
value and provenance, so it stands for as long as the field reads the same, and
lapses only when that field changes: a reviewer re-approves what moved, and nothing
else. It is kept in the record's sign-off file beside the record-level entries, and
never changes what those cover, so `COVERED` and `COVERAGE` in `signoff.py` are as
they were.

**An approval is not evidence.** A flagged field a person approved keeps the
provenance it had, so the record does not earn the mark by being approved, and
`complete` is never read or changed here. An evidenced field is reported as
*evidenced, not reviewed*: the pipeline said it, and nobody checked that it is true.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import signing, words
from .errors import UsageError

#: The three things a field can be, as every format names them.
EVIDENCED = "evidenced"
APPROVED = "approved"
FLAGGED = "flagged"

#: The Art. 30 record's single-valued and list-valued items, in the order a
#: reviewer reads them, with the words a person reads and the Art. 30(1) point.
#: The legal basis is not one of Art. 30(1)'s points; the record carries it
#: because Art. 6(1) asks for one, so it has none here.
ITEMS: tuple[tuple[str, str, str], ...] = (
    ("purpose", "purpose", "b"),
    ("legal_basis", "legal basis", ""),
    ("recipients", "recipients", "d"),
    ("security_measures", "security measures", "g"),
)

#: The parts of a classification entry an approval covers: what it says and where
#: that came from. Which datasets carry it is the lineage's business, not the claim.
_CLASSIFICATION = ("key", "value", "provenance", "unrecognised", "source")


@dataclass(frozen=True)
class Field:
    """One field of one activity, as the record's JSON states it."""

    activity: str
    #: `purpose`, `legal_basis`, `recipients`, `security_measures`, or a
    #: classification as `<key>=<value>`, such as `data_category=financial`.
    item: str
    label: str
    art30: str
    value: str
    provenance: str
    unrecognised: bool
    sha256: str
    declared: bool = False

    @property
    def name(self) -> str:
        """How `qedro sign --field` names it: `<activity>:<item>`."""
        return f"{self.activity}:{self.item}"

    @property
    def flagged(self) -> bool:
        """Whether a person's approval is what this field needs: anything not from an
        emitted facet, and any value the vocabulary does not define."""
        return self.provenance != "facet" or self.unrecognised


def _hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _entry(activity: str, item: str, label: str, art30: str, raw: Any, declared: bool) -> Field:
    raw = raw if isinstance(raw, Mapping) else {}
    if "values" in raw:
        values = [str(v) for v in raw.get("values") or ()]
        shown = "; ".join(values) if values else "none stated"
    else:
        shown = str(raw.get("value") or "") or "none stated"
    return Field(
        activity=activity,
        item=item,
        label=label,
        art30=art30,
        value=shown,
        provenance=str(raw.get("provenance") or "absent"),
        unrecognised=bool(raw.get("unrecognised")),
        sha256=_hash(raw),
        declared=declared,
    )


def fields(payload: Mapping[str, Any]) -> tuple[Field, ...]:
    """Every reviewable field of an Art. 30 record's JSON, activities first, then the
    declared entries, each in the order of `ITEMS` and then its classifications."""
    out: list[Field] = []
    entries = [(a, False) for a in payload.get("activities") or ()]
    entries += [(d, True) for d in payload.get("declared") or ()]
    for entry, declared in entries:
        if not isinstance(entry, Mapping):
            continue
        activity = str(entry.get("job") or entry.get("name") or "")
        for item, label, art30 in ITEMS:
            if item in entry:
                out.append(_entry(activity, item, label, art30, entry[item], declared))
        for c in entry.get("classification") or ():
            if not isinstance(c, Mapping):
                continue
            key, value = str(c.get("key", "")), str(c.get("value", ""))
            kept = {k: c[k] for k in _CLASSIFICATION if k in c}
            out.append(
                Field(
                    activity=activity,
                    item=f"{key}={value}",
                    label=key.replace("_", " "),
                    art30=str(c.get("art30_item") or ""),
                    value=value,
                    provenance=str(c.get("provenance") or "absent"),
                    unrecognised=bool(c.get("unrecognised")),
                    sha256=_hash(kept),
                    declared=declared,
                )
            )
    return tuple(out)


@dataclass(frozen=True)
class Approval:
    """A person's approval of one flagged field, as the sign-off file keeps it."""

    activity: str
    item: str
    sha256: str
    by: str
    at: datetime
    note: str = ""
    signature: signing.Signature | None = None

    @property
    def name(self) -> str:
        return f"{self.activity}:{self.item}"

    def message(self) -> bytes:
        """What the signature is made over: this approval's own fields."""
        fields_ = {
            "approves": "field",
            "activity": self.activity,
            "item": self.item,
            "sha256": self.sha256,
            "by": self.by,
            "at": self.at.isoformat(),
            "note": self.note,
        }
        return json.dumps(
            fields_, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()

    def to_json(self) -> dict[str, Any]:
        return {
            "activity": self.activity,
            "item": self.item,
            "sha256": self.sha256,
            "by": self.by,
            "at": self.at.isoformat(),
            **({"note": self.note} if self.note else {}),
            **({"signature": self.signature.to_json()} if self.signature else {}),
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Approval:
        return cls(
            activity=raw["activity"],
            item=raw["item"],
            sha256=raw["sha256"],
            by=raw["by"],
            at=datetime.fromisoformat(raw["at"]),
            note=raw.get("note", ""),
            signature=(
                signing.Signature.from_json(raw["signature"]) if "signature" in raw else None
            ),
        )


@dataclass(frozen=True)
class Reviewed:
    """Where one field stands: evidenced, approved by somebody, or flagged."""

    field: Field
    #: The approval that stands for the field as it reads now, or none.
    approval: Approval | None = None
    #: The latest approval of an earlier value of the field, when none stands.
    earlier: Approval | None = None
    check: signing.Verification | None = None

    @property
    def state(self) -> str:
        if not self.field.flagged:
            return EVIDENCED
        return APPROVED if self.approval is not None else FLAGGED

    def describe(self) -> str:
        if self.state == EVIDENCED:
            return "evidenced, not reviewed"
        if self.approval is not None:
            said = f" — {self.approval.note}" if self.approval.note else ""
            signed = (
                f"; {self.check.describe()}"
                if self.check is not None and self.check.state != signing.UNSIGNED
                else ""
            )
            return f"approved by {self.approval.by} on {self.approval.at.date()}{signed}{said}"
        if self.earlier is not None:
            return (
                "flagged, not yet approved — the approval on file, by "
                f"{self.earlier.by} on {self.earlier.at.date()}, is for an earlier value"
            )
        return "flagged, not yet approved"


@dataclass(frozen=True)
class Review:
    """Every field of one record, each with where it stands."""

    fields: tuple[Reviewed, ...] = ()

    def count(self, state: str) -> int:
        return sum(1 for f in self.fields if f.state == state)

    @property
    def flagged(self) -> tuple[Reviewed, ...]:
        """The fields that need a person, approved or not."""
        return tuple(f for f in self.fields if f.field.flagged)

    def approvers(self) -> list[tuple[str, int]]:
        """Who approved how many of the flagged fields, most first, then by name."""
        counted = Counter(f.approval.by for f in self.fields if f.approval is not None)
        return sorted(counted.items(), key=lambda item: (-item[1], item[0]))

    def describe(self) -> str:
        """One line: each approver's count, the rest not yet approved, and the
        evidenced fields nobody reviewed. A name appears only beside the fields that
        person approved."""
        flagged = len(self.flagged)
        if not flagged:
            head = "no flagged fields"
        else:
            parts = [f"{n} approved by {by}" for by, n in self.approvers()]
            waiting = self.count(FLAGGED)
            if waiting:
                parts.append(f"{waiting} not yet approved")
            head = f"{words.count(flagged, 'flagged field')}: {', '.join(parts)}"
        evidenced = self.count(EVIDENCED)
        return f"{head}; {words.count(evidenced, 'evidenced field')}, not reviewed"

    #: Said beside every review, so an approval is never read as evidence.
    CAVEAT = (
        "an approval records who accepted an assertion; it does not make it evidence "
        "and does not change the verdict"
    )


def review(
    payload: Mapping[str, Any],
    approvals: Sequence[Approval],
    *,
    check: Any = None,
) -> Review:
    """Each field of *payload* against *approvals*, the latest approval of a field's
    current value standing for it. *check* verifies an approval's signature."""
    out = []
    for f in fields(payload):
        own = [a for a in approvals if a.activity == f.activity and a.item == f.item]
        standing = next((a for a in reversed(own) if a.sha256 == f.sha256), None)
        earlier = None if standing is not None else (own[-1] if own else None)
        verified = check(standing) if (check is not None and standing is not None) else None
        out.append(Reviewed(field=f, approval=standing, earlier=earlier, check=verified))
    return Review(tuple(out))


def select(payload: Mapping[str, Any], names: Iterable[str]) -> tuple[Field, ...]:
    """The flagged fields `qedro sign --field` names: `all`, or `<activity>:<item>`.

    A name that matches no field, or one that is evidenced, is refused in a sentence:
    approving an evidenced field would put a person's name on something the pipeline
    said and nobody was asked to check."""
    every = fields(payload)
    flagged = [f for f in every if f.flagged]
    names = list(names)
    if "all" in names:
        if len(names) > 1:
            raise UsageError("--field all approves every flagged field; name no others with it")
        return tuple(flagged)
    by_name = {f.name: f for f in every}
    chosen: list[Field] = []
    for name in names:
        found = by_name.get(name)
        if found is None:
            listed = ", ".join(f.name for f in flagged[:5]) or "none: every field is evidenced"
            more = f", and {len(flagged) - 5} more" if len(flagged) > 5 else ""
            raise UsageError(
                f"{name} is not a field of this record; flagged fields are named as "
                f"<activity>:<item>, for example {listed}{more}"
            )
        if not found.flagged:
            raise UsageError(
                f"{name} is evidenced: it came from an emitted facet, so there is nothing "
                "for a person to approve"
            )
        if found not in chosen:
            chosen.append(found)
    return tuple(chosen)
