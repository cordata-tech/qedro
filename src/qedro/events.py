"""The OpenLineage event model, as much of it as the projections need.

Deliberately shallow. OpenLineage is an open spec with a long tail of facets,
and every emitter — dbt, Airflow, Spark, Flink, Dagster, this project's own
reference runtime — populates a different subset of it. Modelling every facet
would mean tracking all of them forever and breaking whenever one moves.

So the core fields are typed, because every emitter produces them and the
projections index on them, and **facets are kept as raw dictionaries**. A
projection that wants ``processing`` asks for it and copes with its absence;
a facet nobody has written a projection for still arrives intact.

The other rule here is that parsing never raises on bad input. A directory of
production lineage will contain events from emitters that disagree with the
spec, and a run that dies on the first of them is useless. Malformed events
are skipped and counted, and the count reaches the summary — see
:mod:`qedro.mark` for why that matters more than it sounds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

#: Event types the spec defines. Anything else is passed through rather than
#: rejected: the spec has gained types before and will again, and a reader
#: that refuses unknown ones dies on somebody else's upgrade.
KNOWN_EVENT_TYPES = frozenset({"START", "RUNNING", "COMPLETE", "ABORT", "FAIL", "OTHER"})


@dataclass(frozen=True)
class Tag:
    """One entry of the standard `tags` dataset facet (spec 1-0-0).

    `key` and `value` are required by the spec; `source` says what put it there
    and `field` names a column when the tag is about one rather than about the
    whole dataset. See cordata-tech/qedro#13.
    """

    key: str
    value: str
    source: str = ""
    field: str = ""

    @property
    def column(self) -> bool:
        return bool(self.field)


@dataclass(frozen=True)
class Dataset:
    """One side of a job's edge — an input or an output.

    Two kinds of facet, kept apart because they answer different questions.
    ``facets`` describes the dataset itself and is true whoever is looking:
    its schema, where it lives. ``input_facets`` and ``output_facets`` describe
    **this run's use of it** — what one job asserted about it on one day.

    Merging them would be convenient and wrong. *This table has a unique
    `tx_id`* is a property of the table; *the run on the 14th checked that
    `tx_id` was unique and it held* is an event. The second is evidence and
    the first is a claim, which is the distinction the whole project turns on.
    """

    namespace: str
    name: str
    facets: Mapping[str, Any] = field(default_factory=dict)
    input_facets: Mapping[str, Any] = field(default_factory=dict)
    output_facets: Mapping[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Stable identity across events. Namespace matters: two warehouses
        can hold a `customer` table and they are not the same dataset.

        Namespace and name joined with `/`, which for most platforms in the
        OpenLineage naming conventions is already a URI: `s3://bucket` and
        `key`, `postgres://host:5432` and `db.schema.table`. Two cases would
        otherwise print a double slash (cordata-tech/qedro#23):

        - a name that is an absolute path, as the conventions give for the
          local file system and HDFS, is joined without a second `/`;
        - the bare namespace `file`, which the Airflow provider and the Spark
          integration emit instead of the spec's `file://{host}`, is written
          `file://`, the same namespace with an empty host.

        Where the event names the dataset's catalog table, in the standard
        `symlinks` facet, the key is that table and not where it is stored
        (#67): OpenLineage's Spark integration on Databricks names a Unity
        Catalog table by its storage path, `s3://<bucket>` and a path ending in
        the table's UUID, and its own name only in `symlinks`. Keyed by storage,
        the same table would also appear under the staging location a `CREATE OR
        REPLACE` writes first. `location` keeps where it is stored.

        A Unity Catalog table has one key however an emitter spells its
        namespace (#79): `unity-catalog` from that Spark integration,
        `databricks://<workspace host>` from `dbt-ol`, and `unitycatalog://<host>`
        from the OpenLineage naming conventions all become `unity-catalog`, so a
        table a notebook and a dbt model both write is one dataset.

        A Snowflake table has one key whatever case it is named in (#85): `dbt-ol`
        writes the database as the profile spells it and the schema and table as dbt
        does, `ACME_PROBE.acme.orders`, where Snowflake stores and returns
        `ACME_PROBE.ACME.ORDERS`. The key takes Snowflake's own rule (`snowflake`).
        """
        namespace, name = self.table or (self.namespace, self.name)
        namespace, name = snowflake(namespace, name)
        return _joined(_unity_catalog(namespace, name), name)

    @property
    def location(self) -> str:
        """Where the dataset is stored, as the event named it."""
        return _joined(self.namespace, self.name)

    @property
    def table(self) -> tuple[str, str] | None:
        """The catalog table the `symlinks` facet names, as namespace and name.

        The first identifier of type `TABLE`; one of another type, such as
        `LOCATION`, says where the data sits rather than what it is called. A
        facet that is not the shape the spec gives is passed over, not raised on.
        """
        identifiers = (self.facet("symlinks") or {}).get("identifiers")
        if not isinstance(identifiers, list):
            return None
        for identifier in identifiers:
            if not isinstance(identifier, Mapping):
                continue
            namespace, name = identifier.get("namespace"), identifier.get("name")
            if (
                str(identifier.get("type", "")).upper() == "TABLE"
                and isinstance(namespace, str)
                and namespace
                and isinstance(name, str)
                and name
            ):
                return namespace, name
        return None

    @property
    def legacy_key(self) -> str:
        """The key as it was before #23, so a note of it still resolves."""
        return f"{self.namespace}/{self.name}"

    def facet(self, name: str) -> Mapping[str, Any] | None:
        """A facet of the dataset itself."""
        return _facet(self.facets, name)

    def run_facet(self, name: str) -> Mapping[str, Any] | None:
        """A facet of this run's use of the dataset.

        Only one of the two sides is ever populated for a given dataset — it
        arrived as an input or as an output — so this asks both rather than
        making every caller know which.
        """
        found = _facet(self.input_facets, name)
        return found if found is not None else _facet(self.output_facets, name)

    def tags(self) -> tuple[Tag, ...]:
        """Classification from the standard `tags` dataset facet, or empty.

        Empty means *nothing reported it*, never *nothing applies*: no
        integration emitted this facet as of openlineage 1.53.0, so most real
        lineage carries none and a projection has to say so rather than read
        silence as an answer.

        Entries without both `key` and `value` are dropped: the spec requires
        both, and a tag missing either cannot be resolved against a vocabulary.
        Dropped rather than raised on, like everything else in this module.
        """
        raw = (self.facet("tags") or {}).get("tags")
        if not isinstance(raw, list):
            return ()
        out = []
        for entry in raw:
            if not isinstance(entry, Mapping):
                continue
            key, value = entry.get("key"), entry.get("value")
            if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
                continue
            out.append(
                Tag(
                    key=key,
                    value=value,
                    source=entry["source"] if isinstance(entry.get("source"), str) else "",
                    field=entry["field"] if isinstance(entry.get("field"), str) else "",
                )
            )
        return tuple(out)

    def field_names(self) -> list[str]:
        """Column names from the standard schema facet, or empty.

        Empty means *not reported*, never *no columns* — the distinction
        matters to a projection deciding whether it can claim completeness.
        """
        fields = self.facets.get("schema", {}).get("fields", [])
        return [f["name"] for f in fields if isinstance(f, dict) and "name" in f]


@dataclass(frozen=True)
class Job:
    namespace: str
    name: str
    facets: Mapping[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.namespace}/{self.name}"


@dataclass(frozen=True)
class Run:
    run_id: str
    facets: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Event:
    """One OpenLineage RunEvent.

    ``event_time`` is a :class:`datetime` when it parsed and ``None`` when it
    did not. Emitters disagree about timezone suffixes and fractional seconds,
    and a projection filtering by date would rather see None and say so than
    receive a silently wrong instant.

    It always has a time zone, so any two can be compared and neither depends on
    the computer's own. The spec asks for one; where the source left it out the
    time is read as UTC and ``zone_assumed`` says so, which the read counts
    (#111). ``raw`` keeps the time as it was emitted.
    """

    event_type: str
    event_time: datetime | None
    run: Run
    job: Job
    inputs: tuple[Dataset, ...] = ()
    outputs: tuple[Dataset, ...] = ()
    producer: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)
    zone_assumed: bool = False

    @property
    def datasets(self) -> tuple[Dataset, ...]:
        return self.inputs + self.outputs

    def job_facet(self, name: str) -> Mapping[str, Any] | None:
        return _facet(self.job.facets, name)

    def run_facet(self, name: str) -> Mapping[str, Any] | None:
        return _facet(self.run.facets, name)


def _joined(namespace: str, name: str) -> str:
    """A dataset's namespace and name as one key, as `Dataset.key` describes."""
    namespace = "file://" if namespace == "file" else namespace
    if name.startswith("/"):
        return f"{namespace}{name}"
    return f"{namespace}/{name}"


#: How emitters spell a Unity Catalog namespace: the Spark integration's
#: `unity-catalog`, `dbt-ol`'s `databricks://<host>`, and the naming conventions'
#: `unitycatalog://<host>`.
_UNITY_CATALOG = ("unity-catalog", "databricks://", "unitycatalog://")

#: Catalogs in those namespaces that are not Unity Catalog: the workspace's own
#: Hive metastore, under its two names. Its tables belong to one workspace, so the
#: host is part of what names them and they keep their namespace.
_WORKSPACE_LOCAL = ("hive_metastore", "spark_catalog")


def _unity_catalog(namespace: str, name: str) -> str:
    """`unity-catalog` for a Unity Catalog table's namespace, however spelled.

    Unity Catalog names a table `catalog.schema.table`, unique in its metastore
    whichever workspace host reaches it, so the host is dropped. Only a three-part
    name outside the Hive metastore is one; any other keeps its namespace.
    """
    if not namespace.startswith(_UNITY_CATALOG):
        return namespace
    parts = name.split(".")
    if len(parts) != 3 or not all(parts) or parts[0].lower() in _WORKSPACE_LOCAL:
        return namespace
    return "unity-catalog"


#: OpenLineage's namespace for Snowflake, `snowflake://{organization}-{account}` or
#: the legacy account locator; both are case-insensitive in Snowflake.
_SNOWFLAKE = "snowflake://"


def snowflake(namespace: str, name: str) -> tuple[str, str]:
    """A Snowflake dataset's namespace and name as Snowflake resolves them (#85).

    Snowflake upper-cases an identifier that is not quoted, so `acme.orders`,
    `ACME.Orders` and `ACME.ORDERS` are one table, and it returns that table as
    `ACME.ORDERS` from its own views. The account in the namespace is upper-cased
    too. A part in double quotes is a quoted identifier, which Snowflake keeps as
    written, and is left as it is. Any other namespace is returned unchanged.
    """
    if not namespace.lower().startswith(_SNOWFLAKE):
        return namespace, name
    account = namespace[len(_SNOWFLAKE) :]
    parts = [p if p.startswith('"') and p.endswith('"') and len(p) > 1 else p.upper()
             for p in _identifiers(name)]  # fmt: skip
    return _SNOWFLAKE + account.upper(), ".".join(parts)


def _identifiers(name: str) -> list[str]:
    """The dot-separated parts of a Snowflake name, a dot inside quotes kept."""
    parts, current, quoted = [], "", False
    for char in name:
        if char == '"':
            quoted = not quoted
        if char == "." and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return parts


def _facet(facets: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    """A facet with OpenLineage's bookkeeping keys removed.

    Every facet carries ``_producer`` and ``_schemaURL``. They are useful for
    provenance and noise everywhere else, so callers asking for a facet by
    name get the payload rather than the envelope.
    """
    raw = facets.get(name)
    if not isinstance(raw, Mapping):
        return None
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        # 3.11+ fromisoformat accepts the `Z` suffix and fractional seconds,
        # which covers what emitters actually produce. The project floor is
        # 3.12, so no normalising is needed before it.
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _datasets(raw: Any) -> tuple[Dataset, ...]:
    if not isinstance(raw, list):
        return ()
    out = []
    for d in raw:
        if not isinstance(d, Mapping):
            continue
        name, namespace = d.get("name"), d.get("namespace")
        if not isinstance(name, str) or not isinstance(namespace, str):
            continue  # a dataset without identity cannot be joined to anything
        out.append(
            Dataset(
                namespace,
                name,
                _mapping(d.get("facets")),
                # Dropped until the quality projection needed them, which is
                # how `dataQualityAssertions` went missing: it is an *input*
                # facet, not a dataset facet, and nothing was reading that side.
                _mapping(d.get("inputFacets")),
                _mapping(d.get("outputFacets")),
            )
        )
    return tuple(out)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def parse_event(raw: Any) -> Event | None:
    """Parse one event, or return None if it is not usable.

    None rather than an exception: the caller is iterating a directory that
    may hold thousands of events from several emitters, and one bad record is
    a fact to count, not a reason to stop.

    An event needs an ``eventType`` and a job identity to be worth anything —
    without a job there is nothing to attribute the work to. A missing
    ``runId`` is tolerated because some emitters omit it on OTHER events.
    """
    if not isinstance(raw, Mapping):
        return None

    event_type = raw.get("eventType")
    if not isinstance(event_type, str):
        return None

    job_raw = raw.get("job")
    if not isinstance(job_raw, Mapping):
        return None
    job_name, job_namespace = job_raw.get("name"), job_raw.get("namespace")
    if not isinstance(job_name, str) or not isinstance(job_namespace, str):
        return None

    # Bound to a name before the isinstance check so the narrowing sticks;
    # `raw.get("run") if isinstance(raw.get("run"), ...)` calls get twice and
    # a type checker cannot know the two calls agree.
    run_candidate = raw.get("run")
    run_raw: Mapping[str, Any] = run_candidate if isinstance(run_candidate, Mapping) else {}
    run_id = run_raw.get("runId")

    job_facets = job_raw.get("facets")
    run_facets = run_raw.get("facets")
    producer = raw.get("producer")

    event_time = _datetime(raw.get("eventTime"))
    zone_assumed = event_time is not None and event_time.tzinfo is None
    if event_time is not None and zone_assumed:
        event_time = event_time.replace(tzinfo=UTC)

    return Event(
        event_type=event_type.upper(),
        event_time=event_time,
        run=Run(
            run_id=run_id if isinstance(run_id, str) else "",
            facets=run_facets if isinstance(run_facets, Mapping) else {},
        ),
        job=Job(
            namespace=job_namespace,
            name=job_name,
            facets=job_facets if isinstance(job_facets, Mapping) else {},
        ),
        inputs=_datasets(raw.get("inputs")),
        outputs=_datasets(raw.get("outputs")),
        producer=producer if isinstance(producer, str) else None,
        raw=raw,
        zone_assumed=zone_assumed,
    )
