# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Immutable Medallion policy facts and effective specifications (DD-106--DD-115)."""

from __future__ import annotations

# AdapterName lives in kairos_ontology.core.adapters, which owns the canonical target
# vocabulary (DD-215). Imported -- and therefore still re-exported -- here because most
# of the projection layer already reaches for it through this module.
from ...adapters import AdapterName

from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

from .diagnostics import Diagnostic, DiagnosticSeverity, EvaluationStatus
from .specs import ColumnSpec, ModelIdentity, optional_field

T = TypeVar("T")


class PolicySource(str, Enum):
    """How an effective policy value entered the projection contract."""

    AUTHORED = "authored"
    INHERITED = "inherited"
    DEFAULT = "default"
    OVERRIDE = "override"
    DEVIATION = "deviation"


@dataclass(frozen=True, slots=True)
class PolicyProvenance:
    """Normative and authoring evidence for one effective value."""

    source: PolicySource
    rule_id: str
    resource_uri: str = ""
    predicate_uri: str = ""
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EffectiveValue(Generic[T]):
    """A value that cannot be separated from its policy provenance."""

    value: T
    provenance: PolicyProvenance


@dataclass(frozen=True, slots=True)
class AuthoredValuesFact:
    """All RDF objects authored for one subject/predicate pair."""

    resource_uri: str
    predicate_uri: str
    values: tuple[str, ...]
    ordered: bool = False


@dataclass(frozen=True, slots=True)
class PolicyIssue:
    """A deterministic policy diagnostic carried to the release gate."""

    code: str
    message: str
    rule_id: str
    resource_uri: str
    blocking: bool = True
    projection_blocking: bool = True

    @property
    def diagnostic(self) -> Diagnostic:
        """Expose this legacy issue through the versioned diagnostic contract."""

        return Diagnostic(
            code=self.code,
            message=self.message,
            rule_id=self.rule_id,
            resource_uri=self.resource_uri,
            severity=(DiagnosticSeverity.ERROR if self.blocking else DiagnosticSeverity.WARNING),
            blocking=self.blocking,
            evaluation_status=EvaluationStatus.FAILED,
        )


class NamingConvention(str, Enum):
    CAMEL_TO_SNAKE = "camel-to-snake"


class SchemaEvolutionAction(str, Enum):
    FAIL = "fail"
    QUARANTINE = "quarantine"
    APPROVED_CONTRACT_UPDATE = "approved-contract-update"


class CanonicalTypeKind(str, Enum):
    STRING = "string"
    BOOLEAN = "boolean"
    INT16 = "int16"
    INT32 = "int32"
    INT64 = "int64"
    DECIMAL = "decimal"
    FLOAT64 = "float64"
    DATE = "date"
    TIME = "time"
    TIMESTAMP = "timestamp"
    BINARY = "binary"
    JSON = "json"


@dataclass(frozen=True, slots=True)
class CanonicalTypeSpec:
    """Adapter-neutral type, including bounded type parameters."""

    kind: CanonicalTypeKind
    precision: int | None = None
    scale: int | None = None
    length: int | None = None


@dataclass(frozen=True, slots=True)
class SchemaEvolutionSpec:
    action: EffectiveValue[SchemaEvolutionAction]


class IdentityStrategy(str, Enum):
    BUSINESS_KEY = "business-key"
    SOURCE_SCOPED_IMMUTABLE_KEY = "source-scoped-immutable-key"
    DETERMINISTIC_INTEGRATION_KEY = "deterministic-integration-key"
    EXTERNALLY_MASTERED_IDENTIFIER = "externally-mastered-identifier"
    SURROGATE_ONLY = "surrogate-only"


class KeyScope(str, Enum):
    SOURCE_TABLE = "source-table"
    SOURCE_TABLE_ARRAY_ELEMENT = "source-table-array-element"
    DOMAIN = "domain"
    ENTERPRISE = "enterprise"


class EntityIriMode(str, Enum):
    EMIT = "emit"
    OMIT = "omit"


class ChangeDetectionStrategy(str, Enum):
    COMPARE_COLUMNS = "compare-columns"
    CANONICAL_HASH = "canonical-hash"


class DrivingSourceMode(str, Enum):
    ONLY_SOURCE = "only-source"
    DECLARED = "declared"
    NONE = "none"


class TimestampRole(str, Enum):
    LOADED_AT = "loaded-at"
    INGESTED_AT = "ingested-at"
    SOURCE_UPDATED_AT = "source-updated-at"
    SOURCE_EFFECTIVE_AT = "source-effective-at"


class TimestampOrigin(str, Enum):
    INJECTED_RUN_CLOCK = "injected-run-clock"
    SOURCE_INGESTION = "source-ingestion"
    SOURCE_UPDATE = "source-update"
    SOURCE_BUSINESS_EFFECTIVE = "source-business-effective"
    NOT_SUPPLIED = "not-supplied"


@dataclass(frozen=True, slots=True)
class TimestampSourceSpec:
    """Per-contributor timestamp provenance, including an authored absence."""

    source_identity_ref: str
    source_column: str | None
    origin: TimestampOrigin
    supplied: bool


@dataclass(frozen=True, slots=True)
class TimestampSemanticSpec:
    role: TimestampRole
    column_name: str
    origin: EffectiveValue[TimestampOrigin]
    source_column: str | None = None
    supplied: bool = False
    sources: tuple[TimestampSourceSpec, ...] = ()


@dataclass(frozen=True, slots=True)
class BusinessIdentityPolicy:
    keys: EffectiveValue[tuple[str, ...]]
    authoritative: bool


@dataclass(frozen=True, slots=True)
class SourceIdentityPolicy:
    record_key_refs: EffectiveValue[tuple[str, ...]]
    may_fallback_to_business_key: bool = False


@dataclass(frozen=True, slots=True)
class IntegrationIdentityPolicy:
    emitted: bool
    exact_equivalence_required: bool = True


@dataclass(frozen=True, slots=True)
class MasteredIdentityPolicy:
    external_identifier_refs: EffectiveValue[tuple[str, ...]]
    routed_to_mdm: bool


@dataclass(frozen=True, slots=True)
class SurrogateIdentityPolicy:
    emitted_as_join_key: bool
    establishes_business_identity: bool
    reconciliation_limitation: EffectiveValue[str] | None


@dataclass(frozen=True, slots=True)
class IriPolicy:
    mode: EffectiveValue[EntityIriMode]
    distinct_from_source_and_surrogate: bool = True


@dataclass(frozen=True, slots=True)
class DrivingSourceSpec:
    mode: EffectiveValue[DrivingSourceMode]
    source_ref: EffectiveValue[str] | None


@dataclass(frozen=True, slots=True)
class ContributionLineageSpec:
    policy: EffectiveValue[str]
    emits_all_source_records: bool


@dataclass(frozen=True, slots=True)
class ContributionLineageRelationSpec:
    """Canonical relation emitted for every governed source contribution."""

    relation_name: str
    parent_key_column: str
    source_system_column: str = "_source_system"
    source_record_key_column: str = "_source_record_key"
    source_role_column: str = "_contribution_role"
    source_identity_ref_column: str = "_source_identity_ref"


@dataclass(frozen=True, slots=True)
class LineageSpec:
    policy: EffectiveValue[str]
    contribution: ContributionLineageSpec | None
    timestamps: tuple[TimestampSemanticSpec, ...]


@dataclass(frozen=True, slots=True)
class EntityIdentityFact:
    resource_uri: str
    business_grain: AuthoredValuesFact | None
    strategy: AuthoredValuesFact | None
    iri_policy: AuthoredValuesFact | None
    key_scope: AuthoredValuesFact | None
    source_identities: AuthoredValuesFact | None
    natural_keys: AuthoredValuesFact | None
    change_detection: AuthoredValuesFact | None
    lineage_policy: AuthoredValuesFact | None
    contribution_lineage: AuthoredValuesFact | None
    reconciliation_limitation: AuthoredValuesFact | None
    driving_source: AuthoredValuesFact | None
    multi_source_policy_refs: AuthoredValuesFact | None
    scd_type: AuthoredValuesFact | None
    scd2_time_basis: AuthoredValuesFact | None
    hash_policy_refs: AuthoredValuesFact | None
    incremental_policy_refs: AuthoredValuesFact | None


@dataclass(frozen=True, slots=True)
class EntityIdentitySpec:
    entity_uri: str
    business_grain: EffectiveValue[str]
    strategy: EffectiveValue[IdentityStrategy]
    key_scope: EffectiveValue[KeyScope]
    source: SourceIdentityPolicy
    business: BusinessIdentityPolicy
    integration: IntegrationIdentityPolicy
    mastered: MasteredIdentityPolicy
    surrogate: SurrogateIdentityPolicy
    iri: IriPolicy
    driving_source: DrivingSourceSpec
    change_detection: EffectiveValue[ChangeDetectionStrategy]
    lineage: LineageSpec
    multi_source_policy_ref: str | None
    hash_policy_ref: str | None
    incremental_policy_ref: str | None


class BranchRelationship(str, Enum):
    DISJOINT = "disjoint"
    OVERLAPPING = "overlapping"
    EXACTLY_EQUIVALENT = "exactly-equivalent"


class SourcePrecedenceMode(str, Enum):
    NOT_APPLICABLE_DISJOINT = "not-applicable-disjoint"
    NONE_WITHOUT_EXACT_EQUIVALENCE = "none-without-approved-exact-equivalence"
    DECLARED_ORDER = "declared-order"


class ConflictAction(str, Enum):
    BLOCK = "block"
    QUARANTINE = "quarantine"
    RETAIN_BRANCH_VALUES = "retain-branch-values"


class CollisionAction(str, Enum):
    BLOCK = "block"
    QUARANTINE = "quarantine"
    RETAIN_SOURCE_SCOPED_IDENTITIES = "retain-source-scoped-identities"


class BranchDeleteAction(str, Enum):
    RETAIN_OTHER_BRANCHES = "retain-other-branches"
    DELETE_WHEN_ALL_BRANCHES_DELETED = "delete-when-all-branches-deleted"
    BLOCK = "block"


class BranchLateArrivalAction(str, Enum):
    RECONCILE_ON_ARRIVAL = "reconcile-on-arrival"
    QUARANTINE = "quarantine"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class MultiSourcePolicyFact:
    resource_uri: str
    branch_relationship: AuthoredValuesFact
    normalization: AuthoredValuesFact
    source_precedence: AuthoredValuesFact
    conflict: AuthoredValuesFact
    collision: AuthoredValuesFact
    deletion: AuthoredValuesFact
    late_arrival: AuthoredValuesFact
    reconciliation_tests: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class ExactEquivalenceSpec:
    approved: bool
    rule_refs: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class SourcePrecedenceSpec:
    mode: EffectiveValue[SourcePrecedenceMode]
    ordered_sources: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class NormalizationSpec:
    statement: EffectiveValue[str]


@dataclass(frozen=True, slots=True)
class MultiSourcePolicySpec:
    resource_uri: str
    relationship: EffectiveValue[BranchRelationship]
    exact_equivalence: ExactEquivalenceSpec
    precedence: SourcePrecedenceSpec
    normalization: NormalizationSpec
    conflict: EffectiveValue[ConflictAction]
    collision: EffectiveValue[CollisionAction]
    deletion: EffectiveValue[BranchDeleteAction]
    late_arrival: EffectiveValue[BranchLateArrivalAction]
    reconciliation_tests: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class MdmRoutingSpec:
    entity_uri: str
    probabilistic_matching_owner: str
    survivorship_owner: str
    persistent_enterprise_identity_owner: str
    merge_split_owner: str
    policy: PolicyProvenance


class DeleteAction(str, Enum):
    TOMBSTONE = "tombstone"
    IGNORE = "ignore"
    QUARANTINE = "quarantine"
    BLOCK = "block"
    APPLY_OPERATION = "apply-operation"


class CdcOperation(str, Enum):
    INSERT = "insert"
    UPDATE = "update"
    DELETE = "delete"
    SOFT_DELETE = "soft-delete"
    SNAPSHOT = "snapshot"


class LateArrivalAction(str, Enum):
    RECONCILE_WITH_LOOKBACK = "reconcile-with-lookback"
    QUARANTINE = "quarantine"
    BLOCK = "block"


class CorrectionAction(str, Enum):
    REPLACE_BY_TOTAL_ORDER = "replace-by-total-order"
    REVISE_VALID_TIME = "revise-valid-time"
    APPEND_CORRECTION = "append-correction"
    QUARANTINE = "quarantine"
    BLOCK = "block"


class ReplayAction(str, Enum):
    IDEMPOTENT_MERGE = "idempotent-merge"
    FULL_REBUILD = "full-rebuild"
    BLOCK = "block"


class BackfillAction(str, Enum):
    FULL_REBUILD_APPROVED = "full-rebuild-approved"
    RANGE_REPLAY_APPROVED = "range-replay-approved"
    BLOCK = "block"


class LookbackUnit(str, Enum):
    HOURS = "hours"
    DAYS = "days"


@dataclass(frozen=True, slots=True)
class LookbackWindowSpec:
    amount: int
    unit: LookbackUnit


class ScdType(str, Enum):
    TYPE_1 = "1"
    TYPE_2 = "2"


class Scd2TimeBasis(str, Enum):
    BUSINESS_VALID = "business-valid"
    LOAD_HISTORY = "load-history"


class TemporalMode(str, Enum):
    CURRENT = "current"
    AS_OF = "as-of"
    NONE = "none"


class IntervalBoundary(str, Enum):
    CLOSED_OPEN = "closed-open"


class LookupCardinality(str, Enum):
    ZERO_OR_ONE = "zero-or-one"
    EXACTLY_ONE = "exactly-one"


class ParentAction(str, Enum):
    FAIL = "fail"
    QUARANTINE = "quarantine"
    RETRY = "retry"
    UNKNOWN_MEMBER = "unknown-member"
    RESTATE = "restate"


@dataclass(frozen=True, slots=True)
class IncrementalPolicyFact:
    resource_uri: str
    merge_identity: AuthoredValuesFact
    cdc_operation: AuthoredValuesFact
    source_updated_at: AuthoredValuesFact
    source_effective_at: AuthoredValuesFact
    ingested_at: AuthoredValuesFact
    total_order: AuthoredValuesFact
    lookback: AuthoredValuesFact
    hard_delete: AuthoredValuesFact
    soft_delete: AuthoredValuesFact
    late_arrival: AuthoredValuesFact
    correction: AuthoredValuesFact
    replay: AuthoredValuesFact
    backfill: AuthoredValuesFact
    schema_change: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class HashPolicyFact:
    resource_uri: str
    version: AuthoredValuesFact
    algorithm: AuthoredValuesFact
    inputs: AuthoredValuesFact
    null_representation: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class TemporalRelationshipFact:
    property_uri: str
    mode: AuthoredValuesFact
    as_of_column: AuthoredValuesFact | None
    interval: AuthoredValuesFact | None
    time_zone: AuthoredValuesFact | None
    precision: AuthoredValuesFact | None
    cardinality: AuthoredValuesFact
    missing_action: AuthoredValuesFact
    ambiguous_action: AuthoredValuesFact
    late_parent_action: AuthoredValuesFact
    change_detection: AuthoredValuesFact | None
    #: The binding's authored ``cardinality`` (DD-241). Optional so the legacy graph
    #: path, which has no binding, needs no change.
    relationship_cardinality: AuthoredValuesFact | None = optional_field(None)


@dataclass(frozen=True, slots=True)
class CdcOrderingSpec:
    source_updated_at: EffectiveValue[str]
    source_effective_at: EffectiveValue[str]
    ingested_at: EffectiveValue[str]
    tie_breakers: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class IncrementalPolicySpec:
    resource_uri: str
    merge_identity: EffectiveValue[tuple[str, ...]]
    cdc_operation: EffectiveValue[str]
    supported_operations: EffectiveValue[tuple[CdcOperation, ...]]
    ordering: CdcOrderingSpec
    lookback: EffectiveValue[LookbackWindowSpec]
    hard_delete: EffectiveValue[DeleteAction]
    soft_delete: EffectiveValue[DeleteAction]
    late_arrival: EffectiveValue[LateArrivalAction]
    correction: EffectiveValue[CorrectionAction]
    replay: EffectiveValue[ReplayAction]
    backfill: EffectiveValue[BackfillAction]
    schema_evolution: SchemaEvolutionSpec


@dataclass(frozen=True, slots=True)
class CanonicalHashPolicySpec:
    resource_uri: str
    contract_version: EffectiveValue[str]
    algorithm: EffectiveValue[str]
    inputs: EffectiveValue[tuple[str, ...]]
    encoding: EffectiveValue[str]
    null_representation: EffectiveValue[str]
    length_delimited: bool = True
    typed: bool = True


@dataclass(frozen=True, slots=True)
class HistorySpec:
    scd_type: EffectiveValue[ScdType]
    time_basis: EffectiveValue[Scd2TimeBasis] | None
    business_valid_from_column: str
    business_valid_to_column: str
    system_from_column: str
    system_to_column: str
    current_flag_column: str
    deleted_flag_column: str
    correction: EffectiveValue[CorrectionAction] | None


@dataclass(frozen=True, slots=True)
class SilverRuntimeAuthoritySpec:
    """The sole normalized DD-109 authority for one incremental Silver model."""

    incremental: IncrementalPolicySpec
    history: HistorySpec
    change_detection: EffectiveValue[ChangeDetectionStrategy]
    canonical_hash: CanonicalHashPolicySpec | None


@dataclass(frozen=True, slots=True)
class TemporalRelationshipSpec:
    property_uri: str
    mode: EffectiveValue[TemporalMode]
    as_of_column: EffectiveValue[str] | None
    interval: EffectiveValue[IntervalBoundary] | None
    time_zone: EffectiveValue[str] | None
    precision: EffectiveValue[str] | None
    cardinality: EffectiveValue[LookupCardinality]
    missing_action: EffectiveValue[ParentAction]
    ambiguous_action: EffectiveValue[ParentAction]
    late_parent_action: EffectiveValue[ParentAction]
    participates_in_change_detection: EffectiveValue[bool]
    #: ``one-to-one`` when the binding says so; empty for many-to-one (DD-241).
    relationship_cardinality: str = optional_field()


class DqCategory(str, Enum):
    CONTRACT = "contract"
    SOURCE = "source"
    BUSINESS = "business"
    OPERATIONAL = "operational"


class DqCheckKind(str, Enum):
    CONTRACT_SHAPE = "contract-shape"
    FRESHNESS = "freshness"
    VOLUME = "volume"
    DUPLICATE_RATE = "duplicate-rate"
    RANGE = "range"
    DISTRIBUTION = "distribution"
    RECONCILIATION = "reconciliation"
    REFERENTIAL_COVERAGE = "referential-coverage"
    CROSS_FIELD = "cross-field"


class DqSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class DqAction(str, Enum):
    WARN = "warn"
    QUARANTINE = "quarantine"
    BLOCK = "block"


class DqResultStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"
    NOT_EVALUATED = "not-evaluated"


class DqToleranceKind(str, Enum):
    """Typed interpretation of a DQ acceptance threshold."""

    COUNT = "count"
    RATIO = "ratio"
    DURATION = "duration"
    ABSOLUTE_DIFFERENCE = "absolute-difference"


@dataclass(frozen=True, slots=True)
class DataQualityRuleFact:
    resource_uri: str
    governing_entity_uri: str
    rule_id: AuthoredValuesFact
    version: AuthoredValuesFact
    category: AuthoredValuesFact
    scope: AuthoredValuesFact
    check_kind: AuthoredValuesFact
    check_expression: AuthoredValuesFact
    severity: AuthoredValuesFact
    tolerance: AuthoredValuesFact
    action: AuthoredValuesFact
    owner_role: AuthoredValuesFact
    evidence: AuthoredValuesFact
    test_refs: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class DqParameterSpec:
    """One validated, non-SQL parameter in a toolkit-owned DQ expression."""

    name: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DqExpressionSpec:
    check_kind: EffectiveValue[DqCheckKind]
    parameters: tuple[DqParameterSpec, ...]
    test_refs: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class DqToleranceSpec:
    """Canonical threshold value whose meaning is fixed by the check kind."""

    kind: DqToleranceKind
    value: str
    unit: str = ""


@dataclass(frozen=True, slots=True)
class QuarantineEffectSpec:
    quarantines_rows: bool
    releases_source_rows: bool
    release_requires_passing_recheck: bool


@dataclass(frozen=True, slots=True)
class DataQualityRuleSpec:
    resource_uri: str
    governing_entity_uri: str
    rule_id: EffectiveValue[str]
    version: EffectiveValue[str]
    category: EffectiveValue[DqCategory]
    scope: EffectiveValue[str]
    check: DqExpressionSpec
    severity: EffectiveValue[DqSeverity]
    tolerance: EffectiveValue[DqToleranceSpec]
    owner_role: EffectiveValue[str]
    action: EffectiveValue[DqAction]
    evidence: EffectiveValue[tuple[str, ...]]
    effect: QuarantineEffectSpec
    rule_hash: str


@dataclass(frozen=True, slots=True)
class DqRuntimeFieldSpec:
    """One portable field in the imported immutable runtime-result relation."""

    name: str
    data_type: str
    nullable: bool
    description: str


@dataclass(frozen=True, slots=True)
class DqRuntimeResultContractSpec:
    schema_version: str
    relation_name: str
    fields: tuple[DqRuntimeFieldSpec, ...]
    statuses: tuple[DqResultStatus, ...]
    immutable_imported_evidence: bool = True


class SilverColumnRole(str, Enum):
    BUSINESS = "business"
    BUSINESS_NATURAL_KEY = "business-natural-key"
    SOURCE_IDENTITY = "source-identity"
    INTEGRATION_IDENTITY = "integration-identity"
    MASTERED_IDENTIFIER = "mastered-identifier"
    SURROGATE_JOIN_KEY = "surrogate-join-key"
    ENTITY_IRI = "entity-iri"
    AUDIT = "audit"
    HISTORY = "history"
    FOREIGN_KEY = "foreign-key"


@dataclass(frozen=True, slots=True)
class SilverColumnAuthoritySpec:
    column: ColumnSpec
    role: EffectiveValue[SilverColumnRole]
    nullable: EffectiveValue[bool]


@dataclass(frozen=True, slots=True)
class AuditPolicySpec:
    columns: tuple[TimestampSemanticSpec, ...]
    source_system_column: str
    source_record_key_column: str


@dataclass(frozen=True, slots=True)
class IdentityRoleSpec:
    """One explicit identity role in the generated Silver contract."""

    role: SilverColumnRole
    columns: tuple[str, ...]
    emitted: bool
    establishes_business_identity: bool
    key_scope: KeyScope
    provenance: PolicyProvenance


@dataclass(frozen=True, slots=True)
class SilverModelAuthoritySpec:
    identity: ModelIdentity
    columns: tuple[SilverColumnAuthoritySpec, ...]
    entity_identity: EntityIdentitySpec | None
    audit: AuditPolicySpec
    history: HistorySpec | None
    runtime: SilverRuntimeAuthoritySpec | None
    foreign_keys: tuple[TemporalRelationshipSpec, ...]
    quality_rules: tuple[DataQualityRuleSpec, ...]
    required_capabilities: tuple["AdapterCapability", ...]
    deviation_refs: tuple[str, ...]
    identity_roles: tuple[IdentityRoleSpec, ...] = ()
    multi_source: MultiSourcePolicySpec | None = None
    contribution_lineage: ContributionLineageRelationSpec | None = None


class GoldProfileName(str, Enum):
    DIMENSIONAL_POWERBI_V1 = "dimensional-powerbi-v1"


class GoldTableRole(str, Enum):
    FACT = "fact"
    DIMENSION = "dimension"
    BRIDGE = "bridge"


class FactType(str, Enum):
    TRANSACTION = "transaction"
    PERIODIC_SNAPSHOT = "periodic-snapshot"
    ACCUMULATING_SNAPSHOT = "accumulating-snapshot"


class DimensionExposure(str, Enum):
    CURRENT_ONLY = "current-only"
    HISTORY_ONLY = "history-only"
    DUAL = "dual"


class DimensionVersionBinding(str, Enum):
    CURRENT = "current"
    AS_OF_EVENT_DATE = "as-of-event-date"
    AS_OF_INVOICE_DATE = "as-of-invoice-date"
    AS_OF_EFFECTIVE_DATE = "as-of-effective-date"


class BridgeCardinality(str, Enum):
    ONE_TO_MANY = "one-to-many"
    MANY_TO_MANY = "many-to-many"


class MeasureLifecycle(str, Enum):
    INTENT = "intent"
    PROVISIONAL = "provisional"
    VALIDATED = "validated"
    APPROVED = "approved"


@dataclass(frozen=True, slots=True)
class GoldTablePolicyFact:
    resource_uri: str
    role: AuthoredValuesFact
    table_name: AuthoredValuesFact | None
    source_model: AuthoredValuesFact | None
    source_version: AuthoredValuesFact | None
    fact_grain: AuthoredValuesFact | None
    fact_type: AuthoredValuesFact | None
    dimension_exposure: AuthoredValuesFact | None
    version_binding: AuthoredValuesFact | None
    incremental_policy_refs: AuthoredValuesFact | None
    correction: AuthoredValuesFact | None
    late_arrival: AuthoredValuesFact | None
    bridge_grain: AuthoredValuesFact | None
    bridge_endpoints: AuthoredValuesFact | None
    bridge_endpoint_bindings: AuthoredValuesFact | None
    bridge_cardinality: AuthoredValuesFact | None
    bridge_weight_column: AuthoredValuesFact | None
    bridge_allocation: AuthoredValuesFact | None
    perspectives: AuthoredValuesFact | None


@dataclass(frozen=True, slots=True)
class MeasureFact:
    resource_uri: str
    measure_id: AuthoredValuesFact
    definition: AuthoredValuesFact
    expression: AuthoredValuesFact | None
    column_dependencies: AuthoredValuesFact | None
    measure_dependencies: AuthoredValuesFact | None
    lifecycle: AuthoredValuesFact
    data_type: AuthoredValuesFact | None
    format_string: AuthoredValuesFact | None
    folder: AuthoredValuesFact | None
    owner_role: AuthoredValuesFact | None
    tests: AuthoredValuesFact | None
    evidence: AuthoredValuesFact | None
    #: ``kairos-ext:measureDisplayName`` (DD-238): the name the model carries.
    display_name: AuthoredValuesFact | None = None
    #: ``kairos-ext:measureParameterDependency`` values: parameter ids (#1113).
    parameter_dependencies: AuthoredValuesFact | None = None
    #: ``kairos-ext:measureFormatStringExpression``: a dynamic format string (#1113).
    format_string_expression: AuthoredValuesFact | None = None
    #: ``kairos-ext:measureHomeTable`` (DD-267): the table an ambiguous measure lives on.
    home_table: AuthoredValuesFact | None = None
    #: ``kairos-ext:measureCalculationGroupDependency`` values: group ids (#1303, DD-273).
    calculation_group_dependencies: AuthoredValuesFact | None = None


class ParameterKind(str, Enum):
    """The three report-parameter shapes a data product can author (#1113, DD-262)."""

    #: The viewer picks which column or measure a visual shows.
    FIELD = "field"
    #: The viewer picks a label that measures react to.
    SELECTOR = "selector"
    #: The viewer picks a number.
    RANGE = "range"


@dataclass(frozen=True, slots=True)
class ParameterFact:
    resource_uri: str
    parameter_id: AuthoredValuesFact
    kind: AuthoredValuesFact
    display_name: AuthoredValuesFact
    #: Read with ``_ordered_required``: ``ordered`` is True only for a Turtle collection.
    items: AuthoredValuesFact | None
    values: AuthoredValuesFact | None
    minimum: AuthoredValuesFact | None
    maximum: AuthoredValuesFact | None
    step: AuthoredValuesFact | None
    default: AuthoredValuesFact | None
    format_string: AuthoredValuesFact | None


@dataclass(frozen=True, slots=True)
class CalculationItemFact:
    resource_uri: str
    name: AuthoredValuesFact
    ordinal: AuthoredValuesFact
    expression: AuthoredValuesFact
    format_string: AuthoredValuesFact | None
    column_dependencies: AuthoredValuesFact | None


@dataclass(frozen=True, slots=True)
class CalculationGroupFact:
    resource_uri: str
    group_id: AuthoredValuesFact
    display_name: AuthoredValuesFact
    precedence: AuthoredValuesFact
    item_refs: AuthoredValuesFact
    items: tuple[CalculationItemFact, ...]


@dataclass(frozen=True, slots=True)
class AsOfColumnFact:
    """One ``kairos-ext:AsOfDays`` or ``kairos-ext:AsOfBucket`` resource (DD-269).

    A column the domain's Gold SQL computes relative to the run's as-of date. Authored in
    the domain's Gold extension, because the domain builds the table dbt runs (DD-266).
    """

    resource_uri: str
    #: ``days`` for ``AsOfDays``, ``bucket`` for ``AsOfBucket``.
    kind: str
    table: AuthoredValuesFact
    column_name: AuthoredValuesFact
    description: AuthoredValuesFact | None = None
    #: ``AsOfDays``: ``since`` or ``until``, the date column, and an optional condition.
    direction: AuthoredValuesFact | None = None
    date_column: AuthoredValuesFact | None = None
    condition_column: AuthoredValuesFact | None = None
    condition_values: AuthoredValuesFact | None = None
    #: ``AsOfBucket``: the ``AsOfDays`` column it reads, its ordered ranges and the label
    #: of an empty value.
    days_column: AuthoredValuesFact | None = None
    buckets: AuthoredValuesFact | None = None
    empty_label: AuthoredValuesFact | None = None


@dataclass(frozen=True, slots=True)
class CalendarFact:
    resource_uri: str
    start_date: AuthoredValuesFact
    end_date: AuthoredValuesFact
    fiscal_year_start_month: AuthoredValuesFact
    week_pattern: AuthoredValuesFact
    locale: AuthoredValuesFact
    holiday_source: AuthoredValuesFact
    time_zone: AuthoredValuesFact
    period_closure: AuthoredValuesFact
    role_playing_dates: AuthoredValuesFact
    approval_status: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class GrantTargetFact:
    """What a grant dimension is matched with on one Gold table (DD-263, DD-265).

    ``sort_key`` orders targets deterministically: a target is usually a blank node,
    whose identifier changes on every parse, so it can never be the sort key.
    """

    resource_uri: str
    sort_key: str
    columns: AuthoredValuesFact
    lookup_table: AuthoredValuesFact
    lookup_key_column: AuthoredValuesFact
    lookup_return_column: AuthoredValuesFact
    lookup_condition_column: AuthoredValuesFact
    lookup_condition_values: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class GrantDimensionFact:
    """One ``kairos-ext:grantDimension``: a grant column and what it matches (DD-265)."""

    resource_uri: str
    sort_key: str
    key_column: AuthoredValuesFact
    key_type: AuthoredValuesFact
    wildcard: AuthoredValuesFact
    #: The target written on the dimension itself (``targetColumn``, optional lookup).
    target: GrantTargetFact
    #: ``kairos-ext:grantTarget`` nodes: one per Gold table, when the table filters several.
    targets: tuple[GrantTargetFact, ...] = ()
    #: ``kairos-ext:grantNotApplicable``: ``"<table>: <reason>"`` per table it skips (#1197).
    not_applicable: AuthoredValuesFact | None = None


@dataclass(frozen=True, slots=True)
class GrantTableFact:
    """One ``kairos-ext:GrantTable``: a warehouse table with one row per grant (DD-265)."""

    resource_uri: str
    sort_key: str
    schema: AuthoredValuesFact
    table_name: AuthoredValuesFact
    user_column: AuthoredValuesFact
    grant_id_column: AuthoredValuesFact
    dimensions: tuple[GrantDimensionFact, ...]
    #: ``kairos-ext:grantConditionColumn``: the column naming the data product a grant
    #: row is for (DD-274).
    condition_column: AuthoredValuesFact | None = None


@dataclass(frozen=True, slots=True)
class SecurityFact:
    """One ``kairos-ext:SecurityPolicy`` read from ``model/security/`` (DD-263)."""

    resource_uri: str
    role_policies: AuthoredValuesFact | None = None
    positive_tests: AuthoredValuesFact | None = None
    negative_tests: AuthoredValuesFact | None = None
    test_evidence: AuthoredValuesFact | None = None
    fail_closed: AuthoredValuesFact | None = None
    #: ``kairos-ext:securesProduct``: the data product the policy secures.
    products: AuthoredValuesFact | None = None
    #: The ``model/security/`` file that declares the policy, for diagnostics.
    source_path: str = ""
    identity_expression: AuthoredValuesFact | None = None
    #: ``kairos-ext:grantWildcard`` on the policy: the default of every text dimension.
    wildcard: AuthoredValuesFact | None = None
    #: ``kairos-ext:grantTable``: tables with one row per grant (DD-265).
    grant_tables: tuple[GrantTableFact, ...] = ()
    #: ``kairos-ext:grantConditionValue``: the values of a grant table's condition
    #: column whose rows this product reads (DD-274).
    condition_values: AuthoredValuesFact | None = None
    protected_tables: AuthoredValuesFact | None = None
    public_tables: AuthoredValuesFact | None = None
    #: Local names of the retired DD-113 placeholder terms authored on the policy
    #: (``entitlementSource``, ``identityMapping``, ``filterDirection``,
    #: ``securityBinding``); any of them is refused.
    retired_terms: tuple[str, ...] = ()
    #: Local names of the DD-263 entitlement-table terms still used in the security
    #: folder; grant tables replaced them (DD-265), so any of them is refused.
    retired_entitlement_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GoldProductFact:
    ontology_uri: str
    profile: AuthoredValuesFact | None
    schema: AuthoredValuesFact | None
    measure_refs: AuthoredValuesFact | None
    calendar_refs: AuthoredValuesFact | None
    tables: tuple[GoldTablePolicyFact, ...]
    measures: tuple[MeasureFact, ...]
    calendars: tuple[CalendarFact, ...]
    #: ``kairos-ext:goldExcludeColumn`` values, each ``"Table.column"`` (#703).
    excluded_columns: AuthoredValuesFact | None = None
    #: ``kairos-ext:goldAmountCurrency`` values (DD-275), and the ISO 4217 list they are
    #: checked against: ``(code, withdrawn)``, empty when the closure does not carry it.
    amount_currencies: AuthoredValuesFact | None = None
    currency_codes: tuple[tuple[str, bool], ...] = ()
    #: ``kairos-ext:goldHideColumn`` values, each ``"Table.column"`` (#744).
    hidden_columns: AuthoredValuesFact | None = None
    #: ``kairos-ext:goldPrimaryRelationship`` values, each
    #: ``"Table.column -> Table.column"`` (#792).
    primary_relationships: AuthoredValuesFact | None = None
    #: ``kairos-ext:goldExcludeRelationship`` values, each
    #: ``"Table.column -> Table.column"`` (#1012).
    excluded_relationships: AuthoredValuesFact | None = None
    #: ``kairos-ext:bpaIgnoreRule`` values, each
    #: ``"<RULE_ID> on <kind> [<target>]: <reason>"`` (DD-238).
    bpa_ignore_rules: AuthoredValuesFact | None = None
    #: ``kairos-ext:practiceException`` values, the same grammar as ``bpaIgnoreRule``
    #: under the name that also covers catalogued practices (DD-240).
    practice_exceptions: AuthoredValuesFact | None = None
    #: ``kairos-ext:goldRelationshipCrossFilter`` values, each
    #: ``"Table.column -> Table.column = both|single"`` (DD-238).
    relationship_cross_filters: AuthoredValuesFact | None = None
    #: ``kairos-ext:goldSelectTable`` / ``goldSelectColumn`` values (DD-266 §4). Read only
    #: from a product file.
    selected_tables: AuthoredValuesFact | None = None
    selected_columns: AuthoredValuesFact | None = None
    #: ``kairos-ext:parameter`` links and every ``kairos-ext:Parameter`` (#1113).
    parameter_refs: AuthoredValuesFact | None = None
    parameters: tuple[ParameterFact, ...] = ()
    #: ``kairos-ext:calculationGroup`` links and every authored group (#1113).
    calculation_group_refs: AuthoredValuesFact | None = None
    calculation_groups: tuple[CalculationGroupFact, ...] = ()
    #: Every ``kairos-ext:AsOfDays`` and ``kairos-ext:AsOfBucket`` (DD-269). Read only from
    #: a domain's Gold extension.
    as_of_columns: tuple[AsOfColumnFact, ...] = ()
    #: Security authored in a domain file: the security terms found in
    #: ``<domain>-gold-ext.ttl``, plus ``<domain>-security-ext.ttl`` when that file exists.
    #: Security is read only from ``model/security/`` (DD-263), so any of them is refused.
    misplaced_security: tuple[str, ...] = ()
    #: Semantic-model terms found in a domain's ``<domain>-gold-ext.ttl`` (DD-266). They are
    #: authored per product in ``model/products/<product>.ttl``, so any of them is refused.
    misplaced_model_assets: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProductModelFact:
    """One data product's semantic-model assets, as ``model/products/<product>.ttl`` authors
    them (DD-266). Graph-free; normalized by ``normalize_product_model``."""

    product_name: str
    source_path: str
    #: The product-level terms and resources, read on the file's ``owl:Ontology`` node.
    #: Its data fields (profile, schema, tables, calendars) are always empty.
    gold: GoldProductFact
    #: ``kairos-ext:perspective`` values, as ``(resource IRI, value)`` pairs.
    perspectives: tuple[tuple[str, str], ...] = ()
    #: ``kairos-ext:rolePlayingDate`` values, one entry per calendar profile IRI.
    calendar_roles: tuple[AuthoredValuesFact, ...] = ()
    #: Data terms the file carries; they belong in the domain's Gold extension.
    misplaced_data_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProductModelSpec:
    """A data product's normalized semantic-model assets (DD-266).

    ``gold`` carries only model assets: no profile, schema, tables or calendar.
    ``calendar_roles`` pairs a calendar profile IRI with the role-playing dates the product
    authors on it.
    """

    product_name: str
    source_path: str
    gold: "GoldProductSpec"
    calendar_roles: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class GoldTablePolicySpec:
    resource_uri: str
    role: EffectiveValue[GoldTableRole]
    table_name: EffectiveValue[str]
    source_model: EffectiveValue[str]
    source_version: EffectiveValue[str]
    fact_grain: EffectiveValue[str] | None
    fact_type: EffectiveValue[FactType] | None
    dimension_exposure: EffectiveValue[DimensionExposure] | None
    version_binding: EffectiveValue[DimensionVersionBinding] | None
    incremental_policy_ref: str | None
    correction: EffectiveValue[CorrectionAction] | None
    late_arrival: EffectiveValue[LateArrivalAction] | None
    bridge_grain: EffectiveValue[str] | None
    bridge_endpoints: EffectiveValue[tuple[str, str]] | None
    bridge_endpoint_bindings: EffectiveValue[tuple[str, str]] | None
    bridge_cardinality: EffectiveValue[BridgeCardinality] | None
    bridge_weight_column: EffectiveValue[str] | None
    bridge_allocation: EffectiveValue[str] | None


@dataclass(frozen=True, slots=True)
class MeasureDependencySpec:
    columns: EffectiveValue[tuple[str, ...]]
    measures: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class MeasureSpec:
    resource_uri: str
    measure_id: EffectiveValue[str]
    definition: EffectiveValue[str]
    expression: EffectiveValue[str] | None
    dependencies: MeasureDependencySpec
    lifecycle: EffectiveValue[MeasureLifecycle]
    data_type: EffectiveValue[str] | None
    format_string: EffectiveValue[str] | None
    folder: EffectiveValue[str] | None
    owner_role: EffectiveValue[str] | None
    validation_tests: EffectiveValue[tuple[str, ...]]
    validation_evidence: EffectiveValue[tuple[str, ...]]
    #: ``kairos-ext:measureDisplayName`` (DD-238). None keeps ``measure_id`` as the name.
    display_name: EffectiveValue[str] | None = None
    #: ``kairos-ext:measureParameterDependency`` parameter ids (#1113). Resolved against
    #: the product's parameters when the product is shaped.
    parameter_dependencies: tuple[str, ...] = ()
    #: ``kairos-ext:measureFormatStringExpression`` (#1113), the DAX of a dynamic format
    #: string. Empty for a measure with only its static ``format_string``.
    format_string_expression: str = ""
    #: ``kairos-ext:measureHomeTable`` (DD-267): the table the author chose for a measure
    #: whose dependencies span several. Empty lets the dependencies decide.
    home_table: str = ""
    #: ``kairos-ext:measureCalculationGroupDependency`` group ids (#1303, DD-273). Resolved
    #: against the product's groups when the product is shaped.
    calculation_group_dependencies: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    """One normalized report parameter (#1113, DD-262).

    Only the slots of its own kind are filled; the normalizer refuses the others, so an
    empty tuple here means "not this kind", never "authored empty".
    """

    resource_uri: str
    parameter_id: str
    kind: ParameterKind
    display_name: str
    #: Field items in authored order, each ``(label, "column"|"measure", target)``.
    items: tuple[tuple[str, str, str], ...] = ()
    #: Selector labels in authored order.
    values: tuple[str, ...] = ()
    #: Range bounds as canonical decimal text, so the DAX renders exactly what was authored.
    minimum: str = ""
    maximum: str = ""
    step: str = ""
    #: The selector label or range number ``<name> Value`` falls back to. Empty for a
    #: field parameter and for a selector without one.
    default: str = ""
    #: Range only: whether every bound is a whole number (an int64 column) or not (double).
    whole_numbers: bool = True
    format_string: str = ""


@dataclass(frozen=True, slots=True)
class CalculationItemSpec:
    resource_uri: str
    name: str
    ordinal: int
    expression: str
    format_string: str
    column_dependencies: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CalculationGroupSpec:
    resource_uri: str
    group_id: str
    display_name: str
    precedence: int
    #: Sorted by ordinal.
    items: tuple[CalculationItemSpec, ...]


@dataclass(frozen=True, slots=True)
class AsOfBucketSpec:
    """One range of an ``AsOfBucket``: ``low`` to ``high`` days, both inclusive, either
    open (None)."""

    label: str
    low: int | None
    high: int | None


@dataclass(frozen=True, slots=True)
class AsOfColumnSpec:
    """A normalized as-of column (DD-269). Its table and columns are checked when the
    domain's tables are shaped, because they only exist then."""

    resource_uri: str
    kind: str
    table: str
    name: str
    description: str = ""
    #: ``days``: ``since`` (as-of date minus the date) or ``until`` (the date minus it).
    direction: str = ""
    date_column: str = ""
    condition_column: str = ""
    condition_values: tuple[str, ...] = ()
    #: ``bucket``: the ``days`` column it reads, its ranges in authored (sort) order.
    days_column: str = ""
    buckets: tuple[AsOfBucketSpec, ...] = ()
    empty_label: str = ""


@dataclass(frozen=True, slots=True)
class CalendarProfileSpec:
    resource_uri: str
    start_date: EffectiveValue[str]
    end_date: EffectiveValue[str]
    fiscal_year_start_month: EffectiveValue[int]
    week_pattern: EffectiveValue[str]
    locale: EffectiveValue[str]
    holiday_source: EffectiveValue[str]
    time_zone: EffectiveValue[str]
    period_closure: EffectiveValue[str]
    role_playing_dates: EffectiveValue[tuple[str, ...]]
    approval_status: EffectiveValue[str]

    @property
    def approved(self) -> bool:
        return self.approval_status.value == "approved"


class IdentityExpression(str, Enum):
    """How a dynamic RLS filter identifies the signed-in user (DD-263).

    A closed list, never free DAX: ``USEROBJECTID()`` under an embed token is not yet
    verified, so the author chooses explicitly whether to rely on it.
    """

    UPN = "upn"
    OBJECT_ID = "objectId"
    UPN_OR_OBJECT_ID = "upnOrObjectId"


class GrantColumnType(str, Enum):
    """The data type of a grant dimension's column (DD-265)."""

    STRING = "string"
    INTEGER = "integer"


@dataclass(frozen=True, slots=True)
class GrantLookupSpec:
    """A filter that reaches the target column through another Gold table (DD-263)."""

    table: str
    key_column: str
    return_column: str
    condition_column: str = ""
    condition_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GrantTargetSpec:
    """Where a grant dimension is matched: ``"Table.column"`` values, ORed (DD-265)."""

    columns: tuple[str, ...]
    lookup: GrantLookupSpec | None = None


@dataclass(frozen=True, slots=True)
class GrantDimensionSpec:
    """One dimension of a grant table: its column and what the value is matched with."""

    column: str
    key_type: GrantColumnType
    #: The value meaning "any". Empty only for a list that has none; with several
    #: dimensions each must have one (``security.grant-wildcard-missing``).
    wildcard: str
    #: One target per Gold table the grant table filters; usually one.
    targets: tuple[GrantTargetSpec, ...]
    #: ``grantNotApplicable`` as ``(table, reason)``: tables of the grant table this
    #: dimension is not matched on (#1197). The table name is as authored.
    not_applicable: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class GrantTableSpec:
    """A normalized ``kairos-ext:GrantTable`` (DD-265): OR across rows, AND inside a row.

    The semantic model carries the table hidden and the row filter of the target table
    tests the user's grants against each row, so a grant change is live.
    """

    resource_uri: str
    schema: str
    table_name: str
    user_column: str
    grant_id_column: str
    dimensions: tuple[GrantDimensionSpec, ...]
    #: The column naming the data product a row is for, or empty: the policy then reads
    #: every row of the user (DD-274).
    condition_column: str = ""


@dataclass(frozen=True, slots=True)
class SecurityPolicySpec:
    """A normalized policy for one data product: row filters from grant tables (DD-265)."""

    resource_uri: str
    product: str
    role: str
    identity_expression: IdentityExpression
    #: A user must pass every grant table (AND); inside one, any grant may match (OR).
    grant_tables: tuple[GrantTableSpec, ...]
    positive_tests: tuple[str, ...] = ()
    negative_tests: tuple[str, ...] = ()
    test_evidence: tuple[str, ...] = ()
    source_path: str = ""
    wildcard: str = "*"
    protected_tables: tuple[str, ...] = ()
    #: ``securityPublicTable`` as ``(table, reason)``: facts exempt from coverage.
    public_tables: tuple[tuple[str, str], ...] = ()
    #: ``grantConditionValue``: of a grant table with a condition column, only the rows
    #: holding one of these are read (DD-274). Empty when no grant table has one.
    condition_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PerspectiveSpec:
    name: str
    table_uris: tuple[str, ...]
    is_security_boundary: bool = False


@dataclass(frozen=True, slots=True)
class GoldProductProfileSpec:
    name: GoldProfileName
    version: str
    required_capabilities: tuple["AdapterCapability", ...]


@dataclass(frozen=True, slots=True)
class GoldProductProfileRegistry:
    profiles: tuple[GoldProductProfileSpec, ...]

    def get(self, name: GoldProfileName) -> GoldProductProfileSpec:
        """Return the one exact registered profile or fail closed."""
        for profile in self.profiles:
            if profile.name is name:
                return profile
        raise ValueError(f"Unknown Gold product profile: {name.value}")


@dataclass(frozen=True, slots=True)
class AmountCurrencySpec:
    """The currency of one Gold amount column (``goldAmountCurrency``, #1310, DD-275)."""

    table: str
    column: str
    #: The column of the same table holding each row's currency, or empty.
    currency_column: str = ""
    #: The one currency of every row, or empty.
    code: str = ""
    #: True when ISO 4217 has withdrawn ``code``.
    withdrawn: bool = False


@dataclass(frozen=True, slots=True)
class GoldProductSpec:
    profile: EffectiveValue[GoldProfileName] | None
    schema: EffectiveValue[str] | None
    tables: tuple[GoldTablePolicySpec, ...]
    measures: tuple[MeasureSpec, ...]
    calendar: CalendarProfileSpec | None
    perspectives: tuple[PerspectiveSpec, ...]
    #: ``kairos-ext:goldExcludeColumn`` values, each ``"Table.column"`` (#703). Carried
    #: verbatim: the emitted column set they are checked against only exists once the
    #: tables have been shaped.
    excluded_columns: tuple[str, ...] = ()
    #: ``kairos-ext:goldHideColumn`` values, each ``"Table.column"`` (#744). Carried
    #: verbatim for the same reason as ``excluded_columns``.
    hidden_columns: tuple[str, ...] = ()
    #: ``kairos-ext:goldPrimaryRelationship`` values, each
    #: ``"Table.column -> Table.column"`` (#792). Carried verbatim: the relationship set
    #: they select from only exists once the tables have been shaped.
    primary_relationships: tuple[str, ...] = ()
    #: ``kairos-ext:goldExcludeRelationship`` values, each
    #: ``"Table.column -> Table.column"`` (#1012). Carried verbatim for the same reason as
    #: ``primary_relationships``.
    excluded_relationships: tuple[str, ...] = ()
    #: ``kairos-ext:bpaIgnoreRule`` and ``kairos-ext:practiceException`` values (DD-238,
    #: DD-240), one list: they are one mechanism under two names. Carried verbatim: the
    #: objects they name only exist once the product has been shaped.
    bpa_ignore_rules: tuple[str, ...] = ()
    #: ``kairos-ext:goldRelationshipCrossFilter`` values (DD-238). Carried verbatim: the
    #: relationship set they select from only exists once the tables have been shaped.
    relationship_cross_filters: tuple[str, ...] = ()
    #: The ontology this product was authored on, for diagnostics that have no table.
    ontology_uri: str = ""
    #: Authored report parameters and calculation groups (#1113, DD-262). Their
    #: references to columns and measures are checked when the product is shaped.
    parameters: tuple[ParameterSpec, ...] = ()
    calculation_groups: tuple[CalculationGroupSpec, ...] = ()
    #: The product's selection (DD-266 §4): ``kairos-ext:goldSelectTable`` values, each a
    #: Gold table name, and ``kairos-ext:goldSelectColumn`` values, each ``"Table.column"``.
    #: Both empty means every table and column of the product's domains. Carried verbatim:
    #: the tables they name only exist once the product has been shaped.
    selected_tables: tuple[str, ...] = ()
    selected_columns: tuple[str, ...] = ()
    #: Columns the domain's Gold SQL computes relative to the as-of date (DD-269).
    as_of_columns: tuple[AsOfColumnSpec, ...] = ()
    #: The declared currency of each amount column (DD-275). The columns are checked when
    #: the tables are shaped.
    amount_currencies: tuple[AmountCurrencySpec, ...] = ()


class AdapterCapability(str, Enum):
    CANONICAL_TYPES = "canonical-types"
    CANONICAL_SHA256_HASH = "canonical-sha256-hash"
    INCREMENTAL_SCD1 = "incremental-scd1"
    INCREMENTAL_SCD2 = "incremental-scd2"
    JSON_SCALAR = "json-scalar"
    JSON_ARRAY_CHILD = "json-array-child"
    MERGE_UPSERT = "merge-upsert"
    DELETE_SEMANTICS = "delete-semantics"
    WINDOW_FUNCTIONS = "window-functions"
    TOTAL_ORDERING = "total-ordering"
    TEMPORAL_LOOKUP = "temporal-lookup"
    TEMPORAL_FK_CURRENT = "temporal-fk-current"
    TEMPORAL_FK_AS_OF = "temporal-fk-as-of"
    SCHEMA_EVOLUTION_FAIL = "schema-evolution-fail"
    SCHEMA_EVOLUTION_APPEND_COMPATIBLE = "schema-evolution-append-compatible"
    CONFORMANCE_UNION_ALL = "conformance-union-all"
    CONFORMANCE_DEDUPLICATE = "conformance-deduplicate"
    CONTRACTED_DBT_SOURCE = "contracted-dbt-source"
    CONSTRAINTS = "constraints"
    PHYSICAL_LAYOUT = "physical-layout"
    QUARANTINE = "quarantine"
    DBT_TESTS = "dbt-tests"
    SECURITY_RLS_OLS = "security-rls-ols"
    TMDL = "tmdl"


class CapabilitySupport(str, Enum):
    SUPPORTED = "supported"
    DEVIATION_REQUIRED = "deviation-required"
    UNSUPPORTED = "unsupported"


class CapabilityDisposition(str, Enum):
    SUPPORTED = "supported"
    DEVIATION = "deviation"
    BLOCKING = "blocking"


class AdapterEvidenceStatus(str, Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    PARTIAL = "partial"
    ENVIRONMENT_BLOCKED = "environment-blocked"


@dataclass(frozen=True, slots=True)
class CanonicalTypeMappingSpec:
    semantic_type: CanonicalTypeKind
    physical_type: str
    lossy: bool
    evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AdapterCapabilitySpec:
    capability: AdapterCapability
    support: CapabilitySupport
    rule_id: str
    evidence: tuple[str, ...]
    allowed_deviation: bool = False


@dataclass(frozen=True, slots=True)
class AdapterDialectSpec:
    """Declarative SQL-dialect facts the renderers must branch on (DD-215).

    Distinct from :class:`AdapterCapabilitySpec`, which answers "can this adapter do X
    at all"; a dialect fact answers "what shape must the SQL take on this adapter".
    ``native_boolean`` is the one that bites: Fabric maps the canonical BOOLEAN type to
    ``BIT`` (see :func:`~.capabilities._fabric`), and T-SQL rejects a bare bit column in
    any position where a condition is expected. Rendering therefore has to know whether
    it is emitting a predicate or a value -- see
    :func:`~.mapping_renderers.render_mapping_expression`.
    """

    native_boolean: bool
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AdapterSpec:
    name: AdapterName
    version: str
    type_mappings: tuple[CanonicalTypeMappingSpec, ...]
    capabilities: tuple[AdapterCapabilitySpec, ...]
    reserved_identifiers: frozenset[str] = frozenset()
    preparation_features: frozenset[str] = frozenset()
    #: Defaults to the permissive shape so an adapter profile that predates DD-215
    #: cannot silently acquire Fabric's bit-column restriction.
    dialect: AdapterDialectSpec = AdapterDialectSpec(native_boolean=True)


@dataclass(frozen=True, slots=True)
class AdapterSupportFact:
    resource_uri: str
    adapter_name: AuthoredValuesFact
    adapter_version: AuthoredValuesFact
    scope: AuthoredValuesFact
    capabilities: AuthoredValuesFact
    status: AuthoredValuesFact
    compile_evidence: AuthoredValuesFact | None


@dataclass(frozen=True, slots=True)
class AdapterEvidenceSpec:
    resource_uri: str
    adapter: EffectiveValue[AdapterName]
    adapter_version: EffectiveValue[str]
    scope: EffectiveValue[str]
    capabilities: EffectiveValue[tuple[AdapterCapability, ...]]
    status: EffectiveValue[AdapterEvidenceStatus]
    compile_evidence: EffectiveValue[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class DeviationFact:
    resource_uri: str
    adapter_name: AuthoredValuesFact | None
    policy_reference: AuthoredValuesFact
    scope: AuthoredValuesFact
    rationale: AuthoredValuesFact
    owner_role: AuthoredValuesFact
    approval_status: AuthoredValuesFact
    review_date: AuthoredValuesFact
    expiry_date: AuthoredValuesFact
    evidence: AuthoredValuesFact


@dataclass(frozen=True, slots=True)
class ApprovedDeviationSpec:
    resource_uri: str
    adapter: AdapterName | None
    policy_reference: EffectiveValue[str]
    scope: EffectiveValue[str]
    rationale: EffectiveValue[str]
    owner_role: EffectiveValue[str]
    approval_status: EffectiveValue[str]
    review_date: EffectiveValue[str]
    expiry_date: EffectiveValue[str]
    evidence: tuple[str, ...]

    @property
    def approved(self) -> bool:
        """Return whether this record can ever authorize a deviation."""
        return self.approval_status.value == "approved"


@dataclass(frozen=True, slots=True)
class CapabilityRequirementSpec:
    capability: AdapterCapability
    scope: str
    rule_id: str


@dataclass(frozen=True, slots=True)
class CapabilityResultSpec:
    adapter: AdapterName
    capability: AdapterCapability
    disposition: CapabilityDisposition
    rule_id: str
    scope: str
    evidence: tuple[str, ...]
    deviation_ref: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class AdapterCapabilityRegistry:
    version: str
    adapters: tuple[AdapterSpec, ...]

    def adapter(self, name: AdapterName) -> AdapterSpec:
        """Return an exact adapter record; no fallback adapter exists."""
        for adapter in self.adapters:
            if adapter.name is name:
                return adapter
        raise ValueError(f"Unknown adapter: {name.value}")


@dataclass(frozen=True, slots=True)
class MedallionPolicyFacts:
    ontology_uri: str
    naming_convention: AuthoredValuesFact | None
    identities: tuple[EntityIdentityFact, ...]
    multi_source: tuple[MultiSourcePolicyFact, ...]
    incremental: tuple[IncrementalPolicyFact, ...]
    hashes: tuple[HashPolicyFact, ...]
    temporal_relationships: tuple[TemporalRelationshipFact, ...]
    data_quality: tuple[DataQualityRuleFact, ...]
    gold: GoldProductFact
    adapter_support: tuple[AdapterSupportFact, ...]
    deviations: tuple[DeviationFact, ...]


@dataclass(frozen=True, slots=True)
class MedallionPolicySpec:
    version: str
    target_adapter: EffectiveValue[AdapterName]
    naming_convention: EffectiveValue[NamingConvention]
    identities: tuple[EntityIdentitySpec, ...]
    multi_source: tuple[MultiSourcePolicySpec, ...]
    incremental: tuple[IncrementalPolicySpec, ...]
    hashes: tuple[CanonicalHashPolicySpec, ...]
    temporal_relationships: tuple[TemporalRelationshipSpec, ...]
    data_quality: tuple[DataQualityRuleSpec, ...]
    dq_runtime_result: DqRuntimeResultContractSpec
    silver_models: tuple[SilverModelAuthoritySpec, ...]
    gold_registry: GoldProductProfileRegistry
    gold: GoldProductSpec
    mdm_routing: tuple[MdmRoutingSpec, ...]
    adapter_evidence: tuple[AdapterEvidenceSpec, ...]
    deviations: tuple[ApprovedDeviationSpec, ...]
    capability_requirements: tuple[CapabilityRequirementSpec, ...]
    issues: tuple[PolicyIssue, ...]
