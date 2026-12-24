# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Read authored ``kairos-ext:SecurityPolicy`` resources into graph-free facts.

Security is authored per data product in ``model/security/*.ttl`` (DD-263): each policy
names its product with ``kairos-ext:securesProduct`` and links its grant tables (DD-265). :func:`misplaced_security_terms`
finds security left in a domain's Gold extension, and :data:`RETIRED_TERMS` the terms
that are no longer read, so both are refused instead of silently ignored.
"""

from __future__ import annotations

from rdflib import RDF, BNode, Graph, URIRef

from ..policy_rdf import EXT, _required, _subjects_of_type, _values
from ..policy_specs import (
    GrantDimensionFact,
    GrantTableFact,
    GrantTargetFact,
    SecurityFact,
)

#: Terms a policy may no longer carry: the DD-113 placeholder terms.
RETIRED_TERMS = (
    EXT.entitlementSource,
    EXT.identityMapping,
    EXT.filterDirection,
    EXT.securityBinding,
)

#: The entitlement-table vocabulary of DD-263, replaced by grant tables (DD-265): an
#: entitlement table is a grant table with one dimension. Refused wherever it appears in
#: ``model/security/``, so a policy that still uses it is told how to rewrite it.
RETIRED_ENTITLEMENT_TERMS = (
    EXT.entitlementTable,
    EXT.entitlementWildcard,
    EXT.entitlementSchema,
    EXT.entitlementTableName,
    EXT.entitlementUserColumn,
    EXT.entitlementKeyColumn,
    EXT.entitlementKeyType,
    EXT.entitlementTarget,
)
RETIRED_ENTITLEMENT_CLASSES = (EXT.EntitlementTable, EXT.EntitlementTarget)

#: Terms that linked security to a domain ontology; a policy names its product instead.
RETIRED_LINKS = (EXT.securityPolicy, EXT.securityNotRequired)

#: Terms that only mean something in a security policy file.
_SECURITY_PREDICATES = (
    EXT.securesProduct,
    EXT.rolePolicy,
    EXT.identityExpression,
    EXT.securityProtectedTable,
    EXT.securityPublicTable,
    EXT.positiveSecurityTest,
    EXT.negativeSecurityTest,
    EXT.securityTestEvidence,
    EXT.failClosed,
    EXT.grantTable,
    EXT.grantDimension,
    EXT.grantTarget,
    EXT.grantIdColumn,
    EXT.grantWildcard,
    EXT.grantSchema,
    EXT.grantTableName,
    EXT.grantUserColumn,
    EXT.grantColumn,
    EXT.grantColumnType,
    EXT.grantNotApplicable,
    EXT.grantConditionColumn,
    EXT.grantConditionValue,
    *RETIRED_LINKS,
    *RETIRED_TERMS,
    *RETIRED_ENTITLEMENT_TERMS,
)
_SECURITY_CLASSES = (EXT.SecurityPolicy, EXT.GrantTable, *RETIRED_ENTITLEMENT_CLASSES)


def local_name(term: URIRef) -> str:
    return str(term).rsplit("#", 1)[-1]


def misplaced_security_terms(graph: Graph) -> tuple[str, ...]:
    """The security terms *graph* (a domain's Gold extension) authors, as local names."""
    found = {local_name(term) for term in _SECURITY_PREDICATES if (None, term, None) in graph}
    found |= {local_name(term) for term in _SECURITY_CLASSES if (None, RDF.type, term) in graph}
    return tuple(sorted(found))


def retired_links(graph: Graph) -> tuple[str, ...]:
    """The domain-link terms (``securityPolicy``, ``securityNotRequired``) *graph* uses."""
    return tuple(sorted(local_name(term) for term in RETIRED_LINKS if (None, term, None) in graph))


def _sort_key(graph: Graph, node: URIRef | BNode, predicates: tuple[URIRef, ...]) -> str:
    """A deterministic key: the IRI for a named node, its authored values for a blank one.

    A blank node's identifier changes on every parse, so ordering by it would make the
    rendered roles differ between two compiles of the same hub.
    """
    if isinstance(node, URIRef):
        return str(node)
    return "|".join(
        ",".join(sorted(str(value) for value in graph.objects(node, predicate)))
        for predicate in predicates
    )


_TARGET_KEY = (
    EXT.targetColumn,
    EXT.lookupTable,
    EXT.lookupKeyColumn,
    EXT.lookupReturnColumn,
    EXT.lookupConditionColumn,
    EXT.lookupConditionValue,
)


def _target(graph: Graph, node: URIRef | BNode) -> GrantTargetFact:
    return GrantTargetFact(
        resource_uri=str(node),
        sort_key=_sort_key(graph, node, _TARGET_KEY),
        columns=_required(graph, node, EXT.targetColumn),
        lookup_table=_required(graph, node, EXT.lookupTable),
        lookup_key_column=_required(graph, node, EXT.lookupKeyColumn),
        lookup_return_column=_required(graph, node, EXT.lookupReturnColumn),
        lookup_condition_column=_required(graph, node, EXT.lookupConditionColumn),
        lookup_condition_values=_required(graph, node, EXT.lookupConditionValue),
    )


def _grant_dimension(graph: Graph, node: URIRef | BNode) -> GrantDimensionFact:
    """A dimension is a target plus the grant column whose value is matched (DD-265)."""
    return GrantDimensionFact(
        resource_uri=str(node),
        sort_key=_sort_key(graph, node, (EXT.grantColumn, *_TARGET_KEY)),
        key_column=_required(graph, node, EXT.grantColumn),
        key_type=_required(graph, node, EXT.grantColumnType),
        wildcard=_required(graph, node, EXT.grantWildcard),
        target=_target(graph, node),
        targets=tuple(
            sorted(
                (
                    _target(graph, item)
                    for item in graph.objects(node, EXT.grantTarget)
                    if isinstance(item, (URIRef, BNode))
                ),
                key=lambda item: item.sort_key,
            )
        ),
        not_applicable=_required(graph, node, EXT.grantNotApplicable),
    )


def _grant_tables(graph: Graph, policy: URIRef) -> tuple[GrantTableFact, ...]:
    """The ``grantTable`` resources of a policy (DD-265)."""
    facts = []
    for node in graph.objects(policy, EXT.grantTable):
        if not isinstance(node, (URIRef, BNode)):
            continue
        dimensions = [
            _grant_dimension(graph, item)
            for item in graph.objects(node, EXT.grantDimension)
            if isinstance(item, (URIRef, BNode))
        ]
        facts.append(
            GrantTableFact(
                resource_uri=str(node),
                sort_key=_sort_key(graph, node, (EXT.grantSchema, EXT.grantTableName)),
                schema=_required(graph, node, EXT.grantSchema),
                table_name=_required(graph, node, EXT.grantTableName),
                user_column=_required(graph, node, EXT.grantUserColumn),
                grant_id_column=_required(graph, node, EXT.grantIdColumn),
                dimensions=tuple(sorted(dimensions, key=lambda item: item.sort_key)),
                condition_column=_required(graph, node, EXT.grantConditionColumn),
            )
        )
    return tuple(sorted(facts, key=lambda item: item.sort_key))


def retired_entitlement_terms(graph: Graph) -> tuple[str, ...]:
    """The entitlement-table terms *graph* (the security folder) still uses, as local names."""
    found = {
        local_name(term) for term in RETIRED_ENTITLEMENT_TERMS if (None, term, None) in graph
    }
    found |= {
        local_name(term)
        for term in RETIRED_ENTITLEMENT_CLASSES
        if (None, RDF.type, term) in graph
    }
    return tuple(sorted(found))


def bind_security(graph: Graph, sources: dict[str, str] | None = None) -> tuple[SecurityFact, ...]:
    """Every ``SecurityPolicy`` in *graph*; *sources* maps a policy IRI to its file."""
    entitlement = retired_entitlement_terms(graph)
    return tuple(
        SecurityFact(
            resource_uri=str(resource),
            role_policies=_values(graph, resource, EXT.rolePolicy),
            positive_tests=_values(graph, resource, EXT.positiveSecurityTest),
            negative_tests=_values(graph, resource, EXT.negativeSecurityTest),
            test_evidence=_values(graph, resource, EXT.securityTestEvidence),
            fail_closed=_values(graph, resource, EXT.failClosed),
            products=_values(graph, resource, EXT.securesProduct),
            source_path=(sources or {}).get(str(resource), ""),
            identity_expression=_values(graph, resource, EXT.identityExpression),
            grant_tables=_grant_tables(graph, resource),
            condition_values=_values(graph, resource, EXT.grantConditionValue),
            wildcard=_values(graph, resource, EXT.grantWildcard),
            protected_tables=_values(graph, resource, EXT.securityProtectedTable),
            public_tables=_values(graph, resource, EXT.securityPublicTable),
            retired_terms=tuple(
                local_name(term) for term in RETIRED_TERMS if (resource, term, None) in graph
            ),
            retired_entitlement_terms=entitlement,
        )
        for resource in _subjects_of_type(graph, EXT.SecurityPolicy)
    )
