# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Ontology validation module - syntax, SHACL, consistency, GDPR PII scanning."""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from pyshacl import validate as shacl_validate
from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

# Canonical PII keyword list lives in ._samples (single source of truth, also
# used by the sample-exposure masking policy); re-exported for compatibility.
from ._samples import PII_KEYWORDS, _normalize
from .archetype_loader import ArchetypeError
from .catalog_utils import _declared_ontology_iri
from .hub_config import load_hub_config
from .compiler.kernel import (
    _binding_domain,
    _binding_source_ref,
    _binding_target_class,
    _source_relations,
)
from .hub_utils import is_domain_ontology_stem
from .master_ontology import list_active_master_imports
from .pattern_loader import PatternError, load_pattern
from .reference_modules import (
    ModuleDiagnostic,
    ReferenceModuleContext,
    build_managed_import_plan,
    build_reference_module_context,
)

# SKOS namespace (rdflib does not ship a built-in SKOS namespace constant).
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")

logger = logging.getLogger(__name__)

KAIROS_EXT = Namespace("https://kairos.cnext.eu/ext#")

# Issue #325: a property whose local name ends in a bare "Code" segment is, by
# convention, a reference/lookup identifier for the matched concept -- NOT the concept's
# actual content -- but only for concepts that cannot themselves be compressed into a
# short code. "address" is the only keyword in this set today: a postal address is
# inherently multi-component free text, so "<X>AddressCode" can only be a lookup key into
# an address record, never an address itself (this is what produced the real false
# positive on `Address.addressCode`, issue #325).
#
# This is deliberately NOT extended to the identifier-shaped keywords (national_id, iban,
# ssn, passport, tax_id) or to the categorical ones (gender, nationality, marital_status,
# ethnicity, religion) -- core/_samples.py's own `_IDENTIFIER_TOKENS`/
# `_kind_from_person_column_tokens` already treats a "Code"/"Id"/"Number" suffix on a
# person-context column as identifier-shaped PII, not an exemption, and a
# `nationalIdCode`/`genderCode`/`maritalStatusCode` is routinely the coded value ITSELF
# (e.g. "M"/"F", an ISO nationality code) -- suppressing those would reopen the exact
# false-negative class this fix exists to close. Extend this set only with the same kind
# of concrete, evidenced false positive that motivated "address".
_CODE_SUFFIX_EXEMPT_KEYWORDS: frozenset[str] = frozenset({"address"})


# Thin alias kept for existing call sites below. The actual predicate lives in
# hub_utils.is_domain_ontology_stem — a leaf module shared with core/projector.py,
# core/hub_inspection.py, and core/catalog_test.py — so the four copies cannot drift
# apart again (issue #289).
def _is_domain_ontology(path: Path) -> bool:
    """Return True if *path* looks like a domain ontology file.

    Excludes annotation/configuration files such as ``*-silver-ext.ttl``
    and metadata files whose name starts with ``_`` (e.g. ``_master.ttl``).
    """
    return is_domain_ontology_stem(path.stem)


def validate_content(
    ontology_content: str,
    shapes_content: Optional[str] = None,
    do_syntax: bool = True,
    do_shacl: bool = True,
) -> dict:
    """Validate ontology content (TTL string) programmatically.

    Args:
        ontology_content: Turtle-formatted ontology string.
        shapes_content: Optional SHACL shapes as a Turtle string.
        do_syntax: Run syntax validation.
        do_shacl: Run SHACL validation (requires shapes_content).

    Returns:
        Dict with ``syntax`` and ``shacl`` keys, each containing
        ``passed`` (bool), and ``errors`` (list of str).
    """
    result: dict = {
        "syntax": {"passed": True, "errors": []},
        "shacl": {"passed": True, "errors": []},
    }

    # Syntax
    graph = None
    if do_syntax:
        try:
            graph = Graph()
            graph.parse(data=ontology_content, format="turtle")
        except Exception as e:
            result["syntax"]["passed"] = False
            result["syntax"]["errors"].append(str(e))
            return result  # can't continue without a valid graph

    # SHACL
    if do_shacl and shapes_content:
        if graph is None:
            graph = Graph()
            graph.parse(data=ontology_content, format="turtle")
        shapes_graph = Graph()
        shapes_graph.parse(data=shapes_content, format="turtle")
        conforms, _, report_text = shacl_validate(
            graph,
            shacl_graph=shapes_graph,
            inference="rdfs",
            abort_on_first=False,
        )
        if not conforms:
            result["shacl"]["passed"] = False
            result["shacl"]["errors"].append(report_text)

    return result


def _camel_to_snake(name: str) -> str:
    """Convert CamelCase to snake_case for PII matching."""
    import re

    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _property_range_is_boolean(graph: Graph, prop: URIRef) -> bool:
    """True when *prop* declares ``rdfs:range xsd:boolean``.

    ``rdfs:range`` is author-declared ontology metadata, not inferred from mutable
    sample data (unlike the ``column_types`` gating that issue #302's fix rejected for
    the sample redactor -- see `_CODE_SUFFIX_EXEMPT_KEYWORDS` above and the CHANGELOG for
    the full comparison). A boolean is the one datatype that structurally cannot hold any
    of ``PII_KEYWORDS``'s free-text/identifier concepts, so this gate is scoped to exactly
    that type and nothing else -- numeric and temporal properties are deliberately left
    alone, so a ``dateOfBirth: xsd:dateTime`` or a hypothetical ``age: xsd:decimal`` still
    gets flagged, per the #302 caveat.
    """
    return any(r == XSD.boolean for r in graph.objects(prop, RDFS.range))


#: Cap on concurrent SHACL workers. Each one holds a full import closure plus the RDFS
#: closure pyshacl materialises over a copy of it, so this is bounded by memory rather
#: than by cores; eight large closures at once is already generous on a 16 GB runner.
_MAX_SHACL_WORKERS = 8

#: The same setting as ``validate --jobs``, for a caller that cannot pass a flag.
#: ``KAIROS_VALIDATE_JOBS=1`` forces the serial path -- useful when debugging a single
#: domain's report, or in a container with a low memory ceiling where concurrent closures
#: would be the thing that fails. More workers than cores does not help: SHACL is
#: CPU-bound, so on a 2-vCPU runner the lever is a larger runner, not a larger number.
ENV_VALIDATE_JOBS = "KAIROS_VALIDATE_JOBS"


@dataclass(frozen=True, slots=True)
class _ShaclOutcome:
    """One domain's SHACL verdict, in a form that survives a process boundary.

    Only primitives: the report *graph* is discarded (the caller never used it) and the
    loader's semantic context is flattened, because ``rdflib`` graphs are expensive to
    pickle and there is no reason to ship one back.
    """

    file: str
    conforms: bool
    report_text: str
    error: Optional[str]
    profile: Optional[str]
    closure_hash: Optional[str]
    import_complete: Optional[bool]


def _shacl_data_graph(closure: Graph) -> Graph:
    """A default-store copy of *closure* for pyshacl to validate in place (#1235).

    The loader builds closures on a store that is not context aware (#1225), and pyshacl
    0.40 wraps its data graph in a ``Dataset`` over the same store, which such a store
    refuses. With RDFS inference pyshacl would clone the graph anyway, so copying here and
    validating ``inplace`` costs one copy, as before #1225, and the RDFS closure is
    materialised into the copy, never into the loader's cached graph.
    """
    copy = Graph()
    copy += closure
    return copy


def _shacl_validate_one(
    ontology_file: str,
    shapes_turtle: str,
    catalog_path: Optional[str],
    degraded: bool,
) -> _ShaclOutcome:
    """Load one domain's closure and validate it. Module-level so it can be pickled.

    Shapes cross as Turtle text rather than as a graph: they are small next to a domain
    closure, and re-parsing them per worker costs far less than pickling a graph. Every
    failure is captured and returned rather than raised, so one unloadable domain cannot
    take down the pool -- which mirrors the serial loop's ``except Exception`` exactly.
    """
    try:
        from .ontology_loader import SemanticProfile, load_ontology

        loaded = load_ontology(
            Path(ontology_file),
            catalog_path=Path(catalog_path) if catalog_path else None,
            profile=SemanticProfile.RDFS,
            degraded=degraded,
        )
        shapes_graph = Graph()
        shapes_graph.parse(data=shapes_turtle, format="turtle")
        conforms, _report_graph, report_text = shacl_validate(
            _shacl_data_graph(loaded.graph),
            shacl_graph=shapes_graph,
            inference="rdfs",
            abort_on_first=False,
            inplace=True,
        )
        return _ShaclOutcome(
            file=ontology_file,
            conforms=bool(conforms),
            report_text=report_text or "",
            error=None,
            profile=loaded.profile.value,
            closure_hash=loaded.closure_hash,
            import_complete=loaded.complete,
        )
    except Exception as exc:  # noqa: BLE001 - reported per domain, never fatal
        return _ShaclOutcome(
            file=ontology_file,
            conforms=False,
            report_text="",
            error=f"SHACL could not run ({type(exc).__name__}): {exc}",
            profile=None,
            closure_hash=None,
            import_complete=None,
        )


def _shacl_worker_count(file_count: int, jobs: Optional[int] = None) -> int:
    """How many domains to validate at once: ``--jobs``, else the env var, else the cores."""
    if jobs is not None and jobs > 0:
        return max(1, min(jobs, file_count))
    requested = os.environ.get(ENV_VALIDATE_JOBS, "").strip()
    if requested:
        try:
            explicit = int(requested)
        except ValueError:
            explicit = 0
        if explicit > 0:
            return max(1, min(explicit, file_count))
    return max(1, min(file_count, os.cpu_count() or 1, _MAX_SHACL_WORKERS))


def _run_shacl_validations(
    ontology_files: list[Path],
    shapes_turtle: str,
    catalog_path: Optional[Path],
    degraded: bool,
    jobs: Optional[int] = None,
) -> list[_ShaclOutcome]:
    """Validate every domain, in input order, across processes where that is possible.

    The passes are independent and read-only -- each loads its own closure and shares
    nothing -- but they are CPU-bound Python, so threads would serialise on the GIL and
    only separate processes actually overlap them. On a real 16-ontology hub this was the
    single largest CI step at 161s.

    pyshacl validates ``inplace``, but on a copy (:func:`_shacl_data_graph`), never on the
    object held in the loader's in-process cache: materialising the RDFS closure into that
    would poison every later phase in the same process.

    Order is the caller's, not completion order, so counts, the error list and the printed
    report stay byte-identical to the serial path.
    """
    args = [
        (str(path), shapes_turtle, str(catalog_path) if catalog_path else None, degraded)
        for path in ontology_files
    ]
    if not args:
        return []

    workers = _shacl_worker_count(len(args), jobs)
    if workers > 1:
        try:
            from concurrent.futures import ProcessPoolExecutor

            with ProcessPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(_shacl_validate_one, *zip(*args)))
        except Exception as exc:  # noqa: BLE001 - a pool is an optimisation, never a requirement
            logger.warning(
                "Parallel SHACL validation unavailable (%s); validating serially instead", exc
            )

    return [_shacl_validate_one(*call) for call in args]


def _is_governed_code_property_name(snake_local: str) -> bool:
    """True when the local name's last snake-case segment is a bare ``code``."""
    tokens = snake_local.split("_")
    return len(tokens) > 1 and tokens[-1] == "code"


@dataclass(frozen=True, slots=True)
class _BindingSourceCorpus:
    """The domain-independent inputs of the GDPR binding-evidence scan.

    Both members are a pure function of the hub, not of any one domain, but they used to
    be rebuilt inside :func:`_binding_source_evidence` on every call -- i.e. once per
    domain ontology. Resolving ``relations`` fully parses every source vocabulary in
    ``integration/sources/``, so a 16-domain hub parsed its whole source corpus sixteen
    times to answer sixteen questions that differ only by a one-line filter.
    """

    binding_texts: tuple[tuple[Path, str], ...]
    relations_by_ref: dict[str, object]


def _load_binding_source_corpus(hub_root: Path) -> Optional[_BindingSourceCorpus]:
    """Read every binding and source relation once, or ``None`` if there is nothing to scan.

    ``None`` collapses the four "nothing to do" cases the per-domain function used to
    return an empty dict for: no ``integration/bindings``, no bindings in it, no source
    vocabularies, or a source corpus that would not resolve. Unreadable individual
    bindings are dropped here, exactly as the loop used to skip them.
    """
    bindings_dir = hub_root / "integration" / "bindings"
    if not bindings_dir.is_dir():
        return None

    binding_paths = sorted(bindings_dir.glob("*.binding.yaml"))
    if not binding_paths:
        return None

    sources_dir = hub_root / "integration" / "sources"
    source_paths = tuple(sorted(sources_dir.glob("**/*.ttl"))) if sources_dir.is_dir() else ()
    if not source_paths:
        return None

    try:
        relations = _source_relations(source_paths)
    except Exception:
        logger.debug(
            "GDPR scan: could not resolve source relations under %s", sources_dir, exc_info=True
        )
        return None

    texts: list[tuple[Path, str]] = []
    for binding_path in binding_paths:
        try:
            texts.append((binding_path, binding_path.read_text(encoding="utf-8")))
        except OSError:
            continue

    return _BindingSourceCorpus(
        binding_texts=tuple(texts),
        relations_by_ref={relation.ref: relation for relation in relations},
    )


def _binding_source_evidence(
    hub_root: Path,
    domain_name: str,
    corpus: Optional[_BindingSourceCorpus] = None,
) -> dict[str, list[tuple[str, str, str]]]:
    """Best-effort: map each ``domain_name``-scoped bound class to PII-keyword hits found
    in its EntityBinding's *source* columns (not its canonical property names).

    Returns ``{class_local_name: [(source_relation, column_name, keyword), ...]}``.

    A class bound to a source relation whose physical columns carry a PII keyword is a
    strong positive signal regardless of what the canonical (mapped) property was named --
    this is what issue #325 calls out as the missed false-negative case (a class sourced
    from person data whose canonical properties were renamed to something that no longer
    contains a keyword substring).

    Advisory and deliberately best-effort, mirroring how ``hub_inspection.py`` /
    ``design_landscape.py`` already read bindings for advisory reporting: a hub with no
    ``integration/bindings`` or ``integration/sources``, or a binding/source file that
    fails to parse, yields no evidence rather than raising -- the GDPR scan must never
    crash `validate` on a partially-authored hub.

    Bindings are scoped to *domain_name* via ``metadata.domain`` (``None``/absent counts
    as unscoped, matching ``resolve_scope()``'s own filter in ``compiler/kernel.py`` --
    NOT by comparing the binding's ``target.class`` prefix against the domain name, since
    a class's usable prefix can legitimately differ from the ontology file stem (prefix
    aliasing across an import closure)).
    """
    evidence: dict[str, list[tuple[str, str, str]]] = {}

    # Callers scanning more than one domain pass the corpus in; a single-domain or
    # library caller still gets the original self-contained behaviour.
    if corpus is None:
        corpus = _load_binding_source_corpus(hub_root)
    if corpus is None:
        return evidence
    relations_by_ref = corpus.relations_by_ref

    for _binding_path, text in corpus.binding_texts:
        # An unscoped binding (`domain:` absent or null) contributes to *every* domain,
        # matching resolve_scope()'s own filter -- so this stays a per-domain decision
        # and cannot be hoisted with the parsing above.
        if _binding_domain(text) not in (None, domain_name):
            continue
        target_class = _binding_target_class(text)
        if not target_class:
            continue
        cls_local = target_class.rsplit(":", 1)[-1]
        relation = relations_by_ref.get(_binding_source_ref(text))
        if relation is None:
            continue

        hits = evidence.setdefault(cls_local, [])
        seen_keywords = {kw for _rel, _col, kw in hits}
        for column in relation.columns:
            normalized = _normalize(column.name)
            for kw in PII_KEYWORDS:
                if kw in normalized:
                    if kw not in seen_keywords:
                        hits.append((relation.ref, column.name, kw))
                        seen_keywords.add(kw)
                    break

    return evidence


#: What an author can do about a PII warning. Only controls that change what is emitted:
#: the scan used to recommend ``gdprSatelliteOf``, which nothing reads (#1112).
_PII_ADVICE = """\
  Once bound, these properties reach Silver, and Gold unless you keep them out. For each:
    - leave it unbound, if no one needs it;
    - keep it out of Gold and Power BI with kairos-ext:goldExcludeColumn (it stays in Silver);
    - limit which rows a user sees with a policy in model/security/ (rows, not columns).
  The scan does not read these settings: a property you have dealt with is still listed."""


def validate_gdpr(
    ontology_content: str,
    extension_content: Optional[str] = None,
    *,
    source_evidence: Optional[dict[str, list[tuple[str, str, str]]]] = None,
    loaded: Any = None,
) -> dict:
    """Scan an ontology for PII-like properties, so an author can decide on each.

    For each ``owl:DatatypeProperty``, checks whether the property local name or
    ``rdfs:label`` contains any PII keyword.

    Only a class that is itself declared a satellite (the subject of
    ``kairos-ext:gdprSatelliteOf``) is skipped: its author has already set the PII apart.
    Its *parent* is judged like any other class (#1112): the term is retired and no
    projection reads it, so PII declared on or inherited by the parent still reaches the
    parent's Silver and Gold tables whatever satellite exists beside it.

    A name-keyword match is suppressed (issue #325) when:
      * the property's declared ``rdfs:range`` is ``xsd:boolean`` -- no PII keyword
        describes a plausible boolean fact; or
      * the matched keyword is in ``_CODE_SUFFIX_EXEMPT_KEYWORDS`` (today, just
        ``"address"``) and the property's local name ends in a bare ``Code`` segment --
        a governed reference/lookup code, not the concept's content.

    Independently of name-based matching, *source_evidence* (see
    `_binding_source_evidence`) adds warnings for classes whose EntityBinding source
    columns carry a PII keyword, even when the canonical property name does not. A
    satellite class is skipped there too.

    Args:
        ontology_content: Turtle-formatted domain ontology.
        extension_content: Optional silver-ext TTL with ``kairos-ext:`` annotations.
        source_evidence: Optional ``{class_local_name: [(relation, column, keyword)]}``
            binding-sourced evidence for this domain (see `_binding_source_evidence`).

        loaded: The domain's ``OntologyLoadResult`` when the caller has one (DD-243).
            Then the scan covers every datatype property a class of this ontology
            carries, including those inherited from the modules it imports -- a
            ``bsp:emailAddress`` on a reference parent is PII on the hub's subclass too.
            Only classes in this ontology's own namespace are judged, so a reference
            model's own classes are never reported against the hub. Without it, the scan
            reads *ontology_content* alone, as before.

    Returns:
        Dict with ``passed`` (bool — True if no unprotected PII found),
        ``warnings`` (list of dicts with class, property, keyword, and for an
        inherited property ``origin`` / ``inherited_from``), and
        ``protected_classes`` (list of class URIs that have gdprSatelliteOf).
    """
    graph = Graph()
    if loaded is not None:
        graph += loaded.graph
    else:
        graph.parse(data=ontology_content, format="turtle")

    if extension_content:
        graph.parse(data=extension_content, format="turtle")

    # Collect classes protected by gdprSatelliteOf (the satellite class itself)
    protected_classes: set[str] = set()
    for subj in graph.subjects(KAIROS_EXT.gdprSatelliteOf, None):
        protected_classes.add(str(subj))

    warnings: list[dict] = []

    for prop, cls_uri, origin, inherited_from in _gdpr_candidates(graph, loaded):
        prop_uri = str(prop)
        local = prop_uri.rsplit("#", 1)[-1] if "#" in prop_uri else prop_uri.rsplit("/", 1)[-1]
        snake_local = _camel_to_snake(local)

        # Check label too
        label = str(graph.value(prop, RDFS.label) or "")
        label_lower = label.lower().replace(" ", "_")

        # Find matching PII keyword
        matched_keyword = None
        for kw in PII_KEYWORDS:
            if kw in snake_local or kw in label_lower:
                matched_keyword = kw
                break

        if not matched_keyword:
            continue

        # Datatype/name-shape gates (issue #325) -- see docstring above.
        if _property_range_is_boolean(graph, prop):
            continue
        if matched_keyword in _CODE_SUFFIX_EXEMPT_KEYWORDS and _is_governed_code_property_name(
            snake_local
        ):
            continue

        # Skip if this class IS a GDPR satellite (it's already protected)
        if cls_uri in protected_classes:
            continue
        # Unprotected PII
        cls_local = cls_uri.rsplit("#", 1)[-1] if "#" in cls_uri else cls_uri.rsplit("/", 1)[-1]
        warning = {
            "class": cls_local,
            "class_uri": cls_uri,
            "property": local,
            "property_uri": prop_uri,
            "keyword": matched_keyword,
        }
        if origin == "inherited":
            warning["origin"] = "inherited"
            warning["inherited_from"] = inherited_from
        warnings.append(warning)

    if source_evidence:
        flagged_classes = {w["class"] for w in warnings}
        class_uri_by_local: dict[str, str] = {}
        for cls in graph.subjects(RDF.type, OWL.Class):
            cls_uri = str(cls)
            cls_local = cls_uri.rsplit("#", 1)[-1] if "#" in cls_uri else cls_uri.rsplit("/", 1)[-1]
            class_uri_by_local.setdefault(cls_local, cls_uri)

        for cls_local, hits in source_evidence.items():
            cls_uri = class_uri_by_local.get(cls_local)
            if cls_uri is None:
                continue  # the binding targets a class this ontology file doesn't declare
            if cls_uri in protected_classes:
                continue
            if cls_local in flagged_classes:
                continue  # already unprotected via a name-based hit; avoid duplicate noise
            for relation, column, keyword in hits:
                warnings.append(
                    {
                        "class": cls_local,
                        "class_uri": cls_uri,
                        "property": column,
                        "property_uri": None,
                        "keyword": keyword,
                        "evidence": "source-binding",
                        "source": f"{relation}.{column}",
                    }
                )

    return {
        "passed": len(warnings) == 0,
        "warnings": warnings,
        "protected_classes": list(protected_classes),
    }


def _gdpr_candidates(graph: Graph, loaded: Any) -> list[tuple[URIRef, str, str, str]]:
    """``(property, class_uri, origin, inherited_from)`` pairs the PII scan judges.

    With a load result: every datatype property each own-namespace class carries per the
    closure index, direct or inherited. Without one: every datatype property in the graph
    against its literal ``rdfs:domain``, the pre-DD-243 reading.
    """
    index = getattr(loaded, "semantic_index", None)
    if loaded is None or index is None:
        return [
            (prop, str(domain_cls), "direct", "")
            for prop in graph.subjects(RDF.type, OWL.DatatypeProperty)
            for domain_cls in graph.objects(prop, RDFS.domain)
        ]
    root = loaded.sources[0].graph if loaded.sources else loaded.graph
    root_iri = ""
    for ont in root.subjects(RDF.type, OWL.Ontology):
        root_iri = str(ont).rstrip("#/")
        break
    candidates: list[tuple[URIRef, str, str, str]] = []
    for record in index.classes:
        if root_iri and not (
            record.uri.startswith(root_iri + "#") or record.uri.startswith(root_iri + "/")
        ):
            continue
        for row in index.class_properties(record.uri):
            if row["property_type"] != "datatype":
                continue
            inherited_from = ""
            if row["origin"] == "inherited":
                owner = index.inherited_from(record.uri, row["property_uri"]) or ""
                inherited_from = owner.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            candidates.append(
                (URIRef(row["property_uri"]), record.uri, row["origin"], inherited_from)
            )
    return candidates


def run_gdpr_validation(
    ontologies_path: Path,
    catalog_path: Optional[Path] = None,
    hub_root: Optional[Path] = None,
) -> int:
    """Run GDPR PII scan across all domain ontologies.

    Prints a warning per PII-like property, including classes whose EntityBinding source
    columns carry PII evidence the canonical property name does not (issue #325), and names
    the controls that do protect data (#1112).

    Args:
        ontologies_path: Directory to scan for domain ontology files.
        catalog_path: The hub catalog. With it, each domain is loaded through its
            ``owl:imports`` closure so inherited PII properties are scanned too
            (DD-243); without it, each file is scanned alone.
        hub_root: Root of the ontology hub, used to resolve ``integration/bindings`` and
            ``integration/sources`` for binding-sourced evidence. Defaults to
            ``ontologies_path.parent.parent`` (the ``<hub>/model/ontologies`` convention)
            when omitted; callers with a non-default ``--ontologies`` layout should pass
            the real hub root explicitly (the CLI always does).
    """
    print("\U0001f512 Kairos GDPR PII Scan")
    print("=" * 50)

    resolved_hub_root = hub_root if hub_root is not None else ontologies_path.parent.parent

    ontology_files = list(ontologies_path.glob("**/*.ttl"))
    ontology_files = [f for f in ontology_files if _is_domain_ontology(f)]

    # Pair each domain with its extension (if any)
    ext_map: dict[str, Path] = {}
    for f in ontologies_path.glob("**/*-silver-ext.ttl"):
        domain_name = f.stem.replace("-silver-ext", "")
        ext_map[domain_name] = f

    total_warnings = 0
    total_domains = 0

    # Once for the whole scan: every domain asks the same question of the same bindings
    # and source vocabularies, differing only in which bindings it keeps.
    binding_corpus = _load_binding_source_corpus(resolved_hub_root)

    for ontology_file in ontology_files:
        domain_name = ontology_file.stem
        ext_file = ext_map.get(domain_name)
        ext_content = ext_file.read_text(encoding="utf-8") if ext_file else None

        ontology_content = ontology_file.read_text(encoding="utf-8")
        source_evidence = _binding_source_evidence(
            resolved_hub_root, domain_name, corpus=binding_corpus
        )
        loaded = _gdpr_closure(ontology_file, catalog_path)
        result = validate_gdpr(
            ontology_content, ext_content, source_evidence=source_evidence, loaded=loaded
        )
        total_domains += 1

        if result["warnings"]:
            total_warnings += len(result["warnings"])
            print(f"\n  \u26a0\ufe0f  {ontology_file.name}:")
            for w in result["warnings"]:
                if w.get("evidence") == "source-binding":
                    print(
                        f"     {w['class']} \u2014 bound source column "
                        f"'{w['source']}' matches PII keyword '{w['keyword']}' "
                        "(the canonical property name does not)"
                    )
                else:
                    origin = (
                        f" (inherited from {w['inherited_from']})"
                        if w.get("origin") == "inherited"
                        else ""
                    )
                    print(
                        f"     {w['class']}.{w['property']}{origin} \u2014 "
                        f"PII keyword '{w['keyword']}'"
                    )

    print(f"\n  Scanned {total_domains} domains")
    if total_warnings:
        print(f"  \u26a0\ufe0f  {total_warnings} unprotected PII warning(s)")
        print(_PII_ADVICE)
    else:
        print("  \u2705 No unprotected PII detected")

    return total_warnings


def _gdpr_closure(ontology_file: Path, catalog_path: Optional[Path]) -> Any:
    """The domain's closure for the PII scan, or ``None`` to scan the file alone.

    Degraded on purpose: a missing import must not turn a PII scan into a load failure,
    and the file-only reading is what the scan did before DD-243.
    """
    if catalog_path is None or not Path(catalog_path).is_file():
        # Callers pass the conventional catalog location whether or not it exists.
        return None
    from .ontology_loader import SemanticProfile, load_ontology

    try:
        return load_ontology(
            ontology_file,
            catalog_path=catalog_path,
            profile=SemanticProfile.KAIROS_DESIGN,
            degraded=True,
        )
    except Exception as exc:  # noqa: BLE001 - a scan reports PII, never a loader problem
        logger.debug("GDPR scan reads %s alone: closure load failed: %s", ontology_file, exc)
        return None


_PASCAL_CASE_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_CAMEL_CASE_RE = re.compile(r"^[a-z][A-Za-z0-9]*$")

# Issue #367: a property whose rdfs:comment starts with this literal marker (after
# stripping surrounding whitespace) is deliberately domainless -- a "reusable" property
# (bsp/party#hasContact, #hasAddress, #hasParty, ...) whose domain is intentionally
# omitted to avoid inferring subsumption of every hub class that uses it onto one
# "owning" class (the subclass-identity-by-role anti-pattern, by the back door). Kept as
# a strict, unnormalized prefix match (str.startswith), matching this function's existing
# strict-equality style (the rdfs:range == OWL.Thing check below) -- verified directly
# against the 5 real shipped instances in bsp/party, all of which start with exactly this
# text, no leading whitespace.
REUSABLE_NO_DOMAIN_MARKER = "REUSABLE — no rdfs:domain by design"

# Issue #364: the temporal-quartet pattern's synonym-ban anti-pattern applies only to
# these three XSD ranges (its own applies_to_ranges). A small, closed table rather than a
# generic CURIE->URIRef derivation: if the upstream pattern.yaml ever adds a 4th range,
# this under-enforces (treats that range as out of scope) rather than erroring -- a
# one-line fix (derive via getattr(XSD, curie.split(":")[1])) if that ever happens.
_TEMPORAL_QUARTET_RANGE_CURIES = {
    "xsd:dateTime": XSD.dateTime,
    "xsd:date": XSD.date,
    "xsd:time": XSD.time,
}

# Tokenizes a property local name into word-boundary tokens, acronym-run-aware: splits on
# underscores, then within each piece tries (in order) an acronym run immediately
# followed by a new titlecase word (kept whole, e.g. "HTTPRequest" -> "HTTP", "Request"),
# else one titlecase-or-lowercase word, else a trailing acronym run with no lowercase
# suffix (e.g. "ETA" at the end of a name).
_TEMPORAL_QUARTET_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z]+")


def _tokenize_property_local_name(local_name: str) -> list[str]:
    tokens: list[str] = []
    for piece in local_name.split("_"):
        tokens.extend(_TEMPORAL_QUARTET_TOKEN_RE.findall(piece))
    return tokens


def _load_temporal_quartet_synonym_rule(ref_models_dir: Path | None) -> dict | None:
    """Best-effort load of the temporal-quartet pattern's 'synonym-for-estimated-or-
    requested' anti_pattern dict (issue #364). Returns None -- the check is skipped, not
    failed -- when no reference-models checkout is configured/resolvable, or the
    pattern/entry isn't present there.

    Catches both ``PatternError`` (missing pattern directory/pattern.yaml) and
    ``ArchetypeError`` (``load_pattern`` -> ``_patterns_dir`` ->
    ``normalize_refmodels_root`` raises this when *ref_models_dir* doesn't look like a
    reference-models root at all -- verified directly: a malformed root reaches this,
    not just a missing pattern). This is a best-effort lookup; no exception from it
    should ever be allowed to crash `validate`.
    """
    if ref_models_dir is None or not Path(ref_models_dir).is_dir():
        return None
    try:
        pattern = load_pattern(Path(ref_models_dir), "temporal-quartet")
    except (PatternError, ArchetypeError):
        return None
    for entry in pattern.anti_patterns:
        if isinstance(entry, dict) and entry.get("id") == "synonym-for-estimated-or-requested":
            return entry
    return None


def _check_temporal_quartet_synonyms(
    graph: Graph,
    datatype_property_uris: set[str],
    synonym_rule: dict,
    warnings: list["NamingDiagnostic"],
) -> None:
    """Issue #364: flag a datatype property, in an in-scope temporal range, whose local
    name contains a whole token from the temporal-quartet pattern's closed
    banned_name_tokens list -- unless the property is explicitly exempted (by bare local
    name or full IRI) in the pattern's own exemptions[]. Matching semantics (scope,
    exemptions-first, tokenization, whole-token-only violation) mirror the pattern's own
    published pattern.md exactly.
    """
    banned = {str(t).lower() for t in (synonym_rule.get("banned_name_tokens") or [])}
    applies_to = {
        _TEMPORAL_QUARTET_RANGE_CURIES[curie]
        for curie in (synonym_rule.get("applies_to_ranges") or [])
        if curie in _TEMPORAL_QUARTET_RANGE_CURIES
    }
    exempt_local_names: set[str] = set()
    exempt_iris: set[str] = set()
    for exemption in synonym_rule.get("exemptions") or []:
        name = exemption.get("name") if isinstance(exemption, dict) else None
        if not name:
            continue
        (exempt_iris if "://" in name else exempt_local_names).add(name)

    for property_uri in sorted(datatype_property_uris):
        subject = URIRef(property_uri)
        declared_range = graph.value(subject, RDFS.range)
        if declared_range not in applies_to:
            continue
        if property_uri in exempt_iris:
            continue
        local_name = _local_name(property_uri)
        if local_name in exempt_local_names:
            continue
        tokens = _tokenize_property_local_name(local_name)
        violating_tokens = sorted({t.lower() for t in tokens if t.lower() in banned})
        if violating_tokens:
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="temporal_quartet_synonym_ban",
                    message=(
                        f"Datatype property {property_uri} uses a temporal-quartet synonym "
                        f"token ({', '.join(violating_tokens)}) instead of the published "
                        "estimated*/requested*/actual* names (reference-models "
                        "temporal-quartet pattern, anti-pattern "
                        "synonym-for-estimated-or-requested). Rename to the canonical "
                        "qualifier, or add an exempted local name to the pattern library's "
                        "exemptions[] with a cited reason if this is a genuine domain term "
                        "of art."
                    ),
                    term_uri=property_uri,
                )
            )


@dataclass(frozen=True)
class NamingDiagnostic:
    """Structured naming/annotation-convention diagnostic."""

    level: str
    code: str
    message: str
    term_uri: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _local_name(term_uri: str) -> str:
    if "#" in term_uri:
        return term_uri.rsplit("#", 1)[-1]
    return term_uri.rsplit("/", 1)[-1]


# ── Phase D authoring-quality lints (issues #474, #475) ──────────────────────

# Default source-system name patterns to look for in rdfs:comment strings. These are
# common source-system identifiers that should not leak into canonical ontology
# comments. Configurable via the ``source_system_names`` parameter on
# :func:`validate_naming_conventions`.
_DEFAULT_SOURCE_SYSTEM_NAMES: tuple[str, ...] = (
    "SAP",
    "Salesforce",
    "Dynamics",
    "Oracle",
    "Workday",
    "ServiceNow",
    "NetSuite",
    "coupa",
    "JDE",
    "E1",
    "Baan",
    "Sage",
)

# Regex for triple-quoted strings in Turtle (``"""..."""``). Non-greedy dot-all so each
# block is one match. We then scan inside for lines starting with ``#``.
_TRIPLE_QUOTED_RE = re.compile(r'"""(.*?)"""', re.DOTALL)
# A line that starts with ``#`` (optional leading whitespace) inside a triple-quoted
# string is likely a comment line that Turtle will include verbatim in the literal
# value, which is almost never what the author intended.
_HASH_LINE_RE = re.compile(r"^\s*#", re.MULTILINE)


def _effective_ranges(graph: Graph, prop: URIRef) -> dict[URIRef, URIRef]:
    """``range -> the property that declares it``, widened over ``rdfs:subPropertyOf``.

    Mirrors the widening ``semantic_index`` performs when it builds
    ``PropertyRecord.ranges``: a subproperty inherits its superproperty's range as well as
    declaring its own. Walked here rather than read from the index because the naming
    lints run against a raw graph.
    """
    ranges: dict[URIRef, URIRef] = {}
    seen: set[URIRef] = {prop}
    frontier = [prop]
    while frontier:
        current = frontier.pop()
        for value in graph.objects(current, RDFS.range):
            if isinstance(value, URIRef):
                ranges.setdefault(value, current)
        for parent in graph.objects(current, RDFS.subPropertyOf):
            if isinstance(parent, URIRef) and parent not in seen:
                seen.add(parent)
                frontier.append(parent)
    return ranges


def _subsumes(graph: Graph, lower: URIRef, upper: URIRef) -> bool:
    """Whether *lower* is, or descends from, *upper* via ``rdfs:subClassOf``."""
    if lower == upper:
        return True
    seen: set[URIRef] = {lower}
    frontier = [lower]
    while frontier:
        current = frontier.pop()
        for parent in graph.objects(current, RDFS.subClassOf):
            if not isinstance(parent, URIRef) or parent in seen:
                continue
            if parent == upper:
                return True
            seen.add(parent)
            frontier.append(parent)
    return False


def _check_range_subsumption(
    graph: Graph,
    warnings: list["NamingDiagnostic"],
) -> None:
    """Warn when an object property's effective ranges do not form a subsumption chain.

    Scoped to range classes the file itself describes; see the filter below. A chain that
    runs through an imported class is out of this lint's sight either way, so a
    superproperty declared in an import is also not widened here -- the compiler's
    semantic index is the place that sees the whole closure.

    RDFS says the object of a property must be in **every** declared range -- the
    intersection. That only makes sense if the ranges are related by ``rdfs:subClassOf``:
    for ``hasCustomer rdfs:subPropertyOf hasParty`` with ranges ``Customer`` and ``Party``,
    the intersection is inhabited precisely because ``Customer`` is a ``Party``. Reference
    models routinely declare a subproperty's range without asserting that chain, leaving a
    property whose effective range is ``A ∩ B`` with no proof the intersection is
    inhabited by anything (#731).

    A warning in the validator, deliberately not an error in the compiler: #729's
    relationship-endpoint check accepts a target that is or descends from **any** declared
    range, because intersection semantics would turn today-green hubs red on exactly this
    ontology-quality issue. The compiler's non-suppressible safety kernel is the wrong
    place to adjudicate reference-model quality; this is the right one.
    """
    for prop in sorted(set(graph.subjects(RDF.type, OWL.ObjectProperty)), key=str):
        if not isinstance(prop, URIRef):
            continue
        ranges = _effective_ranges(graph, prop)
        # Only ranges this file *describes* can be judged here. The naming lints run on
        # one domain file with no owl:imports resolution, so a range class merely
        # referenced -- `party:Shipper`, declared and subclassed in the shared kernel --
        # has no rdfs:subClassOf visible from this graph, and every such pair looked
        # unrelated: 132 spurious warnings across the installed reference models, and
        # a remedy ("assert the missing rdfs:subClassOf") for an axiom that exists.
        ranges = {
            cls: owner for cls, owner in ranges.items() if (cls, None, None) in graph
        }
        if len(ranges) < 2:
            continue
        unrelated = sorted(
            {
                (str(left), str(right))
                for left in ranges
                for right in ranges
                if str(left) < str(right)
                and not _subsumes(graph, left, right)
                and not _subsumes(graph, right, left)
            }
        )
        if not unrelated:
            continue
        pairs = "; ".join(
            f"{_local_name(left)} and {_local_name(right)}" for left, right in unrelated[:3]
        )
        declared_by = sorted({str(owner) for owner in ranges.values()})
        inherited = [uri for uri in declared_by if uri != str(prop)]
        via = (
            f" (inherited from {', '.join(_local_name(uri) for uri in inherited)})"
            if inherited
            else ""
        )
        warnings.append(
            NamingDiagnostic(
                level="warning",
                code="range_not_subsumption_chain",
                message=(
                    f"Object property {prop} has effective ranges that are not related by "
                    f"rdfs:subClassOf: {pairs}{via}. RDFS requires the object to be in "
                    "every range, so this asserts an intersection nothing is proven to "
                    "inhabit. Assert the missing rdfs:subClassOf, or narrow the range."
                ),
                term_uri=str(prop),
            )
        )


def _check_alt_label_whitespace(
    graph: Graph,
    warnings: list["NamingDiagnostic"],
) -> None:
    """Issue #475 item 2: warn when an ``skos:altLabel`` has leading/trailing space."""
    for subj, obj in graph.subject_objects(SKOS.altLabel):
        if not isinstance(obj, str):
            continue
        label = str(obj)
        if label != label.strip():
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="alt_label_whitespace",
                    message=(
                        f"skos:altLabel '{label}' for {subj} has leading or trailing "
                        "whitespace. Strip it so the label does not silently break "
                        "string-equality or SKOS exact-match checks."
                    ),
                    term_uri=str(subj),
                )
            )


def _check_hash_in_triple_quoted(
    ontology_content: str,
    warnings: list["NamingDiagnostic"],
) -> None:
    """Issue #475 item 1: warn when a line starting with ``#`` appears inside a
    triple-quoted string literal (``\"\"\"...\"\"\"``).

    Turtle treats everything inside a triple-quoted literal as part of the string
    value, so a line that *looks* like a comment is actually included in the
    ``rdfs:comment``/``rdfs:label`` text the consumer receives.
    """
    for match in _TRIPLE_QUOTED_RE.finditer(ontology_content):
        block = match.group(1)
        if _HASH_LINE_RE.search(block):
            snippet = block.strip().split("\n")[0][:80]
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="hash_inside_triple_quoted_string",
                    message=(
                        "A line starting with '#' appears inside a triple-quoted string "
                        f"literal (\"\"\"...\"\"\"). Turtle includes it verbatim in the "
                        f"string value, not as a comment: '{snippet}...'. Move the "
                        "comment outside the string or remove it."
                    ),
                )
            )


def discover_hub_source_system_names(ontologies_path: Path) -> tuple[str, ...]:
    """Return the hub's actual source-system names, read off ``integration/sources/``.

    Every imported source system gets a directory there, so the hub already states its
    own vendor names on disk — no configuration required. Deriving them closes the hole
    :func:`load_hub_source_system_names` documents but cannot fix on its own: a generic
    vendor list can never carry a name like ``Qargo`` or ``Qlik``, so the check silently
    passed on precisely the names a hub actually leaks into its canonical comments.

    Returns ``()`` when the directory is absent, which leaves the caller's configured or
    default list untouched.
    """
    try:
        sources_dir = Path(ontologies_path).resolve().parent.parent / "integration" / "sources"
        if not sources_dir.is_dir():
            return ()
        return tuple(
            sorted(
                entry.name
                for entry in sources_dir.iterdir()
                # "_analysis" and friends are toolkit-managed, not source systems.
                if entry.is_dir() and not entry.name.startswith(("_", "."))
            )
        )
    except Exception:  # defensive: an unreadable hub tree must not break validate
        return ()


def load_hub_source_system_names(ontologies_path: Path) -> tuple[str, ...] | None:
    """Read ``validation.source_system_names`` from the hub's ``kairos.yaml`` (#501).

    Returns ``None`` when the key is absent, so the caller falls back to
    :data:`_DEFAULT_SOURCE_SYSTEM_NAMES` **unioned with the hub's own discovered source
    systems** (:func:`discover_hub_source_system_names`). An explicitly empty list
    returns ``()``, which disables the check outright -- that distinction is the point of
    returning ``None`` rather than an empty tuple for "not configured".

    An explicit list still wins: a hub that configures the key gets exactly what it
    configured, because overriding a deliberate choice with a directory listing would
    make the setting unreliable.
    """
    try:
        hub_root = Path(ontologies_path).resolve().parent.parent
        validation = load_hub_config(hub_root).get("validation")
        if not isinstance(validation, dict) or "source_system_names" not in validation:
            return None
        names = validation.get("source_system_names")
        if names is None:
            return ()
        if not isinstance(names, list):
            return None
        return tuple(str(name) for name in names if str(name).strip())
    except Exception:  # defensive: a malformed kairos.yaml must not break validate
        return None


def _check_source_system_names_in_comments(
    graph: Graph,
    warnings: list["NamingDiagnostic"],
    source_system_names: tuple[str, ...] | None,
) -> None:
    """Warn when a known source-system name appears in canonical ontology annotations.

    Issue #474 covered ``rdfs:comment``; #501 extends the same rule to ``rdfs:label`` and
    ``skos:altLabel``, which the original check missed entirely even though a label is the
    surface every downstream report and ERD renders.

    Source-system names belong in the source TTL and the EntityBinding, not in the
    canonical model (design-domain SKILL.md §5: 'Keep source representation details out of
    the canonical model').

    The default list is a starting point, not an authority -- it ships with the common
    ERP/CRM vendors and knows nothing about a given hub's actual systems. Hubs extend it
    via ``validation.source_system_names`` in ``kairos.yaml``; passing an empty tuple
    disables the check.
    """
    names = source_system_names if source_system_names is not None else _DEFAULT_SOURCE_SYSTEM_NAMES
    if not names:
        return
    # Case-insensitive whole-word matching for each name.
    name_patterns = [re.compile(r"\b" + re.escape(name) + r"\b", re.IGNORECASE) for name in names]

    def _scan(predicate, code: str, label: str) -> None:
        for subj, obj in graph.subject_objects(predicate):
            if not isinstance(obj, str):
                continue
            text = str(obj)
            found = sorted({names[i] for i, p in enumerate(name_patterns) if p.search(text)})
            if found:
                warnings.append(
                    NamingDiagnostic(
                        level="warning",
                        code=code,
                        message=(
                            f"{label} for {subj} contains source-system name(s): "
                            f"{', '.join(found)}. Keep source representation details out of "
                            "the canonical model (design-domain SKILL.md §5). Reference the "
                            "source system in the EntityBinding or source TTL instead."
                        ),
                        term_uri=str(subj),
                    )
                )

    _scan(RDFS.comment, "source_system_name_in_comment", "rdfs:comment")
    # #501: labels leak source-system names just as readily as comments do, and a label is
    # the *more* visible surface -- it is what every downstream report, ERD and picker
    # renders. Kept as a separate code so an existing consumer filtering on
    # ``source_system_name_in_comment`` does not silently start matching labels too.
    _scan(RDFS.label, "source_system_name_in_label", "rdfs:label")
    _scan(SKOS.altLabel, "source_system_name_in_label", "skos:altLabel")


def validate_naming_conventions(
    ontology_content: str,
    temporal_quartet_synonym_rule: dict | None = None,
    source_system_names: tuple[str, ...] | None = None,
) -> dict:
    """Check ontology naming and annotation conventions for one domain file.

    Every rule below is already documented as authoring convention (scaffold
    ``ontologies/README.md`` and ``copilot-instructions.md``) but was previously
    enforced only by an LLM re-deriving the checks by hand each design session.
    This validates the whole file every run, matching every other check in this
    module — there is no "new vs existing" scoping.

    Checks (scoped to terms this file itself declares — safe because this
    parses only *ontology_content*, a single file, with no ``owl:imports``
    resolution, so every ``owl:Class``/``owl:DatatypeProperty``/
    ``owl:ObjectProperty`` type-assertion found here was authored here; there
    is no imported/accelerator content in this graph to accidentally flag):
      - exactly one ``owl:Ontology`` declaration, with ``rdfs:label`` and
        ``owl:versionInfo``;
      - every class has ``rdfs:label`` and ``rdfs:comment``;
      - every ``owl:DatatypeProperty``/``owl:ObjectProperty`` has
        ``rdfs:label`` and ``rdfs:domain`` — except a property whose
        ``rdfs:comment`` starts with :data:`REUSABLE_NO_DOMAIN_MARKER`, a
        deliberately domainless "reusable" property (issue #367): asserting a
        domain on one would infer that domain's subsumption onto every hub
        class that uses the property, re-creating the
        subclass-identity-by-role anti-pattern by the back door. Silent, not a
        downgraded warning — this is a permanent, intentional end state, not a
        transitional one with a future action item.
      - a property whose ``rdfs:domain`` *is* ``owl:Thing`` (warning, DD-204,
        issue #328): ``owl:Thing`` is never declared ``owl:Class``/
        ``rdfs:Class`` in any real ontology file, so it never enters the
        semantic index's class set and the property attaches to nothing —
        invisible to the compiler and every projector, the domain-side twin
        of the ``rdfs:range owl:Thing`` warning below.
      - every ``owl:DatatypeProperty`` has ``rdfs:range`` (error). For an
        ``owl:ObjectProperty`` an absent ``rdfs:range`` is only a **warning**:
        DD-133 §7 states that a ``relationships:`` entry does not require the
        object property to declare a named ``rdfs:range``, and the compiler
        validates such a relationship on its authored ``target:``/``on:``
        endpoint alone. The reference-model ``deferred-relationship`` pattern
        prescribes declaring the range against a marked stub class instead;
        an omitted range is merely *tolerated*. Erroring here on an omitted
        range would block, in ``validate``, a shape ``compile`` declares
        supported.
      - an ``owl:ObjectProperty`` whose ``rdfs:range`` *is* ``owl:Thing``
        (warning): that is strictly worse than omitting the range, because the
        compiler's relationship guard rejects a declared range that differs from
        the authored ``target:`` class while an omitted one compiles.
      - class names are PascalCase; property names are camelCase;
      - no term is declared as more than one of
        {Class, DatatypeProperty, ObjectProperty};
      - (issue #364, opt-in) when *temporal_quartet_synonym_rule* is supplied
        (the reference-models temporal-quartet pattern's own
        ``synonym-for-estimated-or-requested`` anti_pattern dict), a
        datatype property in an in-scope temporal range whose local name
        contains a whole banned synonym token (warning) — see
        :func:`_check_temporal_quartet_synonyms`. ``None`` (the default)
        skips this check entirely; it is never on by default.

    - (issue #475 item 2) ``skos:altLabel`` with leading/trailing whitespace
      (warning);
    - (issue #475 item 1) a line starting with ``#`` inside a triple-quoted
      string literal (warning) — Turtle includes it verbatim in the string
      value, not as a comment;
    - (issue #474) a known source-system name pattern in an ``rdfs:comment``
      (warning) — source-system names belong in source TTL / EntityBindings,
      not canonical comments.  The pattern list defaults to
      :data:`_DEFAULT_SOURCE_SYSTEM_NAMES` and can be overridden via the
      ``source_system_names`` parameter (pass an empty tuple to disable).

    Not checked here (requires judgment, stays in the design skill's prose):
    whether a class is an accidental reference-model specialization, and
    whether source types can feasibly populate a proposed property's range.

    Returns dict: {"passed": bool, "errors": list[dict], "warnings": list[dict]}
    (errors/warnings are ``NamingDiagnostic.to_dict()`` entries).
    """
    graph = Graph()
    graph.parse(data=ontology_content, format="turtle")

    errors: list[NamingDiagnostic] = []
    warnings: list[NamingDiagnostic] = []

    ontology_subjects = [s for s in graph.subjects(RDF.type, OWL.Ontology) if isinstance(s, URIRef)]
    if not ontology_subjects:
        errors.append(
            NamingDiagnostic(
                level="error",
                code="missing_ontology_declaration",
                message="No owl:Ontology declaration found in this file.",
            )
        )
    else:
        if len(ontology_subjects) > 1:
            for extra in ontology_subjects[1:]:
                errors.append(
                    NamingDiagnostic(
                        level="error",
                        code="multiple_ontology_declarations",
                        message=f"Multiple owl:Ontology declarations found: {extra}",
                        term_uri=str(extra),
                    )
                )
        primary = ontology_subjects[0]
        if graph.value(primary, RDFS.label) is None:
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="ontology_missing_label",
                    message=f"owl:Ontology {primary} is missing rdfs:label.",
                    term_uri=str(primary),
                )
            )
        if graph.value(primary, OWL.versionInfo) is None:
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="ontology_missing_version_info",
                    message=f"owl:Ontology {primary} is missing owl:versionInfo.",
                    term_uri=str(primary),
                )
            )

    class_uris = {str(s) for s in graph.subjects(RDF.type, OWL.Class) if isinstance(s, URIRef)}
    datatype_property_uris = {
        str(s) for s in graph.subjects(RDF.type, OWL.DatatypeProperty) if isinstance(s, URIRef)
    }
    object_property_uris = {
        str(s) for s in graph.subjects(RDF.type, OWL.ObjectProperty) if isinstance(s, URIRef)
    }
    property_uris = datatype_property_uris | object_property_uris

    for term_uri in sorted(class_uris & property_uris):
        errors.append(
            NamingDiagnostic(
                level="error",
                code="term_declared_as_multiple_types",
                message=f"{term_uri} is declared as both a class and a property.",
                term_uri=term_uri,
            )
        )

    for class_uri in sorted(class_uris):
        subject = URIRef(class_uri)
        if graph.value(subject, RDFS.label) is None:
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="class_missing_label",
                    message=f"Class {class_uri} is missing rdfs:label.",
                    term_uri=class_uri,
                )
            )
        if graph.value(subject, RDFS.comment) is None:
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="class_missing_comment",
                    message=f"Class {class_uri} is missing rdfs:comment.",
                    term_uri=class_uri,
                )
            )
        if not _PASCAL_CASE_RE.match(_local_name(class_uri)):
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="class_name_not_pascal_case",
                    message=f"Class {class_uri} is not PascalCase.",
                    term_uri=class_uri,
                )
            )
        # #730: owl:equivalentClass to a *named* class looks like an anchor and is not one.
        # The compiler resolves inherited properties and relationship endpoints through
        # rdfs:subClassOf only (DD-103 rdfs profile; equivalent_classes is never read), so
        # a class anchored this way binds nothing while every check upstream stays green.
        # Blank-node objects (owl:oneOf enumerations, as in IATA OneRecord) are a class
        # *definition*, not an anchor, and are left alone.
        for equivalent in sorted(
            (e for e in graph.objects(subject, OWL.equivalentClass) if isinstance(e, URIRef)),
            key=str,
        ):
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="class_equivalence_not_a_compile_anchor",
                    message=(
                        f"Class {class_uri} declares owl:equivalentClass {equivalent}. The "
                        "compiler does not read owl:equivalentClass: inherited properties and "
                        "relationship endpoints resolve through rdfs:subClassOf only, so this "
                        "class inherits nothing from the equivalent and cannot stand in for it "
                        "as a relationship target (#730, DD-133 §8b). To anchor it, declare "
                        f"rdfs:subClassOf {equivalent} instead, or bind {equivalent} directly "
                        "(DD-144). Keep the equivalence only if it serves downstream cross-model "
                        "querying; it has no effect on binding."
                    ),
                    term_uri=class_uri,
                )
            )

    for property_uri in sorted(property_uris):
        subject = URIRef(property_uri)
        if graph.value(subject, RDFS.label) is None:
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="property_missing_label",
                    message=f"Property {property_uri} is missing rdfs:label.",
                    term_uri=property_uri,
                )
            )
        if graph.value(subject, RDFS.domain) is None:
            comment = graph.value(subject, RDFS.comment)
            is_marked_reusable = comment is not None and str(comment).strip().startswith(
                REUSABLE_NO_DOMAIN_MARKER
            )
            if not is_marked_reusable:
                errors.append(
                    NamingDiagnostic(
                        level="error",
                        code="property_missing_domain",
                        message=f"Property {property_uri} is missing rdfs:domain.",
                        term_uri=property_uri,
                    )
                )
        elif OWL.Thing in set(graph.objects(subject, RDFS.domain)):
            # Same failure family as property_range_owl_thing, opposite direction
            # (DD-133 §7 warned the range case; DD-204/#328 is the domain case): a
            # property whose rdfs:domain resolves to owl:Thing attaches to no class in
            # the semantic index (_class_uris never contains owl:Thing -- it is the
            # OWL spec's implicit universal class, not something any real ontology
            # file declares owl:Class), so it is invisible to the compiler and every
            # projector. Warning, not error: this is the only escape a cross-cutting
            # property currently has, so it must not block a build while that design
            # question is open -- but it must not be silent either.
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="property_domain_owl_thing",
                    message=(
                        f"Property {property_uri} declares rdfs:domain owl:Thing, which "
                        "attaches to no class in the semantic index and is silently invisible "
                        "to the compiler and every projector (issue #328). This is often an "
                        "attempt to model a cross-cutting property with no fixed domain; "
                        "consider schema:domainIncludes naming each consuming class instead, "
                        "which does not require an owl:imports cycle. Otherwise declare the "
                        "real rdfs:domain class."
                    ),
                    term_uri=property_uri,
                )
            )
        # An object property that is *also* declared a datatype property is not a
        # trustworthy "object property" — keep the strict datatype rules for it.
        is_object_property = (
            property_uri in object_property_uris and property_uri not in datatype_property_uris
        )
        declared_range = graph.value(subject, RDFS.range)
        if declared_range is None:
            if is_object_property:
                # DD-133 §7: "A relationships: entry does not require the object property
                # to declare a named rdfs:range." An absent range leaves the range
                # unconstrained and the relationship is validated on its authored
                # target:/on: endpoint alone — the reference-model deferred-relationship
                # shape. compile supports it, so validate must not block it; warn only.
                warnings.append(
                    NamingDiagnostic(
                        level="warning",
                        code="property_missing_range",
                        message=(
                            f"Object property {property_uri} is missing rdfs:range. This is "
                            "tolerated (DD-133 §7): the relationship is validated on its "
                            "authored target:/on: endpoint alone. The reference-model "
                            "deferred-relationship pattern prescribes declaring the range "
                            "against a marked stub class instead of omitting it -- mint the "
                            "target class now, declare it owl:Class, and give it an "
                            "rdfs:comment starting with 'STUB (deferred-relationship):'. "
                            "Declare (or stub) the target class once it exists."
                        ),
                        term_uri=property_uri,
                    )
                )
            else:
                errors.append(
                    NamingDiagnostic(
                        level="error",
                        code="property_missing_range",
                        message=f"Property {property_uri} is missing rdfs:range.",
                        term_uri=property_uri,
                    )
                )
        elif is_object_property and declared_range == OWL.Thing:
            # Worse than omitting it: the compiler's relationship guard accepts a target
            # that is, or descends from, any declared named range, and deliberately keeps
            # owl:Thing out of the ancestor closure it consults (#729, #330). So an omitted
            # range short-circuits and compiles, while owl:Thing is a resolvable named range
            # that never equals -- and is never an ancestor of -- the authored target: class
            # and therefore always fails as safety.relationship-endpoint (DD-133 §7).
            warnings.append(
                NamingDiagnostic(
                    level="warning",
                    code="property_range_owl_thing",
                    message=(
                        f"Object property {property_uri} declares rdfs:range owl:Thing, which "
                        "is worse than omitting rdfs:range entirely. The compiler accepts a "
                        "target: class that is the declared named range or a subclass of it, "
                        "and never treats owl:Thing as an ancestor, so owl:Thing always fails "
                        "as safety.relationship-endpoint, whereas an omitted range leaves the "
                        "range unconstrained and compiles (DD-133 §7). Remove the rdfs:range "
                        "triple, or declare the real target class."
                    ),
                    term_uri=property_uri,
                )
            )
        if not _CAMEL_CASE_RE.match(_local_name(property_uri)):
            errors.append(
                NamingDiagnostic(
                    level="error",
                    code="property_name_not_camel_case",
                    message=f"Property {property_uri} is not camelCase.",
                    term_uri=property_uri,
                )
            )

    if temporal_quartet_synonym_rule is not None:
        _check_temporal_quartet_synonyms(
            graph, datatype_property_uris, temporal_quartet_synonym_rule, warnings
        )

    # Phase D authoring-quality lints (issues #474, #475).
    _check_alt_label_whitespace(graph, warnings)
    _check_range_subsumption(graph, warnings)
    _check_hash_in_triple_quoted(ontology_content, warnings)
    _check_source_system_names_in_comments(graph, warnings, source_system_names)

    return {
        "passed": len(errors) == 0,
        "errors": [e.to_dict() for e in errors],
        "warnings": [w.to_dict() for w in warnings],
    }


def validate_managed_imports(
    ontology_file: Path,
    *,
    domain: str | None = None,
    module_context: ReferenceModuleContext | None = None,
    modes_served: list[str] | None = None,
) -> list[ModuleDiagnostic]:
    """Validate configured and authored managed imports."""
    graph = Graph()
    graph.parse(
        ontology_file,
        format="turtle" if ontology_file.suffix == ".ttl" else "xml",
    )
    resolved_domain = domain or ontology_file.stem
    plan = build_managed_import_plan(
        domain=resolved_domain,
        context=module_context,
        ontology_graph=graph,
        modes_served=modes_served,
    )
    return list(plan.diagnostics)


@dataclass(frozen=True)
class LifecycleStateProposal:
    """A computed, non-writing suggestion of the DD-080 lifecycle boundary that
    a validation run's results evidence.

    This is informational only. ``run_validation`` never mutates
    ``.kairos-state/`` — writing versioned lifecycle evidence (e.g.
    ``design-validation.json``) remains exclusively the domain of the
    interactive skills / ``kairos-flow`` orchestrator (see DD-080). A caller
    that wants to persist this suggestion as evidence must do so itself; the
    validator performs no filesystem side effects beyond the explicit
    JSON/Markdown report paths it is asked to write.
    """

    suggested_state: str
    achieved: bool
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation."""
        return {
            "suggested_state": self.suggested_state,
            "achieved": self.achieved,
            "reason": self.reason,
        }


def propose_lifecycle_state(
    results: dict,
    *,
    do_syntax: bool,
    do_shacl: bool,
) -> LifecycleStateProposal:
    """Compute a non-writing DD-080 lifecycle-state suggestion from *results*.

    Pure function: reads only the in-memory ``results`` dict produced by
    ``run_validation`` and performs no I/O. It never reads or writes
    ``.kairos-state/`` — see ``LifecycleStateProposal`` for why.
    """
    total_failed = (
        results["syntax"]["failed"]
        + results.get("naming", {}).get("failed", 0)
        + results["imports"]["failed"]
        + results["shacl"]["failed"]
        + results["consistency"]["failed"]
        + results.get("decisions", {}).get("failed", 0)
        + results.get("integrity", {}).get("failed", 0)
    )
    if total_failed:
        return LifecycleStateProposal(
            suggested_state="design-valid",
            achieved=False,
            reason=(
                f"{total_failed} finding(s) failed; syntax/import/SHACL/consistency "
                "checks must pass before design-valid evidence can be claimed."
            ),
        )
    if not (do_syntax and do_shacl):
        return LifecycleStateProposal(
            suggested_state="design-valid",
            achieved=False,
            reason=(
                "Run with --all (or --syntax --shacl together) to produce evidence "
                "covering the design-valid boundary; this run only covers a subset."
            ),
        )
    return LifecycleStateProposal(
        suggested_state="design-valid",
        achieved=True,
        reason=(
            "Syntax and SHACL checks passed with no consistency failures. To have "
            "kairos-flow recognize this boundary, record versioned evidence under "
            ".kairos-state/reports/design-validation.json yourself — this suggestion "
            "does not write that file."
        ),
    )


def _finding_sort_key(error: object) -> str:
    """Return a stable sort key for a findings entry (dict or plain string)."""
    if isinstance(error, dict):
        return json.dumps(error, sort_keys=True, default=str)
    return str(error)


def render_validation_markdown(
    results: dict,
    *,
    toolkit_version: str,
    ontologies_path: Path,
    shapes_path: Path,
    catalog_path: Optional[Path],
    ref_models_dir: Optional[Path],
    accelerator: Optional[str],
    do_syntax: bool,
    do_shacl: bool,
    do_consistency: bool,
    degraded: bool,
    ontology_files: list[Path],
    state_proposal: Optional[LifecycleStateProposal] = None,
    repo_root: Optional[Path] = None,
) -> str:
    """Render a deterministic Markdown validation report.

    Includes the toolkit version, the effective command options, catalog and
    accelerator, the scope of scanned files, and the findings — all derived only
    from the passed-in values, so identical input always renders byte-identical
    Markdown regardless of dict/glob iteration order or wall-clock time.

    *repo_root*, when given, renders every path repo-relative with forward slashes --
    the same treatment #822 gave ``validation-report.json``. The Markdown sibling kept
    the absolute paths, so a hub tracking it still saw the file rewrite on every other
    checkout and still leaked the developer's filesystem layout when pasted.
    """

    def _shown(path: object) -> str:
        if not isinstance(path, Path) or repo_root is None:
            return str(path)
        try:
            return path.resolve().relative_to(Path(repo_root).resolve()).as_posix()
        except ValueError:
            return str(path)
    lines: list[str] = []
    lines.append("# Kairos Ontology Validation Report")
    lines.append("")
    lines.append(f"- **Toolkit version:** {toolkit_version}")
    lines.append(f"- **Catalog:** {_shown(catalog_path) if catalog_path else '_none resolved_'}")
    lines.append(f"- **Accelerator:** {accelerator if accelerator else '_none_'}")
    lines.append("")
    lines.append("## Effective command options")
    lines.append("")
    lines.append("| Option | Value |")
    lines.append("|--------|-------|")
    options: list[tuple[str, object]] = [
        ("ontologies", _shown(ontologies_path)),
        ("shapes", _shown(shapes_path)),
        ("catalog", _shown(catalog_path) if catalog_path else "_(auto-detect)_"),
        ("ref-models", _shown(ref_models_dir) if ref_models_dir else "_(auto-detect)_"),
        ("accelerator", accelerator or "_(none)_"),
        ("syntax", do_syntax),
        ("shacl", do_shacl),
        ("consistency", do_consistency),
        ("degraded", degraded),
    ]
    for name, value in options:
        lines.append(f"| `{name}` | {value} |")
    lines.append("")
    lines.append("## Scope / files")
    lines.append("")
    sorted_files = sorted(_shown(f) for f in ontology_files)
    if sorted_files:
        for f in sorted_files:
            lines.append(f"- `{f}`")
    else:
        lines.append("_No ontology files found in scope._")
    lines.append("")
    lines.append("## Findings")
    lines.append("")
    sections = ("syntax", "naming", "imports", "shacl", "consistency", "decisions")
    lines.append("| Check | Passed | Failed | Warnings |")
    lines.append("|-------|--------|--------|----------|")
    for section in sections:
        data = results.get(section, {})
        warning_count = len(data.get("warnings") or [])
        lines.append(
            f"| {section} | {data.get('passed', 0)} | {data.get('failed', 0)} | {warning_count} |"
        )
    lines.append("")
    # Warnings are rendered as well as errors — they never feed ``total_failed`` or the
    # exit code, but a finding nobody can see is a finding nobody acts on (e.g. the
    # DD-133 §7 object-property range warnings). Errors first, then warnings; within a
    # kind the section order is fixed and the entries are sorted by ``_finding_sort_key``,
    # so the rendered Markdown stays byte-deterministic (DD-120).
    for kind in ("errors", "warnings"):
        for section in sections:
            findings = results.get(section, {}).get(kind) or []
            if not findings:
                continue
            lines.append(f"### {section.capitalize()} {kind}")
            lines.append("")
            for finding in sorted(findings, key=_finding_sort_key):
                if isinstance(finding, dict):
                    file_ = finding.get("file", "")
                    message = (
                        finding.get("error")
                        or finding.get("message")
                        or finding.get("report")
                        or ""
                    )
                    lines.append(f"- `{file_}`: {message}")
                else:
                    lines.append(f"- {finding}")
            lines.append("")
    if state_proposal is not None:
        lines.append("## Suggested lifecycle state (non-writing signal)")
        lines.append("")
        lines.append(f"- **State:** `{state_proposal.suggested_state}`")
        lines.append(f"- **Achieved:** {state_proposal.achieved}")
        lines.append(f"- **Reason:** {state_proposal.reason}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _first_error_message(section: dict) -> str:
    """Return the first recorded error text of one validation section, if any (#757).

    Sections record errors in slightly different shapes -- a diagnostic ``to_dict()``
    carrying ``message``, a ``{"file", "error"}`` pair from a parse failure, or a bare
    string -- so this reads whichever is present rather than forcing one shape on them.
    """
    for item in section.get("errors", []):
        if isinstance(item, str):
            return item
        if isinstance(item, dict):
            text = item.get("message") or item.get("error")
            if text:
                return str(text)
    return ""


def run_validation(
    ontologies_path: Path,
    shapes_path: Path,
    catalog_path: Path,
    do_syntax: bool,
    do_shacl: bool,
    do_consistency: bool,
    report_path: Optional[Path] = None,
    degraded: bool = False,
    ref_models_dir: Optional[Path] = None,
    accelerator: Optional[str] = None,
    markdown_report_path: Optional[Path] = None,
    decisions_path: Optional[Path] = None,
    gdpr_warnings: int = 0,
    modes_served: Optional[list[str]] = None,
    repo_root: Optional[Path] = None,
    shacl_jobs: Optional[int] = None,
):
    """Run validation pipeline.

    Args:
        ontologies_path: Directory to scan for domain ontology files.
        shapes_path: Directory containing SHACL shape files (optional; skipped
            if it does not exist).
        catalog_path: Optional XML catalog used to resolve ``owl:imports``.
        do_syntax: Run Level 1 syntax validation.
        do_shacl: Run Level 2 SHACL validation.
        do_consistency: Run Level 3 consistency validation.
        report_path: Explicit path to write the JSON results report to. The
            parent directory is created if missing. When omitted (the
            default), no report file is written — this keeps the contract
            explicit for direct library callers instead of silently guessing
            a location relative to the process's current working directory.
            CLI callers should always pass
            ``<repo>/ontology-hub-publish/validation-report.json``.
        repo_root: Optional anchor for the ``file`` paths in the report. When given,
            every path is emitted relative to it with forward slashes, so the report is
            comparable across machines and clickable in a pull request. Absolute,
            machine-local paths were embedded before (#822): they leak the developer's
            filesystem layout into an artifact routinely pasted into issues, and a hub
            that tracks the report saw ~130 lines rewrite on every other checkout. Omitted
            by default, which keeps the previous output for direct library callers.
        markdown_report_path: Additive: explicit path to also (or instead) write a
            deterministic Markdown validation report (toolkit version, effective
            command options, catalog, accelerator, scope/files, and findings — see
            ``render_validation_markdown``). Omitted by default, which preserves the
            pre-existing JSON-only report contract exactly.
        decisions_path: Optional OKF decision bundle directory to validate when present.
        gdpr_warnings: Count of unprotected-PII warnings from a GDPR scan that already
            ran earlier in this same ``validate`` invocation (issue #325). Purely
            advisory and does NOT affect the exit code here (see the issue's own framing:
            whether unprotected PII should block is a separate product decision, and this
            fix keeps the GDPR scan non-blocking, matching the toolkit's other
            warning-tolerant advisory checks -- DD-089's silver-sample-audit, the
            NK-coverage-warned-not-enforced precedent). What it DOES change: the final
            summary line below no longer claims a clean bill of health while GDPR
            warnings are open. Defaults to 0 (unchanged behavior) for callers that ran no
            GDPR scan or don't pass it.
    """

    def _report_path(path: Path) -> str:
        """Render *path* for the report: repo-relative and POSIX when we can (#822).

        `.as_posix()` unconditionally, because a `str()` of a relative Windows path still
        differs across platforms and would defeat the cross-machine comparability this
        exists for. Falls back to the absolute path for anything outside the tree, which a
        library caller passing no root also gets.
        """
        if repo_root is None:
            return str(path)
        try:
            return path.resolve().relative_to(Path(repo_root).resolve()).as_posix()
        except ValueError:
            return str(path)


    print("🔍 Kairos Ontology Validation")
    print("=" * 50)

    results = {
        "syntax": {"passed": 0, "failed": 0, "errors": []},
        "naming": {"passed": 0, "failed": 0, "errors": [], "warnings": []},
        "imports": {"passed": 0, "failed": 0, "errors": [], "warnings": []},
        "shacl": {"passed": 0, "failed": 0, "errors": []},
        "consistency": {"passed": 0, "failed": 0, "errors": []},
        "decisions": {"passed": 0, "failed": 0, "errors": [], "warnings": []},
        "integrity": {"passed": 0, "failed": 0, "errors": [], "warnings": []},
    }

    # Find all ontology files. Sorted for deterministic iteration/reporting order
    # (glob() order is filesystem-dependent), which the Markdown report relies on.
    ontology_files = list(ontologies_path.glob("**/*.ttl")) + list(ontologies_path.glob("**/*.rdf"))
    # Skip non-domain files: silver-ext annotations, _master imports, etc.
    ontology_files = sorted((f for f in ontology_files if _is_domain_ontology(f)), key=str)

    print(f"\nFound {len(ontology_files)} ontology files\n")

    results["ontology_files_found"] = len(ontology_files)
    if not ontology_files:
        print("  (no domain ontology files under model/ontologies — nothing to validate)\n")

    # _master.ttl import-sync check (issue #393): a cheap, purely structural check
    # that a domain fully authored, cataloged, bound, and otherwise valid can still
    # be unreachable from the hub's single ontology entry point if _master.ttl never
    # imports it. Deliberately unconditional -- unlike the managed-import preflight
    # below, this does not depend on --shacl/--consistency, and it reuses the
    # existing imports/warnings bucket so it flows through every counting/printing/
    # markdown-rendering path with zero new rendering code.
    master_path = ontologies_path / "_master.ttl"
    if not master_path.is_file():
        results["imports"]["warnings"].append(
            {
                "message": (
                    "_master.ttl not found — domain ontologies are not unified "
                    "under a master graph."
                )
            }
        )
    else:
        try:
            active_master_imports = {
                iri.rstrip("/") for iri in list_active_master_imports(master_path)
            }
        except Exception as exc:  # defensive: a malformed _master.ttl must never crash validate
            active_master_imports = None
            results["imports"]["warnings"].append(
                {
                    "file": _report_path(master_path),
                    "message": f"_master.ttl could not be read for the import-sync check: {exc}",
                }
            )
        if active_master_imports is not None:
            for ontology_file in ontology_files:
                try:
                    declared_iri = _declared_ontology_iri(ontology_file)
                except Exception:
                    continue  # syntax errors are already reported by Level 1 below
                if not declared_iri:
                    continue
                if declared_iri.rstrip("/") not in active_master_imports:
                    results["imports"]["warnings"].append(
                        {
                            "file": _report_path(ontology_file),
                            "message": (
                                f"_master.ttl does not import {ontology_file.stem} "
                                f"({declared_iri}) — run "
                                f'"kairos-ontology init --domain {ontology_file.stem}" to add '
                                f'it, or add "owl:imports <{declared_iri}>" manually.'
                            ),
                        }
                    )

    # Semantic import preflight is separate from syntax parsing. It catches
    # externally used governed terms whose required owl:imports edge is absent;
    # the canonical loader cannot discover an import edge that was never authored.
    #
    # Deliberately mode-independent (issue #426, DD-155), like the _master.ttl
    # check above: this is static rdflib parsing, not SHACL/consistency work, and
    # gating it on --shacl/--consistency let a domain missing its managed imports
    # sail through Gate 5's inner-loop `validate --syntax` with four green gates.
    # The only remaining gate is resolvability: when reference models cannot be
    # resolved (no ref-models checkout, or no accelerator module config — every
    # case where `build_reference_module_context` returns None), there is nothing
    # to check, so the parse pre-pass, the section header, and the per-file loop
    # are all skipped — a run on a hub without reference models keeps
    # byte-identical output. Knowingly accepted: on a misconfigured
    # refmodels-present hub, catalog/module infrastructure errors (e.g.
    # module_unresolved) now fail `--syntax` runs too.
    module_context: ReferenceModuleContext | None = None
    if ref_models_dir is not None and Path(ref_models_dir).is_dir():
        imported_ontology_iris: set[str] = set()
        for ontology_file in ontology_files:
            try:
                scope_graph = Graph().parse(ontology_file)
            except Exception:  # syntax diagnostics below retain ownership of parse failures
                continue
            imported_ontology_iris.update(
                str(imported) for imported in scope_graph.objects(predicate=OWL.imports)
            )
        module_context = build_reference_module_context(
            ref_models_dir,
            catalog_path=catalog_path,
            accelerator=accelerator,
            requested_domains=(path.stem for path in ontology_files),
            imported_ontology_iris=imported_ontology_iris,
        )
    if module_context is not None:
        print("🔗 Managed Import Completeness")
        print("-" * 50)
        for ontology_file in ontology_files:
            try:
                diagnostics = validate_managed_imports(
                    ontology_file,
                    domain=ontology_file.stem,
                    module_context=module_context,
                    modes_served=modes_served,
                )
            except Exception as exc:  # noqa: BLE001
                results["imports"]["failed"] += 1
                results["imports"]["errors"].append({"file": _report_path(ontology_file), "error": str(exc)})
                print(f"  ✗ {ontology_file.name}: {exc}")
                continue

            errors = [item for item in diagnostics if item.level == "error"]
            warnings = [item for item in diagnostics if item.level != "error"]
            hard_errors = [item for item in errors if item.code != "missing_managed_import"]
            degradable_errors = [item for item in errors if item.code == "missing_managed_import"]
            results["imports"]["warnings"].extend(
                {"file": _report_path(ontology_file), **item.to_dict()} for item in warnings
            )
            if hard_errors or (degradable_errors and not degraded):
                results["imports"]["failed"] += 1
                results["imports"]["errors"].extend(
                    {"file": _report_path(ontology_file), **item.to_dict()} for item in errors
                )
                print(f"  ✗ {ontology_file.name}: {len(errors)} missing/invalid import(s)")
                for item in errors:
                    print(f"    {item.message}")
            else:
                results["imports"]["passed"] += 1
                if degradable_errors:
                    results["imports"]["warnings"].extend(
                        {"file": _report_path(ontology_file), **item.to_dict()} for item in degradable_errors
                    )
                    print(
                        f"  ⚠ {ontology_file.name}: degraded mode accepted "
                        f"{len(degradable_errors)} import error(s)"
                    )
                else:
                    print(f"  ✓ {ontology_file.name}")
            for item in warnings:
                print(f"    ⚠ {item.message}")
        imports_warning_count = len(results["imports"]["warnings"])
        imports_warnings_suffix = (
            f", Warnings: {imports_warning_count}" if imports_warning_count else ""
        )
        # #757: same footer shape as the decision-log section, so a failed import check
        # is visible at the section boundary and not only in the per-file lines above.
        print(
            f"\n  Imports — Passed: {results['imports']['passed']}, "
            f"Failed: {results['imports']['failed']}{imports_warnings_suffix}"
        )
        print()

    # Hub-wide ontology integrity (DD-163). Every check above reads one
    # file at a time, which is precisely why cross-domain concept duplication survived
    # a full 21-domain autopilot run and surfaced only as a dbt duplicate-model build
    # failure two stages later. This pass reads the hub as a whole.
    # Staged business evidence nothing consumed (DD-233). This is a hard stop on
    # purpose: source schemas the pipeline can re-read at will, but the client's own
    # documents and their Power BI models are the two inputs only a human can supply,
    # and a hub modelled without them is modelled from column names. Silence here
    # reads identically whether the client sent nothing or sent thirty documents to a
    # directory no command looks in.
    #
    # Deliberately outside the `if ontology_files:` block (#903): it reads `.import/` and
    # nothing else, and a hub with no domain ontology yet is exactly the one that most
    # needs telling -- the gate exists to stop modelling from column names alone.
    from .import_evidence import audit_import_evidence

    hub_dir = ontologies_path.parent.parent
    evidence_report = audit_import_evidence(hub_dir.parent, hub_dir)
    results["integrity"]["import_evidence"] = evidence_report.to_dict()
    if evidence_report.findings:
        print("📥 Staged business evidence")
        print("-" * 50)
        if degraded:
            results["integrity"]["warnings"].extend(
                item.to_dict() for item in evidence_report.findings
            )
            print(
                f"  ⚠ degraded mode accepted {len(evidence_report.findings)} "
                "unused evidence item(s)"
            )
        else:
            results["integrity"]["failed"] += len(evidence_report.findings)
            results["integrity"]["errors"].extend(
                item.to_dict() for item in evidence_report.findings
            )
            shown = evidence_report.findings[:10]
            for item in shown:
                print(f"  ✗ [{item.kind}] {item.path}: {item.detail}")
            remaining = len(evidence_report.findings) - len(shown)
            if remaining:
                print(f"    … and {remaining} more")
            for remediation in dict.fromkeys(i.remediation for i in shown):
                print(f"    ↪ {remediation}")
        print()

    if ontology_files:
        from .ontology_integrity import audit_ontology_integrity

        data_domains: dict = {}
        if ref_models_dir is not None and accelerator:
            try:
                from .analyse_sources import load_data_domains

                data_domains = load_data_domains(Path(ref_models_dir), accelerator=accelerator)
            except Exception:  # noqa: BLE001 - a broken blueprint must not crash validate
                data_domains = {}

        integrity_report = audit_ontology_integrity(
            ontologies_dir=ontologies_path,
            data_domains=data_domains,
            catalog_path=catalog_path,
            domains=sorted({path.stem for path in ontology_files}),
        )
        results["integrity"]["report"] = integrity_report.to_dict()

        print("🧩 Ontology Integrity (hub-wide)")
        print("-" * 50)
        from .ontology_integrity import NON_DEGRADABLE_CODES

        integrity_warnings = integrity_report.warnings
        results["integrity"]["warnings"].extend(item.to_dict() for item in integrity_warnings)

        # --degraded is scoped, not blanket: a hub cannot edit the accelerator pack, so a
        # blueprint-boundary divergence is degradable, while a cross-domain redeclaration
        # (a real build break) and a file contradicting its own header are not.
        hard_errors = [
            item for item in integrity_report.errors if item.code in NON_DEGRADABLE_CODES
        ]
        soft_errors = [
            item for item in integrity_report.errors if item.code not in NON_DEGRADABLE_CODES
        ]
        blocking = hard_errors + ([] if degraded else soft_errors)

        if blocking:
            results["integrity"]["failed"] += len(blocking)
            results["integrity"]["errors"].extend(item.to_dict() for item in blocking)
            for item in blocking:
                print(f"  ✗ [{item.domain}] {item.message}")
                print(f"    ↪ {item.remediation}")
            if degraded and hard_errors:
                print(
                    f"  ℹ --degraded does not clear {len(hard_errors)} of these; "
                    "they are correctness failures, not policy divergence."
                )
        if degraded and soft_errors:
            results["integrity"]["warnings"].extend(item.to_dict() for item in soft_errors)
            print(f"  ⚠ degraded mode accepted {len(soft_errors)} boundary divergence(s)")
        if not blocking:
            results["integrity"]["passed"] += 1
            print("  ✓ no cross-domain or boundary violations")

        for item in integrity_warnings:
            print(f"  ⚠ [{item.domain}] {item.message}")
        for notice in integrity_report.notices:
            print(f"  ℹ {notice}")

        # DD-241: relationship cardinality is declared in OWL; a SHACL count on an object
        # property duplicates, contradicts or hides it. Warnings, never the exit code.
        from .cardinality_audit import audit_shacl_cardinality, hand_authored_shapes

        parsed_shapes: list[tuple[str, Graph]] = []
        for shapes_file in hand_authored_shapes(shapes_path):
            try:
                parsed_shapes.append(
                    (
                        shapes_file.name.removesuffix(".shacl.ttl"),
                        Graph().parse(shapes_file, format="turtle"),
                    )
                )
            except Exception:  # noqa: BLE001 - a shapes file that does not parse is Level 2's
                continue
        cardinality_warnings = audit_shacl_cardinality(ontology_files, parsed_shapes, catalog_path)
        results["integrity"]["warnings"].extend(item.to_dict() for item in cardinality_warnings)
        for item in cardinality_warnings:
            print(f"  ⚠ [{item.domain}] {item.code}: {item.message}")

        scores = integrity_report.scores()
        print(
            "\n  Fit scores — "
            + ", ".join(f"{name}: {value:.0%}" for name, value in sorted(scores.items()))
        )
        print()

        # Source-table disposition (DD-164). The blueprint deliberately
        # scopes which domains exist, so homeless source tables are expected — what is
        # not acceptable is disposing of them silently, in either direction (dropped as
        # "no canonical home", or force-fitted by minting a local class).
        from .source_disposition import audit_source_dispositions

        disposition_report = audit_source_dispositions(hub_root=ontologies_path.parent.parent)
        results["integrity"]["source_dispositions"] = disposition_report.to_dict()
        if disposition_report.tables_total:
            print("🗂  Source-table dispositions")
            print("-" * 50)
            disposition_errors = disposition_report.errors
            results["integrity"]["warnings"].extend(
                item.to_dict() for item in disposition_report.warnings
            )
            if disposition_errors and not degraded:
                results["integrity"]["failed"] += len(disposition_errors)
                results["integrity"]["errors"].extend(
                    item.to_dict() for item in disposition_errors
                )
                for item in disposition_errors:
                    print(f"  ✗ {item.message}")
                print(f"    ↪ {disposition_errors[0].remediation}")
            elif disposition_errors:
                results["integrity"]["warnings"].extend(
                    item.to_dict() for item in disposition_errors
                )
                print(
                    f"  ⚠ degraded mode accepted {len(disposition_errors)} undecided table(s)"
                )
            else:
                print("  ✓ every source table is bound or explicitly disposed")
            for item in disposition_report.warnings:
                print(f"  ⚠ {item.message}")
            print(
                f"\n  Decision coverage: {disposition_report.coverage():.0%} "
                f"({disposition_report.tables_bound} bound, "
                f"{disposition_report.tables_disposed} disposed, "
                f"{disposition_report.tables_undecided} undecided "
                f"of {disposition_report.tables_total})"
            )
            print()

        # Class-level disposition (DD-231): the class-side sibling of DD-164. An owl:Class
        # no binding targets never enters the plan -- correct as compile behaviour -- but
        # "deliberately unbound, because X" had nowhere to live. A warning until the hub
        # creates the ledger, so no existing hub goes red on upgrade; an error afterwards,
        # degradable exactly like DD-164. A ledger that cannot be parsed is itself the
        # error, never read as empty.
        from .class_disposition import ClassDispositionError, audit_class_dispositions

        class_report = None
        try:
            class_report = audit_class_dispositions(hub_root=ontologies_path.parent.parent)
        except ClassDispositionError as exc:
            results["integrity"]["failed"] += 1
            results["integrity"]["errors"].append(
                {"code": "class-disposition.malformed-ledger", "message": str(exc)}
            )
            print("🧾 Class dispositions")
            print("-" * 50)
            print(f"  ✗ {exc}")
            print()
        if class_report is not None:
            results["integrity"]["class_dispositions"] = class_report.to_dict()
        if class_report is not None and class_report.classes_total:
            print("🧾 Class dispositions")
            print("-" * 50)
            class_errors = class_report.errors
            results["integrity"]["warnings"].extend(
                item.to_dict() for item in class_report.warnings
            )
            if class_errors and not degraded:
                results["integrity"]["failed"] += len(class_errors)
                results["integrity"]["errors"].extend(item.to_dict() for item in class_errors)
                for item in class_errors:
                    print(f"  ✗ {item.message}")
                print(f"    ↪ {class_errors[0].remediation}")
            elif class_errors:
                results["integrity"]["warnings"].extend(item.to_dict() for item in class_errors)
                print(f"  ⚠ degraded mode accepted {len(class_errors)} undecided class(es)")
            elif class_report.classes_undecided:
                print(
                    f"  ⚠ {class_report.classes_undecided} class(es) neither bound nor "
                    "explicitly disposed (warnings until the hub adopts the ledger)"
                )
            else:
                print("  ✓ every hub class is bound or explicitly disposed")
            shown = 0
            for item in class_report.warnings:
                if shown == 10:
                    print(f"  ⚠ ... and {len(class_report.warnings) - shown} more")
                    break
                print(f"  ⚠ {item.message}")
                shown += 1
            for notice in class_report.notices:
                print(f"  ℹ {notice}")
            print(
                f"\n  Decision coverage: {class_report.coverage():.0%} "
                f"({class_report.classes_bound} bound, "
                f"{class_report.classes_disposed} disposed, "
                f"{class_report.classes_undecided} undecided "
                f"of {class_report.classes_total})"
            )
            print()

        # A property a Power BI model uses by name that no binding populates (#942). The
        # imported model says what the hub's consumers need; a declared-but-unbound
        # property it names is a report that cannot be built. Warnings: a name match.
        from .bi_demand import unbound_demanded_properties

        unbound_demand = unbound_demanded_properties(ontologies_path.parent.parent)
        if unbound_demand:
            print("📊 Power BI demand")
            print("-" * 50)
            results["integrity"]["warnings"].extend(item.to_dict() for item in unbound_demand)
            for item in unbound_demand:
                print(f"  ⚠ {item.message}")
            print()

        # Cross-domain join keys (#934). `compile` checks an externalReference key only
        # against the parent's Silver contract, which most hubs never author, so it could
        # not tell a join on a column the parent never emits from a correct one. Here the
        # whole hub is in view: check the key against what the parent's binding derives.
        # Warnings, because a contract can pin names a binding alone does not show.
        from .external_reference_audit import audit_external_references

        reference_report = audit_external_references(ontologies_path.parent.parent)
        results["integrity"]["external_references"] = reference_report.to_dict()
        if reference_report.findings:
            print("🔗 Cross-domain join keys")
            print("-" * 50)
            results["integrity"]["warnings"].extend(
                item.to_dict() for item in reference_report.findings
            )
            for item in reference_report.findings:
                print(f"  ⚠ {item.message}")
            print()

        # Unmapped real signal (DD-169). A HARD stop, not degradable: alignment is the
        # first stage that can say "this column holds business data the canonical model
        # has nowhere to put", and entity binding is where that becomes permanent — a
        # binding either maps a column or silently leaves it behind, and afterwards the
        # omission is indistinguishable from a finished mapping. Deciding is cheap here
        # and expensive later, so the gate sits before binding rather than after.
        from .alignment_report import GAP_RESOLUTIONS, undecided_gap_columns

        undecided_columns = undecided_gap_columns(
            ontologies_path.parent.parent, domains=sorted({p.stem for p in ontology_files})
        )
        if undecided_columns:
            results["integrity"]["failed"] += len(undecided_columns)
            results["integrity"]["errors"].extend(
                {
                    "code": "alignment.undecided-gap-column",
                    "message": (
                        f"{c.system}.{c.table}.{c.column} ({c.data_type}) carries real "
                        f"signal with no canonical home [{c.reason}]"
                        + (f"; {c.read_by_note()}" if c.read_by else "")
                    ),
                }
                for c in undecided_columns
            )
            print("🕳  Unmapped source signal")
            print("-" * 50)
            print(
                f"  ✗ {len(undecided_columns)} source column(s) carry real business data "
                "with no home in the domain model, and no recorded decision."
            )
            by_table: dict[str, int] = {}
            for column in undecided_columns:
                key = f"{column.system}.{column.table}"
                by_table[key] = by_table.get(key, 0) + 1
            for table, count in sorted(by_table.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
                print(f"     {table}: {count} column(s)")
            print("\n  Resolve each by one of:")
            for resolution in GAP_RESOLUTIONS:
                print(f"     - {resolution}")
            print(
                "\n  Full list: kairos-ontology alignment-report --format json "
                "('undecided_columns'; the 'Columns needing a decision' table in the "
                "markdown form lists the same)"
            )
            print(
                "  This is not degradable: --degraded is for policy divergence, and an "
                "unmapped business signal is a modelling decision nobody has made yet."
            )
            print()

    if decisions_path is not None and Path(decisions_path).is_dir():
        from .decision_records import validate_decision_bundle

        dres = validate_decision_bundle(Path(decisions_path))
        results["decisions"]["errors"].extend(d.to_dict() for d in dres.errors)
        results["decisions"]["warnings"].extend(d.to_dict() for d in dres.warnings)
        results["decisions"]["failed"] = len(dres.errors)
        results["decisions"]["passed"] = len(
            [r for r in dres.records if not any(e.file == r.path.name for e in dres.errors)]
        )

        print("🗒️  Decision Log")
        print("-" * 50)
        record_names = {record.path.name for record in dres.records}
        if not dres.records and not dres.errors and not dres.warnings:
            print("  ✓ No decision records found")
        for record in dres.records:
            record_errors = [error for error in dres.errors if error.file == record.path.name]
            record_warnings = [
                warning for warning in dres.warnings if warning.file == record.path.name
            ]
            if record_errors:
                print(f"  ✗ {record.path.name}: {len(record_errors)} error(s)")
                for error in record_errors:
                    print(f"    {error.message}")
            else:
                print(f"  ✓ {record.path.name}")
            for warning in record_warnings:
                print(f"    ⚠ {warning.message}")
        for error in dres.errors:
            if error.file not in record_names:
                print(f"  ✗ {error.file}: {error.message}")
        for warning in dres.warnings:
            if warning.file not in record_names:
                print(f"  ⚠ {warning.file}: {warning.message}")
        decisions_warning_count = len(results["decisions"]["warnings"])
        decisions_warnings_suffix = (
            f", Warnings: {decisions_warning_count}" if decisions_warning_count else ""
        )
        print(
            f"\n  Passed: {results['decisions']['passed']}, "
            f"Failed: {results['decisions']['failed']}{decisions_warnings_suffix}\n"
        )

    # Level 1: Syntax Validation
    if do_syntax:
        print("📋 Level 1: Syntax Validation")
        print("-" * 50)
        # Issue #364: best-effort, opt-in by resolvability -- None (no ref-models
        # checkout resolvable) skips the temporal-quartet synonym-ban check entirely,
        # it is never required for validate to run.
        temporal_quartet_synonym_rule = _load_temporal_quartet_synonym_rule(ref_models_dir)
        # #501: let the hub name its own source systems; None keeps the vendor defaults.
        hub_source_system_names = load_hub_source_system_names(ontologies_path)
        if hub_source_system_names is None:
            # Unconfigured: union the generic vendor defaults with the systems this hub
            # demonstrably imported. Without this the check can only catch vendors a
            # generic list happens to name, and never the hub's own ("Qargo", "Qlik") --
            # which are exactly the names that leak into canonical comments.
            discovered = discover_hub_source_system_names(ontologies_path)
            if discovered:
                hub_source_system_names = tuple(
                    sorted({*_DEFAULT_SOURCE_SYSTEM_NAMES, *discovered})
                )
        for ontology_file in ontology_files:
            try:
                g = Graph()
                g.parse(ontology_file, format="turtle" if ontology_file.suffix == ".ttl" else "xml")
                results["syntax"]["passed"] += 1
                print(f"  ✓ {ontology_file.name}")
            except Exception as e:
                results["syntax"]["failed"] += 1
                results["syntax"]["errors"].append({"file": _report_path(ontology_file), "error": str(e)})
                print(f"  ✗ {ontology_file.name}: {e}")
                continue

            naming_result = validate_naming_conventions(
                ontology_file.read_text(encoding="utf-8"),
                temporal_quartet_synonym_rule=temporal_quartet_synonym_rule,
                source_system_names=hub_source_system_names,
            )
            if naming_result["errors"]:
                results["naming"]["failed"] += 1
                results["naming"]["errors"].extend(
                    {"file": _report_path(ontology_file), **e} for e in naming_result["errors"]
                )
                print(
                    f"    ✗ {len(naming_result['errors'])} naming/annotation error(s) "
                    f"in {ontology_file.name}"
                )
            else:
                results["naming"]["passed"] += 1
            results["naming"]["warnings"].extend(
                {"file": _report_path(ontology_file), **w} for w in naming_result["warnings"]
            )

        print(f"\n  Passed: {results['syntax']['passed']}, Failed: {results['syntax']['failed']}\n")
        naming_warning_count = len(results["naming"]["warnings"])
        naming_warnings_suffix = (
            f", Warnings: {naming_warning_count}" if naming_warning_count else ""
        )
        print(
            f"  Naming/annotation — Passed: {results['naming']['passed']}, "
            f"Failed: {results['naming']['failed']}{naming_warnings_suffix}\n"
        )
        # Mirror render_validation_markdown's per-section warning rendering (rc22): a
        # warning nobody sees on the console is a warning nobody acts on, and the JSON/
        # Markdown reports already surface these (issue #332).
        if naming_warning_count:
            print("  Naming/annotation warnings:")
            for w in results["naming"]["warnings"]:
                file_ = w.get("file", "")
                message = w.get("message", "")
                print(f"    ⚠ {file_}: {message}")
            print()

    # Level 2: SHACL Validation
    if do_shacl and shapes_path.exists():
        print("📐 Level 2: SHACL Validation")
        print("-" * 50)

        # Load all shapes
        shapes_graph = Graph()
        for shape_file in shapes_path.glob("**/*.shacl.ttl"):
            shapes_graph.parse(shape_file, format="turtle")

        workers = _shacl_worker_count(len(ontology_files), shacl_jobs)
        if workers > 1:
            # Said up front because the per-domain lines can only be printed once every
            # worker has reported: this is the longest phase, and silence with no
            # explanation reads as a hang.
            print(f"  validating {len(ontology_files)} domain(s) across {workers} workers…")
        outcomes = _run_shacl_validations(
            ontology_files,
            shapes_graph.serialize(format="turtle"),
            catalog_path,
            degraded,
            shacl_jobs,
        )

        for ontology_file, outcome in zip(ontology_files, outcomes):
            if outcome.error is not None:
                results["shacl"]["failed"] += 1
                results["shacl"]["errors"].append(
                    {"file": _report_path(ontology_file), "error": outcome.error}
                )
                print(f"  ✗ {ontology_file.name}: {outcome.error}")
            elif outcome.conforms:
                results["shacl"]["passed"] += 1
                results["shacl"].setdefault("semantic_context", {})[_report_path(ontology_file)] = {
                    "profile": outcome.profile,
                    "closure_hash": outcome.closure_hash,
                    "import_complete": outcome.import_complete,
                }
                print(f"  ✓ {ontology_file.name}")
            else:
                results["shacl"]["failed"] += 1
                results["shacl"]["errors"].append(
                    {"file": _report_path(ontology_file), "report": outcome.report_text}
                )
                print(f"  ✗ {ontology_file.name}")
                print(f"    {outcome.report_text}")

        print(f"\n  Passed: {results['shacl']['passed']}, Failed: {results['shacl']['failed']}\n")

    # Level 3: Consistency Validation (SPARQL queries)
    if do_consistency:
        print("🔗 Level 3: Consistency Validation")
        print("-" * 50)
        # TODO: Implement naturalKey completeness check once the validator
        # loads extension files (silver-ext.ttl). Currently, naturalKey
        # annotations may live in extensions rather than the domain ontology,
        # so checking here would produce false positives. The dbt projector
        # already emits warnings for missing naturalKey at projection time
        # (when the merged graph is available).
        print("  (Custom SPARQL queries for consistency checks)")
        print("  Not implemented yet - future enhancement\n")

    # Save results (explicit destination only — see report_path docstring above)
    # Non-writing lifecycle-state suggestion (typed, DD-080): computed here purely
    # from in-memory `results`; never persisted to `.kairos-state/` by this function.
    state_proposal = propose_lifecycle_state(results, do_syntax=do_syntax, do_shacl=do_shacl)
    results["state_proposal"] = state_proposal.to_dict()

    if report_path is not None:
        report_path = Path(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"📄 Results saved to {report_path}")

    if markdown_report_path is not None:
        from kairos_ontology import __version__ as _toolkit_version

        markdown_report_path = Path(markdown_report_path)
        markdown_report_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_report_path.write_text(
            render_validation_markdown(
                results,
                toolkit_version=_toolkit_version,
                ontologies_path=ontologies_path,
                shapes_path=shapes_path,
                catalog_path=catalog_path,
                ref_models_dir=ref_models_dir,
                accelerator=accelerator,
                do_syntax=do_syntax,
                do_shacl=do_shacl,
                do_consistency=do_consistency,
                degraded=degraded,
                ontology_files=ontology_files,
                state_proposal=state_proposal,
                repo_root=repo_root,
            ),
            encoding="utf-8",
        )
        print(f"📄 Markdown report saved to {markdown_report_path}")

    # Exit code
    section_failures = [
        (section, results[section]["failed"])
        for section in ("syntax", "naming", "imports", "shacl", "consistency", "decisions")
    ]
    section_failures.append(("integrity", results.get("integrity", {}).get("failed", 0)))
    total_failed = sum(count for _, count in section_failures)
    # Issue #332: warnings never feed the exit code (unchanged), but the final line
    # must not claim a clean bill of health while ANY section still has open warnings
    # -- naming/imports/decisions (each carries its own `warnings` list, printed with
    # its section above, mirroring render_validation_markdown's per-section rendering)
    # as well as the GDPR scan's warnings (issue #325's precedent for this same
    # qualified-summary pattern, kept verbatim below for compatibility).
    section_warning_count = (
        len(results["naming"]["warnings"])
        + len(results["imports"]["warnings"])
        + len(results["decisions"]["warnings"])
        + len(results.get("integrity", {}).get("warnings", []))
    )
    total_open_warnings = gdpr_warnings + section_warning_count

    if total_failed > 0:
        # #757: name the failing section(s) and quote each one's first error, so the
        # reader is not sent scrolling back through every section to find the one that
        # failed.
        failing = [(section, count) for section, count in section_failures if count]
        by_section = ", ".join(f"{section} {count}" for section, count in failing)
        print(f"\n❌ Validation failed with {total_failed} error(s): {by_section}")
        for section, _ in failing:
            first = _first_error_message(results.get(section, {}))
            if first:
                print(f"   {section}: {first}")
        exit(1)
    elif not ontology_files:
        detail_parts = []
        if gdpr_warnings:
            detail_parts.append(f"{gdpr_warnings} unprotected PII warning(s) from the GDPR scan above")
        if section_warning_count:
            detail_parts.append(f"{section_warning_count} warning(s) in the sections above")
        qualifier = f" (⚠️  {' and '.join(detail_parts)} remain open)" if detail_parts else ""
        print(
            "\n⚠️  No domain ontology files found under model/ontologies — nothing was "
            f"validated{qualifier}."
        )
    elif total_open_warnings:
        # Deliberately non-blocking (exit 0) -- see `gdpr_warnings` docstring above;
        # whether warnings should ever fail the run is a separate product decision
        # this fix does not make.
        detail_parts = []
        if gdpr_warnings:
            detail_parts.append(
                f"{gdpr_warnings} unprotected PII warning(s) from the GDPR scan above"
            )
        if section_warning_count:
            detail_parts.append(f"{section_warning_count} warning(s) in the sections above")
        print(f"\n✅ All validations passed (⚠️  {' and '.join(detail_parts)} remain open)")
    else:
        print("\n✅ All validations passed!")


# ---------------------------------------------------------------------------
# DD-044: Whitelist / mapping mismatch validation
# ---------------------------------------------------------------------------


def validate_whitelist_mapping(
    ontology_path: Path,
    extensions_dir: Path,
    mappings_dir: Optional[Path] = None,
) -> list[dict]:
    """Check for mismatches between silverInclude annotations and SKOS mappings.

    Returns a list of warning dicts with keys: ``class_uri``, ``class_name``,
    ``warning_type`` ("mapped_not_whitelisted" | "whitelisted_not_mapped"),
    and ``message``.
    """
    warnings: list[dict] = []

    # 1. Collect silverInclude'd classes from extension files
    whitelisted: set[str] = set()
    for ext_file in extensions_dir.glob("**/*-silver-ext.ttl"):
        try:
            g = Graph()
            g.parse(ext_file, format="turtle")
            for subj in g.subjects(KAIROS_EXT.silverInclude, None):
                val = g.value(subj, KAIROS_EXT.silverInclude)
                if val is not None and str(val).lower() in ("true", "1"):
                    whitelisted.add(str(subj))
        except Exception:
            pass

    # 2. Collect mapped classes from SKOS mapping files
    mapped: set[str] = set()
    if mappings_dir and mappings_dir.is_dir():
        SKOS_NS = Namespace("http://www.w3.org/2004/02/skos/core#")
        for mapping_file in mappings_dir.glob("*.ttl"):
            try:
                g = Graph()
                g.parse(mapping_file, format="turtle")
                for _s, _p, o in g.triples((None, SKOS_NS.broadMatch, None)):
                    # The object is typically a domain property URI — extract class
                    uri_str = str(o)
                    if "#" in uri_str:
                        mapped.add(uri_str.rsplit("#", 1)[0] + "#")
                    elif "/" in uri_str:
                        mapped.add(uri_str.rsplit("/", 1)[0] + "/")
            except Exception:
                pass

    if not whitelisted and not mapped:
        return warnings

    # 3. Check for mismatches
    for cls_uri in mapped - whitelisted:
        cls_name = cls_uri.split("#")[-1].split("/")[-1] if cls_uri else cls_uri
        warnings.append(
            {
                "class_uri": cls_uri,
                "class_name": cls_name,
                "warning_type": "mapped_not_whitelisted",
                "message": (
                    f"Class {cls_name} has SKOS source mappings but no "
                    f"silverInclude annotation. It will not be projected to silver."
                ),
            }
        )

    for cls_uri in whitelisted - mapped:
        cls_name = cls_uri.split("#")[-1].split("/")[-1] if cls_uri else cls_uri
        warnings.append(
            {
                "class_uri": cls_uri,
                "class_name": cls_name,
                "warning_type": "whitelisted_not_mapped",
                "message": (
                    f"Class {cls_name} has silverInclude but no source mappings. "
                    f"It will produce an empty silver table."
                ),
            }
        )

    return warnings
