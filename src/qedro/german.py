"""German sentences, written beside the English ones they say the same as (#107).

`qedro ropa --lang de` builds the record a second time with ``lang="de"``, and each
place that writes a sentence picks its German one with :func:`say`. A finished English
sentence is never translated: it already holds names and counts, and German needs other
cases and other plurals around them.

**Giving a sentence its German** is one more argument at the place that writes it:
`say(lang, "3 jobs", "3 Jobs")`. A sentence without one stays English and is listed as
untranslated in the German file, so nothing passes for German that nobody wrote in
German. :class:`German` marks the difference, since two texts being equal does not show
it: a row that holds only names reads the same in both.

**The conditions stay out of here.** Whether a reason applies is decided once, by the
code around the sentence, and both languages word the same decision.
"""

from __future__ import annotations

EN = "en"
DE = "de"


class German(str):
    """A text written in German, or one that reads the same in it, such as a list of names."""

    __slots__ = ()


def say(lang: str, english: str, german: str | None = None) -> str:
    """*german* where *lang* asks for it and somebody wrote it, else *english*."""
    return German(german) if lang == DE and german is not None else english


def number(n: int) -> str:
    """`1.284`, as German groups the thousands."""
    return f"{n:,}".replace(",", ".")


def count(n: int, one: str, many: str) -> str:
    """`1 Ereignis`, `1.284 Ereignisse`, with both forms spelled out."""
    return f"{number(n)} {one if n == 1 else many}"
