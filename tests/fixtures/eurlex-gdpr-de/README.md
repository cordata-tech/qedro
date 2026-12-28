# Nine passages of the GDPR in German

`passages.tsv` holds the official German text of the nine passages qedro quotes, one to a
line: the id it has in `src/qedro/regulations/gdpr.de.yaml`, and the text.
`tests/test_german_text.py` compares the two character for character.

A script copied them on 2026-12-28 from the consolidated text of 2016-05-04, CELEX
02016R0679-20160504, which takes in the corrigenda. The Publications Office of the EU
serves it from Cellar, the repository behind EUR-Lex:
<http://publications.europa.eu/resource/cellar/5f2552c2-cc45-11e6-ad7c-01aa75ed71a1.0001.02/DOC_3>.
The script also compared them with the Official Journal's text, CELEX 32016R0679, at
<http://publications.europa.eu/resource/cellar/3e485e15-11bd-11e6-ba9a-01aa75ed71a1.0004.03/DOC_1>.
The words and the punctuation are the same. The Official Journal sets some of the spaces
after "Artikel", "Absatz" and "Absatzes" as no-break spaces, and the consolidated text and
this file have ordinary ones.
