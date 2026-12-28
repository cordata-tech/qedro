"""What a run looked at, and what it could never have looked at.

Printed on **every** run of every projection, including one that earns the
tombstone. The mark is conditional and means *is what I found trustworthy*;
this is unconditional and means *what did I look at*. A scope statement that
appeared only when something was wrong would teach a reader that its absence
means full coverage, which is the invisible hole one level up. See
cordata-tech/qedro#3.

This started inside `ropa.py`. #3 asked whether `quality` and `provenance`
would need the same concept, and left it open on the grounds that guessing
would produce the wrong shape. `quality` needed it, so it moved here — with
the parts that are genuinely common in the base and the counts each projection
cares about in its own subclass. The shared part is *the window, the source,
the domains, and the standing sentence*; everything else differs, because what
counts as coverage differs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import german, words
from .german import EN, say
from .sources import ReadFacts, passed_over_text


@dataclass(frozen=True)
class Scope:
    """The part every projection's scope statement has in common."""

    source: str = ""
    since: datetime | None = None
    until: datetime | None = None
    events: int = 0
    domains_declared: tuple[str, ...] = ()
    domains_seen: tuple[str, ...] = ()
    #: Where each seen domain came from. A domain is in both when one job was
    #: mapped to it and another guessed into it. See cordata-tech/qedro#9.
    domains_guessed: tuple[str, ...] = ()
    domains_mapped: tuple[str, ...] = ()
    #: Files in the source directory that were not read, from
    #: `ReadReport.passed_over`. Stated rather than withholding the mark — see
    #: cordata-tech/qedro#28.
    passed_over: tuple[str, ...] = ()
    #: Records identical to one already read, from `ReadReport.duplicates`. Stated
    #: rather than withholding the mark, as `passed_over` is: the record counts each
    #: event once, and the reader learns the source held copies (#58).
    duplicates: int = 0
    #: What the read found, for the JSON's `scope.read` (#57). The statement takes the
    #: times read as UTC from it (#111), and the events whose time is unclear (#115); its
    #: other counts are in the fields above.
    read: ReadFacts | None = None
    #: The language the sentences below are in: German for the second build that
    #: `qedro ropa --lang de` makes (#107). It words the statement and decides nothing.
    lang: str = EN

    #: The standing sentence, overridden per projection. Deliberately factual
    #: about what was not examined rather than advisory about what that means
    #: for compliance — the second would be a legal interpretation, which a
    #: lawyer signs off and a CLI does not. See the open question on
    #: cordata-tech/qedro#3.
    OUT_OF_VIEW = (
        "This artefact covers what the pipelines that emit lineage reported. "
        "Systems that do not emit lineage are not represented here, and their "
        "absence is not evidence of their absence from the organisation."
    )

    @property
    def domains_silent(self) -> tuple[str, ...]:
        """Declared domains that produced nothing.

        The difference between *nothing happened* and *nothing was recorded*,
        which is invisible in the output unless something says it.
        """
        seen = set(self.domains_seen)
        return tuple(d for d in self.domains_declared if d not in seen)

    def domains_source(self) -> str:
        """Which domains in view were guessed and which were mapped, or "".

        Stated only when `domains:` is set, because that is when the guess
        decides the verdict: a job guessed into the wrong domain makes a
        declared one look silent, and without this line a wrong guess and a
        silent domain read the same. See cordata-tech/qedro#9.
        """
        if not self.domains_declared or not self.domains_seen:
            return ""
        parts = []
        if self.domains_guessed:
            names = ", ".join(self.domains_guessed)
            parts.append(
                say(
                    self.lang,
                    f"{names} guessed from the job namespace",
                    f"{names} aus dem Namensraum des Jobs vermutet",
                )
            )
        if self.domains_mapped:
            names = ", ".join(self.domains_mapped)
            parts.append(
                say(
                    self.lang,
                    f"{names} from a mapping rule",
                    f"{names} aus einer Regel in der Zuordnungsdatei",
                )
            )
        text = "; ".join(parts)
        return say(self.lang, text, text)

    def silent_reason(self) -> str:
        """The withholding reason for silent domains, or "" when none are.

        One copy for every projection that has domains. When any domain in view
        was guessed, the reason says so and names the override, since a wrong
        guess is the other way a domain comes to look silent.
        """
        if not self.domains_silent:
            return ""
        silent = ", ".join(self.domains_silent)
        reason = f"declared in scope but produced no lineage in the window: {silent}"
        grund = f"als Teil des Geltungsbereichs deklariert, aber ohne Lineage im Zeitraum: {silent}"
        if self.domains_guessed:
            n = len(self.domains_guessed)
            guessed = ", ".join(self.domains_guessed)
            reason += (
                f" — the {words.plural(n, 'domain', 'domains')} in view named "
                f"{guessed} {words.plural(n, 'was', 'were')} guessed "
                "from the job namespace, and a wrong guess reads the same as silence; "
                "`domain:` on a mapping rule overrides the guess"
            )
            grund += (
                f" — {words.plural(n, 'die betrachtete Domäne', 'die betrachteten Domänen')} "
                f"{guessed} {words.plural(n, 'wurde', 'wurden')} aus dem Namensraum des Jobs "
                "vermutet, und eine falsche Vermutung sieht genauso aus wie fehlende Lineage; "
                "`domain:` in einer Regel der Zuordnungsdatei ersetzt die Vermutung"
            )
        return say(self.lang, reason, grund)

    def window(self) -> str:
        """The window as resolved, not as typed."""
        if self.since is None and self.until is None:
            return say(
                self.lang,
                "all events available from the source",
                "alle in der Quelle verfügbaren Ereignisse",
            )
        start = self.since.isoformat() if self.since else "the earliest event available"
        end = self.until.isoformat() if self.until else "the latest event available"
        von = self.since.isoformat() if self.since else "vom frühesten verfügbaren Ereignis"
        bis = self.until.isoformat() if self.until else "zum spätesten verfügbaren Ereignis"
        return say(self.lang, f"{start} to {end}", f"{von} bis {bis}")

    def lines(self) -> tuple[tuple[str, str], ...]:
        """Projection-specific summary lines, as label and value.

        Rendered in order by every format. Returning them from the scope rather
        than building them in each renderer is what keeps four formats and
        three projections from drifting into twelve slightly different
        summaries.
        """
        return ()

    def statement(self) -> tuple[tuple[str, str], ...]:
        """`lines()` followed by what every projection states about the read.

        What renderers call. Subclasses override `lines()` and never this, so a
        row added here reaches every projection in every format without each
        override having to remember it.
        """
        common = []
        if self.passed_over:
            common.append(
                (
                    say(self.lang, "passed over", "nicht gelesen"),
                    passed_over_text(self.passed_over, self.lang),
                )
            )
        if self.duplicates:
            n = self.duplicates
            copies = words.count(n, "record")
            common.append(
                (
                    say(self.lang, "duplicates", "Duplikate"),
                    say(
                        self.lang,
                        f"{copies} identical to one already read, counted once",
                        f"{german.count(n, 'Eintrag ist', 'Einträge sind')} mit einem bereits "
                        f"gelesenen identisch und {words.plural(n, 'wurde', 'wurden')} nur einmal "
                        "gezählt",
                    ),
                )
            )
        if self.read is not None and self.read.times_without_zone:
            n = self.read.times_without_zone
            times = words.count(n, "event time")
            were = words.plural(n, "was", "were")
            common.append(
                (
                    say(self.lang, "time zone", "Zeitzone"),
                    say(
                        self.lang,
                        f"{times} had no time zone and {were} read as UTC",
                        f"{german.count(n, 'Ereigniszeit hatte', 'Ereigniszeiten hatten')} keine "
                        f"Zeitzone und {words.plural(n, 'wurde', 'wurden')} als UTC gelesen",
                    ),
                )
            )
        if self.read is not None and self.read.times_unreadable:
            n = self.read.times_unreadable
            events = words.count(n, "event")
            were = words.plural(n, "was", "were")
            done = "left out of the window" if self.read.untimed_left_out else "kept"
            getan = (
                "nicht in den Zeitraum aufgenommen" if self.read.untimed_left_out else "behalten"
            )
            common.append(
                (
                    say(self.lang, "event times", "Ereigniszeiten"),
                    say(
                        self.lang,
                        f"{events} whose time is missing or cannot be read {were} {done}",
                        f"{german.count(n, 'Ereignis, dessen', 'Ereignisse, deren')} Zeit fehlt "
                        f"oder nicht lesbar ist, {words.plural(n, 'wurde', 'wurden')} {getan}",
                    ),
                )
            )
        if self.read is not None and self.read.times_without_zone_left_out:
            n = self.read.times_without_zone_left_out
            events = words.count(n, "event")
            were = words.plural(n, "was", "were")
            them = words.plural(n, "it", "them")
            common.append(
                (
                    say(self.lang, "window edge", "Rand des Zeitraums"),
                    say(
                        self.lang,
                        f"{events} without a time zone {were} left out when read as UTC, and "
                        f"another time zone could put {them} inside the window",
                        f"{german.count(n, 'Ereignis', 'Ereignisse')} ohne Zeitzone "
                        f"{words.plural(n, 'wurde', 'wurden')}, als UTC gelesen, nicht "
                        "aufgenommen, und mit einer anderen Zeitzone "
                        f"{words.plural(n, 'könnte es', 'könnten sie')} im Zeitraum liegen",
                    ),
                )
            )
        return (*self.lines(), *common)
