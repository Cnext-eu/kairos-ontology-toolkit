# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Read authored ``kairos-ext:SecurityPolicy`` resources into graph-free facts."""

from __future__ import annotations

from rdflib import BNode, Graph, URIRef

from ..policy_rdf import EXT, _required, _subjects_of_type, _values
from ..policy_specs import EntitlementTableFact, EntitlementTargetFact, SecurityFact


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
_TABLE_KEY = (EXT.entitlementSchema, EXT.entitlementTableName)


def _targets(graph: Graph, table: URIRef | BNode) -> tuple[EntitlementTargetFact, ...]:
    targets = [
        EntitlementTargetFact(
            resource_uri=str(node),
            sort_key=_sort_key(graph, node, _TARGET_KEY),
            columns=_required(graph, node, EXT.targetColumn),
            lookup_table=_required(graph, node, EXT.lookupTable),
            lookup_key_column=_required(graph, node, EXT.lookupKeyColumn),
            lookup_return_column=_required(graph, node, EXT.lookupReturnColumn),
            lookup_condition_column=_required(graph, node, EXT.lookupConditionColumn),
            lookup_condition_values=_required(graph, node, EXT.lookupConditionValue),
        )
        for node in graph.objects(table, EXT.entitlementTarget)
        if isinstance(node, (URIRef, BNode))
    ]
    return tuple(sorted(targets, key=lambda item: item.sort_key))


def _entitlement_tables(graph: Graph, policy: URIRef) -> tuple[EntitlementTableFact, ...]:
    tables = [
        EntitlementTableFact(
            resource_uri=str(node),
            sort_key=_sort_key(graph, node, _TABLE_KEY),
            schema=_required(graph, node, EXT.entitlementSchema),
            table_name=_required(graph, node, EXT.entitlementTableName),
            user_column=_required(graph, node, EXT.entitlementUserColumn),
            key_column=_required(graph, node, EXT.entitlementKeyColumn),
            key_type=_required(graph, node, EXT.entitlementKeyType),
            targets=_targets(graph, node),
        )
        for node in graph.objects(policy, EXT.entitlementTable)
        if isinstance(node, (URIRef, BNode))
    ]
    return tuple(sorted(tables, key=lambda item: item.sort_key))


def bind_security(graph: Graph) -> tuple[SecurityFact, ...]:
    return tuple(
        SecurityFact(
            resource_uri=str(resource),
            entitlement_source=_required(graph, resource, EXT.entitlementSource),
            identity_mapping=_required(graph, resource, EXT.identityMapping),
            role_policies=_required(graph, resource, EXT.rolePolicy),
            filter_direction=_required(graph, resource, EXT.filterDirection),
            bindings=_required(graph, resource, EXT.securityBinding),
            positive_tests=_required(graph, resource, EXT.positiveSecurityTest),
            negative_tests=_required(graph, resource, EXT.negativeSecurityTest),
            test_evidence=_required(graph, resource, EXT.securityTestEvidence),
            fail_closed=_required(graph, resource, EXT.failClosed),
            identity_expression=_values(graph, resource, EXT.identityExpression),
            wildcard=_values(graph, resource, EXT.entitlementWildcard),
            entitlement_tables=_entitlement_tables(graph, resource),
            protected_tables=_values(graph, resource, EXT.securityProtectedTable),
            public_tables=_values(graph, resource, EXT.securityPublicTable),
        )
        for resource in _subjects_of_type(graph, EXT.SecurityPolicy)
    )
