# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Move semantic-model terms from domain Gold extensions into product files (DD-266).

DD-266 reads a data product's semantic model only from ``model/products/<product>.ttl``.
A hub authored before it keeps those terms in ``model/extensions/<domain>-gold-ext.ttl``,
and the compiler refuses them there (``gold.model-asset-in-domain-extension``). This module
plans and writes the move the migration guide describes:

- every domain's moved terms are copied into the file of each product that reads it;
- a value the product never applied is left out of that product, because in a product
  file it names a table the product does not hold and fails. Which values those are comes
  from the product report the previous toolkit emitted
  (``<publish root>/powerbi/<product>/<product>-gold-product.json``):
  ``references_outside_product`` lists the skipped values of most terms, and
  ``excluded_relationships`` the ``goldExcludeRelationship`` values the product applied
  (one it did not apply was never listed as skipped);
- the moved triples are removed from the domain extensions.

Everything is read and written with rdflib. A rewritten extension keeps its triples and
prefixes, not its comments or layout.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rdflib import BNode, Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF

from ...determinism import write_text_lf
from ...hub_utils import publish_root
from .gold_connection import implicit_gold_product, load_gold_products
from .policy_bind import MODEL_ASSET_CLASSES, MODEL_ASSET_PREDICATES
from .policy_rdf import EXT

#: Terms that keep their subject (the calendar profile, the class) when they move.
KEEP_SUBJECT: frozenset[URIRef] = frozenset({EXT.rolePlayingDate, EXT.perspective})
#: Terms that move onto the product file's ``owl:Ontology`` resource.
PRODUCT_LEVEL: frozenset[URIRef] = frozenset(MODEL_ASSET_PREDICATES) - KEEP_SUBJECT
_EXTENSION_SUFFIX = "-gold-ext.ttl"
_SPACES = re.compile(r"\s+")


class ProductMigrationError(Exception):
    """The migration cannot be planned or written."""


@dataclass(frozen=True)
class SkippedValue:
    """A value a product does not get, and why."""

    term: str
    value: str
    reason: str


@dataclass
class DomainMove:
    """What leaves one domain's Gold extension."""

    domain: str
    path: Path
    original: Graph
    moved: set = field(default_factory=set)
    #: Product-level triples, by their original subject.
    product_level: list = field(default_factory=list)
    #: rolePlayingDate / perspective triples, subject kept.
    keep_subject: list = field(default_factory=list)
    #: Triples of Measure / Parameter / CalculationGroup / CalculationItem resources.
    resources: list = field(default_factory=list)

    @property
    def remaining(self) -> Graph:
        graph = Graph()
        for prefix, namespace in self.original.namespaces():
            graph.bind(prefix, namespace, override=True)
        for triple in self.original:
            if triple not in self.moved:
                graph.add(triple)
        return graph


@dataclass
class ProductPlan:
    """One product file to write."""

    name: str
    domains: tuple[str, ...]
    path: Path
    iri: URIRef
    graph: Graph
    report: Path
    report_found: bool
    skipped: list[SkippedValue] = field(default_factory=list)
    exists: bool = False


@dataclass
class MigrationPlan:
    """The whole move, planned without touching disk."""

    domains: dict[str, DomainMove]
    products: list[ProductPlan]

    @property
    def conflicts(self) -> list[Path]:
        return [product.path for product in self.products if product.exists]


def _local(term: URIRef) -> str:
    return "kairos-ext:" + str(term).rsplit("#", 1)[-1]


def _normalized(value: str) -> str:
    return _SPACES.sub(" ", value.strip()).casefold()


def _closure(graph: Graph, nodes: list) -> set:
    """Every triple reachable from *nodes* through blank nodes."""
    found: set = set()
    frontier = [node for node in nodes if isinstance(node, BNode)]
    seen: set = set()
    while frontier:
        node = frontier.pop()
        if node in seen:
            continue
        seen.add(node)
        for triple in graph.triples((node, None, None)):
            found.add(triple)
            if isinstance(triple[2], BNode):
                frontier.append(triple[2])
    return found


def _domain_move(domain: str, path: Path) -> DomainMove:
    try:
        graph = Graph().parse(path, format="turtle")
    except Exception as exc:  # noqa: BLE001 - reported with the file it came from
        raise ProductMigrationError(f"{path.as_posix()} does not parse: {exc}") from exc
    move = DomainMove(domain=domain, path=path, original=graph)
    resources = {
        subject for cls in MODEL_ASSET_CLASSES for subject in graph.subjects(RDF.type, cls)
    }
    for triple in sorted(graph):
        subject, predicate, _ = triple
        if subject in resources:
            move.resources.append(triple)
        elif predicate in PRODUCT_LEVEL:
            move.product_level.append(triple)
        elif predicate in KEEP_SUBJECT:
            move.keep_subject.append(triple)
    selected = move.resources + move.product_level + move.keep_subject
    move.moved = set(selected) | _closure(graph, [triple[2] for triple in selected])
    return move


def _read_report(path: Path) -> tuple[bool, set[str], set[str] | None]:
    """``(found, values outside the product, applied exclusions or None)``."""
    if not path.is_file():
        return False, set(), None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProductMigrationError(f"{path.as_posix()} is not readable JSON: {exc}") from exc
    outside = {
        _normalized(str(item.get("value", "")))
        for item in report.get("references_outside_product") or ()
        if isinstance(item, dict)
    }
    applied = report.get("excluded_relationships")
    return (
        True,
        outside,
        None if applied is None else {_normalized(str(value)) for value in applied},
    )


def _product_iri(moves: list[DomainMove], name: str) -> URIRef:
    """``<ontology base>/products/<product>``, beside the domains' ontology IRIs."""
    for move in moves:
        for triple in move.product_level:
            subject = str(triple[0])
            if "/" in subject.rstrip("/#"):
                return URIRef(f"{subject.rstrip('/#').rsplit('/', 1)[0]}/products/{name}")
    return URIRef(f"urn:kairos:product:{name}")


def plan_product_migration(hub_root: Path) -> MigrationPlan:
    """Plan the DD-266 move for every domain extension that still authors model terms."""
    hub_root = Path(hub_root)
    extensions = hub_root / "model" / "extensions"
    moves: dict[str, DomainMove] = {}
    for path in sorted(extensions.glob(f"*{_EXTENSION_SUFFIX}")):
        move = _domain_move(path.name.removesuffix(_EXTENSION_SUFFIX), path)
        if move.moved:
            moves[move.domain] = move
    declared = list(load_gold_products(hub_root))
    claimed = {domain for product in declared for domain in product.domains}
    products = [product for product in declared if set(product.domains) & set(moves)]
    products += [
        implicit_gold_product(hub_root, domain) for domain in sorted(moves) if domain not in claimed
    ]
    plans = [
        _plan_product(hub_root, product.name, tuple(product.domains), moves) for product in products
    ]
    return MigrationPlan(domains=moves, products=plans)


def _plan_product(
    hub_root: Path, name: str, domains: tuple[str, ...], moves: dict[str, DomainMove]
) -> ProductPlan:
    members = [moves[domain] for domain in domains if domain in moves]
    path = hub_root / "model" / "products" / f"{name}.ttl"
    report = publish_root(hub_root) / "powerbi" / name / f"{name}-gold-product.json"
    found, outside, applied = _read_report(report)
    iri = _product_iri(members, name)
    graph = Graph()
    graph.bind("owl", OWL)
    for move in members:
        for prefix, namespace in move.original.namespaces():
            graph.bind(prefix, namespace)
    graph.add((iri, RDF.type, OWL.Ontology))
    plan = ProductPlan(
        name=name,
        domains=domains,
        path=path,
        iri=iri,
        graph=graph,
        report=report,
        report_found=found,
        exists=path.is_file(),
    )

    def skip(predicate: URIRef, value) -> str | None:
        if not isinstance(value, Literal):
            return None
        text = _normalized(str(value))
        if text in outside:
            return "listed under references_outside_product in the product report"
        if (
            predicate == EXT.goldExcludeRelationship
            and applied is not None
            and (text not in applied)
        ):
            return (
                "not in the product report's excluded_relationships: it names a table the "
                "product does not hold"
            )
        return None

    for move in members:
        for subject, predicate, value in move.product_level + move.keep_subject:
            reason = skip(predicate, value)
            if reason is not None:
                plan.skipped.append(SkippedValue(_local(predicate), str(value), reason))
                continue
            target = iri if predicate in PRODUCT_LEVEL else subject
            graph.add((target, predicate, value))
            for triple in _closure(move.original, [value]):
                graph.add(triple)
        for triple in move.resources:
            graph.add(triple)
            for closed in _closure(move.original, [triple[2]]):
                graph.add(closed)
    plan.skipped.sort(key=lambda item: (item.term, item.value))
    return plan


def _turtle(graph: Graph, header: str = "") -> str:
    text = graph.serialize(format="turtle")
    return header + text if text.endswith("\n") else header + text + "\n"


def write_product_migration(plan: MigrationPlan) -> list[Path]:
    """Write every product file and rewrite every domain extension; return what changed.

    Refuses before writing anything when a product file already exists: merging into an
    authored file is a decision the author makes.
    """
    if plan.conflicts:
        raise ProductMigrationError(
            "product files already exist: "
            + ", ".join(path.as_posix() for path in plan.conflicts)
            + "; move their terms by hand, or remove the files and run again"
        )
    written: list[Path] = []
    for product in plan.products:
        product.path.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# The semantic model of data product `{product.name}` (DD-266), moved from the\n"
            f"# Gold extensions of: {', '.join(product.domains)}.\n\n"
        )
        write_text_lf(product.path, _turtle(product.graph, header))
        written.append(product.path)
    for move in plan.domains.values():
        write_text_lf(move.path, _turtle(move.remaining))
        written.append(move.path)
    return written
