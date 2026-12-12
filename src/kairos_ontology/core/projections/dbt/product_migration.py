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

The plan is made with rdflib. The files are written from the authored text
(:mod:`kairos_ontology.core.turtle_layout`): a value leaves its extension together with the
comments written above it, and lands with them in every product file that gets it; nothing
else in an extension changes. Each file written that way is parsed again and must hold exactly
the planned triples. A file that does not, or that uses Turtle the layout reader does not keep
(a blank-node subject, ``@base``), is written by rdflib instead, without comments, and the plan
names it in :attr:`MigrationPlan.layout_lost`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rdflib import BNode, Graph, Literal, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import OWL, RDF

from ...determinism import write_text_lf
from ...hub_utils import publish_root
from ...turtle_layout import LayoutUnsupported, TurtleLayout, comment_lines, read_layout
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
    #: The rewritten extension, from its authored text; ``None`` until planned, or when the
    #: layout could not be kept (then rdflib writes it).
    text: str | None = None
    #: Why the layout could not be kept.
    layout_note: str | None = None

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
    #: The product file, from the extensions' authored text; ``None`` when rdflib writes it.
    text: str | None = None
    layout_note: str | None = None


@dataclass
class MigrationPlan:
    """The whole move, planned without touching disk."""

    domains: dict[str, DomainMove]
    products: list[ProductPlan]
    #: Comments of the extensions that no written file keeps, as ``(extension, comment)``:
    #: written above a value no product got, or in a file written by rdflib.
    dropped_comments: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def conflicts(self) -> list[Path]:
        return [product.path for product in self.products if product.exists]

    @property
    def layout_lost(self) -> list[tuple[Path, str]]:
        """Files written by rdflib, without their comments, and why."""
        lost = [(move.path, move.layout_note) for move in self.domains.values() if move.layout_note]
        lost += [(p.path, p.layout_note) for p in self.products if p.layout_note]
        return lost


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
    plan = MigrationPlan(domains=moves, products=plans)
    _plan_layouts(plan)
    return plan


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


# --- writing from the authored text ------------------------------------------------------

_LEADING_BLANK_LINES = re.compile(r"\A(?:[ \t]*\r?\n)+")
_RULE = "# " + "-" * 75

#: Per statement, per predicate, per object: its triple and the graph it was read into.
_Values = list[list[list[tuple[tuple, Graph]]]]


def _product_header(product: ProductPlan) -> str:
    return (
        f"# The semantic model of data product `{product.name}` (DD-266), moved from the\n"
        f"# Gold extensions of: {', '.join(product.domains)}.\n\n"
    )


def _subgraph(graph: Graph, node) -> Graph:
    found = Graph()
    for triple in _closure(graph, [node]):
        found.add(triple)
    return found


def _read_values(layout: TurtleLayout) -> _Values:
    """Each object's triple, read with the document's directives (rdflib is the authority)."""
    directives = layout.directives_text()
    values: _Values = []
    for statement in layout.statements:
        rows: list[list[tuple[tuple, Graph]]] = []
        for predicate in statement.predicates:
            row = []
            for value in predicate.objects:
                text = f"{directives}\n{statement.subject} {predicate.text} {value.text} .\n"
                try:
                    graph = Graph().parse(data=text, format="turtle")
                except Exception as exc:  # noqa: BLE001 - any parse failure means "not kept"
                    raise LayoutUnsupported(f"{value.text[:60]!r} does not read alone") from exc
                top = [triple for triple in graph if not isinstance(triple[0], BNode)]
                if len(top) != 1:
                    raise LayoutUnsupported(f"{value.text[:60]!r} is not one value")
                row.append((top[0], graph))
            rows.append(row)
        values.append(rows)
    return values


def _holds(target: Graph, triple: tuple, read: Graph, subject=None) -> bool:
    """Whether *target* holds *triple* (a blank-node value: one with the same structure)."""
    own_subject, predicate, value = triple
    subject = own_subject if subject is None else subject
    if not isinstance(value, BNode):
        return (subject, predicate, value) in target
    mine = _subgraph(read, value)
    return any(
        isinstance(candidate, BNode) and isomorphic(_subgraph(target, candidate), mine)
        for candidate in target.objects(subject, predicate)
    )


def _parses_to(text: str, expected: Graph) -> bool:
    try:
        graph = Graph().parse(data=text, format="turtle")
    except Exception:  # noqa: BLE001 - a text that does not parse is simply not kept
        return False
    return isomorphic(graph, expected)


def _render_extension(move: DomainMove, layout: TurtleLayout, values: _Values) -> str:
    """The extension's own text with the moved values, and the comments above them, cut out."""
    remaining = move.remaining
    parts: list[str] = []
    for statement, rows in zip(layout.statements, values):
        if statement.directive:
            parts.append(statement.render())
            continue
        keep = {
            index: [j for j, (triple, read) in enumerate(row) if _holds(remaining, triple, read)]
            for index, row in enumerate(rows)
        }
        kept = sum(len(objects) for objects in keep.values())
        if kept == statement.object_count():
            parts.append(statement.render())
        elif kept:
            parts.append(statement.render(keep))
        # Nothing kept: the statement leaves with the comments above it.
    return "".join(parts) + layout.trailer


def _render_product(product: ProductPlan, members: list[tuple[str, TurtleLayout, _Values]]) -> str:
    """The product file, built from the moved values' text and the comments above them."""
    prefixes: dict[str, str] = {}
    for domain, layout, _ in members:
        if layout.has_base():
            raise LayoutUnsupported(f"{domain}'s extension declares a base IRI")
        for name, namespace in layout.prefixes().items():
            if prefixes.get(name, namespace) != namespace:
                raise LayoutUnsupported(f"prefix {name}: means different things in the extensions")
            prefixes[name] = namespace
    if prefixes.get("owl", str(OWL)) != str(OWL):
        raise LayoutUnsupported("prefix owl: is not the OWL namespace")
    prefixes["owl"] = str(OWL)
    blocks = [
        "\n".join(
            f"@prefix {name}: <{namespace}> ." for name, namespace in sorted(prefixes.items())
        ),
        f"<{product.iri}> a owl:Ontology .",
    ]
    for domain, layout, values in members:
        section: list[str] = []
        for statement, rows in zip(layout.statements, values):
            if statement.directive:
                continue
            groups: dict = {}
            for index, row in enumerate(rows):
                for j, (triple, read) in enumerate(row):
                    target = product.iri if triple[1] in PRODUCT_LEVEL else triple[0]
                    if _holds(product.graph, triple, read, subject=target):
                        groups.setdefault(target, {}).setdefault(index, []).append(j)
            taken = sum(len(objects) for keep in groups.values() for objects in keep.values())
            whole = len(groups) == 1 and taken == statement.object_count()
            for target, keep in groups.items():
                subject = f"<{target}>" if target != _statement_subject(rows) else None
                if whole and subject is None:
                    text = statement.render()
                else:
                    text = statement.render(keep, subject=subject, lead=whole)
                section.append(_LEADING_BLANK_LINES.sub("", text))
        if section:
            divider = f"{_RULE}\n# From model/extensions/{domain}{_EXTENSION_SUFFIX}\n{_RULE}"
            blocks.append(divider + "\n\n" + "\n\n".join(section))
    return _product_header(product) + "\n\n".join(blocks) + "\n"


def _statement_subject(rows: list[list[tuple[tuple, Graph]]]):
    for row in rows:
        for triple, _ in row:
            return triple[0]
    return None


def _plan_layouts(plan: MigrationPlan) -> None:
    """Render every file from its authored text, or record why rdflib must write it."""
    layouts: dict[str, tuple[TurtleLayout, _Values]] = {}
    originals: dict[str, str] = {}
    for domain, move in plan.domains.items():
        originals[domain] = move.path.read_text(encoding="utf-8")
        try:
            layout = read_layout(originals[domain])
            layouts[domain] = (layout, _read_values(layout))
        except LayoutUnsupported as exc:
            move.layout_note = str(exc)
            continue
        text = _render_extension(move, *layouts[domain])
        if _parses_to(text, move.remaining):
            move.text = text
        else:  # pragma: no cover - a renderer defect, never the input's
            move.layout_note = "the kept text does not hold the remaining triples"
    for product in plan.products:
        missing = [d for d in product.domains if d in plan.domains and d not in layouts]
        if missing:
            product.layout_note = f"the extension of {', '.join(missing)} is written by rdflib"
            continue
        members = [(d, *layouts[d]) for d in product.domains if d in layouts]
        try:
            text = _render_product(product, members)
        except LayoutUnsupported as exc:
            product.layout_note = str(exc)
            continue
        if _parses_to(text, product.graph):
            product.text = text
        else:  # pragma: no cover - a renderer defect, never the input's
            product.layout_note = "the copied text does not hold the planned triples"
    written = {
        line
        for text in [m.text for m in plan.domains.values()] + [p.text for p in plan.products]
        if text
        for line in comment_lines(text)
    }
    for domain, move in plan.domains.items():
        for line in comment_lines(originals[domain]):
            if line not in written:
                plan.dropped_comments.append((move.path, line))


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
        text = product.text or _turtle(product.graph, _product_header(product))
        write_text_lf(product.path, text)
        written.append(product.path)
    for move in plan.domains.values():
        write_text_lf(move.path, move.text or _turtle(move.remaining))
        written.append(move.path)
    return written
