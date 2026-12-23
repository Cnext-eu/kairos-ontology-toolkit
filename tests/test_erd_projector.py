# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Unit and CLI-level tests for the binding-independent ERD projector (issue #631)."""


import json

import pytest
from rdflib import BNode, Graph, Literal, Namespace, RDF, RDFS, OWL, XSD

from kairos_ontology.core.projections.erd_projector import generate_erd_artifacts
from kairos_ontology.core.projector import (
    _PROJECTION_MANIFEST_NAME,
    ProjectionRunError,
    run_projections,
)

NS = "http://example.com/order#"
ORDER = Namespace(NS)
#: An imported reference model, outside the domain namespace.
REF = Namespace("https://example.test/ont/ref#")


def _base_graph() -> Graph:
    """A domain graph with classes, datatype properties, and one relationship --
    no EntityBinding, no compile-plan, no DDD overlay vocabulary anywhere."""
    g = Graph()
    g.add((ORDER.Customer, RDF.type, OWL.Class))
    g.add((ORDER.Customer, RDFS.label, Literal("Customer")))
    g.add((ORDER.Order, RDF.type, OWL.Class))
    g.add((ORDER.Order, RDFS.label, Literal("Order")))

    g.add((ORDER.customerName, RDF.type, OWL.DatatypeProperty))
    g.add((ORDER.customerName, RDFS.domain, ORDER.Customer))
    g.add((ORDER.customerName, RDFS.range, XSD.string))

    g.add((ORDER.places, RDF.type, OWL.ObjectProperty))
    g.add((ORDER.places, RDFS.domain, ORDER.Customer))
    g.add((ORDER.places, RDFS.range, ORDER.Order))
    return g


class TestBindingIndependentRendering:
    def test_produces_non_empty_erd_without_ddd_or_binding_annotations(self):
        artifacts = generate_erd_artifacts(_base_graph(), NS, "order")

        assert artifacts
        content = artifacts["order-erd.mmd"]
        assert content.strip()
        assert "classDiagram" in content
        assert "Customer" in content
        assert "Order" in content
        assert "places" in content

    def test_empty_graph_yields_no_artifacts(self):
        assert generate_erd_artifacts(Graph(), NS, "empty") == {}

    def test_class_with_no_relationships_still_renders_as_a_class(self):
        g = Graph()
        g.add((ORDER.Orphan, RDF.type, OWL.Class))

        artifacts = generate_erd_artifacts(g, NS, "order")

        content = artifacts["order-erd.mmd"]
        assert "class Orphan {" in content
        assert "string uri" in content

    def test_only_domain_local_classes_are_rendered(self):
        g = _base_graph()
        other_ns = Namespace("http://example.com/other#")
        g.add((other_ns.Unrelated, RDF.type, OWL.Class))

        artifacts = generate_erd_artifacts(g, NS, "order")

        content = artifacts["order-erd.mmd"]
        assert "Unrelated" not in content


class TestInheritance:
    def test_named_subclass_of_renders_as_inheritance_edge(self):
        g = _base_graph()
        g.add((ORDER.VipCustomer, RDF.type, OWL.Class))
        g.add((ORDER.VipCustomer, RDFS.subClassOf, ORDER.Customer))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        assert "Customer <|-- VipCustomer" in content

    def test_restriction_subclass_of_is_not_rendered_as_inheritance(self):
        # A blank-node restriction subject is cardinality metadata (see
        # TestCardinalityRestrictions below), never a superclass -- it must not
        # produce a spurious inheritance edge.
        g = _base_graph()
        restriction = BNode()
        g.add((restriction, RDF.type, OWL.Restriction))
        g.add((restriction, OWL.onProperty, ORDER.places))
        g.add((restriction, OWL.cardinality, Literal(1)))
        g.add((ORDER.Customer, RDFS.subClassOf, restriction))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        assert "<|--" not in content


class TestImportedReferenceModels:
    """#678/#704: the modeling style `kairos-design-domain` recommends.

    A hub's classes specialize imported reference-model classes, so every superclass
    lives outside the domain namespace. Requiring both ends of an inheritance edge to be
    namespace-local made the edge unreachable in exactly that case -- on a real hub, 1 of
    29 edges and 63 of 237 properties rendered -- which left DD-212's stated reason for
    choosing `classDiagram` over `erDiagram` inert.
    """

    @staticmethod
    def _graph():
        g = _base_graph()
        g.add((REF.TradeParty, RDF.type, OWL.Class))
        g.add((REF.legalName, RDF.type, OWL.DatatypeProperty))
        g.add((REF.legalName, RDFS.domain, REF.TradeParty))
        g.add((REF.legalName, RDFS.range, XSD.string))
        g.add((REF.Address, RDF.type, OWL.Class))
        g.add((REF.hasAddress, RDF.type, OWL.ObjectProperty))
        g.add((REF.hasAddress, RDFS.domain, REF.TradeParty))
        g.add((REF.hasAddress, RDFS.range, REF.Address))
        g.add((ORDER.Customer, RDFS.subClassOf, REF.TradeParty))
        return g

    def _content(self):
        return generate_erd_artifacts(self._graph(), NS, "order")["order-erd.mmd"]

    def test_an_imported_superclass_renders_an_inheritance_edge(self):
        assert "TradeParty <|-- Customer" in self._content()

    def test_an_imported_superclass_renders_as_a_stereotyped_stub(self):
        content = self._content()
        assert "class TradeParty {" in content
        assert "<<ont/ref>>" in content
        # A stub lists no members of its own: they are shown on the classes that
        # inherit them, so repeating them here would double every inherited attribute.
        block = content.split("class TradeParty {")[1].split("}")[0]
        assert "legalName" not in block

    def test_inherited_attributes_are_rendered_and_marked(self):
        content = self._content()
        assert "        #string legalName" in content
        # The subclass's own attribute stays unmarked.
        assert "        string customerName" in content

    def test_inherited_relationships_are_rendered_from_the_subclass(self):
        """The subclass is the class whose instances carry the relationship."""
        content = self._content()
        assert "Customer" in content and "Address" in content
        assert "hasAddress (inherited)" in content

    def test_an_unrelated_imported_class_is_still_excluded(self):
        """Scoping is by reachability, not by "render everything imported"."""
        g = self._graph()
        other = Namespace("http://example.com/other#")
        g.add((other.Unrelated, RDF.type, OWL.Class))
        assert "Unrelated" not in generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

    def test_an_inherited_attribute_is_not_repeated_when_also_declared_locally(self):
        g = self._graph()
        g.add((ORDER.legalName, RDF.type, OWL.DatatypeProperty))
        g.add((ORDER.legalName, RDFS.domain, ORDER.Customer))
        g.add((ORDER.legalName, RDFS.range, XSD.string))
        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]
        assert content.count("legalName") == 2  # the local one, and the inherited one

    def test_a_subclass_cycle_terminates(self):
        """An imported model may assert a cycle; a documentation pass must not hang."""
        g = self._graph()
        g.add((REF.TradeParty, RDFS.subClassOf, REF.Party))
        g.add((REF.Party, RDF.type, OWL.Class))
        g.add((REF.Party, RDFS.subClassOf, REF.TradeParty))
        assert "TradeParty <|-- Customer" in generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

    def test_the_header_states_what_the_stub_convention_means(self):
        """The old header promised the diagram "reflects the ontology graph" while
        silently dropping everything outside the namespace, so absence read as
        non-existence. Whatever is omitted has to be stated."""
        content = self._content()
        assert "stub" in content
        assert "inherited" in content


class TestDeterminism:
    def test_same_input_produces_byte_identical_output(self):
        first = generate_erd_artifacts(_base_graph(), NS, "order")
        second = generate_erd_artifacts(_base_graph(), NS, "order")

        assert first == second
        assert first["order-erd.mmd"].encode("utf-8") == second["order-erd.mmd"].encode("utf-8")

    def test_output_is_sorted_regardless_of_triple_insertion_order(self):
        forward = _base_graph()

        reversed_graph = Graph()
        for triple in reversed(list(forward)):
            reversed_graph.add(triple)

        assert generate_erd_artifacts(forward, NS, "order") == generate_erd_artifacts(
            reversed_graph, NS, "order"
        )


class TestCardinalityRestrictions:
    def test_exact_cardinality_restriction_renders_as_exactly_one(self):
        g = _base_graph()
        restriction = BNode()
        g.add((restriction, RDF.type, OWL.Restriction))
        g.add((restriction, OWL.onProperty, ORDER.places))
        g.add((restriction, OWL.cardinality, Literal(1)))
        g.add((ORDER.Customer, RDFS.subClassOf, restriction))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        relationship_line = next(line for line in content.splitlines() if ": places" in line)
        assert '--> "1" Order' in relationship_line

    def test_min_zero_max_many_restriction_renders_as_zero_or_more(self):
        g = _base_graph()
        restriction = BNode()
        g.add((restriction, RDF.type, OWL.Restriction))
        g.add((restriction, OWL.onProperty, ORDER.places))
        g.add((restriction, OWL.minCardinality, Literal(0)))
        g.add((ORDER.Customer, RDFS.subClassOf, restriction))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        relationship_line = next(line for line in content.splitlines() if ": places" in line)
        assert '--> "0..*" Order' in relationship_line

    def test_functional_property_without_restriction_renders_as_at_most_one(self):
        g = _base_graph()
        g.add((ORDER.places, RDF.type, OWL.FunctionalProperty))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        relationship_line = next(line for line in content.splitlines() if ": places" in line)
        # Functional (max-cardinality-one) without an explicit min defaults to
        # "zero or one" on the range side -- distinct from the unconstrained default
        # ("zero or more", "0..*").
        assert '--> "0..1" Order' in relationship_line
        assert '--> "0..*" Order' not in relationship_line

    def test_restriction_on_the_heir_of_an_inherited_property_is_honoured(self):
        """#753: the hub subclass tightens a reference-model property to exactly one.

        The property is declared on the imported superclass, so the edge is drawn from
        the subclass as ``(inherited)``. The restriction lives on the subclass -- the
        class the modeller controls -- and was read from the superclass instead, so a
        mandatory single ``Voyage`` rendered as ``0..*``.
        """
        g = Graph()
        g.add((REF.Record, RDF.type, OWL.Class))
        g.add((REF.Voyage, RDF.type, OWL.Class))
        g.add((REF.partOfVoyage, RDF.type, OWL.ObjectProperty))
        g.add((REF.partOfVoyage, RDFS.domain, REF.Record))
        g.add((REF.partOfVoyage, RDFS.range, REF.Voyage))
        g.add((ORDER.PortCallRecord, RDF.type, OWL.Class))
        g.add((ORDER.PortCallRecord, RDFS.subClassOf, REF.Record))
        restriction = BNode()
        g.add((restriction, RDF.type, OWL.Restriction))
        g.add((restriction, OWL.onProperty, REF.partOfVoyage))
        g.add((restriction, OWL.minCardinality, Literal(1)))
        g.add((restriction, OWL.maxCardinality, Literal(1)))
        g.add((ORDER.PortCallRecord, RDFS.subClassOf, restriction))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        line = next(line for line in content.splitlines() if ": partOfVoyage" in line)
        assert line == '    PortCallRecord "0..*" --> "1" Voyage : partOfVoyage (inherited)'

    def test_the_nearest_class_wins_when_both_heir_and_superclass_restrict(self):
        g = Graph()
        g.add((REF.Record, RDF.type, OWL.Class))
        g.add((REF.Voyage, RDF.type, OWL.Class))
        g.add((REF.partOfVoyage, RDF.type, OWL.ObjectProperty))
        g.add((REF.partOfVoyage, RDFS.domain, REF.Record))
        g.add((REF.partOfVoyage, RDFS.range, REF.Voyage))
        g.add((ORDER.PortCallRecord, RDF.type, OWL.Class))
        g.add((ORDER.PortCallRecord, RDFS.subClassOf, REF.Record))
        loose = BNode()
        g.add((loose, RDF.type, OWL.Restriction))
        g.add((loose, OWL.onProperty, REF.partOfVoyage))
        g.add((loose, OWL.minCardinality, Literal(0)))
        g.add((REF.Record, RDFS.subClassOf, loose))
        tight = BNode()
        g.add((tight, RDF.type, OWL.Restriction))
        g.add((tight, OWL.onProperty, REF.partOfVoyage))
        g.add((tight, OWL.qualifiedCardinality, Literal(1)))
        g.add((ORDER.PortCallRecord, RDFS.subClassOf, tight))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        line = next(line for line in content.splitlines() if ": partOfVoyage" in line)
        assert '--> "1" Voyage' in line


class TestInverseFolding:
    """#753: an ``owl:inverseOf`` pair is one relationship, not two edges."""

    @staticmethod
    def _graph(*, declare_inverse: bool = True) -> Graph:
        g = Graph()
        g.add((ORDER.Party, RDF.type, OWL.Class))
        g.add((ORDER.Contact, RDF.type, OWL.Class))
        g.add((ORDER.hasPartyContact, RDF.type, OWL.ObjectProperty))
        g.add((ORDER.hasPartyContact, RDFS.domain, ORDER.Party))
        g.add((ORDER.hasPartyContact, RDFS.range, ORDER.Contact))
        g.add((ORDER.contactParty, RDF.type, OWL.ObjectProperty))
        g.add((ORDER.contactParty, RDFS.domain, ORDER.Contact))
        g.add((ORDER.contactParty, RDFS.range, ORDER.Party))
        if declare_inverse:
            g.add((ORDER.contactParty, OWL.inverseOf, ORDER.hasPartyContact))
        return g

    def test_an_inverse_pair_draws_one_edge_labelled_with_both_names(self):
        content = generate_erd_artifacts(self._graph(), NS, "order")["order-erd.mmd"]

        edges = [line for line in content.splitlines() if "-->" in line]
        assert len(edges) == 1
        # The lexicographically smaller property IRI is the canonical direction.
        assert edges[0] == '    Contact "0..*" --> "0..*" Party : contactParty / hasPartyContact'

    def test_the_fold_is_independent_of_which_side_declares_inverse_of(self):
        forward = self._graph()
        backward = self._graph(declare_inverse=False)
        backward.add((ORDER.hasPartyContact, OWL.inverseOf, ORDER.contactParty))

        assert generate_erd_artifacts(forward, NS, "order") == generate_erd_artifacts(
            backward, NS, "order"
        )

    def test_without_inverse_of_both_edges_are_still_drawn(self):
        content = generate_erd_artifacts(self._graph(declare_inverse=False), NS, "order")
        edges = [line for line in content["order-erd.mmd"].splitlines() if "-->" in line]
        assert len(edges) == 2

    def test_the_folded_partner_supplies_the_left_multiplicity(self):
        """The partner is declared on the range class, so its restriction there is the
        multiplicity of the canonical edge's left end -- information the pre-fold second
        edge used to carry and the fold must not lose."""
        g = self._graph()
        restriction = BNode()
        g.add((restriction, RDF.type, OWL.Restriction))
        g.add((restriction, OWL.onProperty, ORDER.hasPartyContact))
        g.add((restriction, OWL.minCardinality, Literal(1)))
        g.add((ORDER.Party, RDFS.subClassOf, restriction))
        g.add((ORDER.contactParty, RDF.type, OWL.FunctionalProperty))

        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        edges = [line for line in content.splitlines() if "-->" in line]
        assert edges == ['    Contact "1..*" --> "0..1" Party : contactParty / hasPartyContact']


class TestOverlayExtension:
    """Plumbing-only ``{domain}-erd-ext.ttl`` overlay hook -- no packaged vocabulary
    exists yet, so this only proves the merge itself is live end-to-end."""

    def test_overlay_triples_are_merged_into_output(self, tmp_path):
        overlay = tmp_path / "order-erd-ext.ttl"
        overlay.write_text(
            f"""
            @prefix owl: <http://www.w3.org/2002/07/owl#> .
            @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
            @prefix order: <{NS}> .

            order:VipCustomer a owl:Class ;
                rdfs:subClassOf order:Customer .
            """,
            encoding="utf-8",
        )

        content = generate_erd_artifacts(_base_graph(), NS, "order", overlay_path=overlay)[
            "order-erd.mmd"
        ]

        assert "class VipCustomer {" in content
        assert "Customer <|-- VipCustomer" in content

    def test_missing_overlay_path_leaves_output_unchanged(self, tmp_path):
        missing = tmp_path / "order-erd-ext.ttl"

        with_missing_overlay = generate_erd_artifacts(_base_graph(), NS, "order", overlay_path=missing)
        without_overlay = generate_erd_artifacts(_base_graph(), NS, "order")

        assert with_missing_overlay == without_overlay


class TestRelationshipOnlyEndpoints:
    """#804: an imported class reached only across an object property.

    The stub rule was justified by "its own attributes are listed on the domain classes
    that inherit them". That holds for an inheritance ancestor. Nothing inherits from a
    class reached only by a relationship, so blanking it means its attributes appear
    nowhere in the diagram at all -- the mirror image of #678, one hop across an edge. On
    one hub that hid every certificate, survey and crew-list class hanging off imo:Vessel.
    """

    @staticmethod
    def _graph():
        """`Order --shipsTo--> ref:Address`, where Address is no one's superclass."""
        g = _base_graph()
        g.add((REF.Address, RDF.type, OWL.Class))
        g.add((REF.street, RDF.type, OWL.DatatypeProperty))
        g.add((REF.street, RDFS.domain, REF.Address))
        g.add((REF.street, RDFS.range, XSD.string))
        g.add((REF.postalCode, RDF.type, OWL.DatatypeProperty))
        g.add((REF.postalCode, RDFS.domain, REF.Address))
        g.add((REF.postalCode, RDFS.range, XSD.string))
        g.add((ORDER.shipsTo, RDF.type, OWL.ObjectProperty))
        g.add((ORDER.shipsTo, RDFS.domain, ORDER.Order))
        g.add((ORDER.shipsTo, RDFS.range, REF.Address))
        return g

    def _content(self):
        return generate_erd_artifacts(self._graph(), NS, "order")["order-erd.mmd"]

    def test_its_members_are_rendered(self):
        block = self._content().split("class Address {")[1].split("}")[0]
        assert "string street" in block
        assert "string postalCode" in block

    def test_it_keeps_the_stereotype_naming_its_model(self):
        assert "<<ont/ref>>" in self._content()

    def test_an_inheritance_ancestor_is_still_blanked(self):
        """Both rules in one diagram: only the relationship endpoint gains members."""
        g = self._graph()
        g.add((REF.TradeParty, RDF.type, OWL.Class))
        g.add((REF.legalName, RDF.type, OWL.DatatypeProperty))
        g.add((REF.legalName, RDFS.domain, REF.TradeParty))
        g.add((REF.legalName, RDFS.range, XSD.string))
        g.add((ORDER.Customer, RDFS.subClassOf, REF.TradeParty))
        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]

        assert "legalName" not in content.split("class TradeParty {")[1].split("}")[0]
        assert "#string legalName" in content  # carried by the heir instead
        assert "string street" in content.split("class Address {")[1].split("}")[0]

    def test_a_class_that_is_both_stays_a_stub(self):
        """Ancestry wins: the heir already lists the members, so drawing them again
        on the ancestor would double them -- the case the stub rule exists for."""
        g = self._graph()
        g.add((ORDER.Customer, RDFS.subClassOf, REF.Address))
        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]
        assert "street" not in content.split("class Address {")[1].split("}")[0]
        assert "#string street" in content


class TestImportedSubclasses:
    """#862: an imported class that specializes a domain class has no heir in the diagram,
    so drawing it as an empty stub hid its members altogether."""

    @staticmethod
    def _graph():
        """``ref:Agent`` and its parent ``ref:Actor``, both imported; Agent is a Customer."""
        g = _base_graph()
        for cls in (REF.Agent, REF.Actor):
            g.add((cls, RDF.type, OWL.Class))
        g.add((REF.Agent, RDFS.subClassOf, ORDER.Customer))
        g.add((REF.Agent, RDFS.subClassOf, REF.Actor))
        for prop, owner in ((REF.agentCode, REF.Agent), (REF.actorName, REF.Actor)):
            g.add((prop, RDF.type, OWL.DatatypeProperty))
            g.add((prop, RDFS.domain, owner))
            g.add((prop, RDFS.range, XSD.string))
        return g

    def _block(self, graph):
        content = generate_erd_artifacts(graph, NS, "order")["order-erd.mmd"]
        assert "Customer <|-- Agent" in content
        return content.split("class Agent {")[1].split("}")[0]

    def test_its_own_members_are_rendered(self):
        assert "        string agentCode" in self._block(self._graph())
        assert "<<ont/ref>>" in self._block(self._graph())

    def test_members_its_drawn_superclass_lists_are_not_repeated(self):
        block = self._block(self._graph())
        assert "customerName" not in block
        # Actor is not in the diagram, so this member would appear nowhere else.
        assert "#string actorName" in block

    def test_a_subclass_that_is_also_an_ancestor_stays_a_stub(self):
        g = self._graph()
        g.add((ORDER.Broker, RDF.type, OWL.Class))
        g.add((ORDER.Broker, RDFS.subClassOf, REF.Agent))
        assert "agentCode" not in self._block(g)
        content = generate_erd_artifacts(g, NS, "order")["order-erd.mmd"]
        assert "#string agentCode" in content.split("class Broker {")[1].split("}")[0]


class TestReDeclaredImportedClasses:
    """#805: `kairos-design-domain` directs authors to reuse a reference-model class and
    re-declare its IRI locally to attach labels. Such a class keeps its reference-model
    IRI, so an IRI-prefix locality test never saw it and the domain emitted no diagram at
    all -- silently, with the CLI reporting success. Five of twelve domains on one hub."""

    def _closure_and_local(self):
        """A domain whose only class is an imported IRI it re-declares."""
        local = Graph()
        local.add((REF.Consignment, RDF.type, OWL.Class))
        local.add((REF.Consignment, RDFS.label, Literal("Consignment")))

        closure = Graph()
        for triple in local:
            closure.add(triple)
        closure.add((REF.consignmentNumber, RDF.type, OWL.DatatypeProperty))
        closure.add((REF.consignmentNumber, RDFS.domain, REF.Consignment))
        closure.add((REF.consignmentNumber, RDFS.range, XSD.string))
        return closure, local

    def test_a_domain_of_only_imported_iris_still_renders(self):
        closure, local = self._closure_and_local()

        assert generate_erd_artifacts(closure, NS, "consignment") == {}, (
            "precondition: the IRI-prefix test alone finds nothing here"
        )

        artifacts = generate_erd_artifacts(closure, NS, "consignment", local_graph=local)
        assert artifacts, "the domain declares a class; it must produce a diagram"
        body = artifacts["consignment-erd.mmd"]
        assert "class Consignment {" in body
        assert "string consignmentNumber" in body

    def test_a_class_only_referenced_by_the_domain_file_stays_external(self):
        """Subject-side only. `:SeaLeg rdfs:subClassOf imo:SeaLeg` names the parent as an
        object; treating that as local would pull the whole reference model in."""
        closure, local = self._closure_and_local()
        local.add((REF.Consignment, RDFS.subClassOf, REF.TransportDocument))
        closure.add((REF.Consignment, RDFS.subClassOf, REF.TransportDocument))
        closure.add((REF.TransportDocument, RDF.type, OWL.Class))

        from kairos_ontology.core.projections.erd_projector import _collect_classes

        assert REF.TransportDocument not in _collect_classes(closure, NS, local)

    def test_a_class_the_file_only_relates_stays_external(self):
        """#1148: `unece:X rdfs:subClassOf :Y` names the imported class as a subject, but
        states nothing the reference model does not own; it is not re-declared."""
        closure, local = self._closure_and_local()
        local.add((REF.TransportModeCodeList, RDFS.subClassOf, REF.Consignment))
        closure.add((REF.TransportModeCodeList, RDFS.subClassOf, REF.Consignment))
        closure.add((REF.TransportModeCodeList, RDF.type, OWL.Class))

        from kairos_ontology.core.projections.erd_projector import _collect_classes

        assert REF.TransportModeCodeList not in _collect_classes(closure, NS, local)
        local.add((REF.TransportModeCodeList, RDFS.label, Literal("Transport mode")))
        assert REF.TransportModeCodeList in _collect_classes(closure, NS, local)

    def test_local_graph_is_optional_and_changes_nothing_for_namespace_local_domains(self):
        graph = _base_graph()
        assert generate_erd_artifacts(graph, NS, "order") == generate_erd_artifacts(
            graph, NS, "order", local_graph=Graph()
        )


class TestNodeIdCollisions:
    """#806: two IRIs sharing a local name collided on one Mermaid node id.

    The canonical case is the one `kairos-design-domain` recommends -- a local subclass
    named after the reference-model class it specialises. Mermaid merged the two blocks
    and drew an inheritance edge from the node to itself, so the diagram asserted
    something the ontology does not.
    """

    @staticmethod
    def _graph():
        """`order:Customer rdfs:subClassOf ref:Customer` -- same local name, two IRIs."""
        g = Graph()
        g.add((ORDER.Customer, RDF.type, OWL.Class))
        g.add((ORDER.orderCount, RDF.type, OWL.DatatypeProperty))
        g.add((ORDER.orderCount, RDFS.domain, ORDER.Customer))
        g.add((ORDER.orderCount, RDFS.range, XSD.integer))
        g.add((REF.Customer, RDF.type, OWL.Class))
        g.add((ORDER.Customer, RDFS.subClassOf, REF.Customer))
        return g

    def _content(self):
        return generate_erd_artifacts(self._graph(), NS, "order")["order-erd.mmd"]

    def test_the_two_classes_get_distinct_node_ids(self):
        content = self._content()
        assert content.count("    class ") == 2
        ids = {
            line.split("class ", 1)[1].split(" ", 1)[0]
            for line in content.splitlines()
            if line.startswith("    class ")
        }
        assert len(ids) == 2, ids

    def test_no_false_self_inheritance_edge(self):
        for line in self._content().splitlines():
            if "<|--" in line:
                parent, child = (part.strip() for part in line.split("<|--"))
                assert parent != child, line

    def test_the_disambiguated_id_names_the_source_model(self):
        assert "Customer_ont_ref" in self._content()

    def test_a_name_claimed_by_one_class_is_left_untouched(self):
        """Hubs track and drift-gate these files, so uncontested output must not move."""
        content = generate_erd_artifacts(_base_graph(), NS, "order")["order-erd.mmd"]
        assert "    class Customer {" in content
        assert "    class Order {" in content
        assert "Customer_" not in content

    def test_ids_are_deterministic(self):
        assert self._content() == self._content()


class TestCliLevelProjection:
    """End-to-end ``project --target erd`` coverage, mirroring how the flat
    ``neo4j``/``azure-search`` targets are exercised in test_projector.py."""

    def test_target_erd_writes_architecture_erd_directory(self, temp_dir, ontology_files):
        output_dir = temp_dir / "output"

        run_projections(
            ontologies_path=ontology_files["dir"],
            catalog_path=None,
            output_path=output_dir,
            target="erd",
        )

        erd_dir = output_dir / "architecture" / "erd"
        assert erd_dir.exists()
        mmd_files = sorted(erd_dir.glob("*-erd.mmd"))
        assert mmd_files
        content = mmd_files[0].read_text(encoding="utf-8")
        assert "classDiagram" in content

    def test_several_targets_share_one_load_of_the_ontologies(
        self, temp_dir, ontology_files, monkeypatch
    ):
        """#998: CI ran `project --target erd` and `--target ddd` separately, so every
        domain was parsed twice. One run with both targets parses each file once."""
        from kairos_ontology.core import ontology_loader

        loads: list[str] = []
        real = ontology_loader.load_ontology

        def counting(path, *args, **kwargs):
            loads.append(str(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(ontology_loader, "load_ontology", counting)
        output_dir = temp_dir / "output"
        run_projections(
            ontologies_path=ontology_files["dir"],
            catalog_path=None,
            output_path=output_dir,
            target=("erd", "ddd"),
        )
        assert loads and len(loads) == len(set(loads))
        assert sorted((output_dir / "architecture" / "erd").glob("*-erd.mmd"))

    def test_written_mmd_uses_lf_endings_on_every_platform(self, temp_dir, ontology_files):
        """Projection output must be byte-identical across platforms.

        ``Path.write_text`` opens in text mode, so Python rewrote every ``\\n`` to
        ``\\r\\n`` on Windows and left it alone on Linux -- the same inputs produced
        different bytes per platform, churning ``git diff`` on every regeneration.

        Determinism is the whole argument. Issue #698's further claim that CRLF breaks
        Mermaid does not reproduce -- mermaid-cli 11.12.0 renders a fully CRLF ``.mmd``
        fine -- so this test deliberately asserts bytes, not renderability.
        """
        output_dir = temp_dir / "output"

        run_projections(
            ontologies_path=ontology_files["dir"],
            catalog_path=None,
            output_path=output_dir,
            target="erd",
        )

        mmd_files = sorted((output_dir / "architecture" / "erd").glob("*-erd.mmd"))
        assert mmd_files
        raw = mmd_files[0].read_bytes()
        # Layout frontmatter first (#855), then the toolkit stamp.
        assert raw.startswith(b"---\nconfig:\n  layout: elk\n---\n%%")
        assert b"\r" not in raw

    def test_erd_is_included_in_target_all(self, temp_dir, ontology_files):
        output_dir = temp_dir / "output"

        run_projections(
            ontologies_path=ontology_files["dir"],
            catalog_path=None,
            output_path=output_dir,
            target="all",
        )

        assert (output_dir / "architecture" / "erd").exists()


_DOMAIN = """\
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix : <https://example.test/ont/{name}#> .
<https://example.test/ont/{name}> a owl:Ontology .
:{cls} a owl:Class .
"""


@pytest.mark.parametrize("target", ["erd", "ddd"])
class TestStaleFilesOfOtherDomains:
    """#861: a renamed domain's diagram stayed in the tracked lane. Removing it must not
    remove the files of a domain this run merely did not look at, which `ddd` did."""

    @pytest.fixture
    def hub(self, tmp_path):
        ontologies = tmp_path / "hub" / "model" / "ontologies"
        ontologies.mkdir(parents=True)
        for name in ("vessel", "party"):
            text = _DOMAIN.format(name=name, cls=name.title())
            (ontologies / f"{name}.ttl").write_text(text, encoding="utf-8")
        return ontologies

    @staticmethod
    def _project(source, target):
        output = source if source.is_dir() else source.parent
        output = output.parents[2] / "publish"
        run_projections(
            ontologies_path=source, catalog_path=None, output_path=output, target=target
        )
        return output / "architecture" / target

    @staticmethod
    def _files(lane):
        return {
            path.relative_to(lane).as_posix(): path.read_text(encoding="utf-8")
            for path in lane.rglob("*")
            if path.is_file()
        }

    def test_a_run_over_one_ontology_deletes_nothing(self, hub, target):
        lane = self._project(hub, target)
        before = self._files(lane)
        assert _PROJECTION_MANIFEST_NAME in before
        self._project(hub / "party.ttl", target)
        assert set(self._files(lane)) >= set(before)
        assert self._files(lane)[_PROJECTION_MANIFEST_NAME] == before[_PROJECTION_MANIFEST_NAME]

    def test_a_domain_that_does_not_load_keeps_its_files(self, hub, target):
        lane = self._project(hub, target)
        before = self._files(lane)
        (hub / "vessel.ttl").write_text("this is not turtle", encoding="utf-8")
        with pytest.raises(ProjectionRunError):
            self._project(hub, target)
        assert set(self._files(lane)) >= set(before)

    def test_a_domain_that_fails_to_draw_keeps_its_files(self, hub, target, monkeypatch):
        from kairos_ontology.core import projector

        lane = self._project(hub, target)
        before = self._files(lane)
        real = projector._run_projection

        def failing(target_name, graph, output, templates, namespace, shapes, name, **kwargs):
            if name == "vessel":
                raise RuntimeError("cannot draw")
            return real(
                target_name, graph, output, templates, namespace, shapes, name, **kwargs
            )

        monkeypatch.setattr(projector, "_run_projection", failing)
        self._project(hub, target)
        assert set(self._files(lane)) >= set(before)


class TestStaleErd:
    hub = TestStaleFilesOfOtherDomains.hub
    _project = staticmethod(TestStaleFilesOfOtherDomains._project)

    def test_a_renamed_domain_leaves_no_diagram_behind(self, hub, capsys):
        lane = self._project(hub, "erd")
        (hub / "vessel.ttl").rename(hub / "vessel-maritime.ttl")
        self._project(hub, "erd")
        assert not (lane / "vessel-erd.mmd").exists()
        recorded = json.loads((lane / _PROJECTION_MANIFEST_NAME).read_text(encoding="utf-8"))
        assert recorded == {
            "files": ["master-class-diagram.mmd", "party-erd.mmd", "vessel-maritime-erd.mmd"]
        }
        assert "removed 1 stale erd" in capsys.readouterr().out

    def test_a_file_no_run_recorded_is_named_on_every_run_and_kept(self, hub, capsys):
        lane = hub.parents[2] / "publish" / "architecture" / "erd"
        lane.mkdir(parents=True)
        (lane / "old-erd.mmd").write_text("classDiagram\n", encoding="utf-8")
        for _ in range(2):
            self._project(hub, "erd")
            assert "old-erd.mmd" in capsys.readouterr().out
        assert (lane / "old-erd.mmd").is_file()

    def test_a_run_over_one_ontology_keeps_the_hub_wide_master(self, hub):
        lane = self._project(hub, "erd")
        master = lane / "master-class-diagram.mmd"
        before = master.read_bytes()
        assert b"class Vessel" in before
        self._project(hub / "party.ttl", "erd")
        assert master.read_bytes() == before
