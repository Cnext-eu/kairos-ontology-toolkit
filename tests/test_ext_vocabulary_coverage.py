# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Invariant: every kairos-ext annotation read by a projector must be declared.

The vocabulary file ``src/kairos_ontology/scaffold/kairos-ext.ttl`` is the single
source of truth for the ``kairos-ext:`` annotations hub authors may use. If a
projector reads an annotation that the vocabulary does not declare, authors get no
``rdfs:comment`` documentation, no IDE autocompletion, and no SHACL validation for
it. This test guards against that drift (see the extension-vocabulary-review doc,
naming-clarity recommendation 6.4).
"""

import re
from pathlib import Path

import rdflib

REPO_ROOT = Path(__file__).resolve().parent.parent
PROJECTIONS_DIR = REPO_ROOT / "src" / "kairos_ontology" / "core" / "projections"
EXT_TTL = REPO_ROOT / "src" / "kairos_ontology" / "scaffold" / "kairos-ext.ttl"
EXT_NS = "https://kairos.cnext.eu/ext#"

# KAIROS_EXT.term("annotationName")
_TERM_RE = re.compile(r'KAIROS_EXT\.term\(\s*["\']([A-Za-z0-9_]+)["\']\s*\)')
# KAIROS_EXT.annotationName  (direct attribute access; excludes the .term helper)
_ATTR_RE = re.compile(r"KAIROS_EXT\.([A-Za-z_][A-Za-z0-9_]*)")

# DD-106 through DD-115 remove these terms without compatibility readers.
RETIRED_PENDING_TYPED_PROJECTOR_REFACTOR = {
    "clusterBy",
    "gdprSatelliteOf",
    "generateDateDimension",
    "generateTimeIntelligence",
    "goldColumnName",
    "goldDataType",
    "goldExclude",
    "goldInheritanceStrategy",
    "hierarchyLevel",
    "hierarchyName",
    "includeNaturalKeyColumn",
    "incrementalColumn",
    "inlineRefThreshold",
    "olsRestricted",
    "degenerateDimension",
    "partitionBy",
    "rolePlayingAs",
    "silverSourceRef",
}


def _annotations_used_in_projectors() -> dict[str, str]:
    """Map each kairos-ext annotation consumed in a projector to its source file."""
    used: dict[str, str] = {}
    for py_file in PROJECTIONS_DIR.rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        for match in _TERM_RE.finditer(source):
            used[match.group(1)] = py_file.name
        for match in _ATTR_RE.finditer(source):
            name = match.group(1)
            if name != "term":
                used[name] = py_file.name
    return used


def _annotations_declared_in_vocabulary() -> set[str]:
    """Local names of all owl:AnnotationProperty declared in kairos-ext.ttl."""
    graph = rdflib.Graph()
    graph.parse(EXT_TTL, format="turtle")
    owl_annotation = rdflib.URIRef("http://www.w3.org/2002/07/owl#AnnotationProperty")
    rdf_type = rdflib.RDF.type
    declared: set[str] = set()
    for subject in graph.subjects(rdf_type, owl_annotation):
        subject_str = str(subject)
        if subject_str.startswith(EXT_NS):
            declared.add(subject_str[len(EXT_NS) :])
    return declared


def test_vocabulary_parses():
    graph = rdflib.Graph()
    graph.parse(EXT_TTL, format="turtle")
    assert len(graph) > 0


def test_every_consumed_annotation_is_declared():
    used = _annotations_used_in_projectors()
    declared = _annotations_declared_in_vocabulary()
    missing = {
        name: src
        for name, src in used.items()
        if name not in declared and name not in RETIRED_PENDING_TYPED_PROJECTOR_REFACTOR
    }
    assert not missing, (
        "Projectors consume kairos-ext annotations that are not declared in "
        f"kairos-ext.ttl: {missing}. Declare each one (with rdfs:label + "
        "rdfs:comment) so the vocabulary stays the single source of truth."
    )


#: ``EXT.term`` / ``_EXT_NS.term`` -- the typed policy binders (``policy_rdf.EXT``) read
#: classes and properties through this namespace object, which the regexes above miss.
_EXT_NAMESPACE_RE = re.compile(r"\b(?:EXT|_EXT_NS)\.([A-Za-z_][A-Za-z0-9_]*)")
CORE_DIR = REPO_ROOT / "src" / "kairos_ontology" / "core"


def test_every_term_read_through_the_ext_namespace_is_declared():
    graph = rdflib.Graph()
    graph.parse(EXT_TTL, format="turtle")
    declared = {
        str(item)[len(EXT_NS) :] for item in graph.subjects() if str(item).startswith(EXT_NS)
    }
    used: dict[str, str] = {}
    for py_file in CORE_DIR.rglob("*.py"):
        for match in _EXT_NAMESPACE_RE.finditer(py_file.read_text(encoding="utf-8")):
            used.setdefault(match.group(1), py_file.name)
    missing = {
        name: src
        for name, src in used.items()
        if name not in declared and name not in RETIRED_PENDING_TYPED_PROJECTOR_REFACTOR
    }
    assert not missing, f"core reads kairos-ext terms not declared in kairos-ext.ttl: {missing}"


def test_retired_fresh_hub_annotations_are_not_declared():
    declared = _annotations_declared_in_vocabulary()
    assert RETIRED_PENDING_TYPED_PROJECTOR_REFACTOR.isdisjoint(declared)
