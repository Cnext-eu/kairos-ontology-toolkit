# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A product file selects what its semantic model holds (DD-266 §4, #1211).

The happy path is pinned in ``test_semantic_model_baseline.py`` (product
``invoicing-external``). These tests change the selection in a copy of
``tests/scenarios/semantic-model-hub`` and check the failures and edges.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests import semantic_baseline as baseline
from tests.test_gold_product_model_files import _append, _emit_product, _run

_EXTERNAL = "model/products/invoicing-external.ttl"
_HEADER = """@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

<https://example.test/products/invoicing-external> a owl:Ontology ;
"""


@pytest.fixture
def hub(tmp_path: Path) -> Path:
    copy = tmp_path / "hub"
    shutil.copytree(baseline.HUB, copy, ignore=shutil.ignore_patterns("expected", ".kairos"))
    return copy


def _external(hub: Path, body: str) -> None:
    """Replace the external product's file with *body* on its owl:Ontology resource."""
    (hub / _EXTERNAL).write_text(_HEADER + body, encoding="utf-8", newline="\n")


def _report(hub: Path, product: str) -> dict:
    from kairos_ontology.core.hub_utils import publish_root

    path = publish_root(hub) / "powerbi" / product / f"{product}-gold-product.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_an_unknown_table_fails(hub: Path):
    _external(hub, '  kairos-ext:goldSelectTable "fact_invoice" , "fact_nowhere" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "gold.unknown-selected-table" in result.output
    assert "fact_nowhere" in result.output


def test_an_unknown_column_fails(hub: Path):
    _external(hub, '  kairos-ext:goldSelectColumn "fact_invoice.no_such_column" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "gold.unknown-selected-column" in result.output


def test_a_column_value_without_a_table_fails(hub: Path):
    _external(hub, '  kairos-ext:goldSelectColumn "amount" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "gold.unknown-selected-column" in result.output


def test_a_domain_that_contributes_no_table_fails(hub: Path):
    _external(hub, '  kairos-ext:goldSelectTable "dim_customer" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "gold.product-domain-unused" in result.output
    assert "billing" in result.output


def test_a_domain_whose_only_table_is_its_calendar_is_used(hub: Path):
    """billing declares the calendar; selecting `dim_date` uses it."""
    _external(hub, '  kairos-ext:goldSelectTable "dim_customer" , "dim_date" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code == 0, result.output
    assert _report(hub, "invoicing-external")["calendar"] is not None


def test_a_key_to_a_table_left_out_is_not_unresolved(hub: Path):
    """fact_invoice keeps its customer keys, but dim_customer is not selected: a choice,
    not a missing domain."""
    _external(hub, '  kairos-ext:goldSelectTable "fact_invoice" , "dim_country" .\n')
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code == 0, result.output
    report = _report(hub, "invoicing-external")
    assert not report.get("unresolved_relationships")
    assert {table["name"] for table in report["tables"]} == {"fact_invoice", "dim_country"}


def test_a_measure_on_a_table_left_out_fails(hub: Path):
    _append(
        hub / _EXTERNAL,
        """
<https://example.test/products/invoicing-external>
  kairos-ext:measure billing:PaidAmount .

billing:PaidAmount a kairos-ext:Measure ;
  kairos-ext:measureId "billing.paid-amount" ;
  kairos-ext:measureDefinition "Sum of payments." ;
  kairos-ext:measureExpression "SUM(fact_payment[paid_amount])" ;
  kairos-ext:measureColumnDependency "fact_payment.paid_amount" ;
  kairos-ext:measureLifecycleState "provisional" ;
  kairos-ext:measureDataType "decimal" ;
  kairos-ext:measureFormatString "#,##0.00" ;
  kairos-ext:measureFolder "Payments" .
""",
    )
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "fact_payment" in result.output


def test_hiding_a_column_the_selection_left_out_fails(hub: Path):
    _append(
        hub / _EXTERNAL,
        """
<https://example.test/products/invoicing-external> kairos-ext:goldHideColumn "fact_invoice.cost" .
""",
    )
    result = _emit_product(hub, "invoicing-external")
    assert result.exit_code != 0
    assert "gold.unknown-hidden-column" in result.output


def test_a_selection_in_a_domain_extension_is_refused(hub: Path):
    _append(
        hub / "model/extensions/billing-gold-ext.ttl",
        """
<https://example.test/ontology/billing> kairos-ext:goldSelectTable "fact_invoice" .
""",
    )
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    assert "gold.model-asset-in-domain-extension" in result.output
    assert "kairos-ext:goldSelectTable" in result.output


def test_security_fails_closed_when_the_granted_dimension_is_left_out(tmp_path: Path):
    """DD-266 §9: selection is not a way around row-level security."""
    hub = tmp_path / "rls-hub"
    source = Path(__file__).parent / "scenarios" / "rls-hub"
    shutil.copytree(source, hub, ignore=shutil.ignore_patterns("expected", ".kairos"))
    (hub / "model/products/sales.ttl").write_text(
        """@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

<https://example.test/products/sales> a owl:Ontology ;
  kairos-ext:goldSelectTable "fact_invoice" , "dim_client" , "fact_exchange_rate" ;
  kairos-ext:practiceException
    "semantic-model.connected-tables on table fact_exchange_rate: public reference rates" ,
    "semantic-model.snapshot-fact-shape on table fact_exchange_rate: no calendar here" .
""",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    assert "[error] security." in result.output
