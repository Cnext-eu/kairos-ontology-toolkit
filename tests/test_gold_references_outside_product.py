# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The helpers of the #1193 skip, which DD-266 retires.

A shared domain's reference to a table a product does not hold was skipped in that product.
Since DD-266 a reference is authored in a product file and resolves in its product or fails
(``test_gold_product_model_files.py``), so nothing reaches the skip. These unit tests cover
the helpers until they are removed with the rest of the deferral and skip machinery.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kairos_ontology.core.projections.dbt.bpa_profile import BpaIgnore
from kairos_ontology.core.projections.dbt.gold_connection import GoldProductConfig
from kairos_ontology.core.projections.dbt.gold_shape import _bpa_target_outside
from tests.test_gold_cross_domain_references import _INVOICE_ROLE

_PARTY = "<https://example.test/ontology/party>"
#: The product that reads `party` for its dimension and does not hold `fact_invoice`.
_CUSTOMERS = GoldProductConfig(name="customers", domains=("party",), shared_domains=("party",))
_INVOICING = GoldProductConfig(
    name="invoicing", domains=("party", "billing"), shared_domains=("party",)
)
_CROSS_FILTER = "fact_invoice.customer_sk -> dim_customer.customer_sk = both"
_RELATIONSHIPS = "customers/Customers.SemanticModel/definition/relationships.tmdl"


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
