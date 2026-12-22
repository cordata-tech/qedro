"""Qedro — turns emitted evidence into the artefacts an auditor asks for."""

#: The single source. `pyproject.toml` reads this rather than restating it.
__version__ = "0.57.0"

#: U+220E END OF PROOF. Printed only when an artefact stands on its own
#: evidence — see `complete` in qedro.mark. Not decoration: withholding it is
#: the signal, so nothing should print it unconditionally.
TOMBSTONE = "∎"

#: The date of every entry in a ZIP qedro writes: a pack, and a workbook, which
#: is a ZIP too (#100). The format stores one per entry, and the clock's would make
#: two files written from the same input differ byte for byte. 1980-01-01 is the
#: earliest date the format can hold.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
