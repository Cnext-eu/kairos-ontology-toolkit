# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""RDF/file binding helpers for retained Gold and runtime policy facts."""

from __future__ import annotations

from pathlib import Path

from rdflib import BNode, Graph, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS

from ...reference_lists import iso_currency_codes
from .policy_specs import (
    AdapterSupportFact,
    AsOfColumnFact,
    AuthoredValuesFact,
    CalculationGroupFact,
    CalculationItemFact,
    CalendarFact,
    DataQualityRuleFact,
    DeviationFact,
    GoldProductFact,
    GoldTablePolicyFact,
    MeasureFact,
    MedallionPolicyFacts,
    ParameterFact,
    ProductModelFact,
)
from .gold_security.security_bind import (
    bind_security,
    misplaced_security_terms,
    retired_links,
)
from .gold_security.security_normalize import ProductSecurity, normalize_product_policies
from .policy_rdf import EXT, _required, _subjects_of_type, _values


class DataQualityRuleBindingError(ValueError):
    """A DD-115 DataQualityRule cannot be bound to exactly one governing entity."""

    def __init__(self, resource_uri: str, message: str) -> None:
        self.resource_uri = resource_uri
        super().__init__(message)


def _product_values(
    graph: Graph,
    subjects: tuple[URIRef, ...],
    predicate: URIRef,
) -> AuthoredValuesFact | None:
    """Values authored on any of *subjects*, credited to the first (the domain node).

    #1004: a Gold extension declares its own ``owl:Ontology``, and the docs say to author
    product terms "on the owl:Ontology resource". Reading only the domain node dropped
    everything written on the extension's node without a word.
    """
    values = tuple(
        sorted({str(value) for subject in subjects for value in graph.objects(subject, predicate)})
    )
    if not values:
        return None
    return AuthoredValuesFact(
        resource_uri=str(subjects[0]),
        predicate_uri=str(predicate),
        values=values,
    )


def _extension_ontologies(extension: Graph, domain: URIRef) -> tuple[URIRef, ...]:
    """The ``owl:Ontology`` nodes the Gold extension file itself declares, domain excluded."""
    return tuple(
        sorted(
            subject
            for subject in extension.subjects(RDF.type, OWL.Ontology)
            if isinstance(subject, URIRef) and subject != domain
        )
    )


def _ordered_required(
    graph: Graph,
    subject: URIRef,
    predicate: URIRef,
) -> AuthoredValuesFact:
    objects = tuple(graph.objects(subject, predicate))
    values: tuple[str, ...]
    ordered = False
    if objects and all(isinstance(value, BNode) for value in objects):
        collections = tuple(
            tuple(str(value) for value in Collection(graph, node)) for node in objects
        )
        values = collections[0]
        ordered = all(value == values for value in collections)
    else:
        values = tuple(sorted({str(value) for value in objects}))
        ordered = False
    return AuthoredValuesFact(
        resource_uri=str(subject),
        predicate_uri=str(predicate),
        values=values,
        ordered=ordered,
    )


def _linked(graph: Graph, subject: URIRef, predicate: URIRef) -> tuple[URIRef, ...]:
    return tuple(
        URIRef(value)
        for value in sorted(
            {
                str(resource)
                for resource in graph.objects(subject, predicate)
                if isinstance(resource, URIRef)
            }
        )
    )


_IDENTITY_PREDICATES = (
    EXT.businessGrain,
    EXT.identityStrategy,
    EXT.entityInstanceIriPolicy,
    EXT.keyScope,
    EXT.sourceIdentity,
    EXT.changeDetectionStrategy,
    EXT.lineagePolicy,
)


def _gold_tables(graph: Graph) -> tuple[GoldTablePolicyFact, ...]:
    resources = tuple(
        URIRef(value)
        for value in sorted(
            {
                str(subject)
                for subject in graph.subjects(EXT.goldTableType, None)
                if isinstance(subject, URIRef)
            }
        )
    )
    return tuple(
        GoldTablePolicyFact(
            resource_uri=str(resource),
            role=_required(graph, resource, EXT.goldTableType),
            table_name=_values(graph, resource, EXT.goldTableName),
            source_model=_values(graph, resource, EXT.goldSourceModel),
            source_version=_values(graph, resource, EXT.goldSourceVersion),
            fact_grain=_values(graph, resource, EXT.factGrain),
            fact_type=_values(graph, resource, EXT.factType),
            dimension_exposure=_values(graph, resource, EXT.dimensionExposure),
            version_binding=_values(graph, resource, EXT.dimensionVersionBinding),
            incremental_policy_refs=None,
            correction=None,
            late_arrival=None,
            bridge_grain=_values(graph, resource, EXT.bridgeGrain),
            bridge_endpoints=_values(graph, resource, EXT.bridgeEndpoint),
            bridge_endpoint_bindings=_values(graph, resource, EXT.bridgeEndpointBinding),
            bridge_cardinality=_values(graph, resource, EXT.bridgeCardinality),
            bridge_weight_column=_values(graph, resource, EXT.bridgeWeightColumn),
            bridge_allocation=_values(graph, resource, EXT.bridgeAllocationSemantics),
            perspectives=_values(graph, resource, EXT.perspective),
        )
        for resource in resources
    )


def _measures(graph: Graph) -> tuple[MeasureFact, ...]:
    return tuple(
        MeasureFact(
            resource_uri=str(resource),
            measure_id=_required(graph, resource, EXT.measureId),
            definition=_required(graph, resource, EXT.measureDefinition),
            expression=_values(graph, resource, EXT.measureExpression),
            column_dependencies=_values(graph, resource, EXT.measureColumnDependency),
            measure_dependencies=_values(graph, resource, EXT.measureDependency),
            lifecycle=_required(graph, resource, EXT.measureLifecycleState),
            data_type=_values(graph, resource, EXT.measureDataType),
            format_string=_values(graph, resource, EXT.measureFormatString),
            folder=_values(graph, resource, EXT.measureFolder),
            owner_role=_values(graph, resource, EXT.measureOwnerRole),
            tests=_values(graph, resource, EXT.measureValidationTest),
            evidence=_values(graph, resource, EXT.measureValidationEvidence),
            display_name=_values(graph, resource, EXT.measureDisplayName),
            parameter_dependencies=_values(graph, resource, EXT.measureParameterDependency),
            format_string_expression=_values(graph, resource, EXT.measureFormatStringExpression),
            home_table=_values(graph, resource, EXT.measureHomeTable),
            calculation_group_dependencies=_values(
                graph, resource, EXT.measureCalculationGroupDependency
            ),
        )
        for resource in _subjects_of_type(graph, EXT.Measure)
    )


def _ordered_optional(
    graph: Graph, subject: URIRef, predicate: URIRef
) -> AuthoredValuesFact | None:
    """An ordered slot that may be absent: a Turtle collection keeps its order (#1113)."""
    if next(graph.objects(subject, predicate), None) is None:
        return None
    return _ordered_required(graph, subject, predicate)


def _parameters(graph: Graph) -> tuple[ParameterFact, ...]:
    return tuple(
        ParameterFact(
            resource_uri=str(resource),
            parameter_id=_required(graph, resource, EXT.parameterId),
            kind=_required(graph, resource, EXT.parameterKind),
            display_name=_required(graph, resource, EXT.parameterDisplayName),
            items=_ordered_optional(graph, resource, EXT.parameterItem),
            values=_ordered_optional(graph, resource, EXT.parameterValue),
            minimum=_values(graph, resource, EXT.parameterMin),
            maximum=_values(graph, resource, EXT.parameterMax),
            step=_values(graph, resource, EXT.parameterStep),
            default=_values(graph, resource, EXT.parameterDefault),
            format_string=_values(graph, resource, EXT.parameterFormatString),
        )
        for resource in _subjects_of_type(graph, EXT.Parameter)
    )


def _calculation_item(graph: Graph, resource: URIRef) -> CalculationItemFact:
    return CalculationItemFact(
        resource_uri=str(resource),
        name=_required(graph, resource, EXT.calculationItemName),
        ordinal=_required(graph, resource, EXT.calculationItemOrdinal),
        expression=_required(graph, resource, EXT.calculationItemExpression),
        format_string=_values(graph, resource, EXT.calculationItemFormatString),
        column_dependencies=_values(graph, resource, EXT.calculationItemColumnDependency),
    )


def _calculation_groups(graph: Graph) -> tuple[CalculationGroupFact, ...]:
    return tuple(
        CalculationGroupFact(
            resource_uri=str(resource),
            group_id=_required(graph, resource, EXT.calculationGroupId),
            display_name=_required(graph, resource, EXT.calculationGroupDisplayName),
            precedence=_required(graph, resource, EXT.calculationGroupPrecedence),
            item_refs=_required(graph, resource, EXT.calculationItem),
            items=tuple(
                _calculation_item(graph, item)
                for item in _linked(graph, resource, EXT.calculationItem)
            ),
        )
        for resource in _subjects_of_type(graph, EXT.CalculationGroup)
    )


def _calendars(graph: Graph) -> tuple[CalendarFact, ...]:
    return tuple(
        CalendarFact(
            resource_uri=str(resource),
            start_date=_required(graph, resource, EXT.calendarStartDate),
            end_date=_required(graph, resource, EXT.calendarEndDate),
            fiscal_year_start_month=_required(graph, resource, EXT.fiscalYearStartMonth),
            week_pattern=_required(graph, resource, EXT.weekPattern),
            locale=_required(graph, resource, EXT.calendarLocale),
            holiday_source=_required(graph, resource, EXT.holidaySource),
            time_zone=_required(graph, resource, EXT.calendarTimeZone),
            period_closure=_required(graph, resource, EXT.periodClosurePolicy),
            role_playing_dates=_required(graph, resource, EXT.rolePlayingDate),
            approval_status=_required(graph, resource, EXT.calendarApprovalStatus),
        )
        for resource in _subjects_of_type(graph, EXT.CalendarProfile)
    )


def _as_of_columns(graph: Graph) -> tuple[AsOfColumnFact, ...]:
    """Every ``AsOfDays`` and ``AsOfBucket`` resource (DD-269), sorted by IRI."""
    found: list[AsOfColumnFact] = []
    for kind, class_uri in (("days", EXT.AsOfDays), ("bucket", EXT.AsOfBucket)):
        for resource in _subjects_of_type(graph, class_uri):
            found.append(
                AsOfColumnFact(
                    resource_uri=str(resource),
                    kind=kind,
                    table=_required(graph, resource, EXT.asOfTable),
                    column_name=_required(graph, resource, EXT.asOfColumnName),
                    description=_values(graph, resource, RDFS.comment),
                    direction=_values(graph, resource, EXT.asOfDirection),
                    date_column=_values(graph, resource, EXT.asOfDateColumn),
                    condition_column=_values(graph, resource, EXT.asOfConditionColumn),
                    condition_values=_values(graph, resource, EXT.asOfConditionValue),
                    days_column=_values(graph, resource, EXT.asOfDaysColumn),
                    buckets=_ordered_optional(graph, resource, EXT.asOfBucket),
                    empty_label=_values(graph, resource, EXT.asOfEmptyLabel),
                )
            )
    return tuple(sorted(found, key=lambda item: item.resource_uri))


def _adapter_support(
    graph: Graph,
    namespace: Namespace,
) -> tuple[AdapterSupportFact, ...]:
    return tuple(
        AdapterSupportFact(
            resource_uri=str(resource),
            adapter_name=_required(graph, resource, namespace.adapterName),
            adapter_version=_required(graph, resource, namespace.adapterVersion),
            scope=_required(graph, resource, namespace.evidenceScope),
            capabilities=_required(graph, resource, namespace.capability),
            status=_required(graph, resource, namespace.supportStatus),
            compile_evidence=_values(graph, resource, namespace.compileEvidence),
        )
        for resource in _subjects_of_type(graph, namespace.AdapterSupport)
    )


def _deviations(
    graph: Graph,
    namespace: Namespace,
) -> tuple[DeviationFact, ...]:
    class_uri = namespace.Deviation if namespace == EXT else namespace.AdapterDeviation
    owner_predicate = namespace.deviationOwnerRole if namespace == EXT else namespace.ownerRole
    return tuple(
        DeviationFact(
            resource_uri=str(resource),
            adapter_name=_values(graph, resource, namespace.adapterName),
            policy_reference=_required(graph, resource, namespace.policyReference),
            scope=_required(graph, resource, namespace.deviationScope),
            rationale=_required(graph, resource, namespace.deviationRationale),
            owner_role=_required(graph, resource, owner_predicate),
            approval_status=_required(graph, resource, namespace.approvalStatus),
            review_date=_required(graph, resource, namespace.reviewDate),
            expiry_date=_required(graph, resource, namespace.expiryDate),
            evidence=_required(graph, resource, namespace.deviationEvidence),
        )
        for resource in _subjects_of_type(graph, class_uri)
    )


def _data_quality_rules(
    graph: Graph,
    namespace: Namespace,
    dq_entity_uris: frozenset[str] | None,
) -> tuple[DataQualityRuleFact, ...]:
    """Read DD-115 DataQualityRule individuals governed by an in-scope entity.

    Each rule must be attached to exactly one governing ``owl:Class`` via the inverse of
    ``kairos-ext:dataQualityRule``. Rules governed by no in-scope entity are skipped; rules
    governed by more than one entity are rejected. ``dqTestRef`` and every other authored slot
    are read unchanged so the normalizer remains the single fail-closed authority.
    """
    rules: list[DataQualityRuleFact] = []
    for resource in _subjects_of_type(graph, namespace.DataQualityRule):
        owners = tuple(
            sorted(
                {
                    str(owner)
                    for owner in graph.subjects(namespace.dataQualityRule, resource)
                    if isinstance(owner, URIRef)
                }
            )
        )
        if dq_entity_uris is not None:
            owners = tuple(owner for owner in owners if owner in dq_entity_uris)
        if not owners:
            continue
        if len(owners) > 1:
            raise DataQualityRuleBindingError(
                str(resource),
                (
                    f"DataQualityRule {str(resource)!r} is governed by multiple entities "
                    f"{list(owners)!r}; attach it to exactly one class via "
                    "kairos-ext:dataQualityRule"
                ),
            )
        rules.append(
            DataQualityRuleFact(
                resource_uri=str(resource),
                governing_entity_uri=owners[0],
                rule_id=_required(graph, resource, namespace.dqRuleId),
                version=_required(graph, resource, namespace.dqRuleVersion),
                category=_required(graph, resource, namespace.dqCategory),
                scope=_required(graph, resource, namespace.dqScope),
                check_kind=_required(graph, resource, namespace.dqCheckType),
                check_expression=_required(graph, resource, namespace.dqCheckExpression),
                severity=_required(graph, resource, namespace.dqSeverity),
                tolerance=_required(graph, resource, namespace.dqTolerance),
                action=_required(graph, resource, namespace.dqAction),
                owner_role=_required(graph, resource, namespace.dqOwnerRole),
                evidence=_required(graph, resource, namespace.dqEvidence),
                test_refs=_required(graph, resource, namespace.dqTestRef),
            )
        )
    return tuple(sorted(rules, key=lambda rule: rule.resource_uri))


def _hub_relative(path: Path, folder: Path) -> str:
    """*path* relative to the hub root, with forward slashes (#1204).

    The policy file's path is written into the product report, which is tracked output: an
    absolute path made it differ per machine and leaked the local folder layout. *folder*
    is ``<hub>/model/security``, so the hub root is two levels up.
    """
    try:
        return path.relative_to(folder.parent.parent).as_posix()
    except ValueError:
        return path.as_posix()


def load_product_security(folder: Path) -> ProductSecurity:
    """Every data product's security policy, from ``model/security/*.ttl`` (DD-263).

    The files are read as one graph, so a policy can link a ``GrantTable`` declared
    in another file. Every policy is normalized, so each authoring error is reported, not
    only the first; a missing folder means no product has a policy.
    """
    files = sorted(folder.glob("*.ttl")) if folder.is_dir() else []
    graph = Graph()
    sources: dict[str, str] = {}
    retired: list[tuple[str, str]] = []
    for path in files:
        own = Graph().parse(path, format="turtle")
        graph += own
        shown = _hub_relative(path, folder)
        for policy in _subjects_of_type(own, EXT.SecurityPolicy):
            sources.setdefault(str(policy), shown)
        links = retired_links(own)
        if links:
            retired.append((shown, ", ".join(links)))
    return normalize_product_policies(bind_security(graph, sources), retired=tuple(retired))


def _security_extension_beside(gold_extension: str | None) -> Path | None:
    """A stale ``<domain>-security-ext.ttl`` next to ``<domain>-gold-ext.ttl``."""
    if not gold_extension:
        return None
    path = Path(gold_extension)
    if not path.name.endswith("-gold-ext.ttl"):
        return None
    beside = path.with_name(path.name.removesuffix("-gold-ext.ttl") + "-security-ext.ttl")
    return beside if beside.is_file() else None


def bind_policy_facts(
    graph: Graph,
    *,
    ontology_uri: str,
    gold_extension: str | None,
    dq_entity_uris: frozenset[str] | None = None,
    model_assets: bool = True,
    currency_codes: tuple[tuple[str, bool], ...] = (),
) -> MedallionPolicyFacts:
    """Read retained extension authoring and emit graph-free immutable facts.

    Security is authored per product in ``model/security/`` (DD-263) and read by
    :func:`load_product_security`. Security left in a domain file is not read; it is
    reported in ``gold.misplaced_security`` so normalization refuses it.

    The compiler passes ``model_assets=False`` for a domain's Gold extension (DD-266):
    semantic-model terms are authored per product in ``model/products/<product>.ttl``, and
    any found in the domain file are reported in ``gold.misplaced_model_assets`` so
    normalization refuses them. The default reads them, for the Python harness that shapes
    one extension as its own product.

    *currency_codes* is the ISO 4217 list of the domain's closure (DD-275), which the
    compiler passes because its *graph* is empty; otherwise it is read from *graph*.
    """
    policy_graph = Graph()
    policy_graph += graph
    ontology = URIRef(ontology_uri)
    subjects: tuple[URIRef, ...] = (ontology,)
    misplaced: tuple[str, ...] = ()
    misplaced_assets: tuple[str, ...] = ()
    if gold_extension and Path(gold_extension).is_file():
        extension = Graph().parse(Path(gold_extension), format="turtle")
        policy_graph += extension
        subjects += _extension_ontologies(extension, ontology)
        misplaced = misplaced_security_terms(extension)
        if not model_assets:
            misplaced_assets = misplaced_model_asset_terms(extension)
    stale = _security_extension_beside(gold_extension)
    if stale is not None:
        misplaced = tuple(sorted({*misplaced, stale.name}))

    def product(predicate: URIRef) -> AuthoredValuesFact | None:
        return _product_values(policy_graph, subjects, predicate)

    amount_currencies = product(EXT.goldAmountCurrency)
    gold = GoldProductFact(
        ontology_uri=ontology_uri,
        profile=product(EXT.goldProductProfile),
        schema=product(EXT.goldSchema),
        measure_refs=product(EXT.measure),
        calendar_refs=product(EXT.calendarProfile),
        tables=_gold_tables(policy_graph),
        measures=_measures(policy_graph),
        calendars=_calendars(policy_graph),
        excluded_columns=product(EXT.goldExcludeColumn),
        amount_currencies=amount_currencies,
        currency_codes=(
            (currency_codes or iso_currency_codes(graph)) if amount_currencies is not None else ()
        ),
        hidden_columns=product(EXT.goldHideColumn),
        primary_relationships=product(EXT.goldPrimaryRelationship),
        excluded_relationships=product(EXT.goldExcludeRelationship),
        bpa_ignore_rules=product(EXT.bpaIgnoreRule),
        practice_exceptions=product(EXT.practiceException),
        relationship_cross_filters=product(EXT.goldRelationshipCrossFilter),
        parameter_refs=product(EXT.parameter),
        parameters=_parameters(policy_graph),
        calculation_group_refs=product(EXT.calculationGroup),
        calculation_groups=_calculation_groups(policy_graph),
        as_of_columns=_as_of_columns(policy_graph),
        misplaced_security=misplaced,
        misplaced_model_assets=misplaced_assets,
    )
    return MedallionPolicyFacts(
        ontology_uri=ontology_uri,
        naming_convention=product(EXT.namingConvention),
        identities=(),
        multi_source=(),
        incremental=(),
        hashes=(),
        temporal_relationships=(),
        data_quality=_data_quality_rules(policy_graph, EXT, dq_entity_uris),
        gold=gold,
        adapter_support=_adapter_support(policy_graph, EXT),
        deviations=_deviations(policy_graph, EXT),
    )


#: Product-level terms that author a semantic model, not data (DD-266). They are read from
#: ``model/products/<product>.ttl`` and refused in a domain's Gold extension.
MODEL_ASSET_PREDICATES: tuple[URIRef, ...] = (
    EXT.measure,
    EXT.rolePlayingDate,
    EXT.goldHideColumn,
    EXT.goldPrimaryRelationship,
    EXT.goldExcludeRelationship,
    EXT.goldRelationshipCrossFilter,
    EXT.perspective,
    EXT.parameter,
    EXT.calculationGroup,
    EXT.bpaIgnoreRule,
    EXT.practiceException,
    EXT.goldSelectTable,
    EXT.goldSelectColumn,
)
#: Resource types that only a product file declares (DD-266).
MODEL_ASSET_CLASSES: tuple[URIRef, ...] = (
    EXT.Measure,
    EXT.Parameter,
    EXT.CalculationGroup,
    EXT.CalculationItem,
)
#: Terms that author Gold data, not a semantic model: they stay in the domain's Gold
#: extension and are refused in a product file (DD-266).
DATA_PREDICATES: tuple[URIRef, ...] = (
    EXT.goldSchema,
    EXT.goldProductProfile,
    EXT.namingConvention,
    EXT.goldTableType,
    EXT.goldTableName,
    EXT.goldSourceModel,
    EXT.goldSourceVersion,
    EXT.factGrain,
    EXT.factType,
    EXT.dimensionExposure,
    EXT.dimensionVersionBinding,
    EXT.bridgeGrain,
    EXT.bridgeEndpoint,
    EXT.bridgeEndpointBinding,
    EXT.bridgeCardinality,
    EXT.bridgeWeightColumn,
    EXT.bridgeAllocationSemantics,
    EXT.goldExcludeColumn,
    EXT.goldAmountCurrency,
    EXT.calendarProfile,
    EXT.calendarStartDate,
    EXT.calendarEndDate,
    EXT.fiscalYearStartMonth,
    EXT.weekPattern,
    EXT.calendarLocale,
    EXT.holidaySource,
    EXT.calendarTimeZone,
    EXT.periodClosurePolicy,
    EXT.calendarApprovalStatus,
    EXT.asOfTable,
    EXT.asOfColumnName,
    EXT.asOfDirection,
    EXT.asOfDateColumn,
    EXT.asOfConditionColumn,
    EXT.asOfConditionValue,
    EXT.asOfDaysColumn,
    EXT.asOfBucket,
    EXT.asOfEmptyLabel,
)
DATA_CLASSES: tuple[URIRef, ...] = (EXT.CalendarProfile, EXT.AsOfDays, EXT.AsOfBucket)


def _local(term: URIRef) -> str:
    return "kairos-ext:" + str(term).rsplit("#", 1)[-1]


def _terms_in(
    graph: Graph, predicates: tuple[URIRef, ...], classes: tuple[URIRef, ...]
) -> tuple[str, ...]:
    found = {_local(term) for term in predicates if (None, term, None) in graph}
    found |= {_local(term) for term in classes if (None, RDF.type, term) in graph}
    return tuple(sorted(found))


def misplaced_model_asset_terms(graph: Graph) -> tuple[str, ...]:
    """The semantic-model terms *graph* (a domain's Gold extension) authors (DD-266)."""
    return _terms_in(graph, MODEL_ASSET_PREDICATES, MODEL_ASSET_CLASSES)


def bind_product_model(path: Path, product_name: str) -> ProductModelFact:
    """Read one product's semantic-model file, ``model/products/<product>.ttl`` (DD-266).

    The file is read on its own: it imports nothing and no other product's file is merged
    with it. Product-level values sit on its ``owl:Ontology`` node(s), as they sat on the
    domain's. ``perspective`` and ``rolePlayingDate`` keep their subjects, the class and
    the calendar profile the domain declares.
    """
    graph = Graph().parse(path, format="turtle")
    subjects = tuple(
        sorted(
            subject
            for subject in graph.subjects(RDF.type, OWL.Ontology)
            if isinstance(subject, URIRef)
        )
    )

    def product(predicate: URIRef) -> AuthoredValuesFact | None:
        return _product_values(graph, subjects, predicate) if subjects else None

    gold = GoldProductFact(
        ontology_uri=str(subjects[0]) if subjects else "",
        profile=None,
        schema=None,
        measure_refs=product(EXT.measure),
        calendar_refs=None,
        tables=(),
        measures=_measures(graph),
        calendars=(),
        hidden_columns=product(EXT.goldHideColumn),
        primary_relationships=product(EXT.goldPrimaryRelationship),
        excluded_relationships=product(EXT.goldExcludeRelationship),
        bpa_ignore_rules=product(EXT.bpaIgnoreRule),
        practice_exceptions=product(EXT.practiceException),
        relationship_cross_filters=product(EXT.goldRelationshipCrossFilter),
        parameter_refs=product(EXT.parameter),
        parameters=_parameters(graph),
        calculation_group_refs=product(EXT.calculationGroup),
        calculation_groups=_calculation_groups(graph),
        misplaced_security=misplaced_security_terms(graph),
        selected_tables=product(EXT.goldSelectTable),
        selected_columns=product(EXT.goldSelectColumn),
    )
    perspectives = tuple(
        sorted(
            (str(subject), str(value))
            for subject, value in graph.subject_objects(EXT.perspective)
            if isinstance(subject, URIRef)
        )
    )
    calendars = sorted(
        {
            str(subject)
            for subject in graph.subjects(EXT.rolePlayingDate, None)
            if isinstance(subject, URIRef)
        }
    )
    roles = tuple(
        role
        for calendar in calendars
        if (role := _values(graph, URIRef(calendar), EXT.rolePlayingDate)) is not None
    )
    return ProductModelFact(
        product_name=product_name,
        source_path=str(path),
        gold=gold,
        perspectives=perspectives,
        calendar_roles=roles,
        misplaced_data_terms=_terms_in(graph, DATA_PREDICATES, DATA_CLASSES),
    )
