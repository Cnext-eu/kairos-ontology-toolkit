# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Immutable data product specifications and physical plans (DD-112/DD-113)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .bpa_profile import BpaIgnore
from .policy_specs import (
    BridgeCardinality,
    CanonicalTypeSpec,
    CorrectionAction,
    DimensionExposure,
    DimensionVersionBinding,
    FactType,
    GoldProfileName,
    GoldTableRole,
    LateArrivalAction,
    MeasureLifecycle,
    ParameterKind,
)


class GoldContractError(ValueError):
    """An authored data product cannot be bound to actual Silver materialization.

    ``findings`` holds every error a check collected before raising (DD-263: a product's
    security findings are reported together, not one per run). For a single error it is
    the error itself.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        rule_id: str,
        resource_uri: str = "",
        findings: tuple["GoldContractError", ...] = (),
    ) -> None:
        self.code = code
        self.rule_id = rule_id
        self.resource_uri = resource_uri
        self.message = message
        self.blocking_rules = ((rule_id, message),)
        self.findings = findings or (self,)
        super().__init__(f"{code}: {message}")

    @classmethod
    def collected(cls, errors: "list[GoldContractError] | tuple[GoldContractError, ...]"):
        """One error carrying every one of *errors*; the error itself when there is one."""
        errors = tuple(item for error in errors for item in error.findings)
        if len(errors) == 1:
            return errors[0]
        first = errors[0]
        error = cls(
            first.code,
            f"{len(errors)} findings:\n" + "\n".join(f"  - {item}" for item in errors),
            rule_id=first.rule_id,
            resource_uri=first.resource_uri,
            findings=errors,
        )
        error.blocking_rules = tuple(rule for item in errors for rule in item.blocking_rules)
        return error


class GoldProductLogicalSpec(Protocol):
    """Common contract implemented by each profile-specific logical product."""

    profile: GoldProfileName
    profile_version: str
    ontology_name: str
    ontology_version: str
    adapter: str


class GoldProductPhysicalSpec(Protocol):
    """Common contract implemented by each profile-specific physical plan."""

    profile: GoldProfileName
    profile_version: str
    adapter: str
    adapter_version: str


@dataclass(frozen=True, slots=True)
class GoldColumnSpec:
    source_name: str
    name: str
    canonical_type: CanonicalTypeSpec
    nullable: bool
    role: str
    comment: str
    provenance: tuple[str, ...]
    #: Emitted as TMDL ``isHidden``. A hidden column is still in the model -- it carries
    #: relationships, feeds DAX and can be granted by a role -- it is only kept out of a
    #: report author's field list. Contrast ``goldExcludeColumn`` (DD-217), which removes
    #: the column from the product entirely.
    hidden: bool = False
    #: SQL the dbt model selects for this column instead of ``source_name``. Empty means a
    #: passthrough. Only a derived column sets it, such as the date key beside a business
    #: timestamp (DD-268); ``source_name`` then names the Silver column it derives from.
    expression: str = ""
    #: The column this one sorts by in the semantic model (TMDL ``sortByColumn``). Set on
    #: an as-of bucket's label, which sorts by its order column (DD-269).
    sort_by: str = ""
    #: The only values the column may hold, tested in the dbt build (DD-269 buckets).
    accepted_values: tuple[str, ...] = ()
    #: The timestamp whose stored day an as-of days column counts from (DD-269, #1278).
    #: Not rendered: it lets the product check warn when the calendar is not in UTC.
    stored_day_of: str = ""
    #: The currency of an amount column (``goldAmountCurrency``, DD-275): the column of the
    #: same table that holds it, or the one code of every row. Not rendered: the product
    #: check reads it to report a measure that mixes currencies.
    currency_column: str = ""
    currency_code: str = ""


#: Provenance of the date key a business timestamp gets (DD-268): the derivation names the
#: timestamp, never a `property:` tag. A copied `property:` tag would make a measure on the
#: timestamp's property resolve to two columns (`_column_by_property`).
DATE_KEY_RULE = "rule:DD-268"
DATE_KEY_DERIVATION = "derived:date-of:"


def date_key_name(column_name: str) -> str:
    """Return the name of the date key beside the timestamp *column_name* (DD-268)."""
    return f"{column_name}_date"


def date_key_source(column: GoldColumnSpec) -> str:
    """Return the timestamp *column* is the date key of, or ``""`` (DD-268)."""
    for item in column.provenance:
        if item.startswith(DATE_KEY_DERIVATION):
            return item[len(DATE_KEY_DERIVATION) :]
    return ""


@dataclass(frozen=True, slots=True)
class GoldTableSpec:
    resource_uri: str
    name: str
    schema_name: str
    role: GoldTableRole
    source_model: str
    source_version: str
    columns: tuple[GoldColumnSpec, ...]
    primary_key: str
    fact_grain: str = ""
    fact_type: FactType | None = None
    version_binding: DimensionVersionBinding | None = None
    correction: CorrectionAction | None = None
    late_arrival: LateArrivalAction | None = None
    incremental_policy_ref: str = ""
    incremental_unique_key: tuple[str, ...] = ()
    incremental_updated_at: str = ""
    dimension_exposure: DimensionExposure | None = None
    silver_scd_type: str = ""
    bridge_grain: str = ""
    bridge_endpoints: tuple[str, str] | None = None
    bridge_endpoint_bindings: tuple[tuple[str, str], ...] = ()
    bridge_cardinality: BridgeCardinality | None = None
    bridge_weight_column: str = ""
    bridge_allocation: str = ""
    perspectives: tuple[str, ...] = ()
    #: True when this table reaches the product from a domain the hub declared shared
    #: (#829) -- a conformed dimension the product *reads* rather than builds. It is
    #: materialized once by its own domain's compile, into that domain's `goldSchema`,
    #: which is why `schema_name` above is already per-table rather than per-product.
    shared: bool = False
    #: The domain that binds and materializes this table. Empty for a table the product
    #: owns, where the product's own domains already answer the question.
    owner_domain: str = ""


@dataclass(frozen=True, slots=True)
class GoldRelationshipSpec:
    name: str
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    cardinality: str
    version_binding: DimensionVersionBinding | None
    role_name: str = ""
    #: False for a relationship Power BI must not filter through (#792). Only one filter
    #: path between any two tables may be active, so an edge that would add a second --
    #: a surplus date role on a fact, a snowflake shortcut duplicating a two-hop path --
    #: is emitted `isActive: false`. Paths are directed (#1012): two facts sharing two
    #: dimensions keep every edge. It stays in the model and DAX can still traverse
    #: it with USERELATIONSHIP.
    is_active: bool = True
    #: Overrides the seed the emitted TMDL relationship name is derived from. Calendar
    #: role edges were invented in the renderer under a `calendar.<role>` seed before
    #: #792 moved them into the shaper; keeping the seed keeps a hub's relationship
    #: identities stable, and in Fabric a renamed relationship is a *new* one.
    guid_seed: str = ""
    #: Why this relationship is inactive, for the product report. "ambiguous-path" when
    #: it would add a second filter route between two tables (#792, #1012); "unproven-key" when the one side has no declared unique
    #: key to back the cardinality (#794). Empty for an active relationship.
    inactive_reason: str = ""
    #: True when Power BI filters both ways across this edge (DD-238). Only a bridge's
    #: edge to its fact-side endpoint defaults to it, so a filter on the far endpoint
    #: can reach the fact; everything else stays single-direction.
    bidirectional: bool = False
    #: Why the direction is what it is, for the product report: "bridge-default" or
    #: "authored". Empty for an ordinary single-direction edge.
    cross_filter_reason: str = ""


@dataclass(frozen=True, slots=True)
class GoldMeasureSpec:
    resource_uri: str
    measure_id: str
    definition: str
    expression: str
    lifecycle: MeasureLifecycle
    home_table: str
    column_dependencies: tuple[tuple[str, str], ...]
    measure_dependencies: tuple[str, ...]
    data_type: str
    format_string: str
    folder: str
    owner_role: str
    tests: tuple[str, ...]
    evidence: tuple[str, ...]
    emitted: bool
    #: ``kairos-ext:measureDisplayName`` (DD-238). Empty keeps ``measure_id`` as the name.
    display_name: str = ""
    #: Parameter ids this measure reads (#1113), each resolved to a product parameter.
    parameter_dependencies: tuple[str, ...] = ()
    #: DAX of a dynamic format string (#1113), emitted as ``formatStringDefinition``.
    format_string_expression: str = ""
    #: Ids of the calculation groups whose items this measure applies (#1303, DD-273).
    calculation_group_dependencies: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        """The name the semantic model carries, and so the one DAX must reference."""
        return self.display_name or self.measure_id


@dataclass(frozen=True, slots=True)
class GoldParameterItemSpec:
    """One resolved field-parameter item: what the viewer sees, and what it shows."""

    label: str
    #: "column" or "measure".
    kind: str
    #: The table the column or measure lives on, as the model names it.
    table: str
    #: The column name, or the measure's model name (its display name when it has one).
    name: str


@dataclass(frozen=True, slots=True)
class GoldParameterSpec:
    """A report parameter, shaped against the product it belongs to (#1113, DD-262).

    Emitted as a disconnected calculated table: no relationship, no Direct Lake data.
    """

    resource_uri: str
    parameter_id: str
    kind: ParameterKind
    display_name: str
    items: tuple[GoldParameterItemSpec, ...] = ()
    values: tuple[str, ...] = ()
    minimum: str = ""
    maximum: str = ""
    step: str = ""
    default: str = ""
    whole_numbers: bool = True
    format_string: str = ""

    @property
    def table_name(self) -> str:
        return self.display_name

    @property
    def order_column(self) -> str:
        """The hidden column a field or selector sorts by; none for a range."""
        return "" if self.kind is ParameterKind.RANGE else f"{self.display_name} Order"

    @property
    def fields_column(self) -> str:
        """A field parameter's hidden NAMEOF column; none for the other kinds."""
        return f"{self.display_name} Fields" if self.kind is ParameterKind.FIELD else ""

    @property
    def value_measure(self) -> str:
        """``<name> Value``: what a selector or range reads as one value; none for a field."""
        return "" if self.kind is ParameterKind.FIELD else f"{self.display_name} Value"

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(
            name for name in (self.display_name, self.fields_column, self.order_column) if name
        )


@dataclass(frozen=True, slots=True)
class GoldCalculationItemSpec:
    name: str
    ordinal: int
    expression: str
    format_string: str
    column_dependencies: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class GoldCalculationGroupSpec:
    """An authored calculation group, shaped against its product (#1113, DD-262)."""

    resource_uri: str
    group_id: str
    display_name: str
    precedence: int
    items: tuple[GoldCalculationItemSpec, ...]


@dataclass(frozen=True, slots=True)
class GoldCalendarRoleSpec:
    role_name: str
    table_name: str
    #: The column the role relates through: the authored column, or for a role bound to a
    #: timestamp, that timestamp's date key (DD-268).
    column_name: str
    #: The column the role was authored on, when it differs from ``column_name``.
    authored_column: str = ""


@dataclass(frozen=True, slots=True)
class GoldCalendarSpec:
    resource_uri: str
    start_date: str
    end_date: str
    fiscal_year_start_month: int
    week_pattern: str
    locale: str
    holiday_source: str
    time_zone: str
    period_closure: str
    roles: tuple[GoldCalendarRoleSpec, ...]
    approved: bool
    #: The other calendar profiles, identical in every setting, that contributed roles to
    #: this one (#859). Empty for a product with one declaring domain.
    contributing_profiles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GoldSecuritySpec:
    """A security policy resolved against one shaped data product (DD-263, DD-265)."""

    resource_uri: str
    identity_expression: str
    #: A user must pass every grant table (AND); inside one, any grant may match (OR).
    grant_tables: tuple["GoldGrantTableSpec", ...]
    #: The one role the policy generates. Roles are unioned, so a second role would have
    #: to carry every filter too and could never differ.
    role: str = "Reader"
    #: The ``model/security/`` file that declares the policy.
    source_path: str = ""
    positive_tests: tuple[str, ...] = ()
    negative_tests: tuple[str, ...] = ()
    test_evidence: tuple[str, ...] = ()
    wildcard: str = "*"
    #: Dimensions the policy secures too (``securityProtectedTable``), as model names.
    protected_tables: tuple[str, ...] = ()
    #: Facts and bridges exempt from coverage (``securityPublicTable``), as
    #: ``(model name, reason)``.
    public_tables: tuple[tuple[str, str], ...] = ()
    #: How each fact and bridge is reached, for review: ``(table, grant table model name,
    #: path)``, the path being the model tables from a target to the table, or
    #: ``("public",)`` for a ``securityPublicTable``.
    coverage: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    #: The values of a grant table's condition column this product reads (DD-274).
    condition_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GoldGrantLookupSpec:
    """A lookup through a Gold table, resolved against the shaped model (DD-263)."""

    table_name: str
    key_column: str
    return_column: str
    condition_column: str = ""
    condition_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GoldGrantTargetSpec:
    """One resolved target: the model table it filters and the columns it matches (ORed)."""

    table_name: str
    columns: tuple[str, ...]
    lookup: GoldGrantLookupSpec | None = None


@dataclass(frozen=True, slots=True)
class GoldGrantDimensionSpec:
    """One grant dimension resolved against the product's tables (DD-265).

    ``targets`` holds one target per Gold table the grant table filters, in table order,
    except the tables in ``not_applicable`` (#1197): there the dimension is not matched,
    and only its blank guard is kept. A target's columns are columns of that table; the
    grant's value matching any of them is enough. A target's ``lookup`` is only ever set
    on the single dimension of a list: the value is then matched with the lookup's key
    column, and the lookup's return column with the target's columns.
    """

    column: str
    #: ``string`` or ``int64``.
    tmdl_type: str
    #: The value meaning "any". Empty only for a list that has none.
    wildcard: str
    targets: tuple[GoldGrantTargetSpec, ...]
    #: ``(model table, reason)`` for each table of the grant table this dimension does
    #: not apply to (``grantNotApplicable``, #1197), in table order.
    not_applicable: tuple[tuple[str, str], ...] = ()

    def on(self, table_name: str) -> GoldGrantTargetSpec:
        """This dimension's target on one of the grant table's Gold tables."""
        return next(item for item in self.targets if item.table_name == table_name)

    def applies_on(self, table_name: str) -> bool:
        """False on a table declared ``grantNotApplicable`` for this dimension."""
        return all(name != table_name for name, _reason in self.not_applicable)


@dataclass(frozen=True, slots=True)
class GoldGrantTableSpec:
    """A grant table as the semantic model carries it: hidden, no relationships (DD-265).

    One row per grant, one column per dimension. ``target_tables`` are the Gold tables
    it filters, usually one: a table's row filter shows a row when any of the user's
    grants matches it on every dimension that applies there. Every dimension names its
    columns on each table, or declares that it does not apply to it (#1197). On a table
    every dimension skips, a list's only one included, the filter shows every row to a
    user who holds a usable grant, and no row to anyone else (#1273).
    """

    model_name: str
    schema: str
    table_name: str
    user_column: str
    grant_id_column: str
    target_tables: tuple[str, ...]
    dimensions: tuple[GoldGrantDimensionSpec, ...]
    #: The column naming the data product a row is for (DD-274), or empty: every row of
    #: the user is read.
    condition_column: str = ""

    def matched_on(self, table_name: str) -> bool:
        """False on a table every dimension declares ``grantNotApplicable`` (#1273)."""
        return any(item.applies_on(table_name) for item in self.dimensions)


@dataclass(frozen=True, slots=True)
class DimensionalGoldSpec:
    profile: GoldProfileName
    profile_version: str
    ontology_name: str
    ontology_version: str
    schema_name: str
    adapter: str
    tables: tuple[GoldTableSpec, ...]
    relationships: tuple[GoldRelationshipSpec, ...]
    measures: tuple[GoldMeasureSpec, ...]
    calendar: GoldCalendarSpec | None
    security: GoldSecuritySpec | None
    perspectives: tuple[tuple[str, tuple[str, ...]], ...]
    silver_registry_names: tuple[tuple[str, str], ...]
    silver_registry_columns: tuple[tuple[str, frozenset[str]], ...]
    #: Every ontology domain contributing tables to this product, in declaration order
    #: (#744). A single-domain product carries exactly its own domain.
    domains: tuple[str, ...] = ()
    #: ``(property_uri, source_table, target_class)`` for each foreign key whose join
    #: column was materialized but whose target table is not in this product -- a dead
    #: column in the emitted model. Reported rather than raised: the fix is an authoring
    #: decision (add the owning domain to the product, or accept the column), and before
    #: #744 this vanished silently, which is how a cross-domain product lost half its star.
    unresolved_relationships: tuple[tuple[str, str, str], ...] = ()
    #: The entries of ``unresolved_relationships`` whose target class a domain of this
    #: product binds in Silver, each ``(property_uri, source_table, column,
    #: target_class)``: the owning domain is here, but no Gold table carries the class,
    #: so adding the domain is not the fix (#1142). Reported as the practice
    #: ``semantic-model.dimension-key-without-dimension``.
    dimension_keys: tuple[tuple[str, str, str, str], ...] = ()
    #: ``(bridge_name, endpoint_uri)`` for each bridge endpoint that is not a Gold
    #: table of *this* shaping. A bridge may legitimately span two domains, so on a
    #: single-domain `compile --check` the other endpoint is simply not in scope --
    #: raising there made a cross-domain bridge unauthorable, since the per-domain
    #: compile applied a union-only rule to a union of one (#763). At product level
    #: the union is real and an endpoint outside it still fails.
    unresolved_bridges: tuple[tuple[str, str], ...] = ()
    #: Authored ``goldExcludeRelationship`` values that removed an edge from this product
    #: (#1012), as authored. The Silver relationship and its column are untouched.
    excluded_relationships: tuple[str, ...] = ()
    #: Authored ``kairos-ext:bpaIgnoreRule`` exceptions (DD-238), each resolved to an
    #: object this product emits, with the target spelled as the emitted name.
    bpa_ignores: tuple[BpaIgnore, ...] = ()
    #: Many-to-many bridges whose filter direction the projector could not decide -- no
    #: endpoint, or both, is on the fact side -- and the author did not declare (DD-238).
    #: Their edges stay single-direction, so a filter on either endpoint stops at the
    #: bridge; reported because that is rarely what a report author expects.
    undecided_bridge_filters: tuple[str, ...] = ()
    #: Non-blocking BPA findings from shaping (DD-238), ``(code, message, resource)``.
    #: `compile --check` reports each as a warning; nothing here changes an artifact.
    advisories: tuple[tuple[str, str, str], ...] = ()
    #: ``(from, to, reason)`` for each relationship the shaper refused to emit (DD-238).
    #: Today only "type-mismatch": its two columns render as different TMDL types, which
    #: Direct Lake refuses to load and DirectQuery joins through an implicit cast.
    dropped_relationships: tuple[tuple[str, str, str], ...] = ()
    #: Authored report parameters (#1113, DD-262), sorted by id. Each is a disconnected
    #: calculated table that reads no Direct Lake data.
    parameters: tuple[GoldParameterSpec, ...] = ()
    #: Authored calculation groups (#1113, DD-262), sorted by id. The built-in Time
    #: Intelligence group is not here: it follows from an approved calendar.
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = ()


@dataclass(frozen=True, slots=True)
class GoldPhysicalColumnPlan:
    ordinal: int
    name: str
    physical_type: str
    tmdl_type: str
    nullable: bool
    role: str
    comment: str
    hidden: bool = False
    #: TMDL ``sortByColumn`` (DD-269); empty for none.
    sort_by: str = ""


@dataclass(frozen=True, slots=True)
class GoldPhysicalTablePlan:
    name: str
    schema_name: str
    role: GoldTableRole
    columns: tuple[GoldPhysicalColumnPlan, ...]
    primary_key: str
    materialization: str
    unique_key: tuple[str, ...]
    updated_at: str
    current_filter: str
    dual_current_name: str


@dataclass(frozen=True, slots=True)
class GoldPhysicalPlan:
    profile: GoldProfileName
    profile_version: str
    adapter: str
    adapter_version: str
    semantic_mode: str
    tables: tuple[GoldPhysicalTablePlan, ...]
    approved_deviations: tuple[str, ...]
    ddl_artifact_path: str
    dbt_schema_artifact_path: str
    erd_artifact_path: str
    report_artifact_path: str
    exposures_artifact_path: str
