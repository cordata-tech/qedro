# Comparing records and signing them off

## What changed between two records

`qedro diff` compares two JSON records with no database between them — a before and
an after a team keeps in Git. It reports the thing neither document shows on its own:

```console
$ qedro ropa ./lineage --format json --out records/2026-06.json
$ qedro ropa ./lineage --format json --out records/2026-09.json
$ qedro diff records/2026-06.json records/2026-09.json

  acme.fraud/transactions-scored-daily
    purpose       fraud-detection, unchanged
                  evidence lost: emitted facet → mapping file
```

The purpose is the same string in both records, and the claim behind it is not. A
pipeline that stopped emitting its facet still produces a record that reads
correctly; what it stopped producing is the evidence, and only a comparison can say
so. The same applies to a cloud migration: the before-and-after legal asks for is two
records, not a database.

**A diff prints no mark.** ∎ means *this artefact stands on its own evidence*, and a
comparison's evidence is two documents it cannot verify — so it reports each record's
own verdict and none of its own. It also says first whether the two records cover the
same source and window, because a difference in coverage otherwise reads as a
difference in processing.

### As a reviewer's change list

Since 0.48.0, `qedro diff --as changes` prints the same findings grouped by kind,
counted, and in order of consequence, each saying whether it needs a person to approve
the record again ([#43](https://github.com/cordata-tech/qedro/issues/43)):

```console
$ qedro diff records/approved.json records/next.json --as changes
  An approval of approved.json does not cover next.json: all 15 changes need a person to
  look again.

  legal basis changed: 1, needs re-approval
    acme.crm/consent-sync: legal-obligation → nothing (evidence lost: emitted facet →
      not declared)

  evidence lost, value unchanged: 12, all need re-approval
    acme.billing/dunning-weekly: legal basis: legitimate-interest, unchanged (evidence
      lost: emitted facet → mapping file)
    …
  covered, and not among what qedro diff compares: 1
    the verdict or its reasons changed
```

A change needs re-approval when it alters a field a sign-off covers, the list
`qedro sign` hashes: the controller, each activity's job, domain, purpose and legal
basis with what each rests on, its classification with what that rests on, the datasets
it reads and writes, its recipients and security measures, the declared activities, and
the verdict with its reasons. So the list says an approval does not cover the later
record exactly when `qedro status` would say the sign-off covers an earlier version.
Run counts, times, the window and where a dataset is stored are outside it, and so is a
domain that stayed the same while the way it was decided changed, from a mapping rule
to the job's namespace or back. A sign-off also covers fields `qedro diff` does not compare, such as
the controller, the verdict and whether the vocabulary recognises a value; a change to
one of those is listed on its own lines.

The JSON (`--format json`) gives each kind with its count and its changes, each with
`needs_reapproval`, and `reapproval` with whether the earlier record's approval covers
the later one, the sentence the text prints (`says`) and the rule in words;
`--out changes.xlsx` gives a sheet with a row per
change that filters on either. A register has no sign-off, so `--as changes` compares
two Art. 30 records only.

### Or a register against the record

Hand one side a register instead of a record and the same command reports where the
two disagree — which is the AI governance programme's spreadsheet checked against what
the pipelines actually did:

```console
$ qedro diff demo/register.yaml record.json

  acme.crm/customers-curated  — crm-enrichment, Customer Platform, S. Okafor
    purpose       register: marketing · record: customer-administration
                  the register contradicts the evidence
```

Which side rests on evidence is the finding. A register contradicting an emitted facet
means the register is wrong or the pipeline is doing something nobody wrote down; two
hand-maintained documents disagreeing means somebody has to decide; and a register
naming a model no run ever reported is a claim nothing can check. Every finding carries
the owner of the register row, because a report whose reader has to go and ask around
for that has done half the job.

A field the register does not carry is not a disagreement — a register is a partial
document by nature, and reporting everything it omits would bury the findings that
matter. See [`docs/evidence/register-drift.md`](evidence/register-drift.md) for
the whole thing, captured from a real run.

## Signing a record off

A record of processing activities is the controller's document, and a person signs it.
`qedro sign` keeps who accepted which version, and when, in a file beside the record's
JSON:

```console
$ qedro ropa ./lineage --out record.json
$ qedro sign record.json --as "Max Mustermann" --state "for sign-off"
  record.json: waiting for sign-off, requested by Max Mustermann on 2026-11-17
$ qedro sign record.json --as "Erika Mustermann" --state approved --note "reviewed with the data team"
  record.json: approved by Erika Mustermann on 2026-11-17, prepared by Max Mustermann on 2026-11-17 — reviewed with the data team
$ qedro status .
  record.json  ropa        mark earned    approved by Erika Mustermann on 2026-11-17, prepared by Max Mustermann on 2026-11-17 — reviewed with the data team
```

The states are *draft*, *for sign-off*, *approved* and *published*, one step forward at
a time or back to draft, and `record.signoff.json` is only ever added to. Each entry
names the SHA-256 of what the record *states*: the controller, each activity's purpose,
legal basis, categories, recipients and the datasets it reads and writes, and the
verdict with its reasons. Run counts, timestamps, the window, the qedro version and
display fields are left out, so a record rebuilt tomorrow over new runs of the same
pipelines, or by a newer qedro, is still covered, while one that states anything
different is not: `qedro status` then reports it as not signed off, naming the earlier
sign-off. The covered fields are an explicit list per projection with a version, which
each entry records, so an upgrade never reopens an approval by accident. Kept in Git,
the file's history is the audit trail.

`--signoff record.signoff.json` on any projection prints where the record it builds
stands, under the verdict, in every format. **A sign-off is a person's acceptance of
the record, not evidence:** it never earns or withholds the mark, and every format says
so beside it.

### Four eyes: a second person approves

The person who sends a version for sign-off is its preparer, and `qedro sign --state
approved` refuses when the approver's name is the preparer's, in a sentence naming
both. Names are compared ignoring case and spacing. Every format prints both names
beside the verdict, and the JSON carries `prepared_by`, `approved_by` and
`second_person`. A team where one person does both says so once, where the records
live:

```yaml
# qedro.yaml
signoff:
  four_eyes: false
```

The approval then stands and says *with no second person: Erika Mustermann also
prepared it*, and `qedro status` counts such approvals, in its text and as
`approved_without_second_person` in its JSON. Approvals made before 0.25 are read the
same way, so one where a single person did both is counted rather than hidden.

What this can prove is limited by where the names come from. `--as` is whatever the
person running the command types, so four eyes on names alone catches a mistake — the
preparer approving their own record out of habit — and does not stop someone typing a
colleague's name. Signing each entry with the signer's own key, below, closes that gap;
an identity provider that identifies people by login is a separate question, for
[#19](https://github.com/cordata-tech/qedro/issues/19).

### Signing each entry with your own key

Since 0.46.0, `qedro sign --key` has OpenSSH's `ssh-keygen` sign the entry, so the
sign-off file carries a signature only the holder of the key could make, which anyone
can check without Git or a forge (#72):

```console
$ qedro sign record.json --as "Erika Mustermann" --state approved --key ~/.ssh/id_ed25519.pub
  record.json: approved by Erika Mustermann on 2026-12-15, prepared by Max Mustermann on 2026-12-15; signature verified for erika@acme.example
  signed with SHA256:…
```

`--key` takes a private key file, or the public half of a key held in your ssh-agent, as
`git` takes one for signing commits. The key stays with ssh-keygen and the agent: qedro
hands ssh-keygen the entry and keeps the signature it returns, with the key's
fingerprint. The signature is made over the entry's own fields — the record's hash,
the state, the name, the time, the note and the coverage — in the namespace
`qedro-signoff`, so editing any of them afterwards breaks it, and a signature made with
the same key for a Git commit cannot pass for a sign-off. What the record states is
covered through its hash, as for an unsigned entry, so signing reopens no approval.

Signatures are checked against an *allowed-signers* file in OpenSSH's own format, the
one `git` uses for SSH signatures, which maps each person's identity to the keys that may
sign for them, and against a revocation list. `qedro.yaml` names both, relative to
itself:

```yaml
signoff:
  allowed_signers: keys/allowed_signers
  revoked: keys/revoked
```

```text
# keys/allowed_signers
erika@acme.example namespaces="qedro-signoff" ssh-ed25519 AAAAC3Nza…
max@acme.example namespaces="qedro-signoff",valid-before="20270101" ssh-ed25519 AAAAC3Nza…
```

Every format that shows a sign-off, and `qedro status`, then says for each entry
whether its signature is *verified*, naming the identity the file gives the key, *does
not verify*, with ssh-keygen's reason, or was *not checked*, because ssh-keygen is not
installed or no allowed-signers file is set; the JSON carries `signature`,
`approved_signature` and `prepared_signature`, each with `state`, `signer` and `reason`.
An entry with no signature says *not signed with a key* once a file is set. A signature
that does not verify is reported and never stops a record being shown: a sign-off is a
person's acceptance, not evidence, whether it is signed or not.

**Four eyes goes by key** where the entries are signed. `qedro sign --state approved`
refuses an approval signed with the key the request for sign-off was signed with, and,
with an allowed-signers file, one signed by a key the file gives the requester's
identity, whatever names were typed. Where both entries verify, *second person* compares
the verified signers rather than the typed names.

**Retiring a key is not revoking it.** Each entry is checked as of its own time, so a key
retired with `valid-before` in the allowed-signers file still verifies the approvals made
before that date, and a person who leaves does not reopen their approvals. A key listed in
the revocation file, OpenSSH's KRL or a file of public keys, fails for every entry it
signed, before and after; use it for a key that may be in someone else's hands.

Checking as of the entry's own time trusts the time written in the entry, so a retired
key that is still held could sign an entry dated before its retirement. The signed Git
commit that added the entry is the check on when it was added, and with signed entries
and signed commits the sign-off file's history says both who approved and when.

### Approving only the fields that need a person

Since 0.54.0. A record-level approval vouches for every field equally, although a
purpose read from the `processing` facet a job emitted is the pipeline's own statement
and a purpose from the mapping file is somebody's assertion. `qedro sign --field`
approves the asserted fields one at a time, so a reviewer's name ends up only beside
what they actually checked. A field is *flagged* when its value came from the mapping
file, from a declared activity, from nobody (absent), or when it names a value the
vocabulary does not define; every other field is *evidenced*. Each field is named as
`<activity>:<item>`, where the item is `purpose`, `legal_basis`, `recipients`,
`security_measures` or a classification such as `data_category=financial`:

```console
$ qedro sign record.json --as "Erika Mustermann" \
    --field acme.billing/dunning-weekly:purpose \
    --field acme.billing/dunning-weekly:legal_basis --note "checked with billing"
  approved acme.billing/dunning-weekly:purpose
  approved acme.billing/dunning-weekly:legal_basis
  record.json: 36 flagged fields: 2 approved by Erika Mustermann, 34 not yet approved; 39 evidenced fields, not reviewed
  an approval records who accepted an assertion; it does not make it evidence and does not change the verdict
```

`--field all` approves every flagged field that has no approval standing for its current
value, and an evidenced field is refused, since nobody was asked to check it. Each
approval holds the SHA-256 of its own field's value and provenance, and lapses only
when that field changes: rebuild the record with a different purpose for one job and
only that job's purpose goes back to *not yet approved*, saying that the approval on
file is for an earlier value, while every other approval stands. Four eyes applies as
it does to a record: whoever sent this version for sign-off cannot approve its fields,
by name or, with `--key`, by key.

The approvals live in `record.signoff.json` beside the record-level entries, under
`fields`, and never change what those entries cover, so adding one reopens no approval.
`--signoff` on `qedro ropa` prints every flagged field with who approved it, or that it
is not yet approved, in every format. The JSON's `field_review` lists every field,
evidenced ones included, with its `state`, and the workbook gives them a sheet of their
own. **Approving a field does not make it evidence:** it keeps the provenance it had,
and approving every flagged field leaves `complete`, the reasons and the mark exactly
as they were.

### Keeping what an approved record was built from

A sign-off names the hash of what the record states, which shows the record has not
changed since, but lineage backends expire old events, so a year later the record could
not be built again as it stood. Since 0.47.0, `qedro sign --state approved --freeze
SOURCE` keeps what it was built from beside it
([#53](https://github.com/cordata-tech/qedro/issues/53)):

```console
$ qedro sign record.json --as "Erika Mustermann" --state approved --config qedro.yaml \
    --freeze ./lineage --activities activities.yaml
  record.json: approved by Erika Mustermann on 2026-12-16, prepared by Max Mustermann on 2026-12-16
  froze 218 events and 2 input files it was built from in record.snapshots/b5f47d6347675e62
  wrote record.signoff.json
```

The freeze reads `SOURCE` again over the window the record states, builds the record
again from those events with the same configuration, vocabulary, declared activities
and tag exports, and goes ahead only when two things hold. The rebuilt record states the
same as the one being approved, by the hash a sign-off makes, and the source gives at least
as many events as the record counts in `scope.read.events`, or in `scope.events` when a
version before 0.26.0 wrote it. The number is compared because the hash covers none:
without one of several runs of a job, a record can state the same.
When the backend has expired events, or received late ones that change what the record
states, the freeze is refused, naming the activities that differ or both numbers, and
neither the approval nor a snapshot is written. Except in the first case listed below, the
freeze is also refused for a record that 0.58.2 or earlier wrote from events [whose time is
unclear](sources.md), because qedro now counts them: build that record again and have it
approved again. Pass `--vocabulary`, `--activities` and `--tags` as they were given to
`qedro ropa`; the configuration is found as `qedro ropa` finds it.

The freeze compares the number of events and not the events themselves. It can therefore go
ahead without an event of the record when at least as many late events in the window make up
the number and the record still states the same. The snapshot then holds the late events and
lacks that one. This can happen with an event the source has lost, and in two cases with an
event the source still holds, because the freeze first asks a lineage API or a Kafka topic
for the window the record states:

- **A record that 0.58.2 or earlier wrote without a window, from events of which one has a
  time that is missing or cannot be read.** An API that applies the window itself holds that
  event back, and so does a topic whose broker stamped it before the window's start.
- **A record of any version, built without `--since`, from a topic whose broker stamped an
  event before the window's start.** The window of such a record starts at the time of its
  first event, and the topic holds back what its broker stamped earlier.

The snapshot is a directory, `record.snapshots/<id>/`, holding the events as the
source held them in `events.ndjson`, a copy of each document the build read, and
`manifest.json`, which gives each file's SHA-256, the source as it was named, and the
window. The approval's entry in the sign-off file names the manifest and its SHA-256,
and an entry signed with `--key` signs that hash too, so a snapshot changed afterwards
no longer matches its approval.

`qedro reproduce` builds the record again from the snapshot the latest freezing
approval made, after checking every file in it against the manifest, and says whether
the rebuilt record states what the approval covers:

```console
$ qedro reproduce record.json --out rebuilt.json
  record.json: rebuilt from 218 events in record.snapshots/b5f47d6347675e62, it states what the approval by Erika Mustermann on 2026-12-16 covers
```

It exits 1 when the rebuilt record states something else, and names any file in the
snapshot that changed since the freeze. *States the same* means the same hash over the
fields a sign-off covers, not the same file byte for byte: a record also names the paths
it read, in `scope.source` and in the file and line an explanation cites, and the
rebuild reads the snapshot's copies. A read can also fall short in ways no event
records: records that were not usable events, files it could not read, a read stopped at
the event limit, a Kafka topic whose retention had deleted the start of the window, events
the window left out because [their time is unclear](sources.md). Each of those withholds
the mark, so the manifest states them and a rebuild adds them to its own read, which gives
it the same reasons.

A snapshot frozen by 0.58.2 or earlier can lack events the record was built from, because
the freeze did not compare their number. It can lack events the source had lost since, which
`qedro reproduce` does not say. For a record built without a window it can also lack the events
whose time is missing or cannot be read. Such a snapshot has no count of the events with an
unclear time, and `qedro reproduce` prints a line saying so. It gives the record as it was
approved, with `null` for `times_unreadable` and `times_without_zone_left_out` in
`scope.read`.

**A snapshot copies the events, and events can carry personal data** in their facets:
dataset and column names, SQL, sometimes values. A snapshot is written only when the
person approving asks for one, only beside the record, and its manifest lists every file
in it. Decide where snapshots are kept, who can read them and for how long as you would
for the lineage backend itself, and keep them out of a repository that is more widely
readable than the backend. Only the Art. 30 record and its deployer view can be frozen
so far; the other projections take arguments a record does not state, such as the
dataset a provenance chain starts from.

### The runs behind one activity

An auditor who reads an activity in the record may ask to see the runs it rests on.
Since 0.47.0, `qedro events --for` picks one job's events out of a source, named as the
record names the activity, `namespace/name`, or by its name alone when only one job has
it:

```console
$ qedro events ./lineage --for acme.billing/invoices-nightly
  acme.billing/invoices-nightly: 42 events from 21 runs, of 218 events read
    8bb31152-9a93-5e0d-bdea-1eae46f8791d  2026-07-06T04:00:00+00:00 to 2026-07-06T04:06:00+00:00  complete, 2 events
    …
```

With `--out invoices.ndjson` it writes those events as the source held them, one a line,
earliest first, and with `--out invoices.xlsx` a workbook with a sheet of the runs and a
sheet of every event, its time, type, run, inputs, outputs and producer. A frozen
snapshot's `events.ndjson` is a source like any other, so the runs behind an approved
record can be shown after the backend has expired them. The export holds only the job's
own events: the orchestrator run that started each run, such as an Airflow DAG run, is
named in the workbook's *Started by* column and is exported by asking for its job. What
the read could not use, such as records that were not events, is said beside the runs
and at the top of the workbook, as it is for a record.

### Whether a signed record still describes what runs

A signed record describes the pipelines on the day it was signed. `qedro status
--against` builds a fresh record from the lineage, as `qedro ropa` would, and compares
every signed Art. 30 record with it, one activity at a time
([#42](https://github.com/cordata-tech/qedro/issues/42)):

```console
$ qedro status records --against ./lineage --config qedro.yaml
  fraud.json  approved by Max Muster on 2026-11-19
    stale       acme.billing/dunning-weekly
                  purpose: debt-collection, unchanged — evidence lost: emitted facet → mapping file
    new         payroll-run
    up to date  acme.billing/invoices-nightly, acme.crm/consent-sync, …

  1 signed record: 6 up to date, 1 stale, 1 new, 0 blocked
```

*Stale* means something the record states has changed since it was signed, and names
it, including a value that is the same string resting on weaker evidence. *New* is an
activity the fresh run has and the signed record does not. A job that only ran again
is up to date: the comparison is `qedro diff`'s, over what a record states, never its
run counts or timestamps. *Blocked* means no comparison could be made, and the reason
is always printed: a fresh run that read no events blocks every signed record rather
than reading as a platform where every job stopped. A fresh run over a different source
or window says so above its findings, since an activity missing from one may never
have been in it.

Since 0.48.0, below the states, each record says whether its approval still covers the
fresh run, by the same rule as `qedro diff --as changes`: the fields a sign-off covers
([#97](https://github.com/cordata-tech/qedro/issues/97)). The two answers differ in both
directions. Every activity can be up to date while the approval no longer covers the
record, because a sign-off also covers fields outside the activities, such as the
verdict and its reasons, which a domain added to `qedro.yaml` that produced no lineage
changes:

```console
  fraud.json  approved by Erika Mustermann on 2026-11-19, prepared by Max Mustermann on 2026-11-19
    up to date  acme.billing/dunning-weekly, acme.billing/invoices-nightly, …
    outside the activities: the verdict or its reasons changed
    An approval of fraud.json does not cover the fresh run: 1 change of 1 needs a
    person to look again.
```

And an activity can be stale while the approval still covers it, when the only change is
how a domain that stayed the same was decided, from a mapping rule to the job's
namespace; the record then says *the approval still covers the fresh run*. The summary
counts the records no longer covered by their approval, and `--regenerate` sends such a
record for sign-off again even when no activity is stale, naming the covered change in
the entry's note.

Under each change, a `why:` line gives its cause as far as the fresh run's events and
files show it ([#49](https://github.com/cordata-tech/qedro/issues/49)):

```console
    stale       acme.fraud/transactions-scored-daily
                  purpose: fraud-detection → chargeback-handling
                    why: first emitted as chargeback-handling by run 3c9e1f20 on 2026-11-18,
                         at commit 4f2a9c1e8b7d of https://github.com/acme/pipelines/jobs/scored.py
    stale       acme.billing/dunning-weekly
                  purpose: debt-collection, unchanged — evidence lost: emitted facet → mapping file
                    why: no run in the window emitted a purpose; now supplied by the rule
                         `acme.billing/dunning-*` in qedro.yaml line 72
```

[`demo/README.md`](../demo/README.md#a-fourth-week-after-a-sign-off) runs the same
against the demo's fourth week, where a new job and a purpose declared for the first
time give most of the causes below.

The fresh run usually reads the whole source, the events from before the signing
included, so the end of the signed record's window is a boundary: what each job did up
to it, and what it did after. The causes qedro names against it:

- **A value a job emits:** the first run after the sign-off that emitted it, with the
  commit its `sourceCodeLocation` names, and the job's last run before the sign-off with
  the commit it ran at.
- **A value from the mapping file:** the rule now supplying it, with its file and line.
  Where `qedro.yaml` is in Git, also the commit that last changed the rule — its pattern
  and the fields under it — with its author, date and message, read with `git log`.
  Where it is not in a repository, has uncommitted changes, or Git is not installed, the
  cause says so.
- **A classification:** the run whose event first tagged a dataset the activity touches
  with the new value, naming the job when it is another one, such as a catalog sync.
- **A dataset newly read:** the first run that read it, and the chain of jobs that
  produce it, nearest first. Each level shows the producing job before → after the
  sign-off: the commit it ran at and the inputs it gained or lost, or that it has no run
  before the sign-off in the events. The walk goes on through what changed at each level,
  stops where nothing did, and is cut at eight jobs.
- **A new activity, or a dataset newly written:** the first run after the sign-off.
- **A declared activity:** the activities document, which no event can date.

Where a job has no run before the sign-off in the events, the cause says the change may
be older than what the events show. A value gone with nothing supplying it is reported as
stopped, and anything else as unattributed with the reason; nothing is guessed. Reading
`git log` is the only thing qedro runs besides itself, in the mapping file's own
repository, with the settings that would let a repository run a program switched off.

`--regenerate --as NAME` turns the stale and new activities into a version to review
([#55](https://github.com/cordata-tech/qedro/issues/55)): for each signed record that
changed, it writes the fresh record beside it as `record.next.json` and adds a *for
sign-off* entry for that version, by NAME, naming what changed. The signed record and
its entries are left exactly as they were. `record.next.json` shares the record's
sign-off file, so `qedro sign record.next.json --state approved` adds to the same
history, and replacing `record.json` with it afterwards keeps the approval:

```console
$ qedro status records --against ./lineage --config qedro.yaml --regenerate --as "Laszlo"
  ...
    wrote fraud.next.json, sent for sign-off by Laszlo
$ qedro sign records/fraud.next.json --as "Erika Mustermann" --state approved
```

Since 0.55.0 a record's JSON says what it is and, when it is written to a file, which
version it is ([#99](https://github.com/cordata-tech/qedro/issues/99)), so a reader
such as a console need not work either out from the file name. `record.title` names it
in words, the same line its text output starts with followed by the days its evidence
is from: *Record of processing activities — ACME Finanz GmbH, 2026-07-06 to
2026-07-26*. The PDF and the workbook open with the same title and carry it as their
document title, so a printed record or one in an auditor's file list can be matched
with the JSON ([#101](https://github.com/cordata-tech/qedro/issues/101)).
`record.replaces` is the file a regenerated version would replace,
`fraud.json` in `fraud.next.json`, and `null` in the record itself; a record printed
rather than written leaves it out, since only the file says which version it is. Both
sit outside what a sign-off covers, so they reopen no approval, and the next version
of a record built from the same events is still covered by that record's approval.

`--format json --out records/status.json` writes the same as a document: each record,
its verdict and sign-off, and with `--against` each activity's state and what changed,
in the words the text uses, for a reader such as a console that shows which signed
records have gone stale. Each change carries `needs_reapproval`, each record's `check`
carries `reapproval` (`covered`, `needed`, `of`, `other_covered_changes`, and `says`,
the sentence the text prints; or `null` where no comparison could be made), and the document's `not_covered` counts the records
whose approval no longer covers the fresh run.

The document also lists everything in the directory, whatever its kind, so a reader
that cannot list a directory itself, such as the console in a browser, can find each
file from it: `documents` names every JSON document qedro wrote there, with its
projection and view and the other formats of it beside it under the same name, and
`passed_over` every JSON file that is not one, with the reason. Both are the same with
`--against`, which compares only the Art. 30 records.

### When a signed record is due for review

Since 0.50.0, `qedro status` lists review items below the records
([#52](https://github.com/cordata-tech/qedro/issues/52)): approvals whose review date has
passed or is near, and, with `--against`, changes in what runs that are worth a review
before the next cycle. Each item is *overdue*, *upcoming* or *open*, and names the
trigger that opened it:

```console
$ qedro status records --against demo/lineage-later --config demo/qedro.yaml
  ...
  review, as of 2027-01-12: 1 overdue, 0 upcoming, 3 open
    overdue   fraud.json  the approval is due for review
              due on 2027-01-10, set when it was approved
    open      fraud.json  a dataset classified as personal data that the signed record does not mention
              warehouse/fraud_curated.device_profiles, read or written by
              acme.fraud/device-profiles-daily, acme.fraud/transactions-scored-daily
    open      fraud.json  a job the signed record does not have reads data it classifies as personal
              acme.fraud/device-profiles-daily reads warehouse/fraud_raw.transactions
    open      fraud.json  the signed record no longer describes what runs
              stale: acme.fraud/transactions-scored-daily; new:
              acme.fraud/device-profiles-daily
```

An approval's review date is the one its approver set, or else one counted from a cycle
in `qedro.yaml`:

```console
$ qedro sign records/fraud.json --as "Erika Mustermann" --state approved --review-by 2027-06-30
```

```yaml
# qedro.yaml
signoff:
  review_every: 6 months     # from the day of each approval that set no date of its own
  review_horizon: 30 days    # how far ahead a date is listed as upcoming; 30 days unless set
```

`--review-by` is kept in the approval's entry, and an entry signed with `--key` signs it
too, so the date cannot be moved afterwards without the signature failing. It is outside
the fields a sign-off covers, so setting one reopens no approval. The cycle is read each
time `qedro status` runs, so changing it moves every date an approver did not set.
Lengths are written in days, weeks, months or years; six months after 31 August is the
last day of February. A date is listed as upcoming from the horizon until the day itself,
and as overdue from the next day. A record sent back to draft after its approval has no
review date, since the approval no longer stands.

The four triggers qedro ships are a document, `src/qedro/triggers/review.yaml`, loaded
when the command runs, as the field checks are:

| Trigger | Opens an item when | Needs `--against` |
|---|---|---|
| `review-date` | the approval's review date has passed, or falls within the horizon | no |
| `personal-data-unmentioned` | the fresh run classifies a dataset as personal data, and the signed record does not mention that dataset | yes |
| `new-reader` | a job the signed record does not have reads a dataset the signed record classifies as personal data | yes |
| `changed` | an activity is stale or new, or the approval no longer covers the fresh run | yes |

Personal data means what it means everywhere in qedro: a classification answering
Art. 30(1)(c), the categories of data subjects and of personal data, that the vocabulary
does not flag `personal: false`. A dataset nobody classified does not count, so a new job
reading only unclassified data opens a `changed` item and no `new-reader` one.
`signoff: {review_triggers: path}` names a document of the organisation's own, which
replaces the shipped one whole; leaving a trigger out of it means no item of that kind,
and its `says` is the wording the list prints. Without `--against`, or when the fresh run
cannot be built, the command says which triggers were not applied rather than listing
nothing for them.

A trigger opens an item and changes nothing else: the verdict, the mark and the sign-off
stay as they were, and the command writes no file and sends no message. It works the
items out from the files and the events each time it runs, so a reminder is for whatever
runs `qedro status` on a schedule, such as CI or cron, to deliver. `--fail-on-overdue` makes the command exit 1
when an item is overdue, so a scheduled CI job fails on it; without the flag the exit
status is unchanged. `--as-of 2027-01-12` counts overdue and upcoming from that day
instead of today.

With `--format json`, the document gains `review`: `as_of`, the day overdue and upcoming
were counted from, or `null` when no review date applies and `--as-of` was not given, so
a directory without review dates writes the same document every day; the trigger document's
`name` and `origin`, the cycle as `every` and the `horizon`, `counts` per status, and
`items`, each with `record`, `trigger`, `rule`, `status`, `says`, `found` and `due`
(`null` for an open item). `not_compared` is the sentence saying which triggers were not
applied, or `null`. Each record's `signoff` gains `review_by`: the `date`, `from` either
`approval` or `cycle`, and `says`, or `null` when no date applies.

## Handing an auditor the records for one scope

Since 0.53.0, `qedro pack` collects what a records directory already holds for one
domain, one group of jobs or one AI use case into a single ZIP, so the auditor receives
the records a person signed, and a manifest that lets them check the files belong
together and are unchanged:

```bash
qedro pack records/ --domain billing --out billing-evidence.zip
qedro pack records/ --jobs "acme.crm/*" --out crm-jobs.zip
qedro pack records/ --use-case acme.fraud/transactions-scored-daily --out fraud-ai.zip
qedro pack records/ --out everything.zip
```

It reads the directory the way `qedro status` does and rebuilds nothing, because a record
rebuilt from lineage would be a new draft rather than the one that was approved. A record
goes into the pack with the files rendered beside it under the same name (`.pdf`, `.xlsx`,
`.md`, `.txt`) and its `.signoff.json`. Which records go in follows from what each says:

- an Art. 30 record or a deployer view, when the scope covers at least one of its
  activities or use cases. It goes in whole, byte for byte as it was signed, even when the
  scope covers only some of its activities, and the manifest lists the ones it covers;
- an assertion history, when it holds a dataset one of those activities reads or writes,
  or, for `--domain`, a dataset of that domain;
- a provenance chain, when its dataset is one those activities write;
- an erasure record, when its dataset or one of its descendants is one they touch;
- a comparison, when one of the two records it compares is in the pack.

`--jobs` matches a pattern the way a rule in `qedro.yaml` does, against `namespace/name`
first and then the bare name. `--use-case` takes a job as a deployer view lists it, and a
job that no deployer view in the directory lists is refused with the ones that are.

`MANIFEST.json`, at the top of the archive, states the pack's scope (which records the
directory holds that the scope left out, and how many JSON files it passed over as not
records qedro wrote) and lists each record with its own verdict, the reasons it gives, where
its sign-off stands and what the scope covers in it, then every file with its SHA-256 and
size. `README.pdf` is the same summary on one page, with one row per record; without the
`pdf` extra it is `README.md`. Neither says whether the pack as a whole is complete: the
pack has no mark of its own, because a pack of records that each earned the mark is still
only as complete as the directory it was drawn from, and a record missing from that
directory leaves no trace in it.

The same directory gives the same archive byte for byte: entries are stored in path order,
uncompressed, with a fixed date, so two packs of unchanged records compare equal.
