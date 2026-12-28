# The Art. 30 record

`qedro ropa` produces one activity per job, with the purpose and lawful basis that
job declared — and **where each field came from**. That last part is the difference
between this and a register somebody maintains by hand:

```console
$ qedro ropa ./lineage
Record of processing activities — ACME Finanz GmbH
  contact: dpo@acme.example

  acme.fraud/transactions-scored-daily
    purpose       fraud-detection
    legal basis   legitimate-interest
    reads         wh/fraud_raw.transactions
    writes        wh/fraud_curated.scores
    runs          14 in window, last 2026-03-01T02:15:00+00:00

  acme.fraud/transactions-scored-daily.validate
    purpose       data-quality-validation (mapping)
    legal basis   legitimate-interest (mapping)
    ...
```

A value marked `(mapping)` came from `qedro.yaml` rather than from an emitted facet.
It is an assertion by whoever wrote the file, not evidence produced by the thing that
ran, and the tombstone is withheld for the whole record when any entry relies on one.

**Every run states its own scope**, including a run that earns the mark:

```console
  Scope of this record
    source        ./lineage
    window        2026-01-01T00:00:00+00:00 to 2026-03-01T02:15:00+00:00
    in view       47 jobs, 112 datasets, 1,284 events
    provenance    41 evidenced, 6 from the mapping file, 0 undeclared
    Art. 30(1)    this record has fields for (a) the controller and (b) the purposes,
                  and none for (c) categories of data subjects and of personal data, (d)
                  categories of recipients, (e) transfers to third countries, (f) time
                  limits for erasure and (g) security measures
    domains       fraud, billing guessed from the job namespace
    silent        marketing (in scope, no lineage)
    This record covers processing performed by pipelines that emit lineage, and any
    activities declared with no lineage. Systems that do not emit lineage — CRM, HR,
    ticketing, marketing tools, anything on paper — are not represented here unless
    they are declared, a declared activity is an assertion rather than evidence, and
    the absence of anything else from this record is not evidence of its absence
    from the organisation.
```

That paragraph is not boilerplate. Art. 30 covers everything a controller processes,
and pipelines are a subset of that — so what this produces is a complete record of
the **pipeline-borne subset** plus whatever has been declared, never the whole thing.
Printing it only when something went wrong would teach a reader that its absence means
full coverage.

The `Art. 30(1)` line is the same kind of statement about fields rather than systems.
Art. 30(1) GDPR lists seven items a controller's record contains, and this record has
fields for two of them. A record whose every activity is evidenced still earns `∎`,
because the mark says the record stands on its own evidence, not that it holds every
item, so the line is printed on every run instead. It states what the record contains
and does not judge whether that is sufficient. The legal basis the record also prints is
not one of the seven items. Deriving (c) to (f) from classification is planned for
v0.3 ([#13](https://github.com/cordata-tech/qedro/issues/13)).

## Orchestration parents are not activities

dbt emits a job for each invocation as well as one per model, and Airflow and Spark
emit a job for a DAG run or an application run in the same way. When a job's run is
named as the parent of other runs in view, through the standard OpenLineage
`ParentRunFacet`, and the job itself read and wrote nothing and declares no purpose,
it is left out of the activity list and named in the scope statement instead:

```console
    in view       5 jobs, 4 datasets, 10 events
    parents       1 job not listed as an activity — a parent run with no datasets and no
                  processing facet: dbt/dbt-run-dbtprobe
```

A parent that has datasets of its own, or declares purpose and legal basis, stays
listed. The match is on the parent's run id, not on the job's name, so nothing depends
on dbt's naming. A backend that drops the `parent` facet, as Snowflake's external
lineage does, leaves the invocation a job with no datasets, described next. The
reasoning is on [#8](https://github.com/cordata-tech/qedro/issues/8).

A job that is no parent and read and wrote no datasets in the window is not listed
either, unless it carries a `processing` facet or a rule in the mapping file matches it
with a purpose, a legal basis or `out_of_scope`. openlineage-spark sends each command a
notebook runs — `USE CATALOG`, `ALTER TABLE … SET TAGS`, `CREATE VOLUME` — as a job of
its own with no inputs and no outputs, and an Airflow task that sends mail looks the
same. Nothing in the events says whether such a job processes personal data, so it is
named on its own line and the mark is withheld until a rule says which it is:

```console
    no datasets   1 job not listed as an activity — it read and wrote no datasets in the
                  window and carries no processing facet or mapping rule:
                  default/orders_daily.notify
```

A rule with a purpose and legal basis makes the job an activity again, and one with
`out_of_scope`, described below, moves it to the `left out` line, and either one stops
the job from withholding the mark. The reasoning is on
[#70](https://github.com/cordata-tech/qedro/issues/70).

A job that read datasets and wrote none stays listed, and is named on its own line.
Spark's integration emits one such job for each action it runs to infer a schema, and
the events do not tell those apart from a real job that only reads, such as an export
or a monitoring count. Which of them is a processing activity is left to the reader:

```console
    read only     3 activities read datasets and wrote none:
                  default/orders_enrichment.collect_limit,
                  default/orders_enrichment.deserialize_to_object,
                  default/orders_enrichment.map_partitions_parallel_collection
```

## Jobs that process no personal data

A platform that also runs pipelines over data about no person — fund prices, sensor
readings, exchange rates — would otherwise list each of those jobs as an activity with
no purpose and no legal basis, and withhold the mark for gaps that are not gaps. A rule
in the mapping file can leave such jobs out, with the reason in the rule's own words:

```yaml
jobs:
  "acme.funds/*":
    out_of_scope: fund prices and figures, no personal data
```

The jobs it matches are left out of the activities and named in the scope statement
with that reason, so the record says what it left out and why rather than leaving it
out silently. They still count among the jobs in view, and a domain whose only jobs were
left out is seen rather than silent:

```console
    left out      5 jobs not listed as activities, by a rule in the mapping file saying
                  fund prices and figures, no personal data: acme.funds/fund_check,
                  acme.funds/fund_figures, acme.funds/fund_kid, acme.funds/fund_prices,
                  acme.funds/fund_share_classes
```

The rule is a statement by whoever wrote the mapping file, so qedro checks it against
what the datasets carry. If a left-out job reads or writes a dataset with a
classification answering Art. 30(1)(c) — the categories of data subjects and of
personal data — the mark is withheld, and the reason names the job and each dataset
with its classification. A value the vocabulary flags `personal: false` is no
contradiction; the shipped vocabulary flags `subject_type: none`, so a table tagged as
holding no personal data agrees with the rule. A rule cannot also give a purpose, a
legal basis, recipients or security measures, since those describe the job as an
activity of the record. In the JSON, `scope.left_out` lists each job with its reason,
its rule and any `personal_data` findings, beside the fields a sign-off covers.

## What the data is

Art. 30(1) asks for more than the purpose. Where the datasets an activity touched carry
the standard OpenLineage `tags` facet, the record reports what that says: categories of
personal data, categories of data subjects, where the data sits, and the erasure period
declared for it.

```console
  acme.fraud/transactions-scored-daily
    purpose       fraud-detection
    legal basis   legitimate-interest
    categories    financial, behavioural
    subjects      customer
    residency     eu
    retention     7y
    unclassified  1 of 3 datasets carry no classification: wh/vendor_feed
```

Three rules make that reportable rather than guessed:

- **Nothing is inferred from a column name.** A column called `email` is not evidence
  of anything; a category is reported only where something declared it.
- **A classification is never carried from one dataset to another.** What an activity
  wrote is the controller's declaration about its own output. The table it read belongs
  to somebody else, and asserting a category for it would invent evidence.
- **Unclassified is counted and named.** A dataset nobody classified is *nobody said*,
  never *no personal data* — the same distinction `quality` keeps between *not checked*
  and *passed*.

A value outside a closed term is reported and withholds the mark, which is how
`special_category` works: Art. 9(1) lists exactly eight kinds of data, and an invented
ninth reaching a record is a defect that looks like data. A *missing* classification
does not withhold the mark, because that would fire on nearly every run and a mark
that is always withheld says nothing.

**No OpenLineage integration emits that facet yet**, although the spec has carried it
since `1-0-0` and both clients generate it. `pipeline-runtime` emits it from the LF-tags
it resolves, and anything else that can attach a dataset facet can too.

Where the classification lives in a catalog instead, an export of the catalog's tags can
be passed with `--tags`. Unity Catalog returns its tags from
`information_schema.table_tags` and `column_tags`, which a team exports as JSON lines
with Databricks' own tools; `--tags` takes the file, or the directory Spark writes, and
may be repeated. A tag reaches a dataset whose key ends in the table's full name,
`catalog.schema.table`, which is where a `symlinks` table identifier puts it:

```console
$ qedro ropa tests/fixtures/databricks-15.4 --tags tests/fixtures/databricks-15.4-tags
    categories    financial (tag export), identification (tag export)
    subjects      customer (tag export)
    ...
    tag export    tests/fixtures/databricks-15.4-tags: 13 tags on 3 tables, read as what
                  the catalog held when it was exported, not as evidence from a run
```

An export says what the catalog held when it was made, not what a run carried, so its
values are labelled `(tag export)` wherever they print, sit below an emitted facet, and
withhold the mark with a reason naming the datasets they classify, as a purpose from
the mapping file does. A key an event tagged a dataset with is the event's to answer,
and the export's value for it is not used. A table the export names and no event does
is listed on the `tag export` line rather than attached to anything, so a misspelt
export is visible. A tag on a column classifies its table, and the column's name stays
out of the record. The reasoning is on [#71](https://github.com/cordata-tech/qedro/issues/71).

**Snowflake** keeps classification as object tags and returns them from
`TAG_REFERENCES`: the database's `INFORMATION_SCHEMA.TAG_REFERENCES` and
`TAG_REFERENCES_ALL_COLUMNS` functions, or the account-wide
`SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES` view, which lags by up to two hours. `--tags`
reads either as Snowflake returns it, a JSON array or JSON lines, recognising its
columns (#86). Snowflake names the table and the tag upper-case, as it stores an
identifier that was not quoted; qedro keys a Snowflake table the same way (#85), and a
tag's name is read lower-case, as a vocabulary writes its keys. Two kinds of row are
counted on the `tag export` line and not used: the column functions repeat a table's
tag on every column as `INHERITED`, and the account view keeps the tags of a table that
no longer exists, as dbt replaces one on every run, with `OBJECT_DELETED` set:

```console
$ qedro ropa tests/fixtures/dbt-snowflake-1.12 \
    --tags tests/fixtures/dbt-snowflake-1.12-account/tags/information_schema.json
    categories    contact (tag export)
    subjects      customer (tag export)
    ...
    tag export    tests/fixtures/dbt-snowflake-1.12-account/tags/information_schema.json:
                  3 tags on 1 table, read as what the catalog held when it was exported,
                  not as evidence from a run; 11 rows repeat a table's tag on one of its
                  columns (INHERITED), so they are not counted again
```

## What only a person can say

Two of the seven Art. 30(1) items are not in any event and never will be: (d) the
categories of recipients, and (g) the security measures. A recipient is who receives
data outside the platform, and a security measure is an arrangement rather than
something that runs. Both can be asserted, in the mapping file for a job that emits
lineage or in the declared-activities document for one that does not:

```yaml
jobs:
  "acme.fraud/transactions-*":
    recipients:
      - the group's fraud bureau
      - the card scheme, for disputed transactions
    security_measures:
      - pseudonymised card numbers at rest
```

Every format marks them `declared`, because there is no evidenced case to tell them
apart from and an unmarked value would read like the columns beside it. **Asserting
them does not withhold the mark**: there is no evidence to fall short of, and
withholding would punish a controller for filling the field in.

The scope statement says the same thing once, for the record as a whole: it has a field
for all seven items, and *(d) and (g) can only be declared*.

## Declared activities

Processing that emits no lineage — a payroll SaaS, staff using a vendor's assistant,
anything on paper — can be written into a separate document and passed with
`--activities`:

```console
$ qedro ropa demo/lineage-declared --config demo/qedro.yaml --activities demo/activities.yaml
  payroll-run  (hr)  — declared, no lineage
    purpose       payroll (declared)
    legal basis   legal-obligation (declared)
    reads         no lineage — declared: employee master data, working time records
    writes        no lineage
    runs          no lineage
```

Every field of a declared activity is an assertion, since nothing in the events shows
the processing happened. Where the events would have supplied a value, the output
says `no lineage` rather than leaving a blank or printing `0`: a blank reads as
*touches no data*, and `0` as *ran zero times*, and neither is known. Declared
activities are counted on their own line in the scope statement and leave the
evidenced counts unchanged. Any declared activity withholds the mark. The reasoning
behind each of those choices is recorded on
[#6](https://github.com/cordata-tech/qedro/issues/6).

## Where each value came from

Every field of an Art. 30 record can say where its value came from in a sentence, built
only from what the record holds, and which requirement of the regulation the field
answers ([#48](https://github.com/cordata-tech/qedro/issues/48)):

```console
$ qedro ropa demo/lineage --config demo/qedro.yaml --explain
  ...
Where each value came from

  ...
  acme.fraud/transactions-scored-daily
    Purpose: fraud-detection
      Asserted in demo/qedro.yaml (line 37), rule acme.fraud/transactions-*, because acme.fraud/transactions-scored-daily emitted no purpose in a processing facet. (Art. 30(1)(b) GDPR)
```

An explanation names the run whose event carried a value, or the mapping rule or default
and its line, or the declaration, and never judges whether the value is the right one. Text
and Markdown add them with `--explain`, to stay readable without. JSON carries them
under `explain`, the PDF as footnotes under each activity, and the workbook on an
Explanations sheet; all three quote the regulation's wording once. The requirements
are a document, `regulations/gdpr.yaml`, loaded at runtime like the vocabulary, and
`references:` in qedro.yaml points at another one.

## Field checks

The mark answers one question for the whole record. Since 0.49.0, field checks answer
smaller ones for each activity, each naming the requirement it serves: is a legal basis
stated, a retention period, the categories of personal data and of data subjects, a
recipient, does every value come from the vocabulary, and do the runs cover the period
the record is for ([#51](https://github.com/cordata-tech/qedro/issues/51)):

```console
$ qedro ropa demo/lineage --config demo/qedro.yaml
  ...
  Field checks — qedro's Art. 30 field checks
  28 pass, 1 fail, 13 cannot tell, over 7 activities; each pass is counted, not listed
  Field checks are not evidence: passing them all does not earn the mark, and failing
  one does not withhold it.
  ...
    acme.crm/consent-sync
    fail          a legal basis is stated (Art. 6(1) GDPR): no legal basis
    cannot tell   a recipient is declared where data leaves the platform (Art. 30(1)(d)
                  GDPR): no recipients, and the lineage does not say whether one is
                  needed
    cannot tell   the runs cover the period the record is for (Art. 5(2) GDPR): the
                  events name no schedule for it
```

Each check passes, fails, or cannot tell, and the three are counted apart; *cannot
tell* is never counted as a pass. A check says what it looked at and never whether a
value is right: *a retention period is stated* is checked, *the retention period is
appropriate* is not offered. Two of the shipped checks often cannot tell:

- **A recipient where data leaves the platform.** Lineage does not say whether an
  activity's data leaves the platform, so an activity with no recipient declared may
  need none.
- **The runs cover the period.** Telling a missed run from a job that runs weekly needs
  the job's schedule. qedro reads the presets Airflow's run facets name for a DAG
  (`@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly`) and reports a gap longer than
  one and a half times the schedule, between the window's start, each run and the
  window's end, as a fail naming the gap. A cron expression, an interval, or no schedule
  at all is *cannot tell*.

**A check is not evidence.** Passing every check does not earn the mark and failing one
does not withhold it; the checks are printed after the verdict, apart from it, and are
outside what a sign-off covers, so adding or changing checks reopens no approval. Text
and Markdown list each check that did not pass and count the passes; JSON gives every
result under `checks`, with its requirement's id and citation; the workbook has a
Checks sheet with a row per check per activity; the PDF lists those that did not pass
before the regulation's wording. The checks run over activities with lineage, not over
declared ones.

**The checks are a document**, `checklists/art30.yaml`, loaded at runtime like the
vocabulary. `checks:` in qedro.yaml names another, which replaces the shipped set whole,
to add a check or leave one out; the record names the set it ran. A check has a
sentence (`says`), the id of its requirement in the references document, and a rule:
`stated` with the fields or classification keys that must have a value, `recognised`,
or `window`. A `stated` check can set `absent: cannot tell` for a field the lineage
cannot say is needed. A document that names a rule or a requirement qedro does not
have is refused with the reason.

## Output

`--format text|markdown|json|jsonld|xlsx|pdf`, and `--out` to write a file. The format follows
the filename when you do not say — `--out ropa.xlsx` is a workbook, `--out ropa.md`
is markdown — and an explicit `--format` always wins.

**jsonld is for another privacy tool**, and only the Art. 30 record has it.
`qedro ropa … --out record.jsonld` writes the record in the terms of the W3C Data Privacy
Vocabulary (DPV), a community specification rather than a W3C standard, so that a tool
which has never heard of qedro can tell that `legitimate-interest` is Art. 6(1)(f):

```json
"dpv:hasLegalBasis": [{
  "@type": ["dpv:LegalBasis", "eu-gdpr:A6-1-f"],
  "qedro:value": "legitimate-interest",
  "qedro:provenance": "mapping",
  "qedro:term": {"@id": "qedro:legal_basis/legitimate-interest"}
}]
```

Each value says where it came from, as in every other format, and `qedro:mark` is there
only when the record earned it. A value takes DPV's name only where the vocabulary says
the two are the same or DPV's is wider; a close or partial match is stated on the term
instead. qedro's own terms, the ones that begin with `qedro:`, are explained at
<https://cordata.tech/qedro/ns>. A value no vocabulary lists, such as your own purpose, is written with no
address until your vocabulary document gives it one. DPV has published no layout for an
Art. 30 record, so the layout is qedro's own, and it says nothing about whether the
processing is lawful. qedro does not read the file back: sign, compare and keep the
`.json`, which holds everything and is the record. JSON-LD leaves out the explanations,
the regulation's wording and which system each job ran on (#94).

**`--lang de` adds the German for the JSON record's texts.**
`qedro ropa … --out record.json --lang de` writes `record.json` as it always does, in
English, and `record.de.json` beside it:

```json
{
  "qedro_translation": 1,
  "language": "de",
  "record": {"file": "record.json", "sha256": "4ed6aafb…"},
  "texts": {
    "/record/title": "Verzeichnis von Verarbeitungstätigkeiten — ACME Finanz GmbH, ab 2026-08-10",
    "/scope/statement/0/label": "Quelle"
  },
  "untranslated": ["/explain/controller/text", "/checks/caveat"]
}
```

Each key under `texts` is the place of a text in `record.json`, written as a JSON Pointer
(RFC 6901), so a program that shows the record, such as the console, can show the German
there instead. The title, the verdict with its reasons, the gaps, the scope statement and
the regulation's passages have German; the passages are the GDPR's official German text.
`untranslated` lists the texts qedro wrote that have none yet: the explanations, the field
checks, the field review, the sign-off's texts, the levels a rule is stated at and the
kinds of storage and engine. Names, purposes and everything from `qedro.yaml`, the
vocabulary or a `references:` or `checks:` document of your own stay as they were written
and are in neither list, and so are codes meant for programs, such as `"provenance": "mapping"`.

The text at `/earned` is in every German file, whether or not the record earned the mark,
as it is in every `record.json`. It says that every activity stands on emitted evidence, so
show it only when `complete` in `record.json` is true. When it is false, the texts under
`/reasons` say why.

`sha256` is the hash of the `record.json` file the texts belong to. Where it differs from
the file beside it, the record was written again without `--lang de`, and the German may
describe an earlier one. The record is what gets signed, compared and kept: an approval
covers `record.json` alone, `qedro status`, `qedro rules` and `qedro pack` pass the German
file by, and `qedro sign` and `qedro diff` refuse it. The option needs `--out` with a name
ending in `.json`, and the deployer view and the other formats have no German yet.

**xlsx is the one an auditor asks for**, and it is the only output that has to
survive being forwarded. Two sheets: the activities, and the scope. The verdict
sits above the table on the first sheet rather than behind it, because a caveat
below the data is a caveat nobody reads — the same failure this tool exists to
prevent, reproduced in its own output. Where a value came from is a column of
words; the tint on a cell is reinforcement and never carries the meaning alone.

**PDF is the version somebody files, prints and signs**, for every record:
`qedro ropa … --out record.pdf`, after `pipx install 'qedro[pdf]'`. The verdict comes
first. The Art. 30 record then lists its activities, and gives each one a table of the
Art. 30(1) items with where every value came from; the deployer view gives each AI use
case a table of its model versions, latest run, inputs and span of run records, under
the AI Act's dates and with the Art. 26 context in words beside each value. The erasure
record and the provenance chain draw a tree with each box's state written in it —
everything descended from the erased dataset, or every step back from the published
one with its commit and whether that commit was signed — and a table of the same rows.
The assertion history gives each checked dataset a table of its expectations, then
names every dataset nothing checked. Each ends with the scope statement, and the same
events give the same bytes. Every PDF is tagged for a screen reader (PDF/UA-1) and is
in the form an archive may ask for (PDF/A-2a). `qedro diff` refuses `--out *.pdf` with
a sentence naming its other formats, since a comparison is read beside the records it
compares rather than filed (#37, #56, #102).

## Configuration

`qedro.yaml` beside the working directory, or `--config`. **YAML, JSON and TOML all
work** — nothing in the tool depends on which you chose.

```yaml
controller:
  name: ACME Finanz GmbH
  contact: dpo@acme.example

domains:            # named here, so a domain that emitted nothing is visible
  - fraud           # in the output instead of silently absent
  - marketing

jobs:               # the fallback, for pipelines that emit no facet
  "acme.fraud/*":
    purpose: fraud-detection
    legal_basis: legitimate-interest

platforms:          # labels for the platform line, merged over qedro's own
  s3: the export bucket
  cordata:          # a namespace scheme qedro does not know, with the kind
    label: AWS Glue # that picks its icon in a PDF tree
    kind: database
```

Patterns are fnmatch against `namespace/name` and then the bare name, first match in
file order winning. A facet always beats the file: a config cannot silently rewrite
what a pipeline emitted.

Where a job emitted one purpose and later another inside the window, the record states
the one from its latest run carrying the facet, so it describes the job as it runs now
([#66](https://github.com/cordata-tech/qedro/issues/66)). A job whose runs completed
without the facet after that has stopped declaring: the value then comes from the
mapping file or nowhere, and its explanation names the last run that emitted one. A run
still in progress, or one that failed, without the facet does not count as stopping,
since an emitter may attach it to COMPLETE only.

A job's domain is guessed from the last segment of its namespace, so `acme.fraud` is in
`fraud`, unless a rule sets `domain:`. The guess fails for an integration that names its
namespace after itself: openlineage-dbt defaults to `dbt`, which puts every model in a
domain called `dbt` and makes a declared `orders` look silent. When `domains:` is set,
the scope statement says which domains were guessed and which came from a rule, and
the silent-domain reason names the guess, so a wrong guess can be told apart from a
domain that emitted nothing:

```yaml
jobs:
  "dbt/*orders*":
    domain: orders
```

### Defaults for the organisation and for a domain

Since 0.51.0, a purpose, a legal basis, recipients and security measures can be stated once for every
job, under `defaults:`, or for the jobs of one domain, by writing `domains:` as a mapping
of each domain to its defaults instead of a list
([#50](https://github.com/cordata-tech/qedro/issues/50)):

```yaml
defaults:           # the organisation: every job, unless something below sets the field
  legal_basis: legitimate-interest
  security_measures:
    - access through the platform's single sign-on

domains:            # still the domains in scope; each may set defaults for its jobs
  billing:
    purpose: invoicing
    legal_basis: contract
  fraud:            # in scope, with no defaults of its own

jobs:               # a rule, for the jobs its pattern matches
  "acme.billing/dunning-*":
    purpose: debt-collection
    legal_basis: legitimate-interest
```

Each field comes from the lowest level that sets it: the job's rule, then its domain's
default, then the organisation's, and an emitted facet before all three. So
`acme.billing/dunning-weekly` above takes its purpose and legal basis from its rule and
its security measures from the organisation, and `acme.billing/invoices-nightly` takes
`invoicing` and `contract` from `billing`. A list is replaced rather than added to: a rule
that names recipients names all of them. The domain is the one the record gives the job,
a rule's `domain:` or the guess from its namespace, so a job no rule matches still takes
its domain's defaults when the guess places it there. Neither level may set `domain` or
`out_of_scope`, which are said of a job rather than of many, and a job a rule leaves out
takes no defaults.

A default is an assertion like a rule, whatever level states it: the value's provenance
is `mapping`, and it withholds the mark exactly as a rule's would. A default also does
not count as saying what a job with no datasets is, which only a rule for that job does.
The record names the level each value came from, in its explanation in every format and
under `stated` in the JSON, beside the fields a sign-off covers, so a value that moves
from a rule to a default unchanged reopens no approval:

```console
$ qedro ropa acme/lineage --config qedro.yaml --explain
  ...
  acme.billing/invoices-nightly
    Purpose: invoicing
      Asserted in qedro.yaml (line 11), the billing domain's default, because acme.billing/invoices-nightly emitted no purpose in a processing facet, and no rule matches it. (Art. 30(1)(b) GDPR)
```

`qedro diff --as changes` traces a changed value to the default that now supplies it,
and to the commit that last changed it, as it does for a rule.

### What a rule governs, and what an edit reopens

Since 0.51.0, `qedro rules` builds a fresh record from a lineage source, as `qedro ropa` does, and lists
each default and rule in `qedro.yaml` with the activities it governs and the fields it
supplies them now. With `--records`, a directory as `qedro status` reads it, each also
says which records hold those activities and in what sign-off state:

```console
$ qedro rules acme/lineage --config qedro.yaml --records records
Rules and defaults in qedro.yaml, over 7 activities

  the organisation's default (line 4)
    governs 7 activities; supplies the legal basis of 5 and the security measures of 7
    in 2 records: 1 approved, 1 draft
  the `billing` domain's default (line 11)
    governs 2 activities; supplies the purpose of 1 and the legal basis of 1
    in 2 records: 1 approved, 1 draft
  ...
```

A level governs an activity when it is consulted for it: the first rule that matches the
job, the default of the job's domain, and the organisation's default. That is wider than
the fields it supplies now, because an edit can add a field a level does not set yet. A
rule that governs nothing says why: it matches no job in the source, or each job it
matches takes an earlier rule first. An out-of-scope rule lists the jobs it leaves out.

`--if-changed` takes one of them by the name its explanations link to: a rule by its
pattern, a domain's default as `domains.billing` or `billing`, the organisation's as
`defaults`. It lists the activities an edit can change and the signed records it can
reopen, those approved or published that hold one of them, or that list one as left out:

```console
$ qedro rules acme/lineage --config qedro.yaml --records records --if-changed billing
An edit to the `billing` domain's default (line 11) in qedro.yaml can change 2 activities:
  acme.billing/dunning-weekly
  acme.billing/invoices-nightly
It supplies the purpose and the legal basis of acme.billing/invoices-nightly now.

1 signed record would reopen: an edit that changes what it states for these activities makes `qedro status --against` report it stale.
  approved.json  approved
1 record not yet approved also holds them: draft.json (draft)
```

The list errs towards naming a record. An edit that leaves every value it supplies as it
was reopens nothing, and `qedro status --against` after the edit is what says which
approvals no longer cover the fresh run. A name `qedro.yaml` does not have is refused
with the names it does have, rather than answered with *no record reopens*.
`--format json` writes every level with its activities, the fields it supplies, and its
records, or `null` for the records where `--records` was not given. Since 0.52.0 each level
also carries `describe`, the words the text and the explanations use for it, and
`reopens`, the signed records an edit to it can reopen, or `null` without `--records`, so
a reader of the JSON such as the console does not decide for itself which sign-off states
count.

## The vocabulary is a document, not an enum

The six Art. 6(1) bases live in a YAML file the tool loads at runtime, not in Python.
Point `--vocabulary` at your own and the shipped one is replaced wholesale — which is
what makes an organisation's own ontology possible later without a rewrite. A value
outside a closed term is flagged and still reported; refusing to read what an emitter
actually sent would hide the finding that matters.

A value can carry `personal: false` to say it describes data about no person, as the
shipped `subject_type: none` does. It is the only way qedro learns that, and it matters
in one place: a job left out as processing no personal data may touch a dataset
classified with such a value without contradicting the rule. A vocabulary of your own
flags its own values; a value it does not flag counts as personal.

A value can also name its concept in a shared vocabulary, so that another tool can tell
that `legitimate-interest` means Art. 6(1)(f). The shipped document maps its values to
version 2.3 of the W3C Data Privacy Vocabulary (DPV), a community specification rather
than a W3C standard:

```yaml
prefixes:
  dpv: https://w3id.org/dpv#
terms:
  purpose:
    values:
      fraud-detection:
        matches: {exact: dpv:FraudPreventionAndDetection}
```

`exact` and `close` say how near the two are; `broad` says the shared concept is wider
than the value, and `narrow` that it covers part of it. `matches: none` records that
somebody looked and found no concept, as for the shipped `prospect` and `global`. DPV
has no concept for a retention period of a given length, only for a storage duration in
general, and the shipped document lists no purposes, so those are for your own document
to map. The mapping is what `--out record.jsonld` writes the record in, and it changes
no other format (#94).

## The deployer view

`--view deployer` shows the same record per AI use case, answering the questions the
EU AI Act puts to a deployer — an organisation using a model somebody else built. For
each activity whose runs reported a model version, it lists the purpose and legal
basis, the model versions with their run counts, the inputs the latest run read, and
the span of run records in view:

```console
$ qedro ropa demo/lineage-declared --config demo/qedro.yaml --view deployer
  acme.fraud/transactions-scored-daily  (fraud)
    purpose                  fraud-detection
    legal basis              legitimate-interest
    model version            2026-07-fraud-v3    7 runs, 2026-07-20 to 2026-07-26
                             2026-06-fraud-v2   14 runs, 2026-07-06 to 2026-07-19
                             reported in the tags run facet
    ...
```

The view is built from the Art. 30 record object rather than from the events a second
time, so each use case holds the record's own purpose and legal basis, with the same
provenance, and the two views cannot disagree about them. The events supply only what
the Art. 30 record does not carry: the model version per run, and what each run read.
The reasoning behind making this a view of `ropa` rather than a separate command is
recorded on [#7](https://github.com/cordata-tech/qedro/issues/7).

Three limits are stated in every format rather than left to the reader:

- **Art. 26 is context, not a finding.** The inputs a run read are printed as context
  for Art. 26(4), not as a check that input data is relevant and sufficiently
  representative, which the view cannot make. The span of run records is printed as
  context for Art. 26(6), not as a retention policy.
- **Art. 26 is cited with its condition.** The deployer duties apply to high-risk
  systems listed in Annex III from 2 December 2027, cited from the consolidated text
  (CELEX 02024R1689-20260727). Nothing in the events says whether a system is
  high-risk, so the view does not decide it.
- **Retention is the span of run records in view**, not a retention policy, which the
  events do not carry. Art. 26(6) sets a minimum period for logs, and GDPR storage
  limitation pulls the other way for personal data, so the view reports the span and
  resolves neither. A short span does not withhold the mark, because withholding it
  would imply Art. 26(6) applies today.
- **Declared use cases are marked as declared.** Most AI use outside engineering teams
  emits no lineage, for example staff pasting text into a vendor's assistant.
  The view takes declared activities from the Art. 30 record and lists the ones that
  name a `model`; each is shown as `declared, no lineage` and withholds the mark. A
  declared activity with no model, such as a payroll SaaS, stays in the Art. 30
  record and is not an AI use case.

The model version is read from two documented places: the standard OpenLineage `tags`
run facet with key `model_version`, and `step_params.<step>.model_version` in the
`cordata_provenance` facet that `pipeline-runtime` emits. An activity whose runs report
neither is counted in the scope statement and not listed.
