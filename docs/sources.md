# The reader

Worth running on its own before anything else — it tells you whether your lineage is
readable at all:

```console
$ qedro events ./lineage
  1,284 events · 37 jobs · 112 datasets · 14 files                             ∎
  complete 641, start 641, fail 2
```

Point it at a directory of `.json`, `.ndjson` or `.jsonl`. It reads newline-delimited
events, JSON arrays and single objects without being told which, walks nested
directories, and never stops on a bad record — malformed events are counted and
reported rather than thrown.

Or point it at a bucket. An `s3://`, `gs://` or `az://` prefix is read with the same
rules as a directory, using the credentials your environment already has, once the
extra for that cloud is installed — `pipx install 'qedro[s3]'`:

```console
$ qedro events s3://acme-lineage/openlineage/
```

Or point it at a Marquez-compatible API and it reads the same events over HTTP:

```console
$ qedro events https://marquez.internal --since 2026-01-01
  4,102 events · 37 jobs · 112 datasets · 42 pages                             ∎
```

Any spelling of the address works — a bare host, `.../api/v1`, or the full endpoint.
The window is passed to the backend as a query and **applied again to what comes
back**, so a backend that ignores it still produces a correct result rather than a
quietly wider one. Reading stops after 10,000 events, and says so, rather than
returning a prefix of the history that looks like all of it.

The HTTP source is read-only by construction: GET is the only verb the code can
build. If the backend needs a token, it comes from `QEDRO_API_TOKEN` and never from
the command line, where it would land in shell history and in `ps`.

Or point it at a Kafka topic, once `pipx install 'qedro[kafka]'` has added the client
the OpenLineage Python transport itself uses:

```console
$ qedro events kafka://broker:9092/openlineage.events --since 2026-11-01
```

Reading a topic moves nobody's position on it: qedro assigns partitions rather than
joining a consumer group, and never commits an offset. `--since` starts each partition
at the offset the broker's timestamp index gives for that time, and the read stops at
the end the topic had when it began. A topic keeps events only as long as its retention,
so when the window starts before the oldest event it still holds, the record says from
when it holds them and does not claim to be a proof. Authentication and TLS settings
come from `QEDRO_KAFKA_*` variables in librdkafka's own names —
`QEDRO_KAFKA_SECURITY_PROTOCOL=SASL_SSL` is `security.protocol` — and a setting that
would commit or join a group is refused. The client's own logging is off unless
`QEDRO_KAFKA_LOG_LEVEL=7` turns it on; a broker that cannot be reached is named in
qedro's summary either way.

If anything was unusable the tombstone is withheld and the reason goes to stderr:

```console
$ qedro events ./lineage
  1,282 events · 37 jobs · 112 datasets · 14 files
  complete 640, start 641, fail 1
  ! 2 records were not usable OpenLineage events
```

An event time that names no time zone, such as `2026-03-08T02:30:00`, is read as UTC.
OpenLineage asks for a time zone, and a source that leaves it out has not said when the
run happened, so the tombstone is withheld with the number of times qedro read this way:

```console
  ! the source gave no time zone for 3 event times, so qedro assumed UTC for them
```

Every record built from them says the same in its scope statement, and its JSON has the
count as `scope.read.times_without_zone`. If the source meant another time zone, the fix
is in the emitter or the export that wrote the events.

With `--since`, `--until` or `--days`, reading such a time as UTC can also leave out an
event that belongs in the window. An event at `2026-03-07T23:30:00` is before `--since
2026-03-08`, and inside it if the source meant New York time. qedro counts each event it
left out that some time zone, from UTC-12:00 to UTC+14:00, would put inside the window, and
withholds the tombstone:

```console
  ! 1 event without a time zone was left out of the window because qedro assumed UTC, and another time zone could put it inside
```

An event whose `eventTime` is missing or cannot be read, such as `yesterday`, has no place
in a window at all. A window leaves every such event out, and a read without one keeps them
all, although nothing then says when they happened. Both withhold the tombstone:

```console
  ! the event time of 2 events is missing or cannot be read, so they were left out of the window
  ! the event time of 2 events is missing or cannot be read, and they were kept, so when they happened is unknown
```

The JSON has these two counts as `scope.read.times_without_zone_left_out` and
`scope.read.times_unreadable`, zero included, and the scope statement has a row for each one
above zero. Copies of one event count once. When the window leaves nothing to report on and
at least one event was left out for one of these reasons, `qedro ropa`, `qedro quality`,
`qedro events` and `qedro rules` give the reasons and exit with 1, and the first two write no
empty record.

The counts cover the events qedro received. A lineage API that applies the window itself, or
a Kafka topic read from the offset its broker gives for `--since`, can leave such an event out
before qedro sees it, and nothing in the record can say so.

Use `--no-symbol`, or `QEDRO_NO_SYMBOL=1`, where U+220E has no glyph.
