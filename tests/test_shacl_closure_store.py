# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""SHACL validation over a loader closure works whatever store the closure uses (#1235).

The loader builds closures on a store that is not context aware (#1225). pyshacl 0.40
wraps its data graph in a ``Dataset`` over the same store, which such a store refuses, so
``validate --all`` failed SHACL for every domain. These tests run the real call site,
``_shacl_validate_one``, over a closure from ``load_ontology``.
"""

from __future__ import annotations

from pathlib import Path

from rdflib import Graph

from kairos_ontology.core import ontology_loader
from kairos_ontology.core.ontology_loader import SemanticProfile, load_ontology
from kairos_ontology.core.validator import _shacl_validate_one

ONTOLOGY = """\
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <https://example.org/ont/sales#> .

<https://example.org/ont/sales> a owl:Ontology .
ex:Party a owl:Class ; rdfs:label "Party" .
ex:Customer a owl:Class ; rdfs:subClassOf ex:Party ; rdfs:label "Customer" .
ex:acme a ex:Customer .
"""

#: Targets ``ex:Party``; ``ex:acme`` is only a ``Party`` through RDFS subclass inference,
#: so a violation proves inference ran.
SHAPES_REQUIRING_A_NAME = """\
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix ex: <https://example.org/ont/sales#> .

ex:PartyShape a sh:NodeShape ;
    sh:targetClass ex:Party ;
    sh:property [ sh:path ex:name ; sh:minCount 1 ] .
"""

SHAPES_REQUIRING_A_LABEL_ON_CLASSES = """\
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

<urn:test:ClassShape> a sh:NodeShape ;
    sh:targetClass owl:Class ;
    sh:property [ sh:path rdfs:label ; sh:minCount 1 ] .
"""


def _write_domain(tmp_path: Path) -> Path:
    path = tmp_path / "sales.ttl"
    path.write_bytes(ONTOLOGY.encode("utf-8"))
    return path


def test_the_closure_store_is_the_one_pyshacl_used_to_reject():
    """Guards the premise: if the loader goes back to a context-aware store, this test
    has nothing left to prove and should be revisited, not silently kept."""
    assert ontology_loader.CLOSURE_GRAPH_STORE == "SimpleMemory"


def test_a_conforming_domain_passes(tmp_path: Path):
    outcome = _shacl_validate_one(
        str(_write_domain(tmp_path)), SHAPES_REQUIRING_A_LABEL_ON_CLASSES, None, False
    )
    assert outcome.error is None
    assert outcome.conforms is True


def test_a_violation_found_through_rdfs_inference_is_reported(tmp_path: Path):
    outcome = _shacl_validate_one(
        str(_write_domain(tmp_path)), SHAPES_REQUIRING_A_NAME, None, False
    )
    assert outcome.error is None
    assert outcome.conforms is False
    assert "acme" in outcome.report_text


def test_validation_leaves_the_cached_closure_untouched(tmp_path: Path):
    """pyshacl validates in place, so it must be handed a copy: RDFS inference written
    into the loader's cached graph would leak into every later phase of the process."""
    path = _write_domain(tmp_path)
    closure = load_ontology(path, profile=SemanticProfile.RDFS).graph
    before = set(closure)

    _shacl_validate_one(str(path), SHAPES_REQUIRING_A_NAME, None, False)

    after = load_ontology(path, profile=SemanticProfile.RDFS).graph
    assert after is closure, "the loader cache should hand back the same graph object"
    assert set(after) == before


def test_a_crash_reads_as_shacl_not_running_rather_than_as_a_violation(tmp_path: Path):
    outcome = _shacl_validate_one(str(_write_domain(tmp_path)), "this is not turtle {", None, False)
    assert outcome.conforms is False
    assert outcome.error is not None
    assert outcome.error.startswith("SHACL could not run (")


def test_the_copy_handed_to_pyshacl_uses_a_context_aware_store(tmp_path: Path):
    from kairos_ontology.core.validator import _shacl_data_graph

    closure = load_ontology(_write_domain(tmp_path), profile=SemanticProfile.RDFS).graph
    copy = _shacl_data_graph(closure)
    assert copy is not closure
    assert copy.store.context_aware
    assert set(copy) == set(closure)
    assert isinstance(copy, Graph)
