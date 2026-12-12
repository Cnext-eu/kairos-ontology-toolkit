# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Semantic-model assets are read from ``model/products/<product>.ttl`` (DD-266, #1211).

Every case runs on a copy of ``tests/scenarios/semantic-model-hub``, which is migrated: its
domain Gold extensions hold data only, and each product's file holds its model. The
unchanged hub emits its committed baseline (``test_semantic_model_baseline.py``); these
tests change one thing in a copy and check what the toolkit does with it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.hub_utils import publish_root
from tests import semantic_baseline as baseline

_PREFIXES = """@prefix billing: <https://example.test/ontology/billing#> .
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
"""


@pytest.fixture
def hub(tmp_path: Path) -> Path:
    copy = tmp_path / "hub"
    shutil.copytree(baseline.HUB, copy, ignore=shutil.ignore_patterns("expected", ".kairos"))
    return copy


def _run(hub: Path, *command: str):
    previous = Path.cwd()
    saved = os.environ.get("KAIROS_SKILL_CONTEXT")
    os.environ["KAIROS_SKILL_CONTEXT"] = "1"
    try:
        os.chdir(hub)
        return CliRunner().invoke(cli, list(command))
    finally:
        os.chdir(previous)
        if saved is None:
            os.environ.pop("KAIROS_SKILL_CONTEXT", None)
        else:
            os.environ["KAIROS_SKILL_CONTEXT"] = saved


def _append(path: Path, text: str) -> None:
    # Turtle allows a prefix anywhere; customers.ttl declares no `billing:` of its own.
    prefix = "@prefix billing: <https://example.test/ontology/billing#> .\n"
    path.write_text(
        path.read_text(encoding="utf-8") + prefix + text, encoding="utf-8", newline="\n"
    )


def _emit_product(hub: Path, product: str):
    """`compile --all --emit`, then `emit-gold`; the result of the first that fails.

    A product-file error fails `compile --all` already (its product stage), and emit-gold
    the same way.
    """
    compiled = _run(hub, "compile", "--all", "--emit", "--confirm-emit")
    if compiled.exit_code != 0:
        return compiled
    return _run(hub, "emit-gold", product, "--confirm-emit")


def _definition(hub: Path, product: str) -> Path:
    return publish_root(hub) / baseline.definition_path(product)


# --- the refusal of the old form --------------------------------------------------------


def test_a_measure_left_in_the_domain_extension_is_refused(hub: Path):
    _append(
        hub / "model/extensions/billing-gold-ext.ttl",
        """
<https://example.test/ontology/billing> kairos-ext:goldHideColumn "fact_invoice.cost" .
""",
    )
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    assert "gold.model-asset-in-domain-extension" in result.output
    assert "kairos-ext:goldHideColumn" in result.output
    assert "migrate-semantic-model-assets-to-products.md" in result.output
    # #1230: the command is named, and the location reads as the file it was found in.
    assert "kairos-ontology migrate-product-files" in result.output
    assert "Found in the domain extension at https://example.test/ontology/billing" in (
        " ".join(result.output.split())
    )


def test_a_date_role_left_on_the_domain_calendar_is_refused(hub: Path):
    _append(
        hub / "model/extensions/billing-gold-ext.ttl",
        """
billing:BillingCalendar kairos-ext:rolePlayingDate "InvoiceDate=fact_invoice.invoice_date" .
""",
    )
    result = _run(hub, "emit-gold", "invoicing", "--confirm-emit")
    assert result.exit_code != 0
    assert "gold.model-asset-in-domain-extension" in result.output


# --- the product file -------------------------------------------------------------------


def test_a_product_without_a_file_has_no_model_assets(hub: Path):
    (hub / "model/products/customers.ttl").unlink()
    result = _emit_product(hub, "customers")
    assert result.exit_code == 0, result.output
    tables = _definition(hub, "customers") / "tables"
    assert "measure " not in (tables / "dim_customer.tmdl").read_text(encoding="utf-8")
    assert not (_definition(hub, "customers") / "perspectives.tmdl").exists()


def test_a_measure_may_read_the_tables_of_two_domains(hub: Path):
    """The case DD-266 makes possible: one domain's compile could never resolve it."""
    _append(
        hub / "model/products/invoicing.ttl",
        """
<https://example.test/products/invoicing> kairos-ext:measure billing:BilledCustomers .

billing:BilledCustomers a kairos-ext:Measure ;
  kairos-ext:measureId "invoicing.billed-customers" ;
  kairos-ext:measureDisplayName "Billed Customers" ;
  kairos-ext:measureDefinition "Customers with at least one invoice in the filter context." ;
  kairos-ext:measureExpression "CALCULATE(DISTINCTCOUNT(dim_customer[customer_id]), fact_invoice)" ;
  kairos-ext:measureColumnDependency "dim_customer.customer_id" ;
  kairos-ext:measureLifecycleState "approved" ;
  kairos-ext:measureDataType "int64" ;
  kairos-ext:measureFormatString "#,##0" ;
  kairos-ext:measureFolder "Customers" ;
  kairos-ext:measureOwnerRole "Finance Data Owner" ;
  kairos-ext:measureValidationTest "billed-customers-reconciliation" ;
  kairos-ext:measureValidationEvidence "dq-run:billed-customers-v1" .
""",
    )
    result = _emit_product(hub, "invoicing")
    assert result.exit_code == 0, result.output
    tables = _definition(hub, "invoicing") / "tables"
    homed = [
        path.name
        for path in tables.glob("*.tmdl")
        if "measure 'Billed Customers'" in path.read_text(encoding="utf-8")
    ]
    assert len(homed) == 1, homed


def test_a_reference_to_a_table_the_product_does_not_hold_fails(hub: Path):
    """No reference is skipped any more (#1193 machinery): each product file names only
    tables its product holds."""
    _append(
        hub / "model/products/customers.ttl",
        """
<https://example.test/products/customers> kairos-ext:practiceException
  "semantic-model.role-playing-dimension on relationship fact_invoice.ship_to_customer_sk -> dim_customer.customer_sk: ship-to analysis is out of scope" .
""",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "fact_invoice" in result.output


def test_a_hidden_column_of_a_table_the_product_does_not_hold_fails(hub: Path):
    _append(
        hub / "model/products/customers.ttl",
        """
<https://example.test/products/customers> kairos-ext:goldHideColumn "fact_invoice.cost" .
""",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.unknown-hidden-column" in result.output


def test_a_perspective_on_a_class_the_product_does_not_hold_fails(hub: Path):
    _append(
        hub / "model/products/customers.ttl",
        """
billing:Invoice kairos-ext:perspective "Customers" .
""",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.perspective-unknown-table" in result.output


def test_a_date_role_on_a_calendar_no_domain_declares_fails(hub: Path):
    _append(
        hub / "model/products/customers.ttl",
        """
billing:BillingCalendar kairos-ext:rolePlayingDate "InvoiceDate=fact_invoice.invoice_date" .
""",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.product-calendar-unknown" in result.output


def test_a_data_term_in_a_product_file_fails(hub: Path):
    _append(
        hub / "model/products/customers.ttl",
        """
party:Customer kairos-ext:goldTableName "dim_client" .
""",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.data-term-in-product-file" in result.output


def test_a_product_file_without_an_ontology_node_fails(hub: Path):
    (hub / "model/products/customers.ttl").write_text(
        _PREFIXES
        + """
party:Customer kairos-ext:perspective "Customers" .
""",
        encoding="utf-8",
        newline="\n",
    )
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.product-file-ontology-missing" in result.output


def test_a_product_file_that_is_not_turtle_fails_with_its_path(hub: Path):
    _append(hub / "model/products/customers.ttl", "party:Customer kairos-ext:perspective .\n")
    result = _emit_product(hub, "customers")
    assert result.exit_code != 0
    assert "gold.product-file-unparseable" in result.output
    assert "model/products/customers.ttl" in result.output


def test_compile_all_check_fails_on_a_product_file_error(hub: Path):
    """DD-266: a domain compile no longer sees the model, so the product stage of
    ``compile --all --check`` must fail on it, as the domain compile did before."""
    _append(
        hub / "model/products/customers.ttl",
        """
<https://example.test/products/customers> kairos-ext:goldHideColumn "dim_customer.nope" .
""",
    )
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    assert "[error] gold.unknown-hidden-column" in result.output
    assert "model/products/customers.ttl" in result.output


def test_a_product_file_naming_no_product_fails(hub: Path):
    shutil.copy(hub / "model/products/customers.ttl", hub / "model/products/costumers.ttl")
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    assert "gold.unknown-product-file" in result.output
    assert "model/products/costumers.ttl" in result.output


# --- a shape error in a secured product (#1230) -------------------------------------------


def test_a_shape_error_keeps_its_code_when_security_is_required(hub: Path, monkeypatch):
    """Wrapped in security.coverage-unchecked alone, a stale value read as a security issue."""
    from dataclasses import replace

    from kairos_ontology.core.projections.dbt import gold_connection

    declared = gold_connection.load_gold_products
    monkeypatch.setattr(
        gold_connection,
        "load_gold_products",
        lambda root: [replace(item, security_required=True) for item in declared(root)],
    )
    path = hub / "model/products/customers.ttl"
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n<https://example.test/products/customers> kairos-ext:goldExcludeRelationship\n"
        '  "fact_invoice.customer_sk -> dim_customer.customer_sk" .\n',
        encoding="utf-8",
        newline="\n",
    )
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code != 0
    output = " ".join(result.output.split())
    assert "[error] gold.unknown-excluded-relationship:" in output
    assert "model/products/customers.ttl" in output
    assert "security.coverage-unchecked" in output
    assert "(gold.unknown-excluded-relationship, reported above)" in output


# --- kairos-ext:measureHomeTable (DD-267, #1111) ----------------------------------------

_REVENUE_PER_CUSTOMER = """
<https://example.test/products/invoicing> kairos-ext:measure billing:RevenuePerCustomer .

billing:RevenuePerCustomer a kairos-ext:Measure ;
  kairos-ext:measureId "invoicing.revenue-per-customer" ;
  kairos-ext:measureDisplayName "Revenue per Customer" ;
  kairos-ext:measureDefinition "Invoiced amount divided by the customers in the filter context." ;
  kairos-ext:measureExpression "DIVIDE([Total Invoice Amount], [Customer Count])" ;
  kairos-ext:measureDependency billing:TotalInvoiceAmount ,
    <https://example.test/ontology/party#CustomerCount> ;
  kairos-ext:measureLifecycleState "provisional" ;
  kairos-ext:measureDataType "decimal" ;
  kairos-ext:measureFormatString "#,##0.00" ;
  kairos-ext:measureFolder "Finance"{home} .
"""


def _ratio(hub: Path, *homes: str) -> None:
    declared = "".join(f' ;\n  kairos-ext:measureHomeTable "{home}"' for home in homes)
    _append(hub / "model/products/invoicing.ttl", _REVENUE_PER_CUSTOMER.format(home=declared))


def _homes(hub: Path, display_name: str) -> list[str]:
    tables = _definition(hub, "invoicing") / "tables"
    return [
        path.stem
        for path in tables.glob("*.tmdl")
        if f"measure '{display_name}'" in path.read_text(encoding="utf-8")
    ]


def test_a_ratio_of_a_fact_and_a_dimension_measure_needs_a_declared_home(hub: Path):
    """#1111: the two measures live on fact_invoice and dim_customer. No rule can pick one
    without choosing for the author, so the refusal names the term that lets them."""
    _ratio(hub)
    result = _emit_product(hub, "invoicing")
    assert result.exit_code != 0
    output = " ".join(result.output.split())
    assert "measure.ambiguous-home-table" in output
    assert "kairos-ext:measureHomeTable" in output


def test_a_declared_home_table_places_the_ratio(hub: Path):
    _ratio(hub, "fact_invoice")
    result = _emit_product(hub, "invoicing")
    assert result.exit_code == 0, result.output
    assert _homes(hub, "Revenue per Customer") == ["fact_invoice"]


def test_a_home_table_the_measure_does_not_read_is_refused(hub: Path):
    _ratio(hub, "fact_payment")
    result = _emit_product(hub, "invoicing")
    assert result.exit_code != 0
    output = " ".join(result.output.split())
    assert "measure.home-table-not-read" in output
    assert "('dim_customer', 'fact_invoice')" in output


def test_a_home_table_on_a_measure_its_dependencies_place_is_refused(hub: Path):
    """Fail-closed like goldExcludeRelationship: a choice with nothing to choose between
    would outlive its reason."""
    path = hub / "model/products/invoicing.ttl"
    text = path.read_text(encoding="utf-8")
    anchor = 'kairos-ext:measureId "party.customer-count" ;'
    assert text.count(anchor) == 1
    path.write_text(
        text.replace(anchor, anchor + '\n  kairos-ext:measureHomeTable "dim_customer" ;'),
        encoding="utf-8",
        newline="\n",
    )
    result = _emit_product(hub, "invoicing")
    assert result.exit_code != 0
    output = " ".join(result.output.split())
    assert "measure.home-table-unused" in output
    assert "already place it on 'dim_customer'" in output


def test_two_home_tables_are_contradictory(hub: Path):
    _ratio(hub, "fact_invoice", "dim_customer")
    result = _emit_product(hub, "invoicing")
    assert result.exit_code != 0
    output = " ".join(result.output.split())
    assert "measure home table must have exactly one value" in output
