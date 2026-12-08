# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A shared domain's reference to a table a product does not hold is skipped there (#1193).

A shared domain is read by several Gold products. A calendar role, primary relationship,
cross-filter, practice exception or parameter item it authors for another domain's table
applies in the products that hold that table. A product that does not hold it records the
reference and shapes without it; ``compile --all --check`` fails a reference that no
product reading the domain applied. A domain only one product reads still fails closed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from kairos_ontology.core.compiler.kernel import build_compile_plan
from kairos_ontology.core.projections.dbt.bpa_profile import BpaIgnore
from kairos_ontology.core.projections.dbt.gold_connection import GoldProductConfig
from kairos_ontology.core.projections.dbt.gold_shape import _bpa_target_outside
from kairos_ontology.core.projections.dbt.gold_specs import GoldContractError
from kairos_ontology.core.projections.medallion_gold_projector import (
    generate_gold_from_compile_plans,
    plan_gold_from_compile_plans,
)
from tests.test_gold_cross_domain_references import _CROSS_PRIMARY, _INVOICE_ROLE, _hub, _report

_PARTY = "<https://example.test/ontology/party>"
#: The product that reads `party` for its dimension and does not hold `fact_invoice`.
_CUSTOMERS = GoldProductConfig(name="customers", domains=("party",), shared_domains=("party",))
_INVOICING = GoldProductConfig(
    name="invoicing", domains=("party", "billing"), shared_domains=("party",)
)
_CROSS_FILTER = "fact_invoice.customer_sk -> dim_customer.customer_sk = both"
_RELATIONSHIPS = "customers/Customers.SemanticModel/definition/relationships.tmdl"


def _party_hub(tmp_path: Path, *extra: str) -> Path:
    """The two-domain hub; `party` owns the calendar and authors *extra* statements."""
    hub = _hub(tmp_path)
    path = hub / "model" / "extensions" / "party-gold-ext.ttl"
    text = path.read_text(encoding="utf-8")
    text += "".join(f"\n{_PARTY} {statement} .\n" for statement in extra)
    path.write_bytes(text.encode("utf-8"))
    return hub


def _shape(hub: Path, product: GoldProductConfig):
    logical, _ = plan_gold_from_compile_plans(
        [build_compile_plan(hub, domain) for domain in product.domains], product
    )
    return logical


class TestCalendarRole:
    def test_the_product_without_the_fact_shapes_with_its_other_roles(self, tmp_path):
        logical = _shape(_party_hub(tmp_path), _CUSTOMERS)
        assert [role.role_name for role in logical.calendar.roles] == ["SignUpDate"]
        assert logical.outside_references == (("rolePlayingDate", _INVOICE_ROLE),)

    def test_the_product_with_the_fact_keeps_every_role(self, tmp_path):
        logical = _shape(_party_hub(tmp_path), _INVOICING)
        assert [role.role_name for role in logical.calendar.roles] == [
            "InvoiceDate",
            "SignUpDate",
        ]
        assert logical.outside_references == ()

    def test_the_report_lists_what_was_not_applied(self, tmp_path):
        hub = _party_hub(tmp_path)
        artifacts = generate_gold_from_compile_plans(
            [build_compile_plan(hub, "party")], _CUSTOMERS
        )
        assert _report(artifacts)["references_outside_product"] == [
            {"term": "rolePlayingDate", "value": _INVOICE_ROLE}
        ]
        assert "fact_invoice" not in artifacts[_RELATIONSHIPS]

    def test_a_product_that_skips_nothing_reports_no_new_key(self, tmp_path):
        hub = _party_hub(tmp_path)
        artifacts = generate_gold_from_compile_plans(
            [build_compile_plan(hub, domain) for domain in _INVOICING.domains], _INVOICING
        )
        assert "references_outside_product" not in _report(artifacts)

    def test_a_domain_only_this_product_reads_still_fails_closed(self, tmp_path):
        alone = GoldProductConfig(name="customers", domains=("party",))
        with pytest.raises(GoldContractError) as excinfo:
            _shape(_party_hub(tmp_path), alone)
        assert excinfo.value.code == "calendar.missing-role-column"

    def test_a_missing_column_on_a_held_table_still_fails(self, tmp_path):
        # Refused before the product is shaped: the table is in the domain's own compile.
        hub = _hub(tmp_path, invoice_role="Other=dim_customer.no_such_date")
        plan = build_compile_plan(hub, "party")
        assert "calendar.missing-role-column" in {item.code for item in plan.diagnostics.items}


class TestRelationshipChoices:
    def test_a_primary_relationship_on_a_skipped_role_is_skipped_with_it(self, tmp_path):
        hub = _party_hub(tmp_path, f'kairos-ext:goldPrimaryRelationship "{_CROSS_PRIMARY}"')
        logical = _shape(hub, _CUSTOMERS)
        assert ("goldPrimaryRelationship", _CROSS_PRIMARY) in logical.outside_references

    def test_the_primary_relationship_still_applies_where_the_fact_is(self, tmp_path):
        hub = _party_hub(tmp_path, f'kairos-ext:goldPrimaryRelationship "{_CROSS_PRIMARY}"')
        logical = _shape(hub, _INVOICING)
        assert logical.outside_references == ()
        (edge,) = [item for item in logical.relationships if item.role_name == "InvoiceDate"]
        assert edge.is_active

    def test_a_stale_primary_relationship_between_held_tables_fails(self, tmp_path):
        stale = "dim_customer.nope -> dim_date.full_date"
        hub = _party_hub(tmp_path, f'kairos-ext:goldPrimaryRelationship "{stale}"')
        plan = build_compile_plan(hub, "party")
        assert "gold.unknown-primary-relationship" in {
            item.code for item in plan.diagnostics.items
        }

    def test_a_cross_filter_on_an_edge_outside_the_product_is_skipped(self, tmp_path):
        hub = _party_hub(tmp_path, f'kairos-ext:goldRelationshipCrossFilter "{_CROSS_FILTER}"')
        logical = _shape(hub, _CUSTOMERS)
        assert ("goldRelationshipCrossFilter", _CROSS_FILTER) in logical.outside_references

    def test_a_stale_cross_filter_between_held_tables_fails(self, tmp_path):
        stale = "dim_customer.nope -> dim_date.full_date = both"
        hub = _party_hub(tmp_path, f'kairos-ext:goldRelationshipCrossFilter "{stale}"')
        with pytest.raises(GoldContractError) as excinfo:
            _shape(hub, _CUSTOMERS)
        assert excinfo.value.code == "gold.unknown-relationship-cross-filter"


class TestPracticeExceptionTarget:
    _TABLES = {"dim_customer", "dim_date"}
    _MEASURES = frozenset({"customer_count"})

    @staticmethod
    def _item(kind: str, target: str) -> BpaIgnore:
        return BpaIgnore(rule_id="ANY", kind=kind, target=target, reason="r", source="s")

    @pytest.mark.parametrize(
        ("kind", "target", "outside"),
        [
            ("table", "fact_invoice", True),
            ("table", "dim_customer", False),
            ("column", "fact_invoice.amount", True),
            ("column", "dim_customer.no_such_column", False),
            ("measure", "invoice_total", True),
            ("measure", "customer_count", False),
            ("relationship", "fact_invoice.customer_sk -> dim_customer.customer_sk", True),
            ("relationship", "dim_customer.nope -> dim_date.full_date", False),
            ("relationship", "not an edge", False),
        ],
    )
    def test_outside_means_a_table_or_measure_the_product_lacks(self, kind, target, outside):
        assert (
            _bpa_target_outside(self._item(kind, target), self._TABLES, self._MEASURES)
            is outside
        )


class TestAppliedNowhere:
    """Across the hub, a skipped reference must apply in a product reading its domain."""

    _TYPO = "InvoiceDate=fact_invoic.invoice_date"

    @staticmethod
    def _plan(*roles: str, primary: tuple[str, ...] = ()) -> SimpleNamespace:
        gold = SimpleNamespace(
            calendar=SimpleNamespace(role_playing_dates=SimpleNamespace(value=roles)),
            primary_relationships=primary,
        )
        return SimpleNamespace(
            normalized_contract=SimpleNamespace(policy=SimpleNamespace(gold=gold))
        )

    @staticmethod
    def _run(plan, shaped):
        from kairos_ontology.cli.compile import _references_applied_nowhere

        return _references_applied_nowhere({"party": plan}, [_CUSTOMERS, _INVOICING], shaped)

    @staticmethod
    def _shaped(*outside: tuple[str, str]) -> SimpleNamespace:
        return SimpleNamespace(outside_references=outside)

    def test_applied_in_one_product_is_enough(self):
        role = ("rolePlayingDate", _INVOICE_ROLE)
        shaped = {"customers": self._shaped(role), "invoicing": self._shaped()}
        assert self._run(self._plan(_INVOICE_ROLE), shaped) == []

    def test_a_misspelled_table_applies_nowhere_and_fails(self):
        role = ("rolePlayingDate", self._TYPO)
        shaped = {"customers": self._shaped(role), "invoicing": self._shaped(role)}
        (diagnostic,) = self._run(self._plan(self._TYPO), shaped)
        assert diagnostic.code == "calendar.missing-role-column"
        assert diagnostic.severity.value == "error"
        assert "customers, invoicing" in diagnostic.message
        assert self._TYPO in diagnostic.message

    def test_each_term_fails_with_its_own_code(self):
        primary = ("goldPrimaryRelationship", "fact_invoic.invoice_date -> dim_date.full_date")
        shaped = {"customers": self._shaped(primary), "invoicing": self._shaped(primary)}
        (diagnostic,) = self._run(self._plan(primary=(primary[1],)), shaped)
        assert diagnostic.code == "gold.unknown-primary-relationship"

    def test_another_domains_reference_is_not_blamed_on_this_one(self):
        role = ("rolePlayingDate", self._TYPO)
        shaped = {"customers": self._shaped(role), "invoicing": self._shaped(role)}
        assert self._run(self._plan(_INVOICE_ROLE), shaped) == []

    def test_not_judged_when_a_reading_product_did_not_shape(self):
        role = ("rolePlayingDate", self._TYPO)
        assert self._run(self._plan(self._TYPO), {"customers": self._shaped(role)}) == []
