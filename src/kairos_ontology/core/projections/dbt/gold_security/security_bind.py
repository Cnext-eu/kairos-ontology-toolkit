# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Read authored ``kairos-ext:SecurityPolicy`` resources into graph-free facts."""

from __future__ import annotations

from rdflib import Graph

from ..policy_rdf import EXT, _required, _subjects_of_type
from ..policy_specs import SecurityFact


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
        )
        for resource in _subjects_of_type(graph, EXT.SecurityPolicy)
    )
