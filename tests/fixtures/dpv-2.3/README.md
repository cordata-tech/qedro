# The concepts of DPV 2.3

`concepts.tsv` lists 1928 concepts and properties of the W3C Data Privacy Vocabulary
2.3, one to a line: the address, and the status DPV gives it. `tests/test_vocabulary.py`
checks every DPV address in the shipped vocabulary against it, so an address that looks
right and does not exist fails a test.

It was taken on 2026-12-22 from the JSON-LD files of the core vocabulary (`dpv`) and its
personal-data (`pd`), GDPR (`legal/eu/gdpr`) and location (`loc`) extensions, under
<https://w3c-cg.github.io/dpv/2.3/>. The subdivisions of countries, such as `loc#US-CA`,
are left out. Labels and definitions are left out too; DPV's own pages have them.

DPV is published by the W3C Data Privacy Vocabularies and Controls Community Group under
the W3C Software and Document licence.
