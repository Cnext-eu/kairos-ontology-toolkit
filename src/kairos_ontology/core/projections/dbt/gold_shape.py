# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Pure Gold profile shaping against the materialized Silver registry."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from .bpa_profile import BpaIgnore, BpaIgnoreError, parse_bpa_ignore
from .gold_bpa_checks import GoldAdvisory, check_product
from .gold_bpa_checks import _scannable
from .gold_shape_checks import (
    check_model_shape,
    modelled_edges,
    relationship_references,
    timestamp_role_references,
)
from .gold_materialize import _TMDL_TYPES
from .calendar_columns import CALENDAR_COLUMN_NAMES, CALENDAR_DATE_TABLE_KEY
from ..uri_utils import camel_to_snake
from .gold_security.security_coverage import check_security_coverage, coverage_paths
from .gold_security.security_shape import shape_security
from .gold_specs import (
    DATE_KEY_DERIVATION,
    DATE_KEY_RULE,
    date_key_name,
    date_key_source,
    DimensionalGoldSpec,
    GoldCalculationGroupSpec,
    GoldCalculationItemSpec,
    GoldCalendarRoleSpec,
    GoldCalendarSpec,
    GoldColumnSpec,
    GoldContractError,
    GoldMeasureSpec,
    GoldParameterItemSpec,
    GoldParameterSpec,
    GoldProductLogicalSpec,
    GoldRelationshipSpec,
    GoldTableSpec,
)
from .policy_specs import (
    BridgeCardinality,
    CanonicalTypeKind,
    CanonicalTypeSpec,
    DimensionExposure,
    DimensionVersionBinding,
    GoldProfileName,
    GoldTableRole,
    MeasureLifecycle,
    MedallionPolicySpec,
    ParameterKind,
    SecurityPolicySpec,
    ScdType,
    SilverColumnRole,
)
from .specs import (
    ForeignKeyDescriptorSpec,
    ForeignKeyPolicy,
    SilverForeignKeySpec,
    SilverModelSpec,
    SilverRegistry,
)
from .time_intelligence import (
    TIME_INTELLIGENCE_COLUMN,
    TIME_INTELLIGENCE_ID,
    TIME_INTELLIGENCE_ITEMS,
    TIME_INTELLIGENCE_TABLE,
)


@dataclass(frozen=True, slots=True)
class GoldDomainInput:
    """One participating domain's compiled inputs for a data product (#744).

    A data product is assembled from one compile plan per participating domain, because
    Silver compilation stays per domain -- only Gold shaping spans them.
    """

    policy: MedallionPolicySpec
    registry: SilverRegistry
    silver_models: tuple[SilverModelSpec, ...]
    foreign_keys: ForeignKeyPolicy
    ontology_name: str
    ontology_version: str
    #: True when the hub declared this domain shared (#829): its tables reach the product
    #: as a conformed dimension it reads, materialized once by this domain's own compile.
    shared: bool = False
    #: True for the one member that carries the product's own semantic-model assets
    #: (DD-266, ``model/products/<product>.ttl``). It holds no tables and is not a domain:
    #: it is left out of the product's domain list.
    product_model: bool = False


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CALENDAR_ROLE = re.compile(
    r"^(?P<role>[A-Za-z_][A-Za-z0-9_]*)="
    r"(?P<table>[A-Za-z_][A-Za-z0-9_]*)\."
    r"(?P<column>[A-Za-z_][A-Za-z0-9_]*)$"
)
#: The calendar table every role-playing date joins, and the column it joins on. It is
#: synthesized by the renderer rather than shaped as a `GoldTableSpec`, so the ambiguity
#: graph has to carry it as a node that no table lookup will ever resolve.
CALENDAR_TABLE = "dim_date"
CALENDAR_COLUMN = CALENDAR_DATE_TABLE_KEY

_DAX_REFERENCE = re.compile(r"\[([^\]]+)\]")
# #619 Bug 11: a DAX table reference is either a single-quoted name (DAX never uses single
# quotes for string literals, only table names -- e.g. COUNTROWS('dim_acmeparty')) or a
# bare identifier immediately before a column bracket (e.g. Sales[Amount]). This is a
# heuristic over the expression text, not a full DAX parser, but it catches the exact
# failure mode reported: a measureExpression naming a table that was never emitted.
_DAX_QUOTED_TABLE_REFERENCE = re.compile(r"'([^']+)'")
_DAX_BARE_TABLE_REFERENCE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\[")


def _fail(
    code: str,
    message: str,
    *,
    rule_id: str,
    resource_uri: str = "",
) -> None:
    raise GoldContractError(
        code,
        message,
        rule_id=rule_id,
        resource_uri=resource_uri,
    )


def _local_name(uri: str) -> str:
    return re.split(r"[/#]", uri.rstrip("/#"))[-1]


def _primary_key(model: SilverModelSpec) -> str:
    priorities = (
        "surrogate-join-key",
        "integration-identity",
        "business-natural-key",
        "source-identity",
    )
    for role in priorities:
        for column in model.columns:
            if column.role == role:
                return column.name
    for column in model.columns:
        if column.nullable is False:
            return column.name
    return model.columns[0].name if model.columns else ""


def _emitted_primary_key(
    model: SilverModelSpec,
    columns: tuple[GoldColumnSpec, ...],
    resource_uri: str,
) -> str:
    """Return the table's primary key, proving it is a column Gold actually emits.

    `_primary_key` reads the raw Silver model, while the emitted column set is filtered
    -- by `goldExcludeColumn` (DD-217) and, since #793, by the DD-109 match-count
    diagnostic. Nothing reconciled the two, so a key could name a column the product does
    not contain, and the failure was silent four ways over: `_shape_relationships` points
    `toColumn` at a column that is not there, while `isKey`, the dbt `unique` test and the
    ERD `PK` marker all just stop appearing. Power BI accepts the dangling endpoint at
    validation and fails when it loads the model.
    """
    key = _primary_key(model)
    if key and not any(column.name == key for column in columns):
        _fail(
            "gold.primary-key-not-emitted",
            (
                f"{model.identity.model_name} has primary key {key!r}, which this Gold "
                "product does not emit"
            ),
            rule_id="DD-112-silver-binding",
            resource_uri=resource_uri,
        )
    return key


#: Silver column roles always hidden from a report author's field list (#744).
#:
#: The columns a dimensional model needs but nobody browses: the surrogate key, the
#: source-identity and entity-IRI plumbing, load audit columns, and SCD history flags.
#: Hiding is presentation only -- a hidden column still carries its relationships, still
#: answers DAX, and can still be granted or denied by a security role.
#:
#: Matching on the role rather than the name is deliberate. The history flag is
#: authorable and defaults to `is_current` with no leading underscore, and a business
#: column may legitimately end in `_sk`, so a name heuristic would both miss real
#: technical columns and hide real business ones.
#:
#: `business`, `business-natural-key`, `integration-identity` and `mastered-identifier`
#: stay visible: those are the values a business user recognises and filters on.
#: `foreign-key` is deliberately absent -- see `_is_hidden_by_role`.
_HIDDEN_COLUMN_ROLES = frozenset(
    {
        SilverColumnRole.SOURCE_IDENTITY.value,
        SilverColumnRole.SURROGATE_JOIN_KEY.value,
        SilverColumnRole.ENTITY_IRI.value,
        SilverColumnRole.AUDIT.value,
        SilverColumnRole.HISTORY.value,
    }
)


#: The rule tag both producers of a DD-109 match-count column agree on. The compiler
#: injects one flavour (`kernel._project_relationship_match_counts`, provenance
#: `relationship:<uri>`) and the shaper another (`shape.py`, provenance `property:<uri>`),
#: so neither the name nor the `property:` tag identifies the pair -- but both carry this.
_MATCH_COUNT_RULE = "rule:DD-109-temporal-fk"


def _is_match_count_diagnostic(column) -> bool:
    """Return whether *column* is a DD-109 temporal-lookup match-count diagnostic.

    These count how many parent rows a temporal lookup matched. They are a *Silver*
    quality signal, and they stay in Silver (#793).

    Deliberately not decided by `_is_hidden_by_role`: that predicate matches any
    `foreign-key` column without a `property:` tag, which is both this column *and* the
    DD-133 generated `{target}_sk` surrogate -- the column relationships actually join
    on. Filtering Gold on that predicate would strip every surrogate key.
    """
    return _MATCH_COUNT_RULE in column.provenance


def _is_hidden_by_role(column) -> bool:
    """Return whether *column* is technical enough to hide by default (#744).

    `foreign-key` cannot be decided on the role alone, because the compiler gives that
    one role to two different kinds of column on the same table:

    * the **generated** join column -- the DD-133 `{target}_sk` surrogate and its
      DD-109 `_kairos_fk_*_match_count` sibling. Machinery; hide it.
    * the **mapped** column the join reads from -- e.g. `country_code`, bound to an
      ontology property under DD-107. That is business data a report author will
      legitimately want to slice by, and hiding it was the over-reach this check exists
      to prevent.

    A mapped column carries a `property:` provenance tag and a generated one never does,
    so provenance separates them exactly, with no name matching.
    """
    if column.role in _HIDDEN_COLUMN_ROLES:
        return True
    if column.role != SilverColumnRole.FOREIGN_KEY.value:
        return False
    return not any(item.startswith("property:") for item in column.provenance)


def _qualified_column_names(values: tuple[str, ...], table_name: str) -> frozenset[str]:
    """Return the column part of every ``"Table.column"`` value naming *table_name*.

    Matching is case-insensitive on the table, mirroring `_table_aliases`.
    """
    prefix = f"{table_name.casefold()}."
    return frozenset(
        value.split(".", 1)[1]
        for value in values
        if value.casefold().startswith(prefix) and "." in value
    )


def _hidden_column_names(policy, table_name: str) -> frozenset[str]:
    """Return the column names ``goldHideColumn`` hides on *table_name* (#744).

    The authored companion to the `_HIDDEN_COLUMN_ROLES` default: a column whose role
    reads as business data but which this product does not want in the field list. It
    hides, never removes -- `goldExcludeColumn` (DD-217) is the tool for removal, and the
    two are deliberately separate because hiding is presentation and excluding is a
    projection boundary.
    """
    return _qualified_column_names(
        tuple(getattr(policy.gold, "hidden_columns", ()) or ()), table_name
    )


def _excluded_column_names(policy, table_name: str) -> frozenset[str]:
    """Return the column names ``goldExcludeColumn`` keeps out of *table_name*.

    ``kairos-ext:goldExcludeColumn`` is the column-level projection control a Gold
    product had no way to express (#703): `_columns` mirrored the Silver model's full
    set, so `contact_email`/`contact_phone` reached a Power BI semantic model with no
    authorable way to stop them. Every alternative was worse -- unbinding the fields
    removes them from Silver too, dropping the dimension loses everything else in it, and
    a `securityPolicy` is the right tool for role-based hiding, not for "this column
    should never leave Silver".

    Matching is case-insensitive on the table, mirroring `_table_aliases`.
    """
    return _qualified_column_names(
        tuple(getattr(policy.gold, "excluded_columns", ()) or ()), table_name
    )


def _date_key(column, resource_uri: str, taken: frozenset[str]) -> GoldColumnSpec:
    """Return the hidden date key beside the business timestamp *column* (DD-268).

    A relationship matches on the exact value, so a timestamp joined to the day-level
    calendar matches no day once it has a time of day (#1109). The key is the day the value
    was stored in: a plain cast, the same on every adapter. It is built here, by the
    domain, because the domain builds the table dbt runs; a product only selects from it.
    """
    name = date_key_name(column.name)
    if name in taken:
        _fail(
            "gold.timestamp-date-key-collision",
            (
                f"{column.name!r} is a timestamp and gets a date key named {name!r}, but the "
                "table already has a column with that name; rename one of them in the "
                "binding, or exclude the timestamp with goldExcludeColumn"
            ),
            rule_id="DD-268-date-key",
            resource_uri=resource_uri,
        )
    return GoldColumnSpec(
        source_name=column.name,
        name=name,
        canonical_type=CanonicalTypeSpec(CanonicalTypeKind.DATE),
        nullable=column.nullable,
        role=column.role,
        comment=f"Day of {column.name}, as stored; relates the row to the calendar.",
        provenance=(f"{DATE_KEY_DERIVATION}{column.name}", DATE_KEY_RULE),
        hidden=True,
        expression=f"cast({column.name} as date)",
    )


def _columns(
    model: SilverModelSpec,
    resource_uri: str,
    excluded: frozenset[str] = frozenset(),
    hidden: frozenset[str] = frozenset(),
) -> tuple[GoldColumnSpec, ...]:
    result: list[GoldColumnSpec] = []
    taken = frozenset(column.name for column in model.columns)
    for column in model.columns:
        if column.name in excluded:
            continue
        # #793. The compiler adds these to `silver_models` *after* `shape_project` has
        # already shaped `gold_product`, so the two Gold consumers disagreed about the
        # table's shape: `compile --emit` rendered the dbt model from the stale spec and
        # omitted them, while `emit-gold` re-shaped from the augmented models and put
        # them in the TMDL and the Gold DDL. dbt builds the table, so the physical Delta
        # table never had the column the semantic model declared, and a Direct Lake
        # refresh failed with a Delta protocol violation. Excluding them here is the one
        # place every Gold writer derives from, so all three agree by construction.
        if _is_match_count_diagnostic(column):
            continue
        if column.canonical_type is None or column.nullable is None:
            _fail(
                "gold.silver-column-contract-incomplete",
                (
                    f"{model.identity.model_name}.{column.name} lacks canonical type "
                    "or nullability in the actual Silver registry"
                ),
                rule_id="DD-112-silver-binding",
                resource_uri=resource_uri,
            )
        result.append(
            GoldColumnSpec(
                source_name=column.name,
                name=column.name,
                canonical_type=column.canonical_type,
                nullable=column.nullable,
                role=column.role,
                comment=column.description,
                provenance=column.provenance,
                hidden=_is_hidden_by_role(column) or column.name in hidden,
            )
        )
        if (
            column.canonical_type.kind is CanonicalTypeKind.TIMESTAMP
            and not _is_hidden_by_role(column)
        ):
            result.append(_date_key(column, resource_uri, taken))
    if not result:
        _fail(
            "gold.empty-silver-model",
            f"Silver model {model.identity.model_name!r} has no materialized columns",
            rule_id="DD-112-silver-binding",
            resource_uri=resource_uri,
        )
    return tuple(result)


#: Provenance of an as-of column (DD-269): derived in the Gold SQL, never a ``property:``
#: tag, so a measure on the date's property still resolves to the date column alone.
AS_OF_RULE = "rule:DD-269"
AS_OF_DERIVATION = "derived:as-of:"
#: The order column beside a bucket label, which the label sorts by (DD-269).
AS_OF_ORDER_SUFFIX = "_order"


def _sql_text(value: str) -> str:
    """A SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def _as_of_days_sql(spec, time_zone: str) -> str:
    """The whole days between a row's date and the run's as-of date (DD-269).

    ``since`` is the as-of date minus the date, positive once the date has passed;
    ``until`` the reverse. The as-of date is ``kairos_as_of_date`` in the calendar's zone,
    the same day ``dim_date.day_offset`` counts from. Empty when the date is empty, or when
    a condition is authored and the row does not meet it.
    """
    as_of = f"kairos_as_of_date({_sql_text(time_zone)})"
    day = f"'cast({spec.date_column} as date)'"
    first, second = (day, as_of) if spec.direction == "since" else (as_of, day)
    # Cast to the bigint the DDL and the TMDL declare: datediff gives an int on both adapters.
    days = f"cast({{{{ dbt.datediff({first}, {second}, 'day') }}}} as {{{{ dbt.type_bigint() }}}})"
    if not spec.condition_column:
        return days
    values = ", ".join(_sql_text(value) for value in spec.condition_values)
    return f"case when {spec.condition_column} in ({values}) then {days} end"


def _as_of_bucket_sql(days: str, buckets, empty: str, value) -> str:
    """A ``case`` giving each row's bucket ``value(index, bucket)``, ``empty`` when the days
    are. Repeats the days expression: a select cannot refer to its own aliases."""
    lines = ["case", f"        when ({days}) is null then {empty}"]
    for index, bucket in enumerate(buckets, start=1):
        if bucket.low is None and bucket.high is None:
            test = "is not null"
        elif bucket.low is None:
            test = f"<= {bucket.high}"
        elif bucket.high is None:
            test = f">= {bucket.low}"
        else:
            test = f"between {bucket.low} and {bucket.high}"
        lines.append(f"        when ({days}) {test} then {value(index, bucket)}")
    lines.append("    end")
    return "\n".join(lines)


def _as_of_column_names(policy, table_name: str) -> tuple[frozenset[str], frozenset[str]]:
    """The as-of columns authored on *table_name*: ``(excludable, hideable)`` (#1278).

    A days column and a bucket label can be excluded or hidden. A bucket's order column
    can only be hidden (it already is): it goes when its label goes, and excluding it on
    its own would leave the label sorting by a column that is not there.
    """
    specs = [
        item
        for item in getattr(policy.gold, "as_of_columns", ()) or ()
        if item.table.casefold() == table_name.casefold()
    ]
    names = frozenset(item.name for item in specs)
    orders = frozenset(f"{item.name}{AS_OF_ORDER_SUFFIX}" for item in specs if item.kind == "bucket")
    return names, names | orders


def _as_of_columns(
    policy,
    authored,
    model,
    emitted,
    resource_uri: str,
    *,
    excluded: frozenset[str] = frozenset(),
    hidden: frozenset[str] = frozenset(),
) -> tuple:
    """The as-of columns (DD-269) the domain authored for one Gold table, after its others.

    They read the table's Silver model, so a column ``goldExcludeColumn`` keeps out of Gold
    can still feed one. Refused on an incremental table: a merge touches only changed rows,
    so every other row would keep the days of the day it was last written.

    *excluded* and *hidden* are the table's ``goldExcludeColumn`` / ``goldHideColumn``
    names (#1278). An excluded days column still feeds its buckets, which repeat its SQL;
    an excluded bucket takes its order column with it.
    """
    table_name = authored.table_name.value
    specs = [
        item
        for item in getattr(policy.gold, "as_of_columns", ()) or ()
        if item.table.casefold() == table_name.casefold()
    ]
    if not specs:
        return ()
    if authored.incremental_policy_ref:
        _fail(
            "gold.as-of-column-on-incremental-table",
            (
                f"{table_name} is incremental, so its as-of columns "
                f"({', '.join(item.name for item in specs)}) would keep the value of the day "
                "each row was last written; compute them on a table that is rebuilt every run"
            ),
            rule_id="DD-269-as-of",
            resource_uri=specs[0].resource_uri,
        )
    calendar = policy.gold.calendar
    if calendar is None:
        _fail(
            "gold.as-of-column-needs-calendar",
            (
                f"the domain authors as-of columns on {table_name} but no calendar profile: "
                "the as-of date is taken in the calendar's time zone, the same day "
                "dim_date.day_offset counts from"
            ),
            rule_id="DD-269-as-of",
            resource_uri=specs[0].resource_uri,
        )
    time_zone = calendar.time_zone.value
    silver = {column.name.casefold(): column for column in model.columns}
    taken = {column.name.casefold() for column in emitted} | set(silver)
    days_sql: dict[str, str] = {}
    result: list[GoldColumnSpec] = []

    def claim(name: str, spec) -> None:
        if name.casefold() in taken:
            _fail(
                "gold.as-of-column-collision",
                f"{table_name} already has a column named {name!r}; rename the as-of column",
                rule_id="DD-269-as-of",
                resource_uri=spec.resource_uri,
            )
        taken.add(name.casefold())

    def source(spec, name: str, kinds, what: str):
        column = silver.get(name.casefold())
        kind = column.canonical_type.kind if column and column.canonical_type else None
        if kind not in kinds:
            _fail(
                "gold.as-of-source-column",
                (
                    f"as-of column {table_name}.{spec.name} reads {name!r}, which is no "
                    f"{what} column of the Silver model {model.identity.model_name}"
                ),
                rule_id="DD-269-as-of",
                resource_uri=spec.resource_uri,
            )
        return column

    for spec in (item for item in specs if item.kind == "days"):
        claim(spec.name, spec)
        date = source(
            spec, spec.date_column, {CanonicalTypeKind.DATE, CanonicalTypeKind.TIMESTAMP}, "date"
        )
        # Silver's spelling, not the author's: the match is case-insensitive, and the
        # emitted SQL must name the column as the warehouse does (#1278).
        condition = (
            source(spec, spec.condition_column, {CanonicalTypeKind.STRING}, "text").name
            if spec.condition_column
            else ""
        )
        expression = _as_of_days_sql(
            replace(spec, date_column=date.name, condition_column=condition), time_zone
        )
        days_sql[spec.name.casefold()] = expression
        if spec.name in excluded:
            continue
        is_timestamp = date.canonical_type.kind is CanonicalTypeKind.TIMESTAMP
        result.append(
            GoldColumnSpec(
                source_name=date.name,
                name=spec.name,
                canonical_type=CanonicalTypeSpec(CanonicalTypeKind.INT64),
                nullable=True,
                role=SilverColumnRole.BUSINESS.value,
                comment=spec.description
                or (
                    f"Days {'since' if spec.direction == 'since' else 'until'} {date.name}, "
                    "counted from the run's as-of date."
                ),
                provenance=(f"{AS_OF_DERIVATION}{date.name}", AS_OF_RULE),
                hidden=spec.name in hidden,
                expression=expression,
                stored_day_of=date.name if is_timestamp else "",
            )
        )
    for spec in (item for item in specs if item.kind == "bucket"):
        order = f"{spec.name}{AS_OF_ORDER_SUFFIX}"
        claim(spec.name, spec)
        claim(order, spec)
        days = days_sql[spec.days_column.casefold()]
        if spec.name in excluded:
            continue
        labels = (*(bucket.label for bucket in spec.buckets), spec.empty_label)
        provenance = (f"{AS_OF_DERIVATION}{spec.days_column}", AS_OF_RULE)
        result.append(
            GoldColumnSpec(
                source_name=spec.days_column,
                name=spec.name,
                # Bytes, not characters: Fabric Warehouse sizes VARCHAR(n) in bytes under
                # its UTF-8 collation, so "Non échu" needs 9, not 8 (#1278).
                canonical_type=CanonicalTypeSpec(
                    CanonicalTypeKind.STRING,
                    length=max(len(label.encode("utf-8")) for label in labels),
                ),
                nullable=False,
                role=SilverColumnRole.BUSINESS.value,
                comment=spec.description or f"Bucket of {spec.days_column}.",
                hidden=spec.name in hidden,
                provenance=provenance,
                expression=_as_of_bucket_sql(
                    days,
                    spec.buckets,
                    _sql_text(spec.empty_label),
                    lambda index, bucket: _sql_text(bucket.label),
                ),
                sort_by=order,
                accepted_values=labels,
            )
        )
        result.append(
            GoldColumnSpec(
                source_name=spec.days_column,
                name=order,
                canonical_type=CanonicalTypeSpec(CanonicalTypeKind.INT32),
                nullable=False,
                role=SilverColumnRole.BUSINESS.value,
                comment=f"Sort order of {spec.name}: the ranges' authored order, empty last.",
                provenance=provenance,
                hidden=True,
                expression=_as_of_bucket_sql(
                    days,
                    spec.buckets,
                    str(len(spec.buckets) + 1),
                    lambda index, bucket: str(index),
                ),
            )
        )
    return tuple(result)


def _check_as_of_tables(policy, table_names: set[str]) -> None:
    """Every as-of column names a Gold table this domain shapes (DD-269)."""
    for spec in getattr(policy.gold, "as_of_columns", ()) or ():
        if spec.table.casefold() not in table_names:
            _fail(
                "gold.as-of-unknown-table",
                f"as-of column {spec.name!r} names {spec.table!r}, which is no Gold table of "
                "this domain",
                rule_id="DD-269-as-of",
                resource_uri=spec.resource_uri,
            )


#: `dim_date`'s emitted columns. The calendar table is synthesized by the renderer
#: rather than shaped as a `GoldTableSpec`, so nothing that resolves against
#: `spec.tables` can see it -- which made every measure referencing it unauthorable.
#: Every column the generated calendar carries, from the one declaration (#747). This
#: was `{full_date, date_key}`, so a measure depending on `dim_date.month_number` --
#: a column the dbt model and the DDL both built -- did not resolve.
_CALENDAR_COLUMNS = CALENDAR_COLUMN_NAMES


def _column_by_property(
    tables: tuple[GoldTableSpec, ...],
    dependency: str,
    *,
    has_calendar: bool = False,
) -> tuple[str, str] | None:
    exact = [
        (table.name, column.name)
        for table in tables
        for column in table.columns
        if f"property:{dependency}" in column.provenance
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        _fail(
            "measure.ambiguous-column-dependency",
            f"column dependency {dependency!r} resolves to multiple emitted columns",
            rule_id="DD-113-measure-dependencies",
            resource_uri=dependency,
        )
    if "." in dependency and not dependency.startswith(("http://", "https://", "urn:")):
        table_name, column_name = dependency.rsplit(".", 1)
        # #792 deactivates the surplus role-playing date relationships, and the only
        # way a report author reaches an inactive one is USERELATIONSHIP -- which
        # needs `dim_date[full_date]` as a declared column dependency. Resolving it
        # here is what makes that measure authorable at all.
        if has_calendar and table_name == CALENDAR_TABLE and column_name in _CALENDAR_COLUMNS:
            return table_name, column_name
        if any(
            table.name == table_name and any(column.name == column_name for column in table.columns)
            for table in tables
        ):
            return table_name, column_name
    local = camel_to_snake(_local_name(dependency))
    local_matches = [
        (table.name, column.name)
        for table in tables
        for column in table.columns
        if column.name == local
    ]
    return local_matches[0] if len(local_matches) == 1 else None


#: What a measure name may not hold (DD-238). Control characters break TMDL and are
#: flagged by BPA; brackets end a DAX `[Name]` reference early.
_INVALID_DISPLAY_NAME = re.compile(r"[\x00-\x1f\x7f\[\]]")


def _display_name(source) -> str:
    display = getattr(source, "display_name", None)
    if display is None:
        return ""
    value = display.value
    if not value.strip() or value != value.strip() or _INVALID_DISPLAY_NAME.search(value):
        _fail(
            "gold.measure-display-name-invalid",
            (
                f"measureDisplayName {value!r} on {source.measure_id.value!r} must be "
                "non-empty, carry no leading or trailing whitespace, and hold no control "
                "characters or square brackets"
            ),
            rule_id="DD-238-measure",
            resource_uri=source.resource_uri,
        )
    return value


def _relationship_endpoints_only(
    expression: str,
    columns: list[tuple[str, str]],
    modelled: set[frozenset[tuple[str, str]]] | None = None,
) -> set[tuple[str, str]]:
    """The declared columns a measure names only as relationship endpoints (#1089, #1205).

    USERELATIONSHIP and CROSSFILTER name the two endpoints of a relationship, not a value
    the measure reads, so the far endpoint -- `dim_date[full_date]`, or a dimension key
    for an origin/destination role -- must not become a second home table. Without this,
    the measure the role-playing and ambiguous-path checks ask for could never be
    authored. A TREATAS over a relationship of the model (*modelled*) is the same thing
    written so that row-level security accepts it; a TREATAS over any other pair is a
    filter path the model does not have, and its columns stay values the measure reads.
    """
    scannable = _scannable(expression)
    references = relationship_references(scannable, modelled or set())
    named = {end for _, pair in references for end in pair}
    if not named:
        return set()
    remainder = scannable
    for match, _ in sorted(references, key=lambda item: item[0].start(), reverse=True):
        remainder = remainder[: match.start()] + " " + remainder[match.end() :]
    remainder = remainder.casefold()
    return {
        (table, column)
        for table, column in columns
        if (table.casefold(), column.casefold()) in named
        and f"[{column.casefold()}]" not in remainder
    }


def _declared_home_table(source, declared: str, candidates: set[str]) -> set[str]:
    """Apply ``kairos-ext:measureHomeTable`` (DD-267) to a measure's candidate homes.

    The term chooses between tables the dependencies already put in contention; it never
    moves a measure the dependencies place unambiguously. Fail-closed both ways, like
    ``goldExcludeRelationship``: a choice with nothing to choose between would outlive its
    reason, and a table the measure does not read is not a choice.
    """
    measure_id = source.measure_id.value
    if len(candidates) < 2:
        _fail(
            "measure.home-table-unused",
            (
                f"measure {measure_id!r} declares kairos-ext:measureHomeTable {declared!r}, "
                "but its dependencies already place it"
                + (f" on {next(iter(candidates))!r}" if candidates else "")
                + "; remove the term"
            ),
            rule_id="DD-267-measure-home-table",
            resource_uri=source.resource_uri,
        )
    chosen = [table for table in candidates if table.casefold() == declared.casefold()]
    if not chosen:
        _fail(
            "measure.home-table-not-read",
            (
                f"measure {measure_id!r} declares kairos-ext:measureHomeTable {declared!r}, "
                f"which is not one of the tables it reads: {tuple(sorted(candidates))!r}"
            ),
            rule_id="DD-267-measure-home-table",
            resource_uri=source.resource_uri,
        )
    return {chosen[0]}


def _check_measure_names(
    measures: tuple[GoldMeasureSpec, ...],
    tables: tuple[GoldTableSpec, ...],
    parameters: tuple[GoldParameterSpec, ...] = (),
) -> None:
    """A measure name is unique in the model and never shadows a home-table column."""
    columns = {
        table.name: {column.name.casefold() for column in table.columns} for table in tables
    }
    # #1113: a measure that reads only a parameter is homed on the parameter's table.
    columns.update(
        {item.table_name: {name.casefold() for name in item.column_names} for item in parameters}
    )
    seen: dict[str, str] = {}
    for measure in measures:
        if not measure.emitted:
            continue
        key = measure.name.casefold()
        other = seen.get(key)
        clash = (
            f"measure {other!r}"
            if other is not None
            else (
                f"column {measure.home_table}.{measure.name}"
                if key in columns.get(measure.home_table, set())
                else ""
            )
        )
        if clash:
            _fail(
                "gold.measure-display-name-collision",
                (
                    f"measure {measure.measure_id!r} would be named {measure.name!r} in the "
                    f"model, which {clash} already is; a measure name is unique in a "
                    "semantic model and may not repeat a column of its home table"
                ),
                rule_id="DD-238-measure",
                resource_uri=measure.resource_uri,
            )
        seen[key] = measure.measure_id


@dataclass(frozen=True, slots=True)
class _ApplicableGroup:
    """What a measure needs to apply an item of a calculation group (#1303, DD-273)."""

    group_id: str
    table_name: str
    column_name: str
    item_names: tuple[str, ...]


def _applicable_groups(
    members: tuple["GoldDomainInput", ...], *, time_intelligence: bool
) -> dict[str, _ApplicableGroup]:
    """The product's calculation groups by casefolded id, before their items resolve.

    A first pass, like ``_product_parameters``, because the references run both ways: a
    measure may apply an item, and an item's DAX may name a measure. Only authored names
    are needed here; a duplicate id is refused when the groups themselves are shaped.
    """
    groups = [
        _ApplicableGroup(
            group.group_id,
            group.display_name,
            group.display_name,
            tuple(item.name for item in group.items),
        )
        for member in members
        for group in getattr(member.policy.gold, "calculation_groups", ()) or ()
    ]
    if time_intelligence:
        groups.append(
            _ApplicableGroup(
                TIME_INTELLIGENCE_ID,
                TIME_INTELLIGENCE_TABLE,
                TIME_INTELLIGENCE_COLUMN,
                tuple(name for name, _, _ in TIME_INTELLIGENCE_ITEMS),
            )
        )
    return {group.group_id.casefold(): group for group in groups}


_DAX_STRING = r'"(?:[^"]|"")*"'


def _applied_item_names(expression: str, group: _ApplicableGroup) -> list[str]:
    """The item names *expression* applies as literals, in the forms DAX is written in.

    ``'G'[G] = "x"``, ``'G'[G] IN { "x" }`` and ``TREATAS({ "x" }, 'G'[G])``. A name
    computed at query time is not a literal, so it is not judged.
    """
    table = re.escape(group.table_name)
    column = rf"(?:'{table}'|\b{table})\s*\[\s*{re.escape(group.column_name)}\s*\]"
    listed = rf"\{{((?:\s|,|{_DAX_STRING})*)\}}"
    found: list[str] = []
    for pattern in (
        rf"{column}\s*={{1,2}}\s*({_DAX_STRING})",
        rf"{column}\s*IN\s*{listed}",
        rf"\bTREATAS\s*\(\s*{listed}\s*,\s*{column}",
    ):
        for match in re.finditer(pattern, expression, re.IGNORECASE):
            found.extend(
                literal[1:-1].replace('""', '"')
                for literal in re.findall(_DAX_STRING, match.group(1))
            )
    return found


def _measure_groups(source, groups: dict[str, _ApplicableGroup]) -> list[_ApplicableGroup]:
    """Resolve a measure's ``measureCalculationGroupDependency`` values."""
    resolved: list[_ApplicableGroup] = []
    for group_id in getattr(source, "calculation_group_dependencies", ()):
        group = groups.get(group_id.casefold())
        if group is None:
            reason = (
                "but this data product has no approved calendar, so it has no Time "
                "Intelligence group"
                if group_id.casefold() == TIME_INTELLIGENCE_ID
                else "which names no calculation group of this data product; it has "
                f"{tuple(sorted(item.group_id for item in groups.values()))!r}"
            )
            _fail(
                "measure.unknown-calculation-group-dependency",
                (
                    f"measure {source.measure_id.value!r} declares "
                    f"measureCalculationGroupDependency {group_id!r}, {reason}"
                ),
                rule_id="DD-273-measure-calculation-group",
                resource_uri=source.resource_uri,
            )
        resolved.append(group)
    return resolved


def _check_applied_items(source, scanned: str, groups: list[_ApplicableGroup]) -> None:
    """An item a measure applies by name exists: the engine ignores an unknown one.

    It would then return the plain measure under the name of a comparison.
    """
    for group in groups:
        known = {name.casefold() for name in group.item_names}
        for name in _applied_item_names(scanned, group):
            if name.casefold() not in known:
                _fail(
                    "measure.unknown-calculation-item",
                    (
                        f"measure {source.measure_id.value!r} applies item {name!r} of "
                        f"calculation group {group.group_id!r}, which has "
                        f"{group.item_names!r}"
                    ),
                    rule_id="DD-273-measure-calculation-group",
                    resource_uri=source.resource_uri,
                )


def _undeclared_group_hint(
    scanned: str,
    groups: dict[str, _ApplicableGroup],
    declared: list[_ApplicableGroup],
) -> str:
    """What to declare when a measure's DAX names a group it does not depend on."""
    tables = {
        *_DAX_QUOTED_TABLE_REFERENCE.findall(scanned),
        *_DAX_BARE_TABLE_REFERENCE.findall(scanned),
    }
    ids = sorted(
        group.group_id
        for group in groups.values()
        if group.table_name in tables and group not in declared
    )
    if not ids:
        return ""
    return (
        "; to apply a calculation item, declare kairos-ext:measureCalculationGroupDependency "
        + ", ".join(repr(item) for item in ids)
    )


def _shape_measures(
    policy: MedallionPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    *,
    has_calendar: bool | None = None,
    parameters: dict[str, GoldParameterSpec] | None = None,
    relationships: tuple[GoldRelationshipSpec, ...] = (),
    calculation_groups: dict[str, _ApplicableGroup] | None = None,
) -> tuple[GoldMeasureSpec, ...]:
    """Shape *policy*'s measures against the product's emitted tables.

    *has_calendar* is the product's answer, not this domain's: in a multi-domain product
    one domain declares the calendar and every domain's DAX may reference `dim_date`
    (#744). It defaults to this policy's own declaration for single-domain callers.

    *parameters* maps each casefolded parameter id of the product to its spec (#1113): a
    ``measureParameterDependency`` resolves there, and is what lets the measure's DAX
    name the parameter's table, columns and value measure.

    *relationships* are the product's, active or not: a TREATAS over one of them names
    relationship endpoints, not values (#1205).

    *calculation_groups* maps each casefolded group id of the product to its names
    (#1303): a ``measureCalculationGroupDependency`` resolves there, and is what lets the
    measure's DAX apply one of the group's items. It never decides the home table: a group
    changes how a measure is evaluated, it holds nothing the measure reads.
    """
    if has_calendar is None:
        has_calendar = policy.gold.calendar is not None
    parameters = parameters or {}
    calculation_groups = calculation_groups or {}
    modelled = modelled_edges(relationships)
    by_resource = {item.resource_uri: item for item in policy.gold.measures}
    shaped: dict[str, GoldMeasureSpec] = {}
    visiting: set[str] = set()

    def shape(resource_uri: str) -> GoldMeasureSpec:
        if resource_uri in shaped:
            return shaped[resource_uri]
        if resource_uri in visiting:
            _fail(
                "measure.dependency-cycle",
                f"measure dependency cycle contains {resource_uri!r}",
                rule_id="DD-113-measure-dependencies",
                resource_uri=resource_uri,
            )
        source = by_resource.get(resource_uri)
        if source is None:
            _fail(
                "measure.unknown-dependency",
                f"measure dependency {resource_uri!r} is not part of this data product",
                rule_id="DD-113-measure-dependencies",
                resource_uri=resource_uri,
            )
        visiting.add(resource_uri)
        measure_dependencies = tuple(shape(item) for item in source.dependencies.measures.value)
        column_dependencies: list[tuple[str, str]] = []
        for dependency in source.dependencies.columns.value:
            resolved = _column_by_property(tables, dependency, has_calendar=has_calendar)
            if resolved is None:
                _fail(
                    "measure.missing-column-dependency",
                    (
                        f"measure {source.measure_id.value!r} references unavailable "
                        f"Silver/Gold column {dependency!r}"
                    ),
                    rule_id="DD-113-measure-dependencies",
                    resource_uri=source.resource_uri,
                )
            column_dependencies.append(resolved)
        parameter_dependencies: list[GoldParameterSpec] = []
        for parameter_id in getattr(source, "parameter_dependencies", ()):
            parameter = parameters.get(parameter_id.casefold())
            if parameter is None:
                _fail(
                    "measure.unknown-parameter-dependency",
                    (
                        f"measure {source.measure_id.value!r} declares "
                        f"measureParameterDependency {parameter_id!r}, which names no "
                        "parameter of this data product"
                    ),
                    rule_id="DD-262-parameter",
                    resource_uri=source.resource_uri,
                )
            parameter_dependencies.append(parameter)
        group_dependencies = _measure_groups(source, calculation_groups)
        expression = source.expression.value if source.expression is not None else ""
        format_expression = getattr(source, "format_string_expression", "") or ""
        endpoints = _relationship_endpoints_only(expression, column_dependencies, modelled)
        home_tables = {
            table_name
            for table_name, column_name in column_dependencies
            if (table_name, column_name) not in endpoints
        } | {item.home_table for item in measure_dependencies if item.home_table}
        if not home_tables:
            home_tables = {table_name for table_name, _ in column_dependencies}
        if not home_tables:
            # #1113: a measure that reads only a parameter -- a dynamic title -- lives on
            # the parameter's own table, the one object it is about.
            home_tables = {item.table_name for item in parameter_dependencies}
        declared_home = getattr(source, "home_table", "") or ""
        if declared_home:
            home_tables = _declared_home_table(source, declared_home, home_tables)
        if len(home_tables) > 1:
            _fail(
                "measure.ambiguous-home-table",
                (
                    f"measure {source.measure_id.value!r} dependencies span multiple "
                    f"home tables: {tuple(sorted(home_tables))!r}. Name the one it belongs "
                    "on with kairos-ext:measureHomeTable"
                ),
                rule_id="DD-113-measure-dependencies",
                resource_uri=source.resource_uri,
            )
        home_table = next(iter(home_tables), "")
        if source.lifecycle.value is not MeasureLifecycle.INTENT:
            # DD-238: a dependency with a display name is called that in the model, so a
            # reference by its ID would not resolve in Power BI. Named, never rewritten.
            renamed = sorted(
                item.measure_id
                for item in measure_dependencies
                if item.display_name
                and item.display_name != item.measure_id
                and f"[{item.measure_id}]" in expression
            )
            if renamed:
                by_id = {item.measure_id: item.name for item in measure_dependencies}
                _fail(
                    "gold.dax-measure-reference-by-id",
                    (
                        f"measure {source.measure_id.value!r} references "
                        + ", ".join(f"[{item}]" for item in renamed)
                        + " by measureId, but the model names "
                        + ", ".join(f"[{by_id[item]}]" for item in renamed)
                        + " by its measureDisplayName; reference that name instead"
                    ),
                    rule_id="DD-238-measure",
                    resource_uri=source.resource_uri,
                )
            allowed = {column for _, column in column_dependencies}
            allowed.update(item.measure_id for item in measure_dependencies)
            allowed.update(item.name for item in measure_dependencies)
            allowed.update(_local_name(item.measure_id) for item in measure_dependencies)
            for parameter in parameter_dependencies:
                allowed.update(parameter.column_names)
                if parameter.value_measure:
                    allowed.add(parameter.value_measure)
            allowed.update(group.column_name for group in group_dependencies)
            # The dynamic format string is DAX too, and must name only what is declared.
            scanned = f"{expression}\n{format_expression}"
            group_hint = _undeclared_group_hint(scanned, calculation_groups, group_dependencies)
            missing_dax = tuple(
                sorted(
                    {
                        reference
                        for reference in _DAX_REFERENCE.findall(scanned)
                        if reference not in allowed
                    }
                )
            )
            if missing_dax:
                _fail(
                    "measure.unresolved-dax-reference",
                    (
                        f"measure {source.measure_id.value!r} has undeclared DAX "
                        f"references: {missing_dax!r}{group_hint}"
                    ),
                    rule_id="DD-113-measure-dependencies",
                    resource_uri=source.resource_uri,
                )
            if not home_table:
                _fail(
                    "measure.home-table-missing",
                    (f"measure {source.measure_id.value!r} has no resolvable emitted home table"),
                    rule_id="DD-113-measure-dependencies",
                    resource_uri=source.resource_uri,
                )
            known_tables = (
                {item.name for item in tables}
                | ({"dim_date"} if has_calendar else set())
                | {item.table_name for item in parameter_dependencies}
                | {group.table_name for group in group_dependencies}
            )
            referenced_tables = {
                *_DAX_QUOTED_TABLE_REFERENCE.findall(scanned),
                *_DAX_BARE_TABLE_REFERENCE.findall(scanned),
            }
            unknown_tables = tuple(sorted(referenced_tables - known_tables))
            if unknown_tables:
                _fail(
                    "measure.unresolved-dax-table-reference",
                    (
                        f"measure {source.measure_id.value!r} DAX references table(s) "
                        f"{unknown_tables!r} that are not emitted in this data product "
                        "(check for a stale prefix such as 'dim_' on an entity whose "
                        f"goldTableName does not use one){group_hint}"
                    ),
                    rule_id="DD-113-measure-dependencies",
                    resource_uri=source.resource_uri,
                )
            _check_applied_items(source, scanned, group_dependencies)
        result = GoldMeasureSpec(
            resource_uri=source.resource_uri,
            measure_id=source.measure_id.value,
            definition=source.definition.value,
            expression=expression,
            lifecycle=source.lifecycle.value,
            home_table=home_table,
            column_dependencies=tuple(column_dependencies),
            measure_dependencies=tuple(item.measure_id for item in measure_dependencies),
            data_type=source.data_type.value if source.data_type is not None else "",
            format_string=(source.format_string.value if source.format_string is not None else ""),
            folder=source.folder.value if source.folder is not None else "",
            owner_role=(source.owner_role.value if source.owner_role is not None else ""),
            tests=source.validation_tests.value,
            evidence=source.validation_evidence.value,
            emitted=source.lifecycle.value is not MeasureLifecycle.INTENT,
            display_name=_display_name(source),
            parameter_dependencies=tuple(item.parameter_id for item in parameter_dependencies),
            format_string_expression=format_expression,
            calculation_group_dependencies=tuple(item.group_id for item in group_dependencies),
        )
        visiting.remove(resource_uri)
        shaped[resource_uri] = result
        return result

    for resource_uri in sorted(by_resource):
        shape(resource_uri)
    return tuple(sorted(shaped.values(), key=lambda item: item.measure_id))


def _product_parameters(
    members: tuple["GoldDomainInput", ...],
) -> tuple[GoldParameterSpec, ...]:
    """Every member's parameters, before their items resolve (#1113, DD-262).

    Shaped in two passes because the references run both ways: a measure may read a
    parameter, and a field parameter may show a measure. A parameter's name and columns
    depend only on what was authored, so measures shape against this first pass, and the
    field items resolve once the measures exist.
    """
    shaped: list[GoldParameterSpec] = []
    owner: dict[str, str] = {}
    for member in members:
        for item in getattr(member.policy.gold, "parameters", ()) or ():
            key = item.parameter_id.casefold()
            if key in owner:
                _fail(
                    "gold.product-parameter-id-collision",
                    (
                        f"parameter {item.parameter_id!r} is authored in both {owner[key]!r} "
                        f"and {member.ontology_name!r}; a parameterId is unique in one product"
                    ),
                    rule_id="DD-262-parameter",
                    resource_uri=item.resource_uri,
                )
            owner[key] = member.ontology_name
            shaped.append(
                GoldParameterSpec(
                    resource_uri=item.resource_uri,
                    parameter_id=item.parameter_id,
                    kind=item.kind,
                    display_name=item.display_name,
                    values=item.values,
                    minimum=item.minimum,
                    maximum=item.maximum,
                    step=item.step,
                    default=item.default,
                    whole_numbers=item.whole_numbers,
                    format_string=item.format_string,
                )
            )
    return tuple(sorted(shaped, key=lambda item: item.parameter_id))


def _resolve_parameter_items(
    members: tuple["GoldDomainInput", ...],
    parameters: tuple[GoldParameterSpec, ...],
    tables: tuple[GoldTableSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    *,
    has_calendar: bool,
) -> tuple[GoldParameterSpec, ...]:
    """Resolve each field parameter's items to emitted columns and measures.

    Fail-closed, like ``goldHideColumn``: an item naming nothing would render a NAMEOF
    the engine refuses at refresh. The product file names only what its product holds
    (DD-266), so an item is never deferred or skipped.
    """
    table_names = {table.name.casefold() for table in tables}
    if has_calendar:
        table_names.add(CALENDAR_TABLE.casefold())
    columns = {
        f"{table.name}.{column.name}".casefold(): (table.name, column.name)
        for table in tables
        for column in table.columns
    }
    if has_calendar:
        columns.update(
            {
                f"{CALENDAR_TABLE}.{name}".casefold(): (CALENDAR_TABLE, name)
                for name in CALENDAR_COLUMN_NAMES
            }
        )
    emitted = {item.measure_id.casefold(): item for item in measures if item.emitted}
    authored = {
        item.resource_uri: item
        for member in members
        for item in getattr(member.policy.gold, "parameters", ()) or ()
    }
    resolved: list[GoldParameterSpec] = []
    for parameter in parameters:
        if parameter.kind is not ParameterKind.FIELD:
            resolved.append(parameter)
            continue
        items: list[GoldParameterItemSpec] = []
        for label, kind, target in authored[parameter.resource_uri].items:
            if kind == "column":
                found = columns.get(target.casefold())
                item = GoldParameterItemSpec(label, kind, *found) if found else None
            else:
                measure = emitted.get(target.casefold())
                item = (
                    GoldParameterItemSpec(label, kind, measure.home_table, measure.name)
                    if measure is not None
                    else None
                )
            if item is not None:
                items.append(item)
                continue
            value = f"{label}={kind}:{target}"
            _fail(
                "gold.parameter-item-unresolved",
                (
                    f"parameter {parameter.parameter_id!r} item {value!r} names a {kind} "
                    "this data product does not emit"
                    + (
                        " (only emitted measures can be shown, not intent ones)"
                        if kind == "measure"
                        else ""
                    )
                ),
                rule_id="DD-262-parameter",
                resource_uri=parameter.resource_uri,
            )
        if items:
            resolved.append(replace(parameter, items=tuple(items)))
    return tuple(resolved)


def _shape_calculation_groups(
    members: tuple["GoldDomainInput", ...],
    tables: tuple[GoldTableSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    parameters: tuple[GoldParameterSpec, ...],
    *,
    has_calendar: bool,
    time_intelligence: bool,
) -> tuple[GoldCalculationGroupSpec, ...]:
    """Shape every authored calculation group against the product (#1113, DD-262).

    Each item's column dependencies resolve like a measure's, and its DAX may name only
    those columns, the product's measures and its parameters' objects. Precedence is
    unique among them: two groups with one precedence have no defined order, and the
    engine refuses the model. Time Intelligence takes the next precedence above them all
    (DD-268 §5, `time_intelligence_precedence`), so it cannot collide.
    """
    groups: list[GoldCalculationGroupSpec] = []
    owner: dict[str, str] = {}
    precedence: dict[int, str] = {}
    known_tables = (
        {table.name for table in tables}
        | ({CALENDAR_TABLE} if has_calendar else set())
        | {item.table_name for item in parameters}
    )
    model_names = {item.name for item in measures if item.emitted}
    for parameter in parameters:
        model_names.update(parameter.column_names)
        if parameter.value_measure:
            model_names.add(parameter.value_measure)
    for member in members:
        for group in getattr(member.policy.gold, "calculation_groups", ()) or ():
            key = group.group_id.casefold()
            if key in owner:
                _fail(
                    "gold.product-calculation-group-id-collision",
                    (
                        f"calculation group {group.group_id!r} is authored in both "
                        f"{owner[key]!r} and {member.ontology_name!r}"
                    ),
                    rule_id="DD-262-calculation-group",
                    resource_uri=group.resource_uri,
                )
            owner[key] = member.ontology_name
            if group.precedence in precedence:
                _fail(
                    "gold.calculation-group-precedence-collision",
                    (
                        f"calculation group {group.group_id!r} has precedence "
                        f"{group.precedence}, which {precedence[group.precedence]!r} already "
                        "has; precedence is unique in a semantic model"
                    ),
                    rule_id="DD-262-calculation-group",
                    resource_uri=group.resource_uri,
                )
            precedence[group.precedence] = group.group_id
            items: list[GoldCalculationItemSpec] = []
            for item in group.items:
                dependencies: list[tuple[str, str]] = []
                for dependency in item.column_dependencies:
                    found = _column_by_property(tables, dependency, has_calendar=has_calendar)
                    if found is None:
                        _fail(
                            "calculation-group.missing-column-dependency",
                            (
                                f"calculation item {group.group_id}/{item.name} references "
                                f"unavailable Silver/Gold column {dependency!r}"
                            ),
                            rule_id="DD-262-calculation-group",
                            resource_uri=item.resource_uri,
                        )
                    dependencies.append(found)
                scanned = f"{item.expression}\n{item.format_string}"
                allowed = {column for _, column in dependencies} | model_names
                undeclared = sorted(
                    {ref for ref in _DAX_REFERENCE.findall(scanned) if ref not in allowed}
                )
                if undeclared:
                    _fail(
                        "calculation-group.unresolved-dax-reference",
                        (
                            f"calculation item {group.group_id}/{item.name} has undeclared "
                            f"DAX references {tuple(undeclared)!r}; declare each column with "
                            "calculationItemColumnDependency"
                        ),
                        rule_id="DD-262-calculation-group",
                        resource_uri=item.resource_uri,
                    )
                unknown = sorted(
                    {
                        *_DAX_QUOTED_TABLE_REFERENCE.findall(scanned),
                        *_DAX_BARE_TABLE_REFERENCE.findall(scanned),
                    }
                    - known_tables
                )
                if unknown:
                    _fail(
                        "calculation-group.unresolved-dax-table-reference",
                        (
                            f"calculation item {group.group_id}/{item.name} DAX references "
                            f"table(s) {tuple(unknown)!r} that this data product does not emit"
                        ),
                        rule_id="DD-262-calculation-group",
                        resource_uri=item.resource_uri,
                    )
                items.append(
                    GoldCalculationItemSpec(
                        name=item.name,
                        ordinal=item.ordinal,
                        expression=item.expression,
                        format_string=item.format_string,
                        column_dependencies=tuple(dependencies),
                    )
                )
            groups.append(
                GoldCalculationGroupSpec(
                    resource_uri=group.resource_uri,
                    group_id=group.group_id,
                    display_name=group.display_name,
                    precedence=group.precedence,
                    items=tuple(items),
                )
            )
    return tuple(sorted(groups, key=lambda item: item.group_id))


def _check_report_object_names(
    tables: tuple[GoldTableSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    parameters: tuple[GoldParameterSpec, ...],
    groups: tuple,
    *,
    has_calendar: bool,
    time_intelligence: bool,
) -> None:
    """Parameters and calculation groups are tables: their names are the model's (#1113).

    A parameter or group id names an emitted file, so it may not repeat a table's name
    either -- ``tables/<id>.tmdl`` would overwrite that table's definition.
    """
    taken: dict[str, str] = {
        table.name.casefold(): f"Gold table {table.name!r}" for table in tables
    }
    if has_calendar:
        taken[CALENDAR_TABLE.casefold()] = f"calendar table {CALENDAR_TABLE!r}"
    if time_intelligence:
        taken["time intelligence"] = "the Time Intelligence calculation group"
    files = {table.name.casefold() for table in tables} | (
        {CALENDAR_TABLE.casefold()} if has_calendar else set()
    )
    objects = [
        (item.parameter_id, item.display_name, "parameter", item.resource_uri, "DD-262-parameter")
        for item in parameters
    ] + [
        (
            item.group_id,
            item.display_name,
            "calculation group",
            item.resource_uri,
            "DD-262-calculation-group",
        )
        for item in groups
    ]
    for object_id, name, what, resource_uri, rule_id in objects:
        clash = taken.get(name.casefold())
        if clash is not None:
            _fail(
                "gold.report-object-name-collision",
                (
                    f"{what} {object_id!r} would be named {name!r}, which {clash} already "
                    "is; a table name is unique in a semantic model"
                ),
                rule_id=rule_id,
                resource_uri=resource_uri,
            )
        taken[name.casefold()] = f"{what} {object_id!r}"
        if what == "parameter" and object_id.casefold() in files:
            _fail(
                "gold.report-object-name-collision",
                (
                    f"parameter id {object_id!r} repeats a Gold table name, and both would "
                    f"be emitted as tables/{object_id}.tmdl"
                ),
                rule_id=rule_id,
                resource_uri=resource_uri,
            )
    measure_names = {item.name.casefold(): item.measure_id for item in measures if item.emitted}
    for parameter in parameters:
        clash = measure_names.get(parameter.value_measure.casefold())
        if parameter.value_measure and clash is not None:
            _fail(
                "gold.report-object-name-collision",
                (
                    f"parameter {parameter.parameter_id!r} emits the measure "
                    f"{parameter.value_measure!r}, which measure {clash!r} is already named"
                ),
                rule_id="DD-262-parameter",
                resource_uri=parameter.resource_uri,
            )


def _table_aliases(tables: tuple[GoldTableSpec, ...]) -> dict[str, GoldTableSpec]:
    aliases: dict[str, GoldTableSpec] = {}
    for table in tables:
        for alias in {
            table.name,
            table.source_model,
            _local_name(table.resource_uri),
        }:
            existing = aliases.get(alias.casefold())
            if existing is not None and existing != table:
                continue
            aliases[alias.casefold()] = table
    return aliases


def _shape_calendar(
    policy: MedallionPolicySpec,
    tables: tuple[GoldTableSpec, ...],
) -> GoldCalendarSpec | None:
    """Shape the product calendar and its role-playing dates (DD-113).

    A product has one calendar, declared in one of its domains, and a role may bind a fact
    from any of them (#1003). The roles are the product file's (DD-266), so a role whose
    table or column the product does not hold fails. Every such role is named, not just
    the first.
    """
    source = policy.gold.calendar
    if source is None:
        return None
    aliases = _table_aliases(tables)
    roles: list[GoldCalendarRoleSpec] = []
    names: set[str] = set()
    missing: list[str] = []
    for value in source.role_playing_dates.value:
        match = _CALENDAR_ROLE.fullmatch(value)
        if match is None:
            _fail(
                "calendar.invalid-role-binding",
                (f"rolePlayingDate {value!r} must use RoleName=GoldOrSilverTable.date_column"),
                rule_id="DD-113-calendar",
                resource_uri=source.resource_uri,
            )
        role_name = match.group("role")
        if role_name.casefold() in names:
            _fail(
                "calendar.duplicate-role",
                f"calendar role {role_name!r} is duplicated",
                rule_id="DD-113-calendar",
                resource_uri=source.resource_uri,
            )
        names.add(role_name.casefold())
        table = aliases.get(match.group("table").casefold())
        column_name = match.group("column")
        column = (
            next(
                (item for item in table.columns if item.name == column_name),
                None,
            )
            if table is not None
            else None
        )
        if column is None:
            missing.append(value)
            continue
        if column.canonical_type.kind not in {
            CanonicalTypeKind.DATE,
            CanonicalTypeKind.TIMESTAMP,
        }:
            _fail(
                "calendar.non-date-role-column",
                f"calendar role {value!r} must bind a date or timestamp column",
                rule_id="DD-113-calendar",
                resource_uri=source.resource_uri,
            )
        if column.canonical_type.kind is CanonicalTypeKind.TIMESTAMP:
            # DD-268: a timestamp matches no day of the calendar once it has a time of
            # day (#1109), so the role relates through the timestamp's date key.
            key = next(
                (item for item in table.columns if date_key_source(item) == column_name),
                None,
            )
            if key is None:
                _fail(
                    "calendar.timestamp-role-without-date-key",
                    (
                        f"calendar role {value!r} binds {column_name!r}, a timestamp with no "
                        "date key: only business timestamps get one, and this one is a "
                        "technical column. Bind the role to a business date or timestamp"
                    ),
                    rule_id="DD-268-date-key",
                    resource_uri=source.resource_uri,
                )
            roles.append(
                GoldCalendarRoleSpec(role_name, table.name, key.name, authored_column=column_name)
            )
            continue
        roles.append(GoldCalendarRoleSpec(role_name, table.name, column_name))
    if missing:
        listed = ", ".join(repr(value) for value in missing)
        _fail(
            "calendar.missing-role-column",
            (
                f"calendar role {listed} does not bind an emitted Gold column"
                if len(missing) == 1
                else f"{len(missing)} calendar roles do not bind an emitted Gold column: {listed}"
            ),
            rule_id="DD-113-calendar",
            resource_uri=source.resource_uri,
        )
    return GoldCalendarSpec(
        resource_uri=source.resource_uri,
        start_date=source.start_date.value,
        end_date=source.end_date.value,
        fiscal_year_start_month=source.fiscal_year_start_month.value,
        week_pattern=source.week_pattern.value,
        locale=source.locale.value,
        holiday_source=source.holiday_source.value,
        time_zone=source.time_zone.value,
        period_closure=source.period_closure.value,
        roles=tuple(sorted(roles, key=lambda item: item.role_name.casefold())),
        approved=source.approved,
    )


def _with_amount_currencies(policy, tables: list[GoldTableSpec]) -> list[GoldTableSpec]:
    """Record each ``goldAmountCurrency`` on its amount column (#1310, DD-275).

    Judged on the domain's own tables, before a product selects columns, so a product that
    leaves an amount out does not fail on its declaration.
    """
    declared = tuple(getattr(policy.gold, "amount_currencies", ()) or ())
    emitted = {
        table.name.casefold(): {column.name.casefold(): column.name for column in table.columns}
        for table in tables
    }
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for item in declared:
        columns = emitted.get(item.table.casefold(), {})
        for name in filter(None, (item.column, item.currency_column)):
            if name.casefold() not in columns:
                _fail(
                    "gold.unknown-amount-currency-column",
                    (
                        f"goldAmountCurrency on {item.table}.{item.column} names "
                        f"{item.table}.{name}, which this domain's Gold tables do not emit"
                    ),
                    rule_id="DD-275-amount-currency",
                    resource_uri=policy.gold.ontology_uri,
                )
        found[(item.table.casefold(), item.column.casefold())] = (
            columns.get(item.currency_column.casefold(), ""),
            item.code,
        )
    if not found:
        return tables
    return [
        replace(
            table,
            columns=tuple(
                replace(column, currency_column=currency[0], currency_code=currency[1])
                if (currency := found.get((table.name.casefold(), column.name.casefold())))
                else column
                for column in table.columns
            ),
        )
        for table in tables
    ]


def _check_excluded_columns(policy, matched: frozenset[str]) -> None:
    """Reject a ``goldExcludeColumn`` value that names nothing (#703).

    Fail-closed on purpose, mirroring ``security.missing-column-binding``: the whole
    value of the term is that a column stays out of Gold, so a stale entry -- after a
    Silver rename, or a typo -- must not read as "successfully excluded" while the column
    is being emitted again.

    *matched* is every authored value that actually removed a column, collected while the
    tables were built. The emitted set cannot answer this on its own: a correctly excluded
    column is absent from it for exactly the same reason a misspelt one is.
    """
    _check_authored_columns(
        tuple(getattr(policy.gold, "excluded_columns", ()) or ()),
        matched,
        code="gold.unknown-excluded-column",
        term="goldExcludeColumn",
        verb="excluded",
        rule_id="DD-217-gold-column",
        ontology_uri=policy.gold.ontology_uri,
    )


def _check_hidden_columns(policy, matched: frozenset[str]) -> None:
    """Reject a ``goldHideColumn`` value that names nothing (#744).

    Fail-closed for the same reason as `_check_excluded_columns`: a stale value must not
    read as "successfully hidden" while the column is back in the field list. The failure
    mode is milder than an exclusion's -- a visible column, not a leaked one -- but the
    silence is identical, and a Silver rename is exactly when an author needs to hear it.
    """
    _check_authored_columns(
        tuple(getattr(policy.gold, "hidden_columns", ()) or ()),
        matched,
        code="gold.unknown-hidden-column",
        term="goldHideColumn",
        verb="hid",
        rule_id="DD-221-gold-column-visibility",
        ontology_uri=policy.gold.ontology_uri,
    )


def _check_authored_columns(
    values: tuple[str, ...],
    matched: frozenset[str],
    *,
    code: str,
    term: str,
    verb: str,
    rule_id: str,
    ontology_uri: str,
) -> None:
    """Reject every authored ``"Table.column"`` value that matched no emitted column."""
    if not values:
        return
    # Compared case-insensitively, because `_qualified_column_names` folds the table part
    # (mirroring `_table_aliases`) while `matched` is rebuilt from the emitted table name.
    seen = {item.casefold() for item in matched}
    for value in sorted({item for item in values if item.casefold() not in seen}):
        _fail(
            code,
            (
                f"{term} {value!r} {verb} no emitted column "
                '(expected "Table.column", naming a Gold table and one of its '
                "Silver columns)"
            ),
            rule_id=rule_id,
            resource_uri=ontology_uri,
        )


def _typed_foreign_key_column(
    table: GoldTableSpec,
    property_uri: str,
    foreign_keys: tuple[SilverForeignKeySpec, ...],
    *,
    resource_uri: str = "",
) -> str | None:
    """The join column of *property_uri*'s typed Silver foreign key, or None if untyped.

    Whether *table* still emits it is the caller's question: an excluded relationship
    (#1012) is matched on this name before the emitted-column check can reject it.
    """
    typed = [item for item in foreign_keys if item.property_uri == property_uri]
    if len(typed) > 1:
        _fail(
            "gold.relationship-fk-ambiguous",
            (
                f"Silver relationship {property_uri!r} resolves to {len(typed)} "
                f"foreign-key specs on {table.source_model!r}"
            ),
            rule_id="DD-112-silver-binding",
            resource_uri=resource_uri or property_uri,
        )
    if not typed:
        return None
    descriptor = typed[0]
    if len(descriptor.columns) != 1 or len(descriptor.referenced_columns) != 1:
        _fail(
            "gold.relationship-composite-key-unsupported",
            (
                f"Silver relationship {property_uri!r} on {table.source_model!r} is "
                "a composite-key foreign key, which Gold relationship projection "
                "does not support yet"
            ),
            rule_id="DD-112-silver-binding",
            resource_uri=resource_uri or property_uri,
        )
    return descriptor.columns[0]


def _relationship_column(
    table: GoldTableSpec,
    property_uri: str,
    explicit: str,
    foreign_keys: tuple[SilverForeignKeySpec, ...] = (),
    *,
    resource_uri: str = "",
) -> str:
    # #625: the generated surrogate FK column and its `_kairos_fk_*_match_count`
    # sibling both carry the exact same provenance tag `relationship:{property_uri}`
    # on the same Silver table (kernel.py DD-133 and DD-109-temporal-fk respectively),
    # so a provenance search over emitted columns can no longer tell them apart. The
    # typed, already-materialized `SilverModelSpec.foreign_keys` is the sole authority
    # now: a match-count column is never recorded there, so it can never displace the
    # real surrogate FK the way the old provenance heuristic allowed (#619 Bug 12
    # regressed by #625).
    column_name = _typed_foreign_key_column(
        table, property_uri, foreign_keys, resource_uri=resource_uri
    )
    if column_name is not None:
        if not any(column.name == column_name for column in table.columns):
            _fail(
                "gold.relationship-column-not-emitted",
                (
                    f"Silver relationship {property_uri!r} names foreign-key column "
                    f"{column_name!r}, which {table.name!r} does not emit"
                ),
                rule_id="DD-112-silver-binding",
                resource_uri=resource_uri or property_uri,
            )
        return column_name
    # No typed Silver FK spec exists for this property (it was never wired as a real
    # join) -- fall back to a plain denormalized natural-key column, either tagged by
    # property or explicitly named by policy.
    candidates = [
        column.name for column in table.columns if f"property:{property_uri}" in column.provenance
    ]
    if explicit and any(column.name == explicit for column in table.columns):
        candidates.append(explicit)
    candidates = list(dict.fromkeys(candidates))
    return candidates[0] if len(candidates) == 1 else ""


def _has_unique_key_evidence(
    model: SilverModelSpec | None,
    column_name: str,
    *,
    filtered: bool,
) -> bool:
    """Return whether *column_name* is declared unique on *model* (#794).

    Power BI requires the "one" side of a many-to-one relationship to be unique, and
    enforces it when it builds the relationship index -- not at validation. A model with
    a non-unique key publishes, refreshes green, answers single-table measures, and then
    fails on the first query whose plan traverses the relationship.

    `_primary_key` does not consult any declared key. It walks a role priority list and
    falls back to "first non-nullable column, else first column", so on a fact it can
    land on `_source_system` -- the same value on every row of a source. `_table_tmdl`
    already refuses to mark such a column `isKey` for exactly this reason; nothing
    protected the relationship endpoint.

    Evidence is a declared single-column `SilverKeySpec`. Two things deliberately do not
    count:

    * a **composite** key, because `GoldTableSpec.primary_key` is a single column and
      cannot represent one -- so a composite grain is not evidence about this endpoint;
    * a **predicated** key (an SCD2 grain carrying `is_current = 1`) unless the emitted
      table applies the same filter, which it does only for a current-only dimension.
    """
    if model is None:
        return False
    candidates = [model.primary_key, *model.unique_keys]
    for key in candidates:
        if key is None or tuple(key.columns) != (column_name,):
            continue
        if key.predicate and not filtered:
            continue
        return True
    return False


def _column_tmdl_type(table: GoldTableSpec, column_name: str) -> str:
    for column in table.columns:
        if column.name == column_name:
            return _TMDL_TYPES.get(column.canonical_type.kind, "")
    return ""


def _drop_type_mismatches(
    relationships: list[GoldRelationshipSpec],
    by_name: dict[str, GoldTableSpec],
) -> tuple[list[GoldRelationshipSpec], list[tuple[str, str, str]]]:
    """Refuse every relationship whose two columns render as different types (DD-238).

    Direct Lake will not load such a relationship and DirectQuery joins it through an
    implicit cast, so emitting it -- even inactive -- ships a model the engine rejects or
    silently degrades. The one case seen in practice is a #794 unproven key: a fact with
    no surrogate falls back to its first non-nullable column (`_source_system`, a
    string), and an integer foreign key was joined to it. That edge answered nothing; it
    is now reported under `dropped_relationships` instead of emitted.
    """
    kept: list[GoldRelationshipSpec] = []
    dropped: list[tuple[str, str, str]] = []
    for item in relationships:
        source = by_name.get(item.source_table)
        target = by_name.get(item.target_table)
        left = _column_tmdl_type(source, item.source_column) if source else ""
        right = _column_tmdl_type(target, item.target_column) if target else ""
        if left and right and left != right:
            dropped.append(
                (
                    f"{item.source_table}.{item.source_column}",
                    f"{item.target_table}.{item.target_column}",
                    "type-mismatch",
                )
            )
            continue
        kept.append(item)
    return kept, dropped


def _shape_relationships(
    tables: tuple[GoldTableSpec, ...],
    descriptors: tuple[ForeignKeyDescriptorSpec, ...],
    silver_models: dict[str, SilverModelSpec],
    *,
    excluded: frozenset[tuple[str, str, str, str]] = frozenset(),
    matched: set[tuple[str, str, str, str]] | None = None,
    excluded_columns: frozenset[tuple[str, str]] = frozenset(),
    dead_keys: list[tuple[str, str, str, str]] | None = None,
) -> tuple[
    tuple[GoldRelationshipSpec, ...],
    tuple[tuple[str, str, str], ...],
    tuple[tuple[str, str, str], ...],
]:
    """Shape every relationship both of whose endpoints are tables in this product.

    Returns the shaped relationships and the *unresolved* ones: a foreign key whose
    source table is in the product, whose join column was materialized, and whose target
    is not here. That is a dead column in the emitted model -- the fact carries
    `customer_sk` and nothing joins it -- and before #744 it vanished with no diagnostic
    at all, which is how a cross-domain product silently lost half its star.

    A descriptor whose *source* is outside the product is not reported: that relationship
    belongs to some other product and is none of this one's business.

    An edge in *excluded* (``goldExcludeRelationship``, #1012) is left out and its key
    added to *matched*. It is matched on the foreign key's own column name, before the
    emitted-column check, so the column may also be removed with ``goldExcludeColumn``.

    A key whose target is not here has no edge to exclude, so ``goldExcludeColumn`` alone
    removes it: *excluded_columns* holds ``(table, column)``, casefolded (#1142). Each
    unresolved key that stays is appended to *dead_keys* as ``(property_uri,
    source_table, column, target_class)``.
    """
    by_resource = {table.resource_uri: table for table in tables}
    relationships: list[GoldRelationshipSpec] = []
    unresolved: list[tuple[str, str, str]] = []
    found = matched if matched is not None else set()

    def is_excluded(source_table: str, column: str, target: GoldTableSpec) -> bool:
        key = (
            source_table.casefold(),
            column.casefold(),
            target.name.casefold(),
            (target.primary_key or "").casefold(),
        )
        if key in excluded:
            found.add(key)
            return True
        return False

    for descriptor in descriptors:
        source = by_resource.get(descriptor.source_class)
        target = by_resource.get(descriptor.target_class)
        if source is None:
            continue
        source_model = silver_models.get(source.source_model)
        if excluded and target is not None:
            typed_column = _typed_foreign_key_column(
                source,
                descriptor.property_uri,
                source_model.foreign_keys if source_model is not None else (),
                resource_uri=descriptor.property_uri,
            )
            if typed_column is not None and is_excluded(source.name, typed_column, target):
                continue
        if target is None and excluded_columns:
            typed_column = _typed_foreign_key_column(
                source,
                descriptor.property_uri,
                source_model.foreign_keys if source_model is not None else (),
                resource_uri=descriptor.property_uri,
            )
            if (
                typed_column is not None
                and (source.name.casefold(), typed_column.casefold()) in excluded_columns
                and not any(column.name == typed_column for column in source.columns)
            ):
                continue
        column_name = _relationship_column(
            source,
            descriptor.property_uri,
            descriptor.silver_column_name or "",
            source_model.foreign_keys if source_model is not None else (),
            resource_uri=descriptor.property_uri,
        )
        if not column_name:
            continue
        if target is None:
            unresolved.append((descriptor.property_uri, source.name, descriptor.target_class))
            if dead_keys is not None:
                dead_keys.append(
                    (descriptor.property_uri, source.name, column_name, descriptor.target_class)
                )
            continue
        if excluded and is_excluded(source.name, column_name, target):
            continue
        if (
            source.version_binding is not None
            and source.version_binding is not DimensionVersionBinding.CURRENT
            and target.role is GoldTableRole.DIMENSION
            and target.dimension_exposure is DimensionExposure.CURRENT_ONLY
        ):
            _fail(
                "gold.incompatible-dimension-version",
                (
                    f"{source.name} uses {source.version_binding.value} but "
                    f"{target.name} exposes current rows only"
                ),
                rule_id="DD-112-dimension-version",
                resource_uri=descriptor.property_uri,
            )
        if not target.primary_key:
            _fail(
                "gold.relationship-target-key-missing",
                f"relationship target {target.name!r} has no materialized key",
                rule_id="DD-112-silver-binding",
                resource_uri=descriptor.property_uri,
            )
        # #794. Emitted inactive rather than refused: a relationship whose one side
        # is unproven is a modelling smell, not necessarily an error, and failing
        # closed would block hubs that publish today. Inactive keeps the model
        # loadable and queryable, and the product report names every one.
        proven = _has_unique_key_evidence(
            silver_models.get(target.source_model),
            target.primary_key,
            filtered=target.dimension_exposure is DimensionExposure.CURRENT_ONLY,
        )
        relationships.append(
            GoldRelationshipSpec(
                name=camel_to_snake(_local_name(descriptor.property_uri)),
                source_table=source.name,
                source_column=column_name,
                target_table=target.name,
                target_column=target.primary_key,
                cardinality="many-to-one",
                version_binding=source.version_binding,
                is_active=proven,
                inactive_reason="" if proven else "unproven-key",
            )
        )
    for bridge in tables:
        if bridge.role is not GoldTableRole.BRIDGE:
            continue
        for endpoint_uri, column_name in bridge.bridge_endpoint_bindings:
            # Absent when the endpoint was deferred rather than failed: the bridge column
            # exists but the table it points at belongs to another domain, so there is no
            # relationship to draw here. Reported via `unresolved_bridges` instead (#763).
            target = by_resource.get(endpoint_uri)
            if target is None:
                continue
            if excluded and is_excluded(bridge.name, column_name, target):
                continue
            # #1093: the bridge's own binding usually declares this edge as a Silver
            # relationship too, and the pass above has already emitted it. A second copy
            # was written inactive -- one column reported as both the active and the
            # inactive role -- and left the bridge with two fact-side edges, so its cross
            # filter was never decided. Keep the Silver edge, whose identity is stable.
            if (bridge.name, column_name, target.name, target.primary_key) in {
                (item.source_table, item.source_column, item.target_table, item.target_column)
                for item in relationships
            }:
                continue
            relationships.append(
                GoldRelationshipSpec(
                    name=f"{bridge.name}_{target.name}",
                    source_table=bridge.name,
                    source_column=column_name,
                    target_table=target.name,
                    target_column=target.primary_key,
                    # The edge's own cardinality, not the bridge's (DD-238): many bridge
                    # rows per endpoint key, one endpoint row per key. `bridgeCardinality`
                    # relates the two endpoints and stays on the table; rendering it here
                    # would declare the endpoint's unique key non-unique.
                    cardinality="many-to-one",
                    version_binding=None,
                )
            )
    relationships, dropped = _drop_type_mismatches(
        relationships, {table.name: table for table in tables}
    )
    return (
        tuple(
            sorted(
                relationships,
                key=lambda item: (
                    item.source_table,
                    item.source_column,
                    item.target_table,
                ),
            )
        ),
        tuple(sorted(set(unresolved))),
        tuple(sorted(dropped)),
    )


_PRIMARY_RELATIONSHIP = re.compile(
    r"^(?P<from_table>[A-Za-z_][A-Za-z0-9_]*)\.(?P<from_column>[A-Za-z_][A-Za-z0-9_]*)"
    r"\s*->\s*"
    r"(?P<to_table>[A-Za-z_][A-Za-z0-9_]*)\.(?P<to_column>[A-Za-z_][A-Za-z0-9_]*)$"
)


def _excluded_relationship_keys(
    members: tuple["GoldDomainInput", ...],
) -> dict[tuple[str, str, str, str], tuple[str, str]]:
    """Parse every ``goldExcludeRelationship`` into its edge key (#1012).

    Maps the key to ``(value, ontology_uri)`` so a stale value is reported as authored,
    against the domain that authored it. A malformed value fails on every path: no
    table is out of scope for a syntax error.
    """
    keys: dict[tuple[str, str, str, str], tuple[str, str]] = {}
    for member in members:
        for value in tuple(getattr(member.policy.gold, "excluded_relationships", ()) or ()):
            match = _PRIMARY_RELATIONSHIP.fullmatch(value.strip())
            if match is None:
                _fail(
                    "gold.unknown-excluded-relationship",
                    f'goldExcludeRelationship {value!r} must use "Table.column -> Table.column"',
                    rule_id="DD-112-relationship-activation",
                    resource_uri=member.policy.gold.ontology_uri,
                )
            key = (
                match.group("from_table").casefold(),
                match.group("from_column").casefold(),
                match.group("to_table").casefold(),
                match.group("to_column").casefold(),
            )
            keys.setdefault(key, (value.strip(), member.policy.gold.ontology_uri))
    return keys


def _check_excluded_relationships(
    excluded: dict[tuple[str, str, str, str], tuple[str, str]],
    matched: set[tuple[str, str, str, str]],
) -> None:
    """Reject a ``goldExcludeRelationship`` that removed nothing (#1012).

    Fail-closed like ``goldExcludeColumn`` (DD-217): the value of the term is that an edge
    is gone, so a stale one -- after a Silver rename, or a typo -- must not read as
    success while the edge is back. The product file names only edges its product holds
    (DD-266), so an edge with a table outside the product fails too.
    """
    for key in sorted(set(excluded) - matched):
        value, ontology_uri = excluded[key]
        hint = (
            "; a calendar role is removed by dropping its kairos-ext:rolePlayingDate"
            if key[2] == CALENDAR_TABLE
            else ""
        )
        _fail(
            "gold.unknown-excluded-relationship",
            f"goldExcludeRelationship {value!r} names no Silver relationship of this product"
            + hint,
            rule_id="DD-112-relationship-activation",
            resource_uri=ontology_uri,
        )


def _calendar_relationships(
    calendar: GoldCalendarSpec | None,
) -> tuple[GoldRelationshipSpec, ...]:
    """Shape one relationship per role-playing date (#792).

    These used to be invented in `_relationships_tmdl`, which meant they never appeared
    in `spec.relationships` at all -- so nothing that reasoned over the relationship set
    could see them, and they are exactly the edges that cause most of the ambiguity: N
    date roles on one fact are N paths between that fact and `dim_date`.

    The `guid_seed` preserves the renderer's old naming so a hub's relationship
    identities do not all change the first time it re-emits.
    """
    if calendar is None or not calendar.approved:
        return ()
    return tuple(
        GoldRelationshipSpec(
            name=f"calendar_{role.role_name}",
            source_table=role.table_name,
            source_column=role.column_name,
            target_table=CALENDAR_TABLE,
            target_column=CALENDAR_COLUMN,
            cardinality="many-to-one",
            version_binding=None,
            role_name=role.role_name,
            guid_seed=f"calendar.{role.role_name}",
        )
        for role in calendar.roles
    )


def _check_dax_names_timestamp_roles(calendar, measures, calculation_groups) -> None:
    """Fail DAX that still relates a timestamp role's timestamp to the calendar (DD-268).

    Every such reference is named, so a hub fixes them in one pass.
    """
    found = timestamp_role_references(
        calendar.roles, CALENDAR_TABLE, CALENDAR_COLUMN, measures, calculation_groups
    )
    if not found:
        return
    # Quoted as DAX writes a table, so the text can be searched for; the dependency is
    # named too, because changing only the expression fails the dependency check next.
    listed = "; ".join(
        f"{label} names '{role.table_name}'[{role.authored_column}] in a relationship "
        f"function, use '{role.table_name}'[{role.column_name}] and list "
        f"{role.table_name}.{role.column_name} in its measureColumnDependency"
        for label, role in found
    )
    _fail(
        "calendar.dax-names-timestamp-role",
        (
            "a calendar role on a timestamp relates through the timestamp's date key "
            f"(DD-268), so DAX must name the key: {listed}. Keep the timestamp's own "
            "dependency only where the expression still reads the timestamp"
        ),
        rule_id="DD-268-date-key",
        resource_uri=calendar.resource_uri,
    )


def _primary_relationship_keys(
    policy: MedallionPolicySpec,
    relationships: tuple[GoldRelationshipSpec, ...],
) -> frozenset[tuple[str, str, str, str]]:
    """Return the endpoints the author declared primary, failing closed on a stale one.

    Mirrors `goldExcludeColumn` (DD-217): the whole value of the term is that a specific
    relationship stays active, so a value matching nothing must not read as success.

    The product file names only edges its product holds (DD-266), so nothing is deferred
    or skipped.
    """
    declared = tuple(getattr(policy.gold, "primary_relationships", ()) or ())
    if not declared:
        return frozenset()
    available = {
        (
            item.source_table.casefold(),
            item.source_column.casefold(),
            item.target_table.casefold(),
            item.target_column.casefold(),
        )
        for item in relationships
    }
    keys: set[tuple[str, str, str, str]] = set()
    for value in declared:
        match = _PRIMARY_RELATIONSHIP.fullmatch(value.strip())
        if match is None:
            _fail(
                "gold.unknown-primary-relationship",
                (f'goldPrimaryRelationship {value!r} must use "Table.column -> Table.column"'),
                rule_id="DD-112-relationship-activation",
                resource_uri=policy.gold.ontology_uri,
            )
        key = (
            match.group("from_table").casefold(),
            match.group("from_column").casefold(),
            match.group("to_table").casefold(),
            match.group("to_column").casefold(),
        )
        if key not in available and key[2] == CALENDAR_TABLE.casefold():
            # DD-268: a role on a timestamp now relates through the timestamp's date key,
            # so a value written before then still names the timestamp.
            keyed = (key[0], date_key_name(key[1]).casefold(), key[2], key[3])
            if keyed in available:
                key = keyed
        if key not in available:
            _fail(
                "gold.unknown-primary-relationship",
                f"goldPrimaryRelationship {value!r} names no emitted relationship",
                rule_id="DD-112-relationship-activation",
                resource_uri=policy.gold.ontology_uri,
            )
        keys.add(key)
    return frozenset(keys)


def _filter_arcs(item: GoldRelationshipSpec) -> tuple[tuple[str, str], ...]:
    """The directions a filter crosses *item* in: one-side to many-side, and back if both."""
    arcs = ((item.target_table, item.source_table),)
    if item.bidirectional:
        arcs += ((item.source_table, item.target_table),)
    return arcs


def _resolve_ambiguous_paths(
    relationships: tuple[GoldRelationshipSpec, ...],
    primary: frozenset[tuple[str, str, str, str]],
) -> tuple[GoldRelationshipSpec, ...]:
    """Deactivate every relationship that would add a second filter path (#792, #1012).

    Power BI allows one *active* filter path between any two tables, and refuses to load
    a model with two, reporting one offending pair per attempt. On the product that
    surfaced this, 21 of 50 edges were ambiguous -- 21 round trips to discover by
    publishing, one pass to compute here.

    A path is *directed*: a filter crosses a many-to-one edge from its one side to its
    many side, and back only when the edge filters both ways. An edge is kept unless,
    with it, some table would reach another along two routes (or reach itself). The
    first version treated the edges as undirected and kept a spanning forest, which
    deactivated the ordinary bus matrix -- two facts sharing two dimensions form an
    undirected cycle, yet no filter reaches any table twice (#1012).

    Edges are considered in a fixed priority order so the choice is deterministic and
    reviewable: whatever the author declared primary, then the ordinary foreign-key and
    bridge edges, then the calendar roles. Within a group the existing sort order applies.
    Keeping role edges last means a business relationship is never deactivated in favour
    of a date role. An edge this function deactivated before is a candidate again, so the
    product can resolve twice: once to decide the bridge directions, once with them.
    """

    def priority(item: GoldRelationshipSpec) -> tuple[int, str, str, str]:
        key = (
            item.source_table.casefold(),
            item.source_column.casefold(),
            item.target_table.casefold(),
            item.target_column.casefold(),
        )
        if key in primary:
            rank = 0
        elif not item.role_name:
            rank = 1
        else:
            rank = 2
        return (rank, item.source_table, item.source_column, item.target_table)

    successors: dict[str, set[str]] = {}
    predecessors: dict[str, set[str]] = {}

    def closure(start: str, graph: dict[str, set[str]]) -> set[str]:
        seen = {start}
        stack = [start]
        while stack:
            for other in graph.get(stack.pop(), ()):
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        return seen

    def reaches(start: str) -> set[str]:
        """Every table a filter on *start* reaches over at least one edge."""
        seen: set[str] = set()
        stack = list(successors.get(start, ()))
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                stack.extend(successors.get(node, ()))
        return seen

    def ambiguous(tail: str, head: str) -> bool:
        # A new route from every table that reaches `tail` to every table `head`
        # reaches. It is a second route wherever the first already existed.
        heads = closure(head, successors)
        return any(
            origin in heads or not heads.isdisjoint(reaches(origin))
            for origin in closure(tail, predecessors)
        )

    active: set[int] = set()
    for item in sorted(relationships, key=priority):
        # An edge already deactivated for its own reason (#794: the one side carries
        # no declared unique key) must not claim a path, or a sound relationship would
        # be deactivated in favour of an unsound one.
        if not item.is_active and item.inactive_reason != "ambiguous-path":
            continue
        arcs = _filter_arcs(item)
        # Both arcs of a two-way edge are tested before either is added: together they
        # are one edge, and a filter crossing it and straight back is not a second route.
        if any(ambiguous(tail, head) for tail, head in arcs):
            continue
        for tail, head in arcs:
            successors.setdefault(tail, set()).add(head)
            predecessors.setdefault(head, set()).add(tail)
        active.add(id(item))
    return tuple(
        (
            replace(item, is_active=True, inactive_reason="")
            if item.inactive_reason == "ambiguous-path"
            else item
        )
        if id(item) in active
        else replace(
            item,
            is_active=False,
            inactive_reason=item.inactive_reason or "ambiguous-path",
            # A default two-way filter on an edge that carries no filter is noise in the
            # report; an authored one is kept as authored.
            **(
                {"bidirectional": False, "cross_filter_reason": ""}
                if item.cross_filter_reason == "bridge-default"
                else {}
            ),
        )
        for item in relationships
    )


def _shape_tables(
    policy: MedallionPolicySpec,
    registry: SilverRegistry,
    silver_models: tuple[SilverModelSpec, ...],
    ontology_name: str,
    ontology_version: str,
    *,
    perspectives: tuple | None = None,
) -> tuple[GoldTableSpec, ...]:
    """Shape one domain's authored Gold tables against its own compiled Silver registry.

    Split out of the product assembly for #744. Tables are the only part of a data product
    that is genuinely per-domain: a table is materialized by the compile of the domain that
    binds it, so this runs once per participating domain. Everything that *spans* tables --
    relationships, measures, the calendar, security, perspectives -- is assembled afterwards
    over the union, because crossing the domain boundary is the whole point of a product.
    """
    profile_value = policy.gold.profile
    if profile_value is None or policy.gold.schema is None:
        _fail(
            "gold.profile-missing",
            "Gold projection requires an explicit registered product profile and schema",
            rule_id="DD-112-profile",
        )
    # Called for its fail-closed side effect, not its value: `get` raises on a profile
    # this build does not register, and this domain's tables must not be shaped under a
    # profile the product assembler would then reject.
    policy.gold_registry.get(profile_value.value)
    names = dict(registry.names)
    registry_columns = dict(registry.columns)
    versions = dict(registry.versions)
    models = {model.identity.model_name: model for model in silver_models}
    incremental = {item.resource_uri: item for item in policy.incremental}
    perspective_by_table = {
        resource_uri: tuple(
            perspective.name
            for perspective in (
                policy.gold.perspectives if perspectives is None else perspectives
            )
            if resource_uri in perspective.table_uris
        )
        for resource_uri in names
    }
    tables: list[GoldTableSpec] = []
    used_names: set[str] = set()
    #: Authored `goldExcludeColumn` values that actually removed a column (#703).
    excluded_matched: set[str] = set()
    #: Authored `goldHideColumn` values that actually hid a column (#744).
    hidden_matched: set[str] = set()
    for authored in policy.gold.tables:
        if not _IDENTIFIER.fullmatch(authored.table_name.value):
            _fail(
                "gold.invalid-table-name",
                f"invalid Gold table identifier {authored.table_name.value!r}",
                rule_id="DD-112-table-role",
                resource_uri=authored.resource_uri,
            )
        if authored.table_name.value.casefold() in used_names:
            _fail(
                "gold.duplicate-table-name",
                f"duplicate Gold table name {authored.table_name.value!r}",
                rule_id="DD-112-table-role",
                resource_uri=authored.resource_uri,
            )
        used_names.add(authored.table_name.value.casefold())
        actual_name = names.get(authored.resource_uri)
        if actual_name is None:
            _fail(
                "gold.unmaterialized-silver-source",
                (
                    f"Gold table {authored.table_name.value!r} has no actual "
                    f"materialized Silver registry entry in domain {ontology_name!r}. "
                    "A Gold table is only materialized by the compile of the domain that "
                    "actually binds it -- an owl:imports of a sibling domain resolves that "
                    "domain's classes but does not carry its compiled Silver bindings. If "
                    "this table belongs to another domain, author it in a separate Gold "
                    f"extension on that domain (model/extensions/<domain>-gold-ext.ttl) and "
                    "emit it with its own `emit-gold <domain>`; a data product spanning a "
                    "cross-domain relationship needs one extension per owning domain."
                ),
                rule_id="DD-112-silver-binding",
                resource_uri=authored.resource_uri,
            )
        if authored.source_model.value != actual_name:
            _fail(
                "gold.source-model-drift",
                (
                    f"authored source model {authored.source_model.value!r} does not "
                    f"match Silver registry model {actual_name!r}"
                ),
                rule_id="DD-112-silver-binding",
                resource_uri=authored.resource_uri,
            )
        actual_version = versions.get(actual_name, ontology_version)
        if not actual_version or authored.source_version.value != actual_version:
            _fail(
                "gold.source-version-drift",
                (
                    f"gold table {authored.table_name.value!r} (silver model "
                    f"{actual_name!r}, domain {ontology_name!r}) pins goldSourceVersion "
                    f"{authored.source_version.value!r} but the domain's owl:versionInfo "
                    f"is {actual_version!r}; update kairos-ext:goldSourceVersion in "
                    f"model/extensions/{ontology_name}-gold-ext.ttl after re-validating "
                    "the Gold table"
                ),
                rule_id="DD-112-silver-binding",
                resource_uri=authored.resource_uri,
            )
        model = models.get(actual_name)
        if model is None:
            _fail(
                "gold.silver-model-plan-missing",
                f"Silver registry model {actual_name!r} has no logical materialization",
                rule_id="DD-112-silver-binding",
                resource_uri=authored.resource_uri,
            )
        actual_columns = frozenset(column.name for column in model.columns)
        if actual_columns != registry_columns.get(actual_name, frozenset()):
            _fail(
                "gold.silver-registry-drift",
                f"Silver registry columns drifted for model {actual_name!r}",
                rule_id="DD-110-parity",
                resource_uri=authored.resource_uri,
            )
        authority = model.authority
        history = authority.history if authority is not None else None
        scd_type = history.scd_type.value.value if history is not None else ""
        if (
            authored.dimension_exposure
            and authored.dimension_exposure.value
            in {DimensionExposure.HISTORY_ONLY, DimensionExposure.DUAL}
            and history is not None
            and history.scd_type.value is not ScdType.TYPE_2
        ):
            _fail(
                "gold.dimension-history-unavailable",
                (
                    f"dimension {authored.table_name.value!r} requests history "
                    "exposure but its Silver authority is not SCD2"
                ),
                rule_id="DD-112-dimension",
                resource_uri=authored.resource_uri,
            )
        unique_key: tuple[str, ...] = ()
        updated_at = ""
        if authored.role.value is GoldTableRole.FACT:
            runtime = incremental.get(authored.incremental_policy_ref or "")
            if runtime is not None:
                unique_key = runtime.merge_identity.value
                updated_at = runtime.ordering.source_updated_at.value
                missing_runtime_columns = tuple(
                    value for value in (*unique_key, updated_at) if value not in actual_columns
                )
                if missing_runtime_columns:
                    _fail(
                        "gold.fact-runtime-column-missing",
                        (
                            f"fact {authored.table_name.value!r} runtime policy references "
                            f"unmaterialized Silver columns {missing_runtime_columns!r}"
                        ),
                        rule_id="DD-112-fact",
                        resource_uri=authored.resource_uri,
                    )
        weight = authored.bridge_weight_column.value if authored.bridge_weight_column else ""
        if weight and weight not in actual_columns:
            _fail(
                "gold.bridge-weight-column-missing",
                f"bridge weight column {weight!r} is not materialized by Silver",
                rule_id="DD-112-bridge",
                resource_uri=authored.resource_uri,
            )
        endpoint_bindings: list[tuple[str, str]] = []
        if authored.bridge_endpoint_bindings is not None:
            endpoints = authored.bridge_endpoints.value if authored.bridge_endpoints else ()
            for value in authored.bridge_endpoint_bindings.value:
                if "=" not in value:
                    _fail(
                        "gold.invalid-bridge-endpoint-binding",
                        (
                            f"bridge endpoint binding {value!r} must use "
                            "EndpointResource=column_name"
                        ),
                        rule_id="DD-112-bridge",
                        resource_uri=authored.resource_uri,
                    )
                endpoint_name, column_name = value.rsplit("=", 1)
                matching = tuple(
                    endpoint
                    for endpoint in endpoints
                    if endpoint == endpoint_name or _local_name(endpoint) == endpoint_name
                )
                if len(matching) != 1 or column_name not in actual_columns:
                    _fail(
                        "gold.invalid-bridge-endpoint-binding",
                        (
                            f"bridge endpoint binding {value!r} does not resolve "
                            "one endpoint and one emitted Silver column"
                        ),
                        rule_id="DD-112-bridge",
                        resource_uri=authored.resource_uri,
                    )
                endpoint_bindings.append((matching[0], column_name))
            if {item[0] for item in endpoint_bindings} != set(endpoints):
                _fail(
                    "gold.incomplete-bridge-endpoint-bindings",
                    "each bridge endpoint requires exactly one column binding",
                    rule_id="DD-112-bridge",
                    resource_uri=authored.resource_uri,
                )
        table_excluded = _excluded_column_names(policy, authored.table_name.value)
        # As-of columns (DD-269) are Gold columns too, so they can be excluded and hidden
        # like the Silver model's own (#1278).
        as_of_excludable, as_of_hideable = _as_of_column_names(
            policy, authored.table_name.value
        )
        excluded_matched.update(
            f"{authored.table_name.value}.{name}"
            for name in table_excluded
            if name in as_of_excludable or any(column.name == name for column in model.columns)
        )
        table_hidden = _hidden_column_names(policy, authored.table_name.value)
        hidden_matched.update(
            f"{authored.table_name.value}.{name}"
            for name in table_hidden
            # An excluded column is not in the product at all, so hiding it matched
            # nothing -- the author has two annotations fighting over one column and
            # should hear about it.
            if name not in table_excluded
            and (name in as_of_hideable or any(column.name == name for column in model.columns))
        )
        emitted_columns = _columns(model, authored.resource_uri, table_excluded, table_hidden)
        emitted_columns = (
            *emitted_columns,
            *_as_of_columns(
                policy,
                authored,
                model,
                emitted_columns,
                authored.resource_uri,
                excluded=table_excluded,
                hidden=table_hidden,
            ),
        )
        tables.append(
            GoldTableSpec(
                resource_uri=authored.resource_uri,
                name=authored.table_name.value,
                schema_name=policy.gold.schema.value,
                role=authored.role.value,
                source_model=actual_name,
                source_version=actual_version,
                columns=emitted_columns,
                primary_key=_emitted_primary_key(
                    model,
                    emitted_columns,
                    authored.resource_uri,
                ),
                fact_grain=(authored.fact_grain.value if authored.fact_grain is not None else ""),
                fact_type=(authored.fact_type.value if authored.fact_type is not None else None),
                version_binding=(
                    authored.version_binding.value if authored.version_binding is not None else None
                ),
                correction=(authored.correction.value if authored.correction is not None else None),
                late_arrival=(
                    authored.late_arrival.value if authored.late_arrival is not None else None
                ),
                incremental_policy_ref=authored.incremental_policy_ref or "",
                incremental_unique_key=unique_key,
                incremental_updated_at=updated_at,
                dimension_exposure=(
                    authored.dimension_exposure.value
                    if authored.dimension_exposure is not None
                    else None
                ),
                silver_scd_type=scd_type,
                bridge_grain=(
                    authored.bridge_grain.value if authored.bridge_grain is not None else ""
                ),
                bridge_endpoints=(
                    authored.bridge_endpoints.value
                    if authored.bridge_endpoints is not None
                    else None
                ),
                bridge_endpoint_bindings=tuple(endpoint_bindings),
                bridge_cardinality=(
                    authored.bridge_cardinality.value
                    if authored.bridge_cardinality is not None
                    else None
                ),
                bridge_weight_column=weight,
                bridge_allocation=(
                    authored.bridge_allocation.value
                    if authored.bridge_allocation is not None
                    else ""
                ),
                perspectives=tuple(sorted(perspective_by_table.get(authored.resource_uri, ()))),
            )
        )
    _check_excluded_columns(policy, frozenset(excluded_matched))
    _check_hidden_columns(policy, frozenset(hidden_matched))
    _check_as_of_tables(policy, {item.name.casefold() for item in tables})
    tables = _with_amount_currencies(policy, tables)
    return tuple(sorted(tables, key=lambda item: (item.role.value, item.name)))


#: The settings that make two calendar profiles the same calendar (#859). Role-playing
#: dates are deliberately absent: each domain binds its own date columns, and those are
#: unioned rather than compared.
_CALENDAR_IDENTITY = (
    "start_date",
    "end_date",
    "fiscal_year_start_month",
    "week_pattern",
    "locale",
    "holiday_source",
    "time_zone",
    "period_closure",
    "approval_status",
)


def _product_calendar(members):
    """The product's one calendar policy, and the other profiles merged into it (#859).

    DD-112 allows one calendar per data product. DD-228 lets a shared conformed domain --
    typically party -- carry a calendar several products read, while a fact domain in the
    same product declares one too. When the two are identical in every setting they are
    one calendar with two contributors, exactly as the dbt lane already treats them
    (#849); their role-playing dates are unioned. Only a real difference in bounds, week
    pattern, fiscal start or the rest is a conflict.
    """
    declaring = sorted(
        (member for member in members if member.policy.gold.calendar is not None),
        key=lambda member: member.ontology_name,
    )
    if not declaring:
        return None, ()
    owner = declaring[0]
    if len(declaring) == 1:
        return owner.policy, ()
    base = owner.policy.gold.calendar
    for member in declaring[1:]:
        other = member.policy.gold.calendar
        different = [
            name
            for name in _CALENDAR_IDENTITY
            if getattr(base, name).value != getattr(other, name).value
        ]
        if different:
            names = ", ".join(m.ontology_name for m in declaring)
            _fail(
                "gold.product-calendar-conflict",
                (
                    f"{len(declaring)} domains declare a calendar profile for this Gold "
                    f"product ({names}) and they differ in {', '.join(different)}; one "
                    "calendar per product (DD-112) -- make them identical, or let one "
                    "domain declare it"
                ),
                rule_id="DD-112-profile",
            )
    roles: list[str] = []
    for member in declaring:
        for value in member.policy.gold.calendar.role_playing_dates.value:
            if value not in roles:
                roles.append(value)
    merged = replace(base, role_playing_dates=replace(base.role_playing_dates, value=tuple(roles)))
    policy = replace(owner.policy, gold=replace(owner.policy.gold, calendar=merged))
    return policy, tuple(m.policy.gold.calendar.resource_uri for m in declaring[1:])


def _sole(
    members: tuple["GoldDomainInput", ...],
    pick,
    *,
    code: str,
    what: str,
) -> "GoldDomainInput | None":
    """Return the one member that declares *what*, or fail if several do.

    A data product has exactly one calendar and one security policy. Both are naturally
    hub-wide concerns that happen to be authored per domain, so the rule is that one
    participating domain declares it and the product inherits it -- which is what makes a
    hub-wide calendar possible at all (#744). Two competing declarations have no defensible
    merge, so they fail rather than silently picking one.
    """
    declaring = [member for member in members if pick(member) is not None]
    if len(declaring) > 1:
        names = ", ".join(sorted(member.ontology_name for member in declaring))
        _fail(
            code,
            (
                f"{len(declaring)} domains declare a {what} for this data product "
                f"({names}); exactly one participating domain may declare it"
            ),
            rule_id="DD-112-profile",
        )
    return declaring[0] if declaring else None


_CROSS_FILTER = re.compile(
    r"^(?P<edge>.+?)\s*=\s*(?P<direction>both|single)$",
)


def _bridge_cross_filters(
    members: tuple["GoldDomainInput", ...],
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
) -> tuple[tuple[GoldRelationshipSpec, ...], tuple[str, ...]]:
    """Decide which edges filter both ways, and name the bridges left undecided (DD-238).

    A bridge is two many-to-one edges. With both single-direction, a filter on one
    endpoint reaches the bridge and stops: the bridge cannot filter the other endpoint,
    so a slicer on the far side never reaches the fact and that path returns wrong
    numbers. The edge towards the fact-side endpoint must filter both ways.

    An endpoint is fact-side when it is a fact, or the target of an active relationship
    from a fact. Exactly one fact-side endpoint decides the default; none or two leave it
    undecided, because guessing a direction changes numbers. The author decides it with
    ``goldRelationshipCrossFilter``, fail-closed like ``goldPrimaryRelationship``.

    A direction chosen here can make a route ambiguous that was not -- a filter crossing
    the bridge both ways reaches further -- so the product resolves the paths again once
    the directions are decided (#1012).
    """
    by_name = {table.name: table for table in tables}
    facts = {table.name for table in tables if table.role is GoldTableRole.FACT}
    fact_targets = {
        item.target_table
        for item in relationships
        if item.is_active and item.source_table in facts
    }
    decided: dict[int, tuple[bool, str]] = {}
    undecided: list[str] = []
    for bridge in tables:
        if (
            bridge.role is not GoldTableRole.BRIDGE
            or bridge.bridge_cardinality is not BridgeCardinality.MANY_TO_MANY
        ):
            continue
        edges = [
            item
            for item in relationships
            if item.source_table == bridge.name and item.target_table in by_name
        ]
        fact_side = [
            item for item in edges if item.target_table in facts | fact_targets
        ]
        if len(fact_side) == 1 and fact_side[0].is_active:
            decided[id(fact_side[0])] = (True, "bridge-default")
        else:
            undecided.append(bridge.name)

    keyed = {_relationship_key(item): item for item in relationships}
    authored_bridges: set[str] = set()
    for member in members:
        for value in tuple(getattr(member.policy.gold, "relationship_cross_filters", ()) or ()):
            match = _CROSS_FILTER.fullmatch(value.strip())
            edge = _PRIMARY_RELATIONSHIP.fullmatch(match.group("edge")) if match else None
            if edge is None:
                _fail(
                    "gold.unknown-relationship-cross-filter",
                    (
                        f"goldRelationshipCrossFilter {value!r} must read "
                        '"Table.column -> Table.column = both|single"'
                    ),
                    rule_id="DD-238-relationship-direction",
                    resource_uri=member.policy.gold.ontology_uri,
                )
            target = keyed.get(
                (
                    edge.group("from_table").casefold(),
                    edge.group("from_column").casefold(),
                    edge.group("to_table").casefold(),
                    edge.group("to_column").casefold(),
                )
            )
            if target is None:
                _fail(
                    "gold.unknown-relationship-cross-filter",
                    f"goldRelationshipCrossFilter {value!r} names no emitted relationship",
                    rule_id="DD-238-relationship-direction",
                    resource_uri=member.policy.gold.ontology_uri,
                )
            decided[id(target)] = (match.group("direction") == "both", "authored")
            authored_bridges.add(target.source_table)

    shaped = tuple(
        replace(item, bidirectional=decided[id(item)][0], cross_filter_reason=decided[id(item)][1])
        if id(item) in decided
        else item
        for item in relationships
    )
    return shaped, tuple(sorted(set(undecided) - authored_bridges))


def _relationship_key(item: GoldRelationshipSpec) -> tuple[str, str, str, str]:
    return (
        item.source_table.casefold(),
        item.source_column.casefold(),
        item.target_table.casefold(),
        item.target_column.casefold(),
    )


_PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _check_schema_names(tables) -> tuple[GoldAdvisory, ...]:
    """Warn on a ``goldSchema`` that needs brackets in every query (#1267, DD-272).

    ``gold_reference-data`` is a delimited identifier on Fabric Warehouse and Databricks
    alike. Not blocking: a hub may already have built and granted such a schema.
    """
    findings: list[GoldAdvisory] = []
    for schema in sorted({table.schema_name for table in tables}):
        if _PLAIN_IDENTIFIER.fullmatch(schema):
            continue
        fixed = re.sub(r"[^A-Za-z0-9_]", "_", schema)
        findings.append(
            GoldAdvisory(
                "gold.schema-not-portable",
                f"goldSchema {schema!r} is not a plain SQL identifier, so every query must "
                f"bracket it; use letters, digits and underscores, for example {fixed!r}. "
                "Name schemas by layer and domain, never by data product",
            )
        )
    return tuple(findings)


def _check_withdrawn_currencies(members) -> tuple[GoldAdvisory, ...]:
    """Warn on an amount declared in a currency ISO 4217 has withdrawn (DD-275).

    Not blocking: historic amounts can be in one.
    """
    return tuple(
        GoldAdvisory(
            "gold.withdrawn-currency-code",
            f"goldAmountCurrency declares {item.table}.{item.column} in {item.code}, a code "
            "ISO 4217 has withdrawn; confirm that the amounts are historic, or name the "
            "currency that replaced it",
            member.policy.gold.ontology_uri,
        )
        for member in members
        for item in getattr(member.policy.gold, "amount_currencies", ()) or ()
        if item.withdrawn
    )


def _shape_bpa_ignores(
    members: tuple["GoldDomainInput", ...],
    tables: tuple[GoldTableSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    *,
    has_calendar: bool,
    parameters: tuple[GoldParameterSpec, ...] = (),
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> tuple[BpaIgnore, ...]:
    """Resolve every authored ``bpaIgnoreRule`` to an emitted object (DD-238).

    Fail-closed, like ``goldExcludeColumn`` (DD-217): an exception naming nothing must
    not read as a recorded decision. The product file names only what its product holds
    (DD-266), so nothing is deferred or skipped.
    """
    table_names = {table.name.casefold(): table.name for table in tables}
    columns = {
        f"{table.name}.{column.name}".casefold(): f"{table.name}.{column.name}"
        for table in tables
        for column in table.columns
    }
    if has_calendar:
        table_names["dim_date"] = "dim_date"
        columns.update({f"dim_date.{name}": f"dim_date.{name}" for name in CALENDAR_COLUMN_NAMES})
    # #1113: a parameter or calculation group is a table a practice exception may name.
    for parameter in parameters:
        table_names[parameter.table_name.casefold()] = parameter.table_name
        columns.update(
            {
                f"{parameter.table_name}.{name}".casefold(): f"{parameter.table_name}.{name}"
                for name in parameter.column_names
            }
        )
    for group in calculation_groups:
        table_names[group.display_name.casefold()] = group.display_name
    emitted_measures = {item.measure_id.casefold(): item.measure_id for item in measures if item.emitted}
    edges = {
        _relationship_key(item): (
            f"{item.source_table}.{item.source_column} -> "
            f"{item.target_table}.{item.target_column}"
        )
        for item in relationships
    }
    resolved: dict[tuple[str, str, str], BpaIgnore] = {}
    for member in members:
        for value in tuple(getattr(member.policy.gold, "bpa_ignore_rules", ()) or ()):
            try:
                item = parse_bpa_ignore(value)
            except BpaIgnoreError as exc:
                _fail(
                    exc.code,
                    str(exc),
                    rule_id="DD-238-bpa-profile",
                    resource_uri=member.policy.gold.ontology_uri,
                )
            if item.kind == "model":
                target = ""
            elif item.kind == "table":
                target = table_names.get(item.target.casefold())
            elif item.kind == "column":
                target = columns.get(item.target.casefold())
            elif item.kind == "measure":
                target = emitted_measures.get(item.target.casefold())
            else:
                match = _PRIMARY_RELATIONSHIP.fullmatch(item.target)
                target = (
                    edges.get(
                        (
                            match.group("from_table").casefold(),
                            match.group("from_column").casefold(),
                            match.group("to_table").casefold(),
                            match.group("to_column").casefold(),
                        )
                    )
                    if match is not None
                    else None
                )
            if target is None:
                _fail(
                    "gold.bpa-ignore-unknown-target",
                    (
                        f"bpaIgnoreRule {value!r} names {item.kind} {item.target!r}, which "
                        "this data product does not emit"
                    ),
                    rule_id="DD-238-bpa-profile",
                    resource_uri=member.policy.gold.ontology_uri,
                )
            resolved[(item.rule_id, item.kind, target.casefold())] = replace(item, target=target)
    return tuple(resolved[key] for key in sorted(resolved))


def _product_selection(members) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The product file's ``goldSelectTable`` and ``goldSelectColumn`` values (DD-266 §4)."""
    tables: list[str] = []
    columns: list[str] = []
    for member in members:
        if member.product_model:
            tables.extend(getattr(member.policy.gold, "selected_tables", ()) or ())
            columns.extend(getattr(member.policy.gold, "selected_columns", ()) or ())
    return tuple(tables), tuple(columns)


def _select_tables(ordered, selected_tables, selected_columns, members):
    """Keep the tables the product selects; return (kept, left out, keep the calendar).

    No selection keeps every table and the calendar. Once anything is selected, a table is
    kept when ``goldSelectTable`` names it or a ``goldSelectColumn`` value names one of its
    columns, and ``dim_date`` when it is named so or a date role is authored.
    """
    has_roles = any(
        member.policy.gold.calendar is not None
        and member.policy.gold.calendar.role_playing_dates.value
        for member in members
    )
    if not selected_tables and not selected_columns:
        return ordered, (), True
    names = {table.name.casefold() for table in ordered}
    calendar = CALENDAR_TABLE.casefold()
    unknown = sorted(
        value for value in selected_tables if value.casefold() not in names | {calendar}
    )
    if unknown:
        _fail(
            "gold.unknown-selected-table",
            (
                f"goldSelectTable {', '.join(repr(value) for value in unknown)} names no Gold "
                f"table of this product (its tables: {', '.join(sorted(names))})"
            ),
            rule_id="DD-266-product-model",
        )
    malformed = sorted(value for value in selected_columns if "." not in value)
    if malformed:
        _fail(
            "gold.unknown-selected-column",
            (
                f"goldSelectColumn {', '.join(repr(value) for value in malformed)} must be "
                '"Table.column"'
            ),
            rule_id="DD-266-product-model",
        )
    wanted = {value.casefold() for value in selected_tables} | {
        value.split(".", 1)[0].casefold() for value in selected_columns
    }
    stray = sorted(
        value
        for value in selected_columns
        if value.split(".", 1)[0].casefold() not in names | {calendar}
    )
    if stray:
        _fail(
            "gold.unknown-selected-column",
            (
                f"goldSelectColumn {', '.join(repr(value) for value in stray)} names no Gold "
                "table of this product"
            ),
            rule_id="DD-266-product-model",
        )
    columns_of = {
        table.name.casefold(): {column.name.casefold() for column in table.columns}
        for table in ordered
    }
    missing = sorted(
        value
        for value in selected_columns
        if value.split(".", 1)[0].casefold() != calendar
        and value.split(".", 1)[1].casefold() not in columns_of[value.split(".", 1)[0].casefold()]
    )
    if missing:
        _fail(
            "gold.unknown-selected-column",
            f"goldSelectColumn {', '.join(repr(value) for value in missing)} names no column",
            rule_id="DD-266-product-model",
        )
    kept = tuple(table for table in ordered if table.name.casefold() in wanted)
    left_out = tuple(table for table in ordered if table.name.casefold() not in wanted)
    return kept, left_out, calendar in wanted or has_roles


def _check_domains_used(members, ordered, owner_of, keep_calendar) -> None:
    """Fail a domain the product lists that contributes no table (DD-266 §7).

    A domain whose only contribution is the calendar it declares counts as used.
    """
    contributing = {owner_of[table.name.casefold()] for table in ordered}
    unused = sorted(
        member.ontology_name
        for member in members
        if not member.product_model
        and member.ontology_name not in contributing
        and not (keep_calendar and member.policy.gold.calendar is not None)
    )
    if unused:
        _fail(
            "gold.product-domain-unused",
            (
                f"domain(s) {', '.join(unused)} contribute no table to this data product: "
                "select one of their tables in the product file, or take the domain out of "
                "the product's kairos.yaml entry"
            ),
            rule_id="DD-266-product-model",
        )


def _select_columns(ordered, selected_columns, relationships, members):
    """Keep the columns ``goldSelectColumn`` names, plus the keys the model needs, hidden.

    Applies to the tables a value names; the others keep every column. A table keeps its
    primary key, the columns of every relationship the model keeps, its bridge weight and
    the columns a kept ``goldHideColumn`` names. A ``goldHideColumn`` value whose column
    the selection left out fails; an unknown column already failed in `_select_tables`.
    """
    chosen: dict[str, set[str]] = {}
    for value in selected_columns:
        table, column = value.split(".", 1)
        chosen.setdefault(table.casefold(), set()).add(column.casefold())
    related: dict[str, set[str]] = {}
    for item in relationships:
        related.setdefault(item.source_table.casefold(), set()).add(item.source_column.casefold())
        related.setdefault(item.target_table.casefold(), set()).add(item.target_column.casefold())
    result: list[GoldTableSpec] = []
    removed: set[tuple[str, str]] = set()
    for table in ordered:
        wanted = chosen.get(table.name.casefold())
        if wanted is None:
            result.append(table)
            continue
        needed = related.get(table.name.casefold(), set()) | {
            (table.primary_key or "").casefold(),
            (table.bridge_weight_column or "").casefold(),
        }
        # A kept column keeps the column it sorts by, or its sortByColumn names nothing.
        needed |= {
            column.sort_by.casefold()
            for column in table.columns
            if column.sort_by and column.name.casefold() in wanted
        }
        columns = []
        for column in table.columns:
            name = column.name.casefold()
            if name in wanted:
                columns.append(column)
            elif name in needed:
                columns.append(replace(column, hidden=True))
            else:
                removed.add((table.name.casefold(), name))
        result.append(replace(table, columns=tuple(columns)))
    hidden = sorted(
        value
        for member in members
        for value in getattr(member.policy.gold, "hidden_columns", ()) or ()
        if "." in value and tuple(part.casefold() for part in value.split(".", 1)) in removed
    )
    if hidden:
        _fail(
            "gold.unknown-hidden-column",
            (
                f"goldHideColumn {', '.join(repr(value) for value in hidden)} names a column "
                "this product's selection leaves out"
            ),
            rule_id="DD-266-product-model",
        )
    return tuple(result)


def _shape_dimensional_product(
    members: tuple["GoldDomainInput", ...],
    product_name: str,
    *,
    defer_bridges: bool = False,
) -> DimensionalGoldSpec:
    """Assemble one data product from one or more compiled domains (#744).

    A single-domain product is the N=1 case of this rather than a separate path, so a hub
    that declares no product keeps emitting exactly what it emitted before.
    """
    primary = members[0]
    profile_value = primary.policy.gold.profile
    if profile_value is None or primary.policy.gold.schema is None:
        _fail(
            "gold.profile-missing",
            "Gold projection requires an explicit registered product profile and schema",
            rule_id="DD-112-profile",
        )
    profile = primary.policy.gold_registry.get(profile_value.value)

    tables: list[GoldTableSpec] = []
    owner_of: dict[str, str] = {}
    # DD-266: a product file's perspectives name classes of every domain it reads.
    model_perspectives = tuple(
        item for member in members if member.product_model for item in member.policy.gold.perspectives
    )
    for member in members:
        for table in _shape_tables(
            member.policy,
            member.registry,
            member.silver_models,
            member.ontology_name,
            member.ontology_version,
            perspectives=tuple(member.policy.gold.perspectives) + model_perspectives,
        ):
            owner = owner_of.get(table.name.casefold())
            if owner is not None:
                _fail(
                    "gold.product-table-name-collision",
                    (
                        f"Gold table {table.name!r} is authored in both {owner!r} and "
                        f"{member.ontology_name!r}; one semantic model cannot carry two "
                        "tables under one name -- rename one with kairos-ext:goldTableName"
                    ),
                    rule_id="DD-112-table-role",
                    resource_uri=table.resource_uri,
                )
            owner_of[table.name.casefold()] = member.ontology_name
            tables.append(
                table
                if not member.shared
                else replace(table, shared=True, owner_domain=member.ontology_name)
            )
    ordered = tuple(sorted(tables, key=lambda item: (item.role.value, item.name)))
    # DD-266 §4: the product file's allow-list. Tables first, so that relationships,
    # bridges, the calendar and every reference are judged on what the model holds.
    selected_tables, selected_columns = _product_selection(members)
    ordered, deselected, keep_calendar = _select_tables(
        ordered, selected_tables, selected_columns, members
    )
    deselected_uris = frozenset(table.resource_uri for table in deselected)
    if not defer_bridges:
        _check_domains_used(members, ordered, owner_of, keep_calendar)

    # Checked over the union, not per domain: a bridge may span two domains' tables.
    # `defer_bridges` is the single-domain compile, where the union is a union of one and
    # the other endpoint is legitimately out of scope. Failing there made a cross-domain
    # bridge -- the construct that gives Power BI a customer slicer over consignments, and
    # the reason `bridge` exists -- impossible to author at all (#763).
    included = {table.resource_uri for table in ordered}
    unresolved_bridges: list[tuple[str, str]] = []
    omitted_bridges: set[str] = set()
    for table in ordered:
        if table.role is not GoldTableRole.BRIDGE:
            continue
        endpoints = set(table.bridge_endpoints or ())
        missing = sorted(endpoints - included)
        if table.bridge_endpoints is None or missing:
            if defer_bridges:
                unresolved_bridges.extend((table.name, uri) for uri in missing)
                continue
            # #1092: a shared domain is read for its conformed dimensions. A bridge it also
            # owns may join a fact only the building product has; in a product without
            # that endpoint the bridge relates nothing, so it is left out here -- with the
            # measures that read it -- instead of failing the product.
            if table.shared and table.bridge_endpoints is not None:
                omitted_bridges.add(table.name)
                unresolved_bridges.extend((table.name, uri) for uri in missing)
                continue
            _fail(
                "gold.bridge-endpoint-not-materialized",
                f"bridge {table.name!r} endpoints must both be explicit Gold tables",
                rule_id="DD-112-bridge",
                resource_uri=table.resource_uri,
            )

    if omitted_bridges:
        ordered = tuple(table for table in ordered if table.name not in omitted_bridges)

    models: dict[str, SilverModelSpec] = {}
    descriptors: list[ForeignKeyDescriptorSpec] = []
    for member in members:
        models.update({model.identity.model_name: model for model in member.silver_models})
        descriptors.extend(member.foreign_keys.descriptors)
    # The calendar is shaped *before* the relationships it contributes edges to: each
    # role-playing date is a path between its fact and `dim_date`, and the path
    # resolution below cannot resolve ambiguity it cannot see (#792).
    calendar_policy, contributing = _product_calendar(members)
    if not keep_calendar:
        calendar_policy, contributing = None, ()
    calendar = (
        _shape_calendar(calendar_policy, ordered)
        if calendar_policy is not None
        else None
    )
    if calendar is not None and contributing:
        calendar = replace(calendar, contributing_profiles=contributing)

    excluded_relationships = _excluded_relationship_keys(members)
    matched_exclusions: set[tuple[str, str, str, str]] = set()
    excluded_columns = frozenset(
        (table.name.casefold(), column.casefold())
        for table in ordered
        for member in members
        for column in _excluded_column_names(member.policy, table.name)
    )
    dead_keys: list[tuple[str, str, str, str]] = []
    relationships, unresolved, dropped_relationships = _shape_relationships(
        ordered,
        tuple(descriptors),
        models,
        excluded=frozenset(excluded_relationships),
        matched=matched_exclusions,
        excluded_columns=excluded_columns,
        dead_keys=dead_keys,
    )
    if deselected_uris:
        # A key to a table the selection left out is a choice, not a missing domain.
        unresolved = tuple(item for item in unresolved if item[2] not in deselected_uris)
        dead_keys = [item for item in dead_keys if item[3] not in deselected_uris]
    # #1142: a dead key whose target class a domain of this product binds in Silver is
    # not a missing domain -- the domain is here, and nobody decided whether the class
    # is a dimension. That is a design question with its own practice; the rest stay
    # `unresolved_relationships`, fixed by adding the owning domain to the product.
    bound_here = {
        model.identity.class_uri for member in members for model in member.silver_models
    }
    dimension_keys = tuple(sorted(set(item for item in dead_keys if item[3] in bound_here)))
    absent_keys = tuple(sorted(set(item for item in dead_keys if item[3] not in bound_here)))
    relationships = relationships + _calendar_relationships(calendar)
    _check_excluded_relationships(excluded_relationships, matched_exclusions)
    declared_primary: frozenset[tuple[str, str, str, str]] = frozenset()
    for member in members:
        declared_primary |= _primary_relationship_keys(member.policy, relationships)
    relationships = _resolve_ambiguous_paths(relationships, declared_primary)
    relationships, undecided_bridge_filters = _bridge_cross_filters(
        members, ordered, relationships
    )
    # Again with the directions just decided: an edge that filters both ways reaches
    # further, so it can make a route ambiguous that was not before (#1012).
    relationships = _resolve_ambiguous_paths(relationships, declared_primary)
    if selected_columns:
        ordered = _select_columns(ordered, selected_columns, relationships, members)

    base_parameters = _product_parameters(members)
    parameter_map = {item.parameter_id.casefold(): item for item in base_parameters}
    applicable_groups = _applicable_groups(
        members, time_intelligence=calendar is not None and calendar.approved
    )
    measures: list[GoldMeasureSpec] = []
    measure_owner: dict[str, str] = {}
    for member in members:
        for measure in _shape_measures(
            member.policy,
            ordered,
            has_calendar=calendar is not None,
            parameters=parameter_map,
            relationships=relationships,
            calculation_groups=applicable_groups,
        ):
            owner = measure_owner.get(measure.measure_id.casefold())
            if owner is not None:
                _fail(
                    "gold.product-measure-id-collision",
                    (
                        f"measure {measure.measure_id!r} is authored in both {owner!r} and "
                        f"{member.ontology_name!r}; a measure name is unique in one model"
                    ),
                    rule_id="DD-113-measure-lifecycle",
                    resource_uri=measure.resource_uri,
                )
            measure_owner[measure.measure_id.casefold()] = member.ontology_name
            measures.append(measure)

    perspectives: list[tuple[str, tuple[str, ...]]] = []
    perspective_owner: dict[str, str] = {}
    shaped_uris = {table.resource_uri for table in ordered}
    for member in members:
        for item in member.policy.gold.perspectives:
            unknown = sorted(set(item.table_uris) - shaped_uris) if member.product_model else []
            if unknown:
                # DD-266: a product file names classes of other domains, so a perspective
                # on a class this product holds no table for is an authoring error.
                _fail(
                    "gold.perspective-unknown-table",
                    (
                        f"perspective {item.name!r} is set on {', '.join(unknown)}, which "
                        "this data product holds no table for"
                    ),
                    rule_id="DD-266-product-model",
                    resource_uri=unknown[0],
                )
            owner = perspective_owner.get(item.name.casefold())
            if owner is not None:
                # One `perspectives.tmdl` per model, so two blocks under one name is not a
                # merge the projector may guess at. Caught here rather than left to the
                # TOM gate, which `--skip-tmdl-validation` turns off.
                _fail(
                    "gold.product-perspective-collision",
                    (
                        f"perspective {item.name!r} is authored in both {owner!r} and "
                        f"{member.ontology_name!r}; a perspective name is unique in one "
                        "semantic model"
                    ),
                    rule_id="DD-112-profile",
                )
            perspective_owner[item.name.casefold()] = member.ontology_name
            perspectives.append(
                (
                    item.name,
                    tuple(
                        sorted(
                            table.name for table in ordered if table.resource_uri in item.table_uris
                        )
                    ),
                )
            )
    ordered_measures = tuple(sorted(measures, key=lambda item: item.measure_id))
    _check_measure_names(ordered_measures, ordered, base_parameters)
    # #1113: parameters and calculation groups, after the measures they may name.
    time_intelligence = calendar is not None and calendar.approved
    _check_report_object_names(
        ordered,
        ordered_measures,
        base_parameters,
        tuple(
            group
            for member in members
            for group in getattr(member.policy.gold, "calculation_groups", ()) or ()
        ),
        has_calendar=calendar is not None,
        time_intelligence=time_intelligence,
    )
    parameters = _resolve_parameter_items(
        members,
        base_parameters,
        ordered,
        ordered_measures,
        has_calendar=time_intelligence,
    )
    calculation_groups = _shape_calculation_groups(
        members,
        ordered,
        ordered_measures,
        parameters,
        has_calendar=calendar is not None,
        time_intelligence=time_intelligence,
    )
    bpa_ignores = _shape_bpa_ignores(
        members,
        ordered,
        ordered_measures,
        relationships,
        has_calendar=calendar is not None and calendar.approved,
        parameters=parameters,
        calculation_groups=calculation_groups,
    )
    advisories = check_product(ordered, ordered_measures, bpa_ignores)
    advisories += _check_schema_names(ordered)
    advisories += _check_withdrawn_currencies(members)
    if calendar is not None:
        _check_dax_names_timestamp_roles(calendar, ordered_measures, calculation_groups)
    if not defer_bridges:
        # Product level only (DD-240): on one domain of a product, half the model is
        # missing, so a route can look ambiguous -- or not -- for that reason alone.
        advisories += check_model_shape(
            ordered,
            relationships,
            bpa_ignores,
            dimension_keys=dimension_keys,
            absent_keys=absent_keys,
            measures=ordered_measures,
            calendar_table=CALENDAR_TABLE if calendar is not None and calendar.approved else "",
            calculation_groups=calculation_groups,
            calendar_time_zone=calendar.time_zone if calendar is not None else "",
            fiscal_year_start_month=calendar.fiscal_year_start_month if calendar else 1,
            timestamp_roles=frozenset(
                role.role_name for role in (calendar.roles if calendar else ()) if role.authored_column
            ),
        )
    registry_names: list[tuple[str, str]] = []
    registry_columns: list[tuple[str, frozenset[str]]] = []
    for member in members:
        registry_names.extend(member.registry.names)
        registry_columns.extend(member.registry.columns)

    return DimensionalGoldSpec(
        profile=profile.name,
        profile_version=profile.version,
        ontology_name=product_name,
        ontology_version=primary.ontology_version,
        schema_name=primary.policy.gold.schema.value,
        adapter=primary.policy.target_adapter.value.value,
        tables=ordered,
        relationships=relationships,
        measures=ordered_measures,
        calendar=calendar,
        security=None,
        perspectives=tuple(sorted(perspectives)),
        silver_registry_names=tuple(sorted(set(registry_names))),
        silver_registry_columns=tuple(sorted(set(registry_columns))),
        domains=tuple(member.ontology_name for member in members if not member.product_model),
        unresolved_relationships=unresolved,
        dimension_keys=dimension_keys,
        unresolved_bridges=tuple(sorted(set(unresolved_bridges))),
        excluded_relationships=tuple(
            sorted(
                excluded_relationships[key][0]
                for key in matched_exclusions
            )
        ),
        bpa_ignores=bpa_ignores,
        undecided_bridge_filters=undecided_bridge_filters,
        advisories=tuple((item.code, item.message, item.resource_uri) for item in advisories),
        dropped_relationships=dropped_relationships,
        parameters=parameters,
        calculation_groups=calculation_groups,
    )


def _shape_dimensional(
    policy: MedallionPolicySpec,
    registry: SilverRegistry,
    silver_models: tuple[SilverModelSpec, ...],
    foreign_keys: ForeignKeyPolicy,
    ontology_name: str,
    ontology_version: str,
) -> DimensionalGoldSpec:
    """The single-domain product: one member, named after its own domain."""
    return _shape_dimensional_product(
        (
            GoldDomainInput(
                policy=policy,
                registry=registry,
                silver_models=silver_models,
                foreign_keys=foreign_keys,
                ontology_name=ontology_name,
                ontology_version=ontology_version,
            ),
        ),
        ontology_name,
        defer_bridges=True,
    )


GoldProfileBuilder = Callable[
    [
        MedallionPolicySpec,
        SilverRegistry,
        tuple[SilverModelSpec, ...],
        ForeignKeyPolicy,
        str,
        str,
    ],
    GoldProductLogicalSpec,
]

_PROFILE_BUILDERS: dict[GoldProfileName, GoldProfileBuilder] = {
    GoldProfileName.DIMENSIONAL_POWERBI_V1: _shape_dimensional,
}


def shape_gold_product(
    policy: MedallionPolicySpec,
    registry: SilverRegistry,
    silver_models: tuple[SilverModelSpec, ...],
    foreign_keys: ForeignKeyPolicy,
    *,
    ontology_name: str,
    ontology_version: str,
    required: bool = False,
) -> GoldProductLogicalSpec | None:
    """Dispatch one exact registered profile; no generic dimensional fallback exists."""
    profile = policy.gold.profile
    if profile is None:
        if required:
            _fail(
                "gold.profile-missing",
                "Gold projection requires goldProductProfile",
                rule_id="DD-112-profile",
            )
        return None
    registered = policy.gold_registry.get(profile.value)
    builder = _PROFILE_BUILDERS.get(registered.name)
    if builder is None:
        _fail(
            "gold.profile-not-implemented",
            f"registered Gold profile {registered.name.value!r} has no implementation",
            rule_id="DD-112-profile",
        )
    return builder(
        policy,
        registry,
        silver_models,
        foreign_keys,
        ontology_name,
        ontology_version,
    )


def shape_gold_products(
    members: tuple[GoldDomainInput, ...],
    *,
    product_name: str,
    required: bool = False,
) -> GoldProductLogicalSpec | None:
    """Dispatch one registered profile over every domain participating in a product.

    Every participating domain must author the same profile: the product is one semantic
    model, and a profile decides how that model is shaped, so two answers would have no
    meaning. Only ``dimensional-powerbi-v1`` exists today, which makes the check cheap now
    and load-bearing the moment a second profile is registered.
    """
    if not members:
        _fail(
            "gold.product-without-domains",
            f"Data product {product_name!r} has no participating domain",
            rule_id="DD-222-gold-product-scope",
        )
    unprofiled = [member.ontology_name for member in members if member.policy.gold.profile is None]
    if unprofiled:
        if required:
            _fail(
                "gold.profile-missing",
                (
                    f"Data product {product_name!r} includes domain(s) "
                    f"{', '.join(sorted(unprofiled))} that author no goldProductProfile; "
                    "every participating domain must author its own Gold extension"
                ),
                rule_id="DD-112-profile",
            )
        return None
    profiles = {member.policy.gold.profile.value for member in members}
    if len(profiles) > 1:
        _fail(
            "gold.product-profile-conflict",
            (
                f"Data product {product_name!r} spans domains authoring different product "
                f"profiles ({', '.join(sorted(str(item) for item in profiles))}); one "
                "product is one semantic model and takes one profile"
            ),
            rule_id="DD-112-profile",
        )
    primary = members[0]
    registered = primary.policy.gold_registry.get(primary.policy.gold.profile.value)
    if _PROFILE_BUILDERS.get(registered.name) is None:
        _fail(
            "gold.profile-not-implemented",
            f"registered Gold profile {registered.name.value!r} has no implementation",
            rule_id="DD-112-profile",
        )
    return _shape_dimensional_product(members, product_name)


def with_security(spec: DimensionalGoldSpec, policy: SecurityPolicySpec) -> DimensionalGoldSpec:
    """Apply a product's security policy to the shaped product (DD-263).

    Security is authored per product in ``model/security/``, so it is applied here, once
    the product is whole: every table a policy names is known, and coverage is judged on
    the relationships the product actually has. An unreached fact blocks, because it
    would be visible to every user of the role.
    """
    security = shape_security(policy, spec.tables, _table_aliases(spec.tables))
    advisories = check_security_coverage(
        security,
        spec.tables,
        spec.relationships,
        spec.measures,
        calculation_groups=spec.calculation_groups,
    )
    security = replace(
        security, coverage=coverage_paths(security, spec.tables, spec.relationships)
    )
    return replace(
        spec,
        security=security,
        advisories=spec.advisories
        + tuple((item.code, item.message, item.resource_uri) for item in advisories),
    )
