# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Move a test hub's semantic-model terms into product files (DD-266).

Tests author a data product the way they always did, in the domains' Gold extensions, and
call :func:`move_model_assets` before compiling. It applies the migration recipe of
``docs/guide/how-to/migrate-semantic-model-assets-to-products.md``: every semantic-model
term leaves the domain file, and a domain's terms are copied into the file of every product
that reads the domain.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from rdflib import BNode, Graph, URIRef
from rdflib.namespace import OWL, RDF

from kairos_ontology.core.projections.dbt.policy_bind import (
    MODEL_ASSET_CLASSES,
    MODEL_ASSET_PREDICATES,
)

EXT_PERSPECTIVE = URIRef("https://kairos.cnext.eu/ext#perspective")
EXT_ROLE = URIRef("https://kairos.cnext.eu/ext#rolePlayingDate")
#: Terms that keep their subject (a class, a calendar profile) in the product file.
_KEEP_SUBJECT = (EXT_PERSPECTIVE, EXT_ROLE)


def product_iri(product: str) -> URIRef:
    return URIRef(f"https://example.test/products/{product}")


def _closure(graph: Graph, subject) -> list[tuple]:
    """Every triple about *subject*, and about the blank nodes it reaches (RDF lists)."""
    triples: list[tuple] = []
    pending = [subject]
    seen = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        for triple in graph.triples((node, None, None)):
            triples.append(triple)
            if isinstance(triple[2], BNode):
                pending.append(triple[2])
    return triples


def _split(graph: Graph) -> tuple[list[tuple], list[tuple]]:
    """Return (product-level values, triples that keep their subject), removed from *graph*.

    Product-level values are returned as ``(predicate, object)`` pairs in a 3-tuple with a
    ``None`` subject, to be re-subjected onto the product's ``owl:Ontology`` node.
    """
    product_level: list[tuple] = []
    kept: list[tuple] = []
    resources = {
        subject for cls in MODEL_ASSET_CLASSES for subject in graph.subjects(RDF.type, cls)
    }
    for subject in sorted(resources, key=str):
        kept.extend(_closure(graph, subject))
    for predicate in MODEL_ASSET_PREDICATES:
        for subject, value in graph.subject_objects(predicate):
            if predicate in _KEEP_SUBJECT:
                kept.append((subject, predicate, value))
            elif subject not in resources:
                product_level.append((None, predicate, value))
                kept.extend(_closure(graph, value) if isinstance(value, BNode) else [])
    for triple in kept:
        graph.remove(triple)
    for _, predicate, value in product_level:
        graph.remove((None, predicate, value))
    return product_level, kept


def move_model_assets(hub: Path, products: Mapping[str, Sequence[str]]) -> dict[str, Path]:
    """Move the semantic-model terms of *hub*'s domain Gold extensions into product files.

    *products* maps each product name to the domains it reads; a domain standing alone is
    ``{"<domain>": ["<domain>"]}``. A product file that exists is added to, not replaced.
    Returns the written product files.
    """
    extensions = hub / "model" / "extensions"
    moved: dict[str, tuple[list[tuple], list[tuple], Graph]] = {}
    domains = sorted({domain for listed in products.values() for domain in listed})
    for domain in domains:
        path = extensions / f"{domain}-gold-ext.ttl"
        if not path.is_file():
            continue
        graph = Graph().parse(path, format="turtle")
        product_level, kept = _split(graph)
        moved[domain] = (product_level, kept, graph)
        path.write_text(graph.serialize(format="turtle"), encoding="utf-8", newline="\n")
    written: dict[str, Path] = {}
    folder = hub / "model" / "products"
    folder.mkdir(parents=True, exist_ok=True)
    for product, listed in products.items():
        path = folder / f"{product}.ttl"
        # Merged into a file an earlier call wrote, so a test may author in steps.
        graph = Graph().parse(path, format="turtle") if path.is_file() else Graph()
        node = product_iri(product)
        graph.add((node, RDF.type, OWL.Ontology))
        for domain in listed:
            if domain not in moved:
                continue
            product_level, kept, source = moved[domain]
            for prefix, namespace in source.namespaces():
                graph.bind(prefix, namespace, override=False)
            for _, predicate, value in product_level:
                graph.add((node, predicate, value))
            for triple in kept:
                graph.add(triple)
        path.write_text(graph.serialize(format="turtle"), encoding="utf-8", newline="\n")
        written[product] = path
    return written
