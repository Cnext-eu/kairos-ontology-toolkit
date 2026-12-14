# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Every product of ``tests/scenarios/semantic-model-hub`` emits its committed baseline.

The guard for #1211, which moves semantic-model assets from the domain Gold extension to a
file per product: a hub migrated by the mechanical recipe must emit, per product, the same
semantic model byte for byte, and the same Gold dbt models.

Three layers, in the order a failure is easiest to read:

1. named assertions on relationships, activation, filter direction, measures and columns,
   written by hand so a careless ``--update`` cannot weaken them;
2. the committed digest (``expected/digest/<product>.json``), a semantic diff;
3. the committed files under ``expected/``, byte for byte.

Regenerate with ``uv run python -m tests.semantic_baseline --update`` and review the diff.
"""

from __future__ import annotations

import pytest

from kairos_ontology.core.compiler import build_compile_plan
from tests import semantic_baseline as baseline


@pytest.fixture(scope="module")
def emitted(tmp_path_factory) -> baseline.Emission:
    return baseline.emit(tmp_path_factory.mktemp("semantic-model-hub"))


@pytest.fixture(scope="module")
def files(emitted) -> dict[str, bytes]:
    return emitted.files


@pytest.fixture(scope="module")
def reports(emitted) -> dict[str, dict]:
    return emitted.reports


@pytest.fixture(scope="module")
def digests(files) -> dict[str, dict]:
    return {product: baseline.digest(files, product) for product in baseline.PRODUCTS}


def _relationship(digest: dict, source: str, target: str) -> dict:
    (match,) = [
        item for item in digest["relationships"] if (item["from"], item["to"]) == (source, target)
    ]
    return match


def _measures(digest: dict) -> dict[str, str]:
    return {name: table for table, body in digest["tables"].items() for name in body["measures"]}


# --- the hub itself ---------------------------------------------------------------------


@pytest.mark.parametrize("domain", ["billing", "party"])
def test_every_domain_compiles_as_committed(domain: str):
    plan = build_compile_plan(baseline.HUB, domain)
    assert not plan.blocked, [item.render() for item in plan.diagnostics.items]


@pytest.mark.parametrize(
    "command",
    ["compile --all --emit --confirm-emit"]
    + [f"emit-gold {product} --confirm-emit" for product in baseline.PRODUCTS],
)
def test_the_hub_emits_with_no_findings(emitted, command: str):
    """Every authored asset is one today's toolkit accepts without a practice finding."""
    assert "finding(s)" not in emitted.outputs[command], emitted.outputs[command]


# --- named assertions: invoicing, the product that holds everything ---------------------


class TestInvoicingRelationships:
    def test_one_date_role_is_active_and_it_is_the_declared_primary(self, digests):
        model = digests["invoicing"]
        roles = {
            item["from"]: item["active"]
            for item in model["relationships"]
            if item["to"] == "dim_date.full_date"
        }
        assert roles == {
            "fact_invoice.invoice_date": True,
            "fact_invoice.due_date": False,
            "fact_payment.payment_date": False,
            # DD-268: the role on the timestamp `posted_at` relates through its date key.
            "fact_payment.posted_at_date": False,
        }

    def test_the_declared_primary_keeps_the_fact_to_fact_edge_active(self, digests):
        model = digests["invoicing"]
        assert _relationship(model, "fact_payment.invoice_sk", "fact_invoice.invoice_sk")["active"]
        # ... so the direct route to the customer is the one the resolver deactivates.
        payer = _relationship(model, "fact_payment.customer_sk", "dim_customer.customer_sk")
        assert payer["active"] is False

    def test_the_inactive_customer_role_stays_inactive(self, digests):
        model = digests["invoicing"]
        billed = _relationship(
            model, "fact_invoice.billed_to_customer_sk", "dim_customer.customer_sk"
        )
        ship_to = _relationship(
            model, "fact_invoice.ship_to_customer_sk", "dim_customer.customer_sk"
        )
        assert (billed["active"], ship_to["active"]) == (True, False)

    def test_the_excluded_relationship_is_absent(self, digests):
        edges = {(item["from"], item["to"]) for item in digests["invoicing"]["relationships"]}
        assert (
            "dim_customer.head_office_country_country_sk",
            "dim_country.country_sk",
        ) not in edges
        assert len(edges) == 9

    def test_the_authored_cross_filter_filters_both_ways(self, digests):
        outrigger = _relationship(
            digests["invoicing"], "dim_customer.country_country_sk", "dim_country.country_sk"
        )
        assert outrigger["cross_filter"] == "bothDirections"
        others = [item for item in digests["invoicing"]["relationships"] if item is not outrigger]
        assert {item["cross_filter"] for item in others} == {"oneDirection"}


class TestInvoicingMeasuresAndColumns:
    def test_every_measure_of_both_domains_is_homed_on_its_table(self, digests):
        assert _measures(digests["invoicing"]) == {
            "Total Invoice Amount": "fact_invoice",
            "Total Cost": "fact_invoice",
            "Margin": "fact_invoice",
            "Amount by Due Date": "fact_invoice",
            "Paid Amount": "fact_payment",
            "Paid by Payment Date": "fact_payment",
            "Paid by Posted Date": "fact_payment",
            "Customer Count": "dim_customer",
        }

    def test_the_userelationship_measures_name_the_inactive_roles(self, digests):
        measures = digests["invoicing"]["tables"]["fact_invoice"]["measures"]
        assert (
            "USERELATIONSHIP(fact_invoice[due_date], dim_date[full_date])"
            in (measures["Amount by Due Date"]["expression"])
        )
        payment = digests["invoicing"]["tables"]["fact_payment"]["measures"]
        assert (
            "USERELATIONSHIP(fact_payment[payment_date], dim_date[full_date])"
            in (payment["Paid by Payment Date"]["expression"])
        )

    def test_hidden_and_excluded_columns(self, digests):
        columns = digests["invoicing"]["tables"]["fact_invoice"]["columns"]
        assert columns["cost"]["hidden"] is True
        assert columns["amount"]["hidden"] is False
        assert "internal_note" not in columns

    def test_report_objects(self, digests):
        model = digests["invoicing"]
        assert set(model["perspectives"]) == {"Customers", "Finance"}
        assert set(model["perspectives"]["Finance"]) == {"fact_invoice", "fact_payment"}
        assert model["calculation_groups"]["date_basis"]["precedence"] == 20
        assert "time-intelligence" in model["calculation_groups"]
        assert [item.split(",")[0] for item in model["parameters"]["finance_measure"]["items"]] == [
            '("Invoiced"',
            '("Paid"',
            '("Customers"',
        ]


# --- named assertions: customers, the dimension-only reader of the shared domain ---------


class TestCustomers:
    def test_holds_only_the_shared_domain(self, digests):
        model = digests["customers"]
        assert set(model["tables"]) == {"dim_customer", "dim_country"}
        assert _measures(model) == {"Customer Count": "dim_customer"}
        assert [(item["from"], item["to"]) for item in model["relationships"]] == [
            ("dim_customer.country_country_sk", "dim_country.country_sk")
        ]
        assert model["calculation_groups"] == {}
        assert model["parameters"] == {}

    def test_no_reference_is_skipped(self, reports):
        """DD-266: each product file names only tables its product holds, so nothing is
        skipped. The ship-to exception is in ``invoicing.ttl`` alone; the same value in
        ``customers.ttl`` fails (``test_gold_product_model_files.py``)."""
        for product in baseline.PRODUCTS:
            assert "references_outside_product" not in reports[product]


# --- named assertions: invoicing-external, a selection over the same domains ------------


class TestInvoicingExternal:
    """DD-266 §4: the same two domains as `invoicing`, narrowed in the product file."""

    def test_only_the_selected_tables(self, digests):
        model = digests["invoicing-external"]
        assert set(model["tables"]) == {"fact_invoice", "dim_customer", "dim_country", "dim_date"}

    def test_selected_columns_visible_kept_keys_hidden_the_rest_gone(self, digests):
        columns = digests["invoicing-external"]["tables"]["fact_invoice"]["columns"]
        assert {name for name, column in columns.items() if not column["hidden"]} == {
            "amount",
            "ageing_bucket",
            "invoice_date",
            "invoice_id",
        }
        # DD-269: the bucket label keeps the column it sorts by, hidden.
        assert {name for name, column in columns.items() if column["hidden"]} == {
            "ageing_bucket_order",
            "invoice_sk",
            "billed_to_customer_sk",
            "ship_to_customer_sk",
        }
        assert "cost" not in columns and "due_date" not in columns
        assert "days_past_due" not in columns

    def test_an_unselected_key_of_an_excluded_relationship_is_gone(self, digests):
        columns = digests["invoicing-external"]["tables"]["dim_customer"]["columns"]
        assert "head_office_country_country_sk" not in columns
        assert columns["country_country_sk"]["hidden"] is True

    def test_its_own_measures_and_no_cost(self, digests):
        assert _measures(digests["invoicing-external"]) == {
            "Customer Count": "dim_customer",
            "Invoice Count": "fact_invoice",
            "Total Invoice Amount": "fact_invoice",
        }

    def test_one_date_role(self, digests):
        model = digests["invoicing-external"]
        roles = [item for item in model["relationships"] if item["to"] == "dim_date.full_date"]
        assert [(item["from"], item["active"]) for item in roles] == [
            ("fact_invoice.invoice_date", True)
        ]

    def test_invoicing_is_unaffected(self, digests):
        """Selection changes one model only: invoicing still holds cost and payments."""
        model = digests["invoicing"]
        assert "fact_payment" in model["tables"]
        assert "cost" in model["tables"]["fact_invoice"]["columns"]


# --- the committed baseline -------------------------------------------------------------


@pytest.mark.parametrize("product", baseline.PRODUCTS)
def test_the_digest_matches_the_committed_one(files, product: str):
    committed = (baseline.EXPECTED / baseline.digest_path(product)).read_text(encoding="utf-8")
    assert baseline.render_digest(files, product) == committed, (
        "the semantic model changed; review it, then "
        "`uv run python -m tests.semantic_baseline --update`"
    )


def test_the_same_files_are_emitted(files):
    assert sorted(files) == sorted(baseline.read_expected())


@pytest.mark.parametrize(
    "path",
    sorted(baseline.read_expected()) if baseline.EXPECTED.is_dir() else [],
)
def test_every_pinned_file_is_byte_identical(files, path: str):
    expected = (baseline.EXPECTED / path).read_bytes()
    assert path in files, f"{path} is no longer emitted"
    assert files[path] == expected, f"{path} differs from the committed baseline"


def test_a_second_emit_is_byte_identical(files, tmp_path):
    """The baseline would be flaky if emitting were not deterministic."""
    assert baseline.emit(tmp_path).files == files
