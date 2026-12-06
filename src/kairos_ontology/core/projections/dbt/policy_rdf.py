# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Shared RDF reading helpers for policy binding (leaf module).

Extracted from ``policy_bind`` so the Gold security module (DD-263) can reuse them
without importing the binder, which imports it back.
"""

from __future__ import annotations

from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import RDF

from .policy_specs import AuthoredValuesFact

EXT = Namespace("https://kairos.cnext.eu/ext#")


def _values(
    graph: Graph,
    subject: URIRef,
    predicate: URIRef,
    *,
    required_slot: bool = False,
) -> AuthoredValuesFact | None:
    values = tuple(sorted({str(value) for value in graph.objects(subject, predicate)}))
    if not values and not required_slot:
        return None
    return AuthoredValuesFact(
        resource_uri=str(subject),
        predicate_uri=str(predicate),
        values=values,
    )


def _required(graph: Graph, subject: URIRef, predicate: URIRef) -> AuthoredValuesFact:
    value = _values(graph, subject, predicate, required_slot=True)
    assert value is not None
    return value


def _subjects_of_type(graph: Graph, class_uri: URIRef) -> tuple[URIRef, ...]:
    return tuple(
        URIRef(value)
        for value in sorted(
            {
                str(subject)
                for subject in graph.subjects(RDF.type, class_uri)
                if isinstance(subject, URIRef)
            }
        )
    )
