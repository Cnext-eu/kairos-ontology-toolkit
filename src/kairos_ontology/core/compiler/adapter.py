# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""v5 binding adapter (DD-133): ``EntityBinding`` -> ``BoundSources`` via typed facts.

This is the seam proven by ``tmp_spike/seam_spike.py``. It takes one parsed, closed
:class:`~kairos_ontology.core.compiler.bindings.EntityBinding` plus a resolved symbol context
and hand-constructs the graph-free typed facts the *existing* immutable dbt pipeline consumes
(``normalize_contract -> shape_project -> plan_materialization -> render_project``). It reads
**no** RDF and writes **no** intermediate mapping / preparation / Silver-extension TTL.

It deliberately reuses the downstream DD-107 mapping type-inference tables and helpers (the
underscore-prefixed names imported from ``mapping_normalize`` / ``policy_normalize``) so the
authored ``AuthoredExpressionFact`` metadata this adapter emits is derived from the *same*
rules the normalizer re-validates. Any divergence surfaces immediately as a
``MappingContractError`` from the pipeline, never as silent corruption.

Scope of this first slice: a **single entity** binding with fields, an explicit grain, and a
source-natural / surrogate identity. Cross-entity relationships / foreign keys, multi-source
conformance, quality-test
emission, and non-full-refresh load modes are handled by later slice todos (kernel + scenario)
and by deferred stages 2+.
"""

from __future__ import annotations

from ..adapters import FABRIC_WAREHOUSE

from dataclasses import dataclass, field, replace

from ..projections.dbt import BoundSources
from ..projections.dbt.context import (
    ActiveSourceScope,
    ActiveSourceTable,
    packaged_macro_names,
)
from ..projections.dbt.mapping_normalize import _BOOLEAN, _INT64, _canonical_type, _type_label
from ..projections.dbt.mapping_specs import (
    AuthoredCaseBranchFact,
    AuthoredExpressionFact,
    ColumnMappingFact,
    MappingCapability,
    MappingContractError,
    MappingNullPolicy,
    SourceMappings,
    TableMappingFact,
)
from ..projections.dbt.policy_normalize import _source_type
from ..projections.dbt.policy_specs import (
    AuthoredValuesFact,
    CanonicalTypeKind,
    CanonicalTypeSpec,
    DataQualityRuleFact,
    EntityIdentityFact,
    GoldProductFact,
    MedallionPolicyFacts,
)
from ..projections.dbt.specs import (
    BoundSchemaModel,
    BoundSilverModel,
    ClassBindingObservation,
    ClassFact,
    ColumnSpec,
    ModelIdentity,
    ModelOutcome,
    OntologyMetadataSpec,
    SilverModelKind,
    SourceBindingSpec,
    SourceBindingsFact,
    SourceColumnFact,
    SourceRefFact,
    SourceSystemFact,
    SourceTableFact,
)
from .bindings import (
    EntityBinding,
    FieldMapping,
    ExprCase,
    ExprColumn,
    ExprFunction,
    ExprLiteral,
    ExprMacro,
    ExprNull,
    ExprOperator,
    Expression,
)
from .load_policy import adapt_load_policy
from .result import CompileDiagnostic, CompileError, SourceLocation, order_compile_diagnostics

# Author identity strategy (schema enum) -> internal DD-108 IdentityStrategy value.
_IDENTITY_STRATEGY = {
    "source-natural": "business-key",
    "surrogate": "surrogate-only",
}

_MACRO_NAMESPACE = "https://kairos.cnext.eu/mapping/macro#"
# Author macro name -> approved namespaced macro IRI (subset of mapping_normalize._APPROVED_MACROS).
_MACRO_IRI = {
    "concat": f"{_MACRO_NAMESPACE}concat",
    "dayOfWeek": f"{_MACRO_NAMESPACE}dayOfWeek",
    "monthName": f"{_MACRO_NAMESPACE}monthName",
    "quarter": f"{_MACRO_NAMESPACE}quarter",
}

_STRING = CanonicalTypeSpec(CanonicalTypeKind.STRING)
_INT32 = CanonicalTypeSpec(CanonicalTypeKind.INT32)


# --------------------------------------------------------------------------------------
# Resolved symbol context (populated by the caller / kernel; hand-authored in adapter tests).
# --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ResolvedColumn:
    """One physical source column resolved from a source vocabulary."""

    name: str
    data_type: str
    nullable: bool
    is_primary_key: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedRelation:
    """One physical source relation the binding's ``source.relation`` resolves to."""

    ref: str
    uri: str
    system_label: str
    table_name: str
    columns: tuple[ResolvedColumn, ...]
    database: str = "raw_db"
    schema: str = "dbo"
    connection_type: str = "jdbc"
    system_uri: str = ""
    # Contracted dbt models carry meta.kairos.target_class here so build_compile_plan can
    # validate it without re-reading the contract a binding already resolved once.
    target_class: str = ""

    def column_uri(self, name: str) -> str:
        """Return the stable URI used for one column of this relation."""
        return f"{self.uri}/{name}"


@dataclass(frozen=True, slots=True)
class ResolvedProperty:
    """One domain property a binding field targets, resolved from the ontology closure."""

    ref: str
    uri: str
    column_name: str
    data_type: str
    description: str = ""
    is_object_property: bool = False
    #: Every resolved class that *exposes* this property -- directly or through
    #: ``rdfs:subClassOf`` inheritance (DD-133 §8b). This is **not** the property's
    #: ``rdfs:domain``: the kernel adds the bound class URI while walking the semantic-index
    #: property closure, so a hub subclass of the declaring class is already a member. A
    #: membership test against it is therefore subsumption-aware without any further walk.
    domain_uris: tuple[str, ...] = ()
    #: Every named ``rdfs:range`` the DD-103 index resolves for the property (own and
    #: superproperty-inherited, URI-sorted). Empty for an object property whose range is
    #: absent or a class expression -- the DD-133 §7 "deferred range" short-circuit. A
    #: relationship target is compatible when it *is*, or descends from, **any** member (#729).
    range_uris: tuple[str, ...] = ()
    #: The classes the property is *declared* on -- its named ``rdfs:domain`` values, read
    #: off the closure graph -- as opposed to ``domain_uris``, the classes that merely
    #: expose it. Carried as bindable tokens (``acc:TradeParty``), not URIs, because this
    #: adapter is graph-free and cannot label an imported class itself. Only diagnostics
    #: read this: an author who bound the wrong class is told which class to bind instead,
    #: and that is the declaring class, not another heir of it in scope (#853).
    declared_domain_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedClass:
    """The single domain class the binding materializes."""

    ref: str
    uri: str
    name: str
    label: str = ""
    comment: str = ""
    #: Direct named ``rdfs:subClassOf`` parents, one hop, straight off the graph.
    parent_uris: tuple[str, ...] = ()
    #: Transitive named ancestors from the semantic-index closure (``ClassRecord.ancestors``
    #: under the compiler's RDFS profile: asserted ``rdfs:subClassOf`` walked to a fixpoint,
    #: no OWL materialization), with ``owl:Thing`` removed. Carried here because the
    #: relationship-endpoint check runs against this graph-free context and needs "is the
    #: declared range an ancestor of the authored target?" (#729). ``owl:Thing`` is excluded
    #: so ``rdfs:range owl:Thing`` stays rejected (#330) even for exports that assert
    #: ``rdfs:subClassOf owl:Thing`` on every class.
    ancestor_uris: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolutionContext:
    """Everything the adapter needs to resolve one binding's symbols, graph-free."""

    domain: str
    namespace: str
    ontology_name: str
    ontology_iri: str
    ontology_version: str
    template_root: str
    target_platform: str = FABRIC_WAREHOUSE
    #: The warehouse schema of the domain's Silver models: ``kairos-ext:silverSchema`` on
    #: the domain's ``owl:Ontology``, else ``silver`` (#1267).
    schema_name: str = "silver"
    relations: tuple[ResolvedRelation, ...] = ()
    classes: tuple[ResolvedClass, ...] = ()
    properties: tuple[ResolvedProperty, ...] = ()
    data_quality_rules: tuple[DataQualityRuleFact, ...] = ()
    #: Ambiguous imported prefix -> other prefixes safely bound to one of its candidate
    #: namespaces, e.g. {"party": ("bsp",)}. Lets an unresolved ``target.class`` token
    #: whose prefix is ambiguous suggest the disambiguated alternative(s) (#674) without
    #: this graph-free adapter needing back the graph/ontology-loader state that computed
    #: the ambiguity in the first place.
    prefix_alternatives: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Unresolved field property token -> the class token(s) that declare it somewhere in
    #: the import closure, e.g. {"imo:flagStateCountryCode": ("imo:FlagState",)}. Computed
    #: where the graph is, for the same reason as ``prefix_alternatives`` above: this
    #: adapter is graph-free and would otherwise have to call a property that demonstrably
    #: exists "unresolved in the ontology" (#853). Only ever populated for tokens that
    #: already failed to resolve in scope.
    closure_property_owners: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Resolved class URI -> its rdfs:comment, for every class in scope (or one of its
    #: ancestors) the import closure marks ``owl:deprecated true`` (#938). Graph-free for
    #: the same reason as the two maps above.
    deprecated_classes: dict[str, str] = field(default_factory=dict)
    #: ``(class URI, object-property URI) -> (target min, source max)``: the OWL bounds of
    #: every relationship a binding in scope names (DD-241). The target min says whether
    #: OWL requires a parent; the source max whether a parent has at most one child.
    #: Graph-free for the same reason as the maps above.
    relationship_bounds: dict[tuple[str, str], tuple[int | None, int | None]] = field(
        default_factory=dict
    )
    #: ``(class URI, object-property URI) -> target max``: how many range values OWL lets
    #: one instance of the class have through every ``via`` a field in scope names
    #: (DD-252). ``1`` is the only value that lets a value object's scalar be a field of
    #: the parent; ``None`` means OWL declares no bound.
    value_object_bounds: dict[tuple[str, str], int | None] = field(default_factory=dict)
    #: ``(code, withdrawn)`` of the ISO 4217 list, when the import closure carries it
    #: (DD-275). Graph-free for the same reason as the maps above.
    currency_codes: tuple[tuple[str, bool], ...] = ()

    def relation(self, ref: str) -> ResolvedRelation | None:
        """Return the resolved relation for an author ``source.relation`` token."""
        return next((item for item in self.relations if item.ref == ref), None)

    def klass(self, ref: str) -> ResolvedClass | None:
        """Return the resolved class for an author ``target.class`` token."""
        matches = self.class_matches(ref)
        distinct_uris = {item.uri for item in matches}
        return matches[0] if len(distinct_uris) == 1 else None

    def property(self, ref: str) -> ResolvedProperty | None:
        """Return the first resolved property for an author field ``property`` token."""
        matches = self.property_matches(ref)
        distinct_uris = {item.uri for item in matches}
        return matches[0] if len(distinct_uris) == 1 else None

    def class_matches(self, ref: str) -> tuple[ResolvedClass, ...]:
        """Return every resolved class sharing ``ref`` for alias-collision detection."""
        return tuple(item for item in self.classes if item.ref == ref)

    def property_matches(self, ref: str) -> tuple[ResolvedProperty, ...]:
        """Return every resolved property sharing ``ref`` (for alias-collision detection).

        With inherited cross-namespace properties, two imported properties can share a local
        name and therefore the same synthesized ``<prefix>:<local>`` ref. Callers use this to
        emit an explicit ambiguity diagnostic instead of silently picking the first match.
        """
        return tuple(item for item in self.properties if item.ref == ref)

    def class_tokens(self, uri: str | None = None) -> tuple[str, ...]:
        """Return bindable class tokens, optionally restricted to one class URI."""
        return tuple(sorted({item.ref for item in self.classes if uri is None or item.uri == uri}))

    def property_tokens(self, uri: str | None = None) -> tuple[str, ...]:
        """Return bindable property tokens, optionally restricted to one property URI."""
        return tuple(
            sorted({item.ref for item in self.properties if uri is None or item.uri == uri})
        )


def _token_list(tokens: tuple[str, ...], *, limit: int = 12) -> str:
    if not tokens:
        return "none"
    head = tokens[:limit]
    suffix = "" if len(tokens) <= limit else f", ... ({len(tokens) - limit} more)"
    return ", ".join(head) + suffix


def _unresolved_column_message(column: str, unrecognised_types: dict[str, str]) -> str:
    """Explain why *column* did not resolve against the bound relation.

    The relation may well have the column: if its declared physical type is one the
    compiler has no alias for, it is dropped from the symbol table and every later
    reference reads as though the column were absent. Naming the type turns a
    schema hunt into a one-line fix (#808, same reasoning as #751).
    """
    declared = unrecognised_types.get(column)
    if declared:
        return (
            f"source column '{column}' has declared type '{declared}', which is not a "
            "recognised source type; the column exists but cannot be typed. Run "
            "'kairos-ontology suggest-type' to see the recognised names"
        )
    return f"source column '{column}' is not a column of the bound relation"


def _no_usable_columns_message(unrecognised_types: dict[str, str]) -> str:
    """Say why a bound relation offered no typed columns at all.

    On a Databricks-backed source every integer column can be declared ``long``, so the
    whole relation drops out at once and the bare message reads as an empty table (#808).
    """
    if not unrecognised_types:
        return "source relation has no usable columns"
    types = ", ".join(sorted(set(unrecognised_types.values())))
    return (
        "source relation has no usable columns: every column declares a source type "
        f"this compiler does not recognise ({types})"
    )


def _ambiguous_targets_by_uri(items: tuple[ResolvedClass | ResolvedProperty, ...]) -> str:
    parts: list[str] = []
    for uri in sorted({item.uri for item in items}):
        tokens = tuple(sorted({item.ref for item in items if item.uri == uri}))
        parts.append(f"{uri} (tokens: {_token_list(tokens)})")
    return "; ".join(parts)


def _prefix_ambiguity_hint(context: ResolutionContext, token: str) -> str:
    """Return a "did you mean X:Y?" suffix when *token*'s prefix is ambiguous (#674).

    Empty when the prefix is unambiguous, unknown, or has no safe alternative -- the
    caller appends this directly to an existing message, so an empty string is a no-op.
    """
    prefix, sep, local = token.partition(":")
    if not sep:
        return ""
    alternatives = context.prefix_alternatives.get(prefix)
    if not alternatives:
        return ""
    suggestions = _token_list(tuple(f"{alt}:{local}" for alt in alternatives))
    return (
        f" '{prefix}' is an ambiguous imported prefix with no root declaration "
        f"(see safety.prefix-ambiguous); did you mean {suggestions}?"
    )


def _preferred_token(candidates: tuple[str, ...], fallback: str) -> str:
    """Pick the token an author would actually type: a qname before a bare IRI.

    Both are valid in `target.class`, but a resolved class carries *both* refs and sorting
    picks between them by first character -- so the message named `acc:TradeParty` and
    `https://example.test/party#LocalTradeParty` for the same kind of thing (#853).
    """
    qualified = tuple(item for item in candidates if "://" not in item)
    return next(iter(qualified or candidates), fallback)


def _owning_class_route(owners: tuple[str, ...]) -> str:
    """The shared second half of both messages: name the owner and the way to reach it.

    Single-sourced because the two diagnostics below describe the *same* authoring
    mistake and differ only in whether the property happened to be pulled into scope by
    something else in the compile (#853). An author who hit one and then the other should
    not have to work out that they were told the same thing twice.
    """
    owner_list = " or ".join(repr(owner) for owner in owners)
    plural = "es" if len(owners) > 1 else ""
    return (
        f"it is declared on class{plural} {owner_list}, not on the bound class. Bind that "
        "class in its own EntityBinding -- an imported class needs no local "
        "rdfs:subClassOf to be bindable (DD-144) -- and reach it from here with a "
        "relationships: entry, or carry the raw value with technicalFields: (DD-139)."
    )


def _unknown_property_message(property_token: str, context) -> str:
    """Explain a field property that resolved against nothing *in scope*.

    It may still exist: the compiler indexes the whole ``owl:imports`` closure (DD-103), so
    a property on a class nothing in this compile pulled in resolves against no token here
    while sitting one hop away in the graph. Saying "does not resolve in the ontology" sent
    the author hunting for a typo or a missing import (#853).
    """
    owners = context.closure_property_owners.get(property_token)
    if owners:
        return (
            f"property '{property_token}' does not resolve against any class in this "
            "compile, but it exists in the import closure: " + _owning_class_route(owners)
        )
    return (
        f"property '{property_token}' does not resolve in the ontology; "
        f"usable property tokens: {_token_list(context.property_tokens())}"
    )


def _property_domain_message(
    property_token: str,
    target_class: str,
    prop: ResolvedProperty,
    context,
) -> str:
    """Name the class(es) that *do* declare the property, not only the one that does not.

    ``declared_domain_refs`` rather than ``domain_uris``: the latter is every class in
    scope that *exposes* the property, so with ``acc:partyName rdfs:domain acc:TradeParty``
    and a local ``party:LocalTradeParty rdfs:subClassOf acc:TradeParty`` it named the local
    heir as the declarer -- a class that declares nothing -- while the unresolved variant
    of this same mistake named ``acc:TradeParty``. Both routes now point at the same class.
    """
    owners = prop.declared_domain_refs or tuple(
        _preferred_token(context.class_tokens(uri), uri) for uri in sorted(prop.domain_uris)
    )
    if not owners:
        return f"property '{property_token}' does not apply to class '{target_class}'"
    return (
        f"property '{property_token}' does not apply to class '{target_class}': "
        + _owning_class_route(owners)
    )


def value_object_column_name(via: ResolvedProperty, leaf: ResolvedProperty) -> str:
    """The Silver column for a value-object field (DD-252): both hops, seam written once.

    ``hasGrossWeight`` + ``weightValue`` -> ``gross_weight_value``; ``hasWeight`` +
    ``weightUnit`` -> ``weight_unit``; ``hasFlagState`` + ``flagStateCountryCode`` ->
    ``flag_state_country_code``. The stem drops a leading ``has``; where the stem's last
    words are the leaf's first words they are written once.
    """
    stem = via.column_name.split("_")
    if len(stem) > 1 and stem[0] == "has":
        stem = stem[1:]
    tail = leaf.column_name.split("_")
    for overlap in range(min(len(stem), len(tail)), 0, -1):
        if stem[-overlap:] == tail[:overlap]:
            return "_".join([*stem, *tail[overlap:]])
    return "_".join([*stem, *tail])


def field_target(
    field_map: FieldMapping, context: ResolutionContext
) -> tuple[ResolvedProperty | None, str | None]:
    """``(property, output column)`` for one field, ``(None, None)`` when unresolved.

    The one place a field's Silver column is named, so the adapter and every kernel check
    (collisions, reserved roles, joins, union keys) agree on it (DD-252).
    """
    prop = context.property(field_map.property)
    if prop is None:
        return None, None
    if not field_map.via:
        return prop, prop.column_name
    via = context.property(field_map.via)
    if via is None:
        return prop, None
    leaf = _value_object_leaf(field_map.property, via, context) or prop
    return leaf, value_object_column_name(via, leaf)


def _value_object_leaf(
    token: str, via: ResolvedProperty, context: ResolutionContext
) -> ResolvedProperty | None:
    """The candidate for *token* that *via*'s range exposes, when exactly one does."""
    ranges = set(via.range_uris)
    found = {
        item.uri: item
        for item in context.property_matches(token)
        if ranges & set(item.domain_uris)
    }
    return next(iter(found.values())) if len(found) == 1 else None


def value_object_bound_message(
    target_class: str, via_token: str, klass: ResolvedClass, bound: int | None
) -> str:
    """Why a ``via`` is refused, and the OWL restriction that would allow it (DD-252)."""
    declared = (
        "declares no upper bound" if bound is None else f"allows up to {bound} values"
    )
    local = klass.ref if ":" in klass.ref else target_class
    return (
        f"via '{via_token}' is not single-valued on class '{target_class}': OWL {declared}, "
        "so one row could need several value objects. A value object's scalar is a field "
        "of its parent only when the parent has at most one (DD-252). If that is true of "
        "this data, declare it on the hub class -- `" + local + " rdfs:subClassOf [ a "
        f"owl:Restriction ; owl:onProperty {via_token} ; owl:maxCardinality 1 ] .` -- or "
        "make the property owl:FunctionalProperty upstream. Otherwise bind the range class "
        "in its own binding and link it with a relationships: entry"
    )


def object_property_in_fields_message(property_token: str, prop: ResolvedProperty) -> str:
    """Return the actionable message for an object property authored under ``fields:``.

    Single-sourced here so the adapter diagnostic (``binding.object-property-in-fields``)
    and the kernel's pre-adapter safety mirror of the same rule read identically. The text
    must point both ways: to ``relationships:`` for the semantically correct authoring, and
    to ``technicalFields:`` (DD-139) as the explicit raw-passthrough escape hatch.
    """
    range_label = ", ".join(prop.range_uris) or "undeclared or a class expression"
    return (
        f"field '{property_token}' targets an object property (range {range_label}); "
        "fields: materializes scalar attributes only. Declare it as a relationships: entry "
        "with a join: clause so the compiler resolves the surrogate-key join. When the range "
        "is a single-valued value object, map its scalars on this binding instead, with "
        f"'property: <scalar of the range>' with 'via: {property_token}' (DD-252). If the "
        "raw reference value really is wanted as a column, author an explicit "
        "technicalFields: entry (DD-139)"
    )


@dataclass(frozen=True, slots=True)
class _Symbol:
    """A resolved source column symbol: URI, canonical type, nullability."""

    uri: str
    type: CanonicalTypeSpec
    nullable: bool


@dataclass
class _ExprBuilder:
    """Recursively converts the closed binding expression grammar into typed facts.

    Each ``build`` returns the authored fact plus the *inferred* output type and nullability
    (mirroring ``mapping_normalize._expression``) so parents can derive their own metadata.
    """

    symbols: dict[str, _Symbol]
    source_path: str
    resource_base: str
    diagnostics: list[CompileDiagnostic] = field(default_factory=list)
    #: Columns the relation really has but whose declared physical type this compiler
    #: does not recognise, so they never reached ``symbols``. Kept only to tell the
    #: author what actually went wrong instead of 'no such column' (#808).
    unrecognised_types: dict[str, str] = field(default_factory=dict)
    _counter: int = 0

    def _uid(self, kind: str) -> str:
        self._counter += 1
        return f"{self.resource_base}/expr-{self._counter}-{kind}"

    def _diag(self, expr: Expression, code: str, message: str) -> None:
        self.diagnostics.append(
            CompileDiagnostic(
                code=code,
                message=message,
                location=SourceLocation(
                    path=self.source_path, pointer=getattr(expr, "pointer", "") or "/"
                ),
            )
        )

    def _placeholder(self) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        # Used only after a diagnostic is recorded; compilation aborts before the pipeline.
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("placeholder"),
            kind="literal",
            output_type="string",
            nullable="false",
            null_policy="never-null",
            determinism="deterministic",
            capabilities=("typed-literal",),
            literal_lexical="",
            literal_datatype="string",
        )
        return fact, _STRING, False

    def build(
        self, expr: Expression, expected_type: CanonicalTypeSpec | None = None
    ) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        """Build one authored expression fact plus its inferred (type, nullable)."""
        if isinstance(expr, ExprColumn):
            result = self._column(expr)
        elif isinstance(expr, ExprLiteral):
            result = self._literal(expr)
        elif isinstance(expr, ExprNull):
            output = expected_type or _STRING
            result = (
                AuthoredExpressionFact(
                    resource_uri=self._uid("null"),
                    kind="null",
                    output_type=_type_label(output),
                    nullable="true",
                    null_policy=MappingNullPolicy.EXPLICIT_NULL.value,
                    determinism="deterministic",
                    capabilities=(MappingCapability.NULL_HANDLING.value,),
                ),
                output,
                True,
            )
        elif isinstance(expr, ExprOperator):
            result = self._operator(expr)
        elif isinstance(expr, ExprFunction):
            result = self._function(expr)
        elif isinstance(expr, ExprCase):
            result = self._case(expr, expected_type)
        elif isinstance(expr, ExprMacro):
            result = self._macro(expr)
        else:
            self._diag(
                expr, "binding.unknown-expression", f"unsupported expression {type(expr).__name__}"
            )
            result = self._placeholder()
        declared = getattr(expr, "null_policy", "")
        if declared and declared != result[0].null_policy:
            self._diag(
                expr,
                "binding.null-policy-incompatible",
                f"declared nullPolicy '{declared}' conflicts with inferred "
                f"'{result[0].null_policy}'",
            )
        return result

    def _column(self, expr: ExprColumn) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        symbol = self.symbols.get(expr.column)
        if symbol is None:
            self._diag(
                expr,
                "binding.unknown-column",
                _unresolved_column_message(expr.column, self.unrecognised_types),
            )
            return self._placeholder()
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("col"),
            kind="source-column",
            output_type=_type_label(symbol.type),
            nullable=_bool_lex(symbol.nullable),
            null_policy=MappingNullPolicy.PROPAGATE.value,
            determinism="deterministic",
            capabilities=(MappingCapability.SOURCE_COLUMN.value,),
            source_column_uri=symbol.uri,
        )
        return fact, symbol.type, symbol.nullable

    def _literal(self, expr: ExprLiteral) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        try:
            output = _canonical_type(expr.datatype, self.resource_base)
        except MappingContractError as exc:
            self._diag(expr, "binding.bad-literal-type", str(exc))
            return self._placeholder()
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("lit"),
            kind="literal",
            output_type=_type_label(output),
            nullable="false",
            null_policy=MappingNullPolicy.NEVER_NULL.value,
            determinism="deterministic",
            capabilities=(MappingCapability.TYPED_LITERAL.value,),
            literal_lexical=expr.lexical,
            literal_datatype=expr.datatype,
        )
        return fact, output, False

    def _operator(
        self, expr: ExprOperator
    ) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        built = [self.build(arg) for arg in expr.args]
        arg_facts = tuple(fact for fact, _, _ in built)
        arg_types = [type_ for _, type_, _ in built]
        any_nullable = any(nullable for _, _, nullable in built)
        numeric = {"add", "subtract", "multiply", "divide", "modulo", "negate"}
        null_test = {"is-null", "is-not-null"}
        if expr.op in numeric:
            output = _numeric_output(arg_types)
            null_policy = MappingNullPolicy.PROPAGATE
            nullable = any_nullable
        elif expr.op in null_test:
            output, null_policy, nullable = _BOOLEAN, MappingNullPolicy.NEVER_NULL, False
        else:  # comparison / logical
            output, null_policy, nullable = _BOOLEAN, MappingNullPolicy.THREE_VALUED, any_nullable
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("op"),
            kind="operator",
            output_type=_type_label(output),
            nullable=_bool_lex(nullable),
            null_policy=null_policy.value,
            determinism="deterministic",
            capabilities=(MappingCapability.SCALAR_OPERATOR.value,),
            operation=expr.op,
            arguments=arg_facts,
        )
        return fact, output, nullable

    def _function(
        self, expr: ExprFunction
    ) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        built = [self.build(arg) for arg in expr.args]
        arg_facts = tuple(fact for fact, _, _ in built)
        arg_types = [type_ for _, type_, _ in built]
        any_nullable = any(nullable for _, _, nullable in built)
        all_nullable = bool(built) and all(nullable for _, _, nullable in built)
        capability = MappingCapability.SCALAR_FUNCTION
        if expr.fn in {"abs", "round"}:
            output, null_policy, nullable = (
                arg_types[0] if arg_types else _INT64,
                MappingNullPolicy.PROPAGATE,
                any_nullable,
            )
        elif expr.fn == "length":
            output, null_policy, nullable = _INT64, MappingNullPolicy.PROPAGATE, any_nullable
        elif expr.fn in {"upper", "lower", "concat"}:
            output, null_policy, nullable = _STRING, MappingNullPolicy.PROPAGATE, any_nullable
        elif expr.fn == "coalesce":
            output = arg_types[0] if arg_types else _STRING
            null_policy, nullable, capability = (
                MappingNullPolicy.FIRST_NON_NULL,
                all_nullable,
                MappingCapability.NULL_HANDLING,
            )
        else:  # nullif
            output = arg_types[0] if arg_types else _STRING
            null_policy, nullable, capability = (
                MappingNullPolicy.NULL_IF_EQUAL,
                True,
                MappingCapability.NULL_HANDLING,
            )
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("fn"),
            kind="function",
            output_type=_type_label(output),
            nullable=_bool_lex(nullable),
            null_policy=null_policy.value,
            determinism="deterministic",
            capabilities=(capability.value,),
            operation=expr.fn,
            arguments=arg_facts,
        )
        return fact, output, nullable

    def _case(
        self, expr: ExprCase, expected_type: CanonicalTypeSpec | None = None
    ) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        branch_facts: list[AuthoredCaseBranchFact] = []
        result_types: list[CanonicalTypeSpec] = []
        any_nullable = False
        for index, branch in enumerate(expr.branches):
            when_fact, _, _ = self.build(branch.when)
            then_fact, then_type, then_nullable = self.build(branch.then, expected_type)
            result_types.append(then_type)
            any_nullable = any_nullable or then_nullable
            branch_facts.append(
                AuthoredCaseBranchFact(
                    resource_uri=f"{self.resource_base}/case-branch-{index}",
                    condition=when_fact,
                    result=then_fact,
                )
            )
        if expr.else_ is None:
            self._diag(
                expr, "binding.case-requires-else", "a case expression requires an explicit else"
            )
            return self._placeholder()
        else_fact, else_type, else_nullable = self.build(expr.else_, expected_type)
        result_types.append(else_type)
        any_nullable = any_nullable or else_nullable
        output = expected_type or (result_types[0] if result_types else _STRING)
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("case"),
            kind="case",
            output_type=_type_label(output),
            nullable=_bool_lex(any_nullable),
            null_policy=MappingNullPolicy.BRANCH.value,
            determinism="deterministic",
            capabilities=(MappingCapability.CASE_EXPRESSION.value,),
            branches=tuple(branch_facts),
            else_expression=else_fact,
        )
        return fact, output, any_nullable

    def _macro(self, expr: ExprMacro) -> tuple[AuthoredExpressionFact, CanonicalTypeSpec, bool]:
        iri = _MACRO_IRI.get(expr.macro)
        if iri is None:
            self._diag(expr, "binding.unknown-macro", f"macro '{expr.macro}' is not approved")
            return self._placeholder()
        built = [self.build(arg) for arg in expr.args]
        arg_facts = tuple(fact for fact, _, _ in built)
        any_nullable = any(nullable for _, _, nullable in built)
        output = _STRING if expr.macro in {"concat", "monthName"} else _INT32
        fact = AuthoredExpressionFact(
            resource_uri=self._uid("macro"),
            kind="macro",
            output_type=_type_label(output),
            nullable=_bool_lex(any_nullable),
            null_policy=MappingNullPolicy.PROPAGATE.value,
            determinism="deterministic",
            capabilities=(MappingCapability.NAMESPACED_MACRO.value,),
            macro_uri=iri,
            arguments=arg_facts,
        )
        return fact, output, any_nullable


def _bool_lex(value: bool) -> str:
    return "true" if value else "false"


def _numeric_output(types: list[CanonicalTypeSpec]) -> CanonicalTypeSpec:
    if not types:
        return _INT64
    if any(item.kind is CanonicalTypeKind.FLOAT64 for item in types):
        return CanonicalTypeSpec(CanonicalTypeKind.FLOAT64)
    decimals = [item for item in types if item.kind is CanonicalTypeKind.DECIMAL]
    if decimals:
        return CanonicalTypeSpec(
            CanonicalTypeKind.DECIMAL,
            precision=max((item.precision or 18) for item in decimals),
            scale=max((item.scale or 0) for item in decimals),
        )
    rank = {CanonicalTypeKind.INT16: 1, CanonicalTypeKind.INT32: 2, CanonicalTypeKind.INT64: 3}
    numeric = [item for item in types if item.kind in rank]
    if numeric:
        return max(numeric, key=lambda item: rank[item.kind])
    return types[0]


def _first_source_column(fact: AuthoredExpressionFact) -> str:
    if fact.kind == "source-column":
        return fact.source_column_uri
    for child in fact.arguments:
        found = _first_source_column(child)
        if found:
            return found
    for branch in fact.branches:
        for child in (branch.condition, branch.result):
            found = _first_source_column(child)
            if found:
                return found
    if fact.else_expression is not None:
        return _first_source_column(fact.else_expression)
    return ""


def _values(resource: str, predicate: str, *values: str) -> AuthoredValuesFact:
    return AuthoredValuesFact(resource, predicate, tuple(values))


def _expression_columns(expression: Expression) -> tuple[str, ...]:
    """Return every source column referenced by an authored expression, order-preserving."""
    ordered: list[str] = []

    def walk(expr: Expression) -> None:
        if isinstance(expr, ExprColumn):
            ordered.append(expr.column)
        elif isinstance(expr, (ExprOperator, ExprFunction, ExprMacro)):
            for arg in expr.args:
                walk(arg)
        elif isinstance(expr, ExprCase):
            for branch in expr.branches:
                walk(branch.when)
                walk(branch.then)
            if expr.else_ is not None:
                walk(expr.else_)

    walk(expression)
    seen: set[str] = set()
    unique: list[str] = []
    for name in ordered:
        if name not in seen:
            seen.add(name)
            unique.append(name)
    return tuple(unique)


def _resolve_identity_output_columns(
    key_columns: tuple[str, ...],
    field_records: list[tuple[Expression, str]],
    pointer: str,
    path: str,
    diagnostics: list[CompileDiagnostic],
) -> tuple[str, ...]:
    """Map ordered identity key SOURCE columns to their emitted target OUTPUT column names.

    Identity facts must carry the emitted output column names, never the raw source column
    names, so downstream generated keys, business grain, and identity roles reference the
    materialized columns (DD-108/DD-133). Emits an actionable diagnostic when a key component
    has no direct single-column field mapping to a target property.
    """
    resolved: list[str] = []
    for column in key_columns:
        direct = [
            output
            for expression, output in field_records
            if isinstance(expression, ExprColumn) and expression.column == column
        ]
        distinct_direct = list(dict.fromkeys(direct))
        if len(distinct_direct) == 1:
            resolved.append(distinct_direct[0])
            continue
        if len(distinct_direct) > 1:
            diagnostics.append(
                CompileDiagnostic(
                    code="identity.ambiguous-key-mapping",
                    message=(
                        f"identity key source column '{column}' maps to multiple target output "
                        f"columns ({', '.join(distinct_direct)}); identity requires an "
                        "unambiguous single target property"
                    ),
                    location=SourceLocation(path=path, pointer=pointer),
                )
            )
            continue
        expression_targets = list(
            dict.fromkeys(
                output
                for expression, output in field_records
                if not isinstance(expression, ExprColumn)
                and column in _expression_columns(expression)
            )
        )
        if expression_targets:
            diagnostics.append(
                CompileDiagnostic(
                    code="identity.key-column-in-expression",
                    message=(
                        f"identity key source column '{column}' is only referenced inside a "
                        f"multi-part expression producing output column(s) "
                        f"{', '.join(expression_targets)}; an identity key must map directly to a "
                        "single target property so its output column name is unambiguous"
                    ),
                    location=SourceLocation(path=path, pointer=pointer),
                )
            )
        else:
            diagnostics.append(
                CompileDiagnostic(
                    code="identity.authored-key-not-supplied",
                    message=(
                        f"IDENTITY key source column '{column}' is not supplied by fields: or "
                        f"technicalFields:; add a fields: entry mapping source column '{column}' "
                        "directly to a scalar target property, or an authored technicalFields: "
                        "entry (DD-139), so the identity key is materialized"
                    ),
                    location=SourceLocation(path=path, pointer=pointer),
                )
            )
    return tuple(resolved)


def _range_scalar_tokens(via: ResolvedProperty, context: ResolutionContext) -> tuple[str, ...]:
    """The datatype-property tokens *via*'s range exposes, prefixed forms preferred."""
    tokens = {
        item.ref
        for item in context.properties
        if set(via.range_uris) & set(item.domain_uris) and not item.is_object_property
    }
    prefixed = {token for token in tokens if "://" not in token}
    return tuple(sorted(prefixed or tokens))


def _resolve_value_object_field(
    field_map: FieldMapping,
    index: int,
    klass: ResolvedClass,
    binding: EntityBinding,
    context: ResolutionContext,
    path: str,
    diagnostics: list[CompileDiagnostic],
) -> tuple[ResolvedProperty, ResolvedProperty] | None:
    """``(via, leaf)`` for a DD-252 value-object field, or ``None`` after a diagnostic."""

    def reject(code: str, message: str, key: str) -> None:
        diagnostics.append(
            CompileDiagnostic(
                code=code,
                message=message,
                location=SourceLocation(path=path, pointer=f"/fields/{index}/{key}"),
                rule_id="DD-252",
            )
        )

    via = context.property(field_map.via)
    if via is None:
        reject(
            "binding.unknown-property",
            _unknown_property_message(field_map.via, context),
            "via",
        )
        return None
    if not via.is_object_property:
        reject(
            "binding.value-object-via-not-object-property",
            f"via '{field_map.via}' is a datatype property; via names the object property "
            "that reaches a value object, and property names the scalar on it (DD-252)",
            "via",
        )
        return None
    if via.domain_uris and klass.uri not in via.domain_uris:
        reject(
            "binding.property-domain-incompatible",
            _property_domain_message(field_map.via, binding.target_class, via, context),
            "via",
        )
        return None
    if not via.range_uris:
        reject(
            "binding.value-object-range-unresolved",
            f"via '{field_map.via}' has no named rdfs:range, so the value object whose "
            f"scalar '{field_map.property}' would be cannot be resolved (DD-252)",
            "via",
        )
        return None
    bound = context.value_object_bounds.get((klass.uri, via.uri))
    if bound != 1:
        reject(
            "binding.value-object-not-single-valued",
            value_object_bound_message(binding.target_class, field_map.via, klass, bound),
            "via",
        )
        return None
    leaf = _value_object_leaf(field_map.property, via, context)
    if leaf is None:
        ranges = ", ".join(
            _preferred_token(context.class_tokens(uri), uri) for uri in via.range_uris
        )
        reject(
            "binding.unknown-property",
            f"property '{field_map.property}' is not a property of '{ranges}', the value "
            f"object '{field_map.via}' reaches (DD-252). Properties it has: "
            + _token_list(_range_scalar_tokens(via, context)),
            "property",
        )
        return None
    if leaf.is_object_property:
        reject(
            "binding.value-object-nested",
            f"property '{field_map.property}' is itself an object property; a via field "
            "reaches one value object and maps one of its scalars (DD-252)",
            "property",
        )
        return None
    return via, leaf


def adapt_binding(binding: EntityBinding, context: ResolutionContext) -> BoundSources:
    """Adapt one parsed :class:`EntityBinding` to a complete graph-free ``BoundSources``.

    Resolves the binding's source relation, target class, and field properties against
    ``context`` and converts every field expression into an ``AuthoredExpressionFact`` whose
    metadata is derived from the same DD-107 rules the downstream normalizer re-validates. A
    DD-108 identity policy is synthesized internally (never authored as TTL).
    Raises :class:`CompileError` with ordered,
    source-located diagnostics for any unresolved symbol or malformed field.
    """
    diagnostics: list[CompileDiagnostic] = []
    path = binding.source_path or "<binding>"

    source_ref = (
        binding.source.dbt_model.name
        if binding.source.dbt_model is not None
        else binding.source.relation
    )
    relation = context.relation(source_ref)
    class_matches = context.class_matches(binding.target_class)
    class_uris = sorted({item.uri for item in class_matches})
    klass = class_matches[0] if len(class_uris) == 1 else None
    if relation is None:
        diagnostics.append(
            CompileDiagnostic(
                code="binding.unknown-relation",
                message=f"source relation '{source_ref}' does not resolve",
                location=SourceLocation(
                    path=path,
                    pointer=(
                        "/source/dbtModel/name"
                        if binding.source.dbt_model is not None
                        else "/source/relation"
                    ),
                ),
            )
        )
    if len(class_uris) > 1:
        diagnostics.append(
            CompileDiagnostic(
                code="binding.ambiguous-class",
                message=(
                    f"target class '{binding.target_class}' is ambiguous; usable tokens by URI: "
                    f"{_ambiguous_targets_by_uri(class_matches)}"
                ),
                location=SourceLocation(path=path, pointer="/target/class"),
            )
        )
    elif klass is None:
        diagnostics.append(
            CompileDiagnostic(
                code="binding.unknown-class",
                message=(
                    f"target class '{binding.target_class}' does not resolve; usable class "
                    f"tokens: {_token_list(context.class_tokens())}."
                    f"{_prefix_ambiguity_hint(context, binding.target_class)}"
                ),
                location=SourceLocation(path=path, pointer="/target/class"),
            )
        )
    if relation is None or klass is None:
        raise CompileError(order_compile_diagnostics(diagnostics))

    # A column whose declared physical type this compiler cannot resolve is kept out of
    # the symbol table -- every binding expression is typed, so an untyped symbol has
    # nothing to offer. Remember why it was dropped: reporting it later as 'not a column
    # of the bound relation' sent four separate authors hunting a schema problem that did
    # not exist (#808).
    symbols: dict[str, _Symbol] = {}
    unrecognised_types: dict[str, str] = {}
    for column in relation.columns:
        resolved = _source_type(column.data_type)
        if resolved is None:
            unrecognised_types[column.name] = column.data_type
            continue
        symbols[column.name] = _Symbol(
            uri=relation.column_uri(column.name),
            type=resolved,
            nullable=column.nullable,
        )

    model_name = _slug(klass.name)
    resource_base = f"urn:kairos:v5:{context.domain}:{model_name}:binding:{_slug(binding.name)}"
    meta = OntologyMetadataSpec(iri=context.ontology_iri, version=context.ontology_version)

    builder = _ExprBuilder(
        symbols=symbols,
        source_path=path,
        resource_base=resource_base,
        unrecognised_types=unrecognised_types,
    )
    column_mappings: list[ColumnMappingFact] = []
    column_specs: list[ColumnSpec] = []
    field_records: list[tuple[Expression, str]] = []
    for index, field_map in enumerate(binding.fields):
        via_prop: ResolvedProperty | None = None
        if field_map.via:
            resolved = _resolve_value_object_field(
                field_map, index, klass, binding, context, path, diagnostics
            )
            if resolved is None:
                continue
            via_prop, prop = resolved
            output_column = value_object_column_name(via_prop, prop)
            matches = (prop,)
        else:
            matches = context.property_matches(field_map.property)
            output_column = ""
        distinct_uris = sorted({item.uri for item in matches})
        if len(distinct_uris) > 1:
            diagnostics.append(
                CompileDiagnostic(
                    code="binding.ambiguous-property",
                    message=(
                        f"property '{field_map.property}' is ambiguous; usable tokens by URI: "
                        f"{_ambiguous_targets_by_uri(matches)}"
                    ),
                    location=SourceLocation(path=path, pointer=f"/fields/{index}/property"),
                )
            )
            continue
        prop = matches[0] if matches else None
        if prop is None:
            diagnostics.append(
                CompileDiagnostic(
                    code="binding.unknown-property",
                    message=_unknown_property_message(field_map.property, context),
                    location=SourceLocation(path=path, pointer=f"/fields/{index}/property"),
                )
            )
            continue
        if via_prop is None and prop.domain_uris and klass.uri not in prop.domain_uris:
            diagnostics.append(
                CompileDiagnostic(
                    code="binding.property-domain-incompatible",
                    message=_property_domain_message(
                        field_map.property, binding.target_class, prop, context
                    ),
                    location=SourceLocation(path=path, pointer=f"/fields/{index}/property"),
                )
            )
            continue
        if prop.is_object_property:
            # DD-133 §5 rule 3 / §7: ``fields:`` materializes scalar attributes only, and an
            # owl:ObjectProperty has no canonical scalar target type. Emitting the raw source
            # value as a business column loses the surrogate key, the join and the
            # orphan-detection window, and drops the relationship from the ERD (issue #280).
            diagnostics.append(
                CompileDiagnostic(
                    code="binding.object-property-in-fields",
                    message=object_property_in_fields_message(field_map.property, prop),
                    location=SourceLocation(path=path, pointer=f"/fields/{index}/property"),
                )
            )
            continue
        output_column = output_column or prop.column_name
        map_uri = f"{resource_base}:map:{output_column}"
        target_type = _canonical_type(prop.data_type, map_uri)
        expr_fact, _out_type, nullable = builder.build(field_map.expression, target_type)
        if isinstance(field_map.expression, ExprColumn):
            expression: AuthoredExpressionFact | None = None
            source_uri = expr_fact.source_column_uri
        else:
            expression = expr_fact
            source_uri = _first_source_column(expr_fact)
            if not source_uri and not symbols:
                diagnostics.append(
                    CompileDiagnostic(
                        code="binding.unknown-column",
                        message=_no_usable_columns_message(unrecognised_types),
                        location=SourceLocation(path=path, pointer=f"/fields/{index}/expression"),
                    )
                )
                continue
            source_uri = source_uri or sorted(symbol.uri for symbol in symbols.values())[0]
        # DD-108/DD-133: the emitted silver/dbt column name is the resolved property's
        # ``column_name`` (already snake-cased at kernel resolution), never the source column;
        # a value-object field is named from both hops (DD-252).
        column_mappings.append(
            ColumnMappingFact(
                resource_uri=map_uri,
                source_column_uri=source_uri,
                target_property_uri=prop.uri,
                match_type="exact",
                expression=expression,
                target_column_name=output_column,
                target_data_type=prop.data_type,
                target_is_object_property=prop.is_object_property,
                via_property_uri=via_prop.uri if via_prop is not None else "",
            )
        )
        column_specs.append(
            ColumnSpec(
                name=output_column,
                data_type=prop.data_type,
                nullable=nullable,
                mapping_resource_uri=map_uri,
                description=prop.description,
            )
        )
        field_records.append((field_map.expression, output_column))

    # DD-139: authored technical (non-ontology) passthrough outputs. These materialize a
    # source expression as a Silver output column, exactly like a semantic ``fields:`` entry,
    # but assert no ontology property (``target_property_uri`` is a synthetic technical
    # marker, never a real property URI) and are never auto-materialized -- only an explicitly
    # authored ``technicalFields:`` entry produces one.
    technical_records: list[tuple[Expression, str]] = []
    for index, technical_field in enumerate(binding.technical_fields):
        pointer = f"/technicalFields/{index}"
        target_type = _canonical_type(technical_field.type, f"{resource_base}:technical:{index}")
        if isinstance(technical_field.expression, ExprColumn):
            symbol = symbols.get(technical_field.expression.column)
            if symbol is not None and symbol.type.kind is not target_type.kind:
                diagnostics.append(
                    CompileDiagnostic(
                        code="technical-field.type-incompatible",
                        message=(
                            f"technical field '{technical_field.name}' declares type "
                            f"'{technical_field.type}' but source column "
                            f"'{technical_field.expression.column}' has incompatible physical "
                            f"type '{_type_label(symbol.type)}'"
                        ),
                        location=SourceLocation(path=path, pointer=f"{pointer}/type"),
                    )
                )
                continue
        expr_fact, _out_type, _nullable = builder.build(technical_field.expression, target_type)
        if isinstance(technical_field.expression, ExprColumn):
            expression: AuthoredExpressionFact | None = None
            source_uri = expr_fact.source_column_uri
        else:
            expression = expr_fact
            source_uri = _first_source_column(expr_fact)
            if not source_uri and not symbols:
                diagnostics.append(
                    CompileDiagnostic(
                        code="binding.unknown-column",
                        message=_no_usable_columns_message(unrecognised_types),
                        location=SourceLocation(path=path, pointer=f"{pointer}/expression"),
                    )
                )
                continue
            source_uri = source_uri or sorted(symbol.uri for symbol in symbols.values())[0]
        map_uri = f"urn:kairos:v5:technical:{resource_base}#{technical_field.name}"
        column_mappings.append(
            ColumnMappingFact(
                resource_uri=map_uri,
                source_column_uri=source_uri,
                target_property_uri=map_uri,
                match_type="exact",
                expression=expression,
                target_column_name=technical_field.name,
                target_data_type=technical_field.type,
                target_is_object_property=False,
            )
        )
        column_specs.append(
            ColumnSpec(
                name=technical_field.name,
                data_type=technical_field.type,
                nullable=technical_field.nullable,
                mapping_resource_uri=map_uri,
                description=(
                    f"Technical passthrough column (purpose: {technical_field.purpose}; DD-139)"
                ),
            )
        )
        technical_records.append((technical_field.expression, technical_field.name))

    diagnostics.extend(builder.diagnostics)

    for check in binding.quality:
        if check.kind not in {"not-null", "unique"}:
            continue
        # A multi-column `unique` check is a claim about the tuple, not about any one
        # column in isolation -- decomposing it into per-column `unique` tests (like
        # `not-null` legitimately does, since "all not null" does mean "each not null")
        # produces tests that are both semantically wrong and guaranteed to fail on any
        # real multi-column grain (bug #17b). Composite uniqueness across these columns
        # is left untested here; when they coincide with the model's own identity/grain
        # columns it is already covered by the grain's own composite test.
        if check.kind == "unique" and len(check.columns) > 1:
            continue
        dbt_test = "not_null" if check.kind == "not-null" else "unique"
        for column in check.columns:
            source_uri = relation.column_uri(column)
            matched = False
            for index, mapping in enumerate(column_mappings):
                if mapping.source_column_uri != source_uri:
                    continue
                matched = True
                tests = tuple(dict.fromkeys((*column_specs[index].tests, dbt_test)))
                column_specs[index] = replace(column_specs[index], tests=tests)
            if not matched:
                diagnostics.append(
                    CompileDiagnostic(
                        code="binding.quality-column-unmapped",
                        message=(
                            f"QUALITY check column '{column}' is a source column, but no fields "
                            f"or technicalFields entry maps source column '{column}' to a scalar "
                            "target property or technical output; add a fields: entry, an "
                            "authored technicalFields: entry (DD-139), or remove it from the "
                            "quality check"
                        ),
                        location=SourceLocation(path=path, pointer=check.pointer),
                    )
                )

    # Validate identity/grain columns resolve to real source columns.
    for pointer, columns in (
        ("/identity/sourceKey", binding.identity.source_key),
        ("/grain/columns", binding.grain.columns),
    ):
        for column in columns:
            if column not in symbols:
                diagnostics.append(
                    CompileDiagnostic(
                        code="binding.unknown-key-column",
                        message=_unresolved_column_message(column, unrecognised_types),
                        location=SourceLocation(path=path, pointer=pointer),
                    )
                )

    strategy_value = _IDENTITY_STRATEGY.get(binding.identity.strategy)
    if strategy_value is None:
        diagnostics.append(
            CompileDiagnostic(
                code="binding.unknown-identity-strategy",
                message=f"identity strategy '{binding.identity.strategy}' is not supported",
                location=SourceLocation(path=path, pointer="/identity/strategy"),
            )
        )

    # Resolve the ordered business/source identity key SOURCE columns to their emitted target
    # OUTPUT column names so the identity fact never couples a source column name to a target
    # property name (DD-108/DD-133). source_key remains the raw source columns for source-record
    # identity and conformance; only the natural-key/business identity uses output columns.
    if strategy_value == "business-key":
        identity_key_columns = binding.identity.business_key or binding.identity.source_key
        identity_key_pointer = (
            "/identity/businessKey" if binding.identity.business_key else "/identity/sourceKey"
        )
        natural_key_output = _resolve_identity_output_columns(
            identity_key_columns,
            field_records + technical_records,
            identity_key_pointer,
            path,
            diagnostics,
        )
    else:
        natural_key_output = ()

    if diagnostics:
        raise CompileError(order_compile_diagnostics(diagnostics))

    bound = _assemble_bound_sources(
        binding=binding,
        context=context,
        relation=relation,
        klass=klass,
        symbols=symbols,
        model_name=model_name,
        resource_base=resource_base,
        meta=meta,
        strategy_value=strategy_value,
        natural_key_columns=natural_key_output,
        column_mappings=tuple(column_mappings),
        column_specs=tuple(column_specs),
    )
    load = adapt_load_policy(binding)
    if load.mode == "full-refresh":
        return bound

    assert load.incremental is not None
    assert load.canonical_hash is not None
    assert load.scd_type is not None
    identity = bound.policy_facts.identities[0]
    hash_inputs: list[str] = []
    for authored_input in load.canonical_hash.inputs.values:
        match = context.property(authored_input) or next(
            (
                field_target(field, context)[0]
                for field in binding.fields
                if (
                    isinstance(field.expression, ExprColumn)
                    and field.expression.column == authored_input
                )
                or field_target(field, context)[1] == authored_input
            ),
            None,
        )
        hash_inputs.append(match.uri if match is not None else authored_input)
    canonical_hash = replace(
        load.canonical_hash,
        inputs=replace(load.canonical_hash.inputs, values=tuple(hash_inputs)),
    )
    return replace(
        bound,
        policy_facts=replace(
            bound.policy_facts,
            identities=(
                replace(
                    identity,
                    scd_type=_values(
                        identity.resource_uri,
                        "scdType",
                        load.scd_type.value.value,
                    ),
                    change_detection=_values(
                        identity.resource_uri,
                        "changeDetectionStrategy",
                        "canonical-hash",
                    ),
                    scd2_time_basis=(
                        _values(identity.resource_uri, "scd2TimeBasis", "business-valid")
                        if load.scd_type.value.value == "2"
                        else None
                    ),
                    hash_policy_refs=_values(
                        identity.resource_uri,
                        "hashPolicy",
                        canonical_hash.resource_uri,
                    ),
                    incremental_policy_refs=_values(
                        identity.resource_uri,
                        "incrementalPolicy",
                        load.incremental.resource_uri,
                    ),
                ),
            ),
            incremental=(load.incremental,),
            hashes=(canonical_hash,),
        ),
    )


def system_fact_for_relation(relation: ResolvedRelation) -> SourceSystemFact:
    """Build the canonical single-table ``SourceSystemFact`` for one resolved relation.

    Shared by binding adaptation below and by the kernel's contracted ``source()``
    declaration path (#584) so a table declared for a contracted read is byte-identical
    to the same table declared for a relation-backed binding.
    """
    system_uri = relation.system_uri or f"{relation.uri}#system"
    source_columns = tuple(
        SourceColumnFact(
            relation.column_uri(column.name),
            column.name,
            column.data_type,
            column.nullable,
            column.is_primary_key,
        )
        for column in relation.columns
    )
    pk_columns = tuple(column.name for column in relation.columns if column.is_primary_key)
    is_dbt_model = relation.connection_type == "dbt"
    return SourceSystemFact(
        uri=system_uri,
        label=relation.system_label,
        database=relation.database,
        schema=relation.schema,
        connection_type=relation.connection_type,
        tables=(
            SourceTableFact(
                uri=relation.uri,
                name=relation.table_name,
                label=relation.table_name,
                primary_key_columns=pk_columns,
                incremental_column=None,
                columns=source_columns,
                relation_kind="physical",
                ref_model=relation.table_name if is_dbt_model else "",
            ),
        ),
    )


def _assemble_bound_sources(
    *,
    binding: EntityBinding,
    context: ResolutionContext,
    relation: ResolvedRelation,
    klass: ResolvedClass,
    symbols: dict[str, _Symbol],
    model_name: str,
    resource_base: str,
    meta: OntologyMetadataSpec,
    strategy_value: str,
    natural_key_columns: tuple[str, ...],
    column_mappings: tuple[ColumnMappingFact, ...],
    column_specs: tuple[ColumnSpec, ...],
) -> BoundSources:
    class_uri = klass.uri
    is_dbt_model = relation.connection_type == "dbt"
    system = system_fact_for_relation(relation)

    mappings = SourceMappings(
        tables=(
            TableMappingFact(
                resource_uri=f"{resource_base}:table-map",
                source_table_uri=relation.uri,
                target_class_uri=class_uri,
                mapping_type="direct",
                match_type="exact",
            ),
        ),
        columns=column_mappings,
    )

    record_key_uri = f"{resource_base}:record-key"

    surrogate = strategy_value == "surrogate-only"
    identity = EntityIdentityFact(
        resource_uri=class_uri,
        business_grain=_values(class_uri, "businessGrain", f"one {model_name} per source grain"),
        strategy=_values(class_uri, "identityStrategy", strategy_value),
        iri_policy=_values(class_uri, "entityInstanceIriPolicy", "omit"),
        key_scope=_values(class_uri, "keyScope", "source-table"),
        source_identities=_values(class_uri, "sourceIdentity", record_key_uri),
        natural_keys=(
            _values(class_uri, "naturalKey")
            if surrogate
            else _values(class_uri, "naturalKey", *natural_key_columns)
        ),
        change_detection=_values(class_uri, "changeDetectionStrategy", "compare-columns"),
        lineage_policy=_values(class_uri, "lineagePolicy", "source-lineage-only"),
        contribution_lineage=None,
        reconciliation_limitation=(
            _values(
                class_uri,
                "reconciliationLimitation",
                "surrogate-only key does not assert cross-source business identity",
            )
            if surrogate
            else None
        ),
        driving_source=None,
        multi_source_policy_refs=None,
        scd_type=None,
        scd2_time_basis=None,
        hash_policy_refs=None,
        incremental_policy_refs=None,
    )

    model_identity = ModelIdentity(
        class_name=klass.name,
        class_uri=class_uri,
        model_name=model_name,
        domain_name=context.domain,
        schema_name=context.schema_name,
        # The folder is the layer, not the warehouse schema (#1267): a domain that sets
        # kairos-ext:silverSchema keeps its files where every other domain's are.
        artifact_path=f"models/silver/{context.domain}/{model_name}.sql",
        outcome=ModelOutcome.GENERATED,
    )
    silver_model = BoundSilverModel(
        identity=model_identity,
        kind=SilverModelKind.ENTITY,
        columns=column_specs,
        sources=(
            SourceBindingSpec(
                alias="src",
                # Always describe the bound relation; ``ref_model`` alone selects the
                # dbt ``ref()`` form. Blanking these hid contracted dbt models from
                # branch naming and ``_source_system`` lineage (issue #284).
                source_name=relation.system_label,
                table_name=relation.table_name,
                table_uri=relation.uri,
                ref_model=relation.table_name if is_dbt_model else "",
            ),
        ),
        ontology_metadata=meta,
        source_identity_ref=record_key_uri,
        source_record_key_expression=(
            "{{ dbt_utils.generate_surrogate_key(["
            + ", ".join(
                repr(value)
                for value in (
                    f"'{relation.system_label}'",
                    f"'{relation.table_name}'",
                    *(f"src.{name}" for name in binding.identity.source_key),
                )
            )
            + "]) }}"
        ),
        source_record_key_generated_after_mapping=True,
    )
    schema_model = BoundSchemaModel(
        name=model_name,
        description=klass.comment or klass.label or model_name,
        metadata=(
            ("ontology_class", klass.name),
            ("ontology_iri", context.ontology_iri),
            ("ontology_version", context.ontology_version),
        ),
        columns=column_specs,
        grain_columns=binding.grain.columns,
        source_identity_columns=("_source_system", "_source_record_key"),
        table_type="entity",
        ontology_class=klass.name,
        ontology_iri=context.ontology_iri,
        ontology_version=context.ontology_version,
    )

    return BoundSources(
        classes=(ClassFact(class_uri, klass.name, klass.label or klass.name, klass.comment),),
        namespace=context.namespace,
        ontology_name=context.ontology_name,
        ontology_metadata=meta,
        target_platform=context.target_platform,
        template_root=context.template_root,
        logical_sources_only=False,
        systems=(system,),
        mappings=mappings,
        contracts=(),
        virtual_table_uris=frozenset({relation.uri}) if is_dbt_model else frozenset(),
        replacement_input_uris=frozenset(),
        contracted_input_uris=frozenset(),
        source_bindings=SourceBindingsFact(
            active_contracts=(),
            virtual_table_uris=(frozenset({relation.uri}) if is_dbt_model else frozenset()),
            class_to_sources=(
                (
                    class_uri,
                    (SourceRefFact(relation.system_label, relation.table_name, relation.uri),),
                ),
            ),
            folded_source_targets=(),
            warnings=(),
        ),
        binding_observations=(ClassBindingObservation(class_uri, True, None),),
        foreign_key_facts=(),
        ontology_uri=context.ontology_iri,
        parent_relations=(),
        silver_candidates=(silver_model,),
        silver_outcomes=(),
        schema_candidates=(schema_model,),
        coverage=None,
        macro_names=packaged_macro_names(context.template_root),
        warnings=(),
        policy_facts=MedallionPolicyFacts(
            ontology_uri=context.ontology_iri,
            naming_convention=None,
            identities=(identity,),
            multi_source=(),
            incremental=(),
            hashes=(),
            temporal_relationships=(),
            data_quality=(),
            gold=GoldProductFact(
                ontology_uri=context.ontology_iri,
                profile=None,
                schema=None,
                measure_refs=None,
                calendar_refs=None,
                tables=(),
                measures=(),
                calendars=(),
            ),
            adapter_support=(),
            deviations=(),
        ),
        active_source_scope=ActiveSourceScope(
            (
                ActiveSourceTable(
                    relation.uri,
                    "physical",
                    ("v5 binding adapter",),
                ),
            )
        ),
    )


def _slug(value: str) -> str:
    out = "".join(char if char.isalnum() else "_" for char in value).strip("_").lower()
    return out or "entity"
