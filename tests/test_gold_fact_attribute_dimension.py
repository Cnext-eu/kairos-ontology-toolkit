# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A dimension from the attributes of a fact, as the relationship guide describes (#1241).

``Invoice`` stands for the shipment and ``LineCheck`` for the check of one. The attributes
get a class of their own, bound to the source the fact is bound to, so both facts can relate
to one dimension instead of copying attributes with lookup measures.
"""

from __future__ import annotations

from pathlib import Path

from kairos_ontology.core.compiler.kernel import build_compile_plan
from kairos_ontology.core.projections.dbt.gold_connection import GoldProductConfig
from kairos_ontology.core.projections.medallion_gold_projector import plan_gold_from_compile_plans
from tests.test_gold_product_scope import _hub

_PRODUCT = GoldProductConfig(name="invoicing", domains=("billing", "party"))

_ONTOLOGY = """
billing:InvoiceProfile a owl:Class ; rdfs:label "Invoice profile" ;
  rdfs:comment "The describing attributes of an invoice." .
billing:profile_id a owl:DatatypeProperty ;
  rdfs:domain billing:InvoiceProfile ; rdfs:range xsd:string ; rdfs:comment "Invoice number." .
billing:issue_date a owl:DatatypeProperty ;
  rdfs:domain billing:InvoiceProfile ; rdfs:range xsd:date ; rdfs:comment "Issue date." .
billing:profile a owl:ObjectProperty ;
  rdfs:domain billing:Invoice ; rdfs:range billing:InvoiceProfile ; rdfs:comment "Attributes." .
billing:LineCheck a owl:Class ; rdfs:label "Line check" ; rdfs:comment "One invoice check." .
billing:check_id a owl:DatatypeProperty ;
  rdfs:domain billing:LineCheck ; rdfs:range xsd:string ; rdfs:comment "Check number." .
billing:checkOf a owl:ObjectProperty ;
  rdfs:domain billing:LineCheck ; rdfs:range billing:InvoiceProfile ; rdfs:comment "Checked." .
"""

_GOLD = """
billing:InvoiceProfile
  kairos-ext:goldTableType "dimension" ;
  kairos-ext:goldTableName "dim_invoice" ;
  kairos-ext:goldSourceModel "invoiceprofile" ;
  kairos-ext:goldSourceVersion "1.0.0" ;
  kairos-ext:dimensionExposure "current-only" ;
  kairos-ext:dimensionVersionBinding "current" .
billing:LineCheck
  kairos-ext:goldTableType "fact" ;
  kairos-ext:goldTableName "fact_check" ;
  kairos-ext:goldSourceModel "linecheck" ;
  kairos-ext:goldSourceVersion "1.0.0" ;
  kairos-ext:factGrain "one row per check" ;
  kairos-ext:factType "transaction" ;
  kairos-ext:dimensionVersionBinding "current" .
"""

_BINDING = """apiVersion: kairos.eu/v5
kind: EntityBinding
metadata: {{name: {name}, domain: billing}}
source: {{relation: erp.invoices}}
target: {{class: "billing:{cls}"}}
grain: {{columns: [invoice_id]}}
identity: {{strategy: source-natural, sourceKey: [invoice_id]}}
load: {{mode: full-refresh}}
fields:
{fields}{relationships}quality:
  - {{kind: unique, columns: [invoice_id]}}
  - {{kind: not-null, columns: [invoice_id]}}
"""


def _relationship(name: str) -> str:
    return f"""  - property: billing:{name}
    target: billing:InvoiceProfile
    join: [{{local: invoice_id, foreign: invoice_id}}]
    cardinality: many-to-one
    mode: non-temporal
    missingParent: error
    ambiguousParent: error
"""


def _append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _codes(plan) -> list[str]:
    return [item.code for item in plan.diagnostics.items]


def test_two_facts_share_a_dimension_bound_to_the_source_of_one(tmp_path: Path):
    hub = _hub(tmp_path)
    _append(hub / "model/ontologies/billing.ttl", _ONTOLOGY)
    _append(hub / "model/extensions/billing-gold-ext.ttl", _GOLD)
    bindings = hub / "integration" / "bindings"
    (bindings / "profile.binding.yaml").write_text(
        _BINDING.format(
            name="erp-invoice-profile",
            cls="InvoiceProfile",
            fields=(
                "  - {property: billing:profile_id, expression: invoice_id}\n"
                "  - {property: billing:issue_date, expression: invoice_date}\n"
            ),
            relationships="",
        ),
        encoding="utf-8",
    )
    (bindings / "check.binding.yaml").write_text(
        _BINDING.format(
            name="erp-line-check",
            cls="LineCheck",
            fields="  - {property: billing:check_id, expression: invoice_id}\n",
            relationships="relationships:\n" + _relationship("checkOf"),
        ),
        encoding="utf-8",
    )
    invoice = bindings / "invoice.binding.yaml"
    invoice.write_text(
        invoice.read_text(encoding="utf-8").replace(
            "quality:\n", _relationship("profile") + "quality:\n"
        ),
        encoding="utf-8",
    )

    plans = [build_compile_plan(hub, domain) for domain in _PRODUCT.domains]
    assert not any(plan.blocked for plan in plans), [_codes(plan) for plan in plans]
    logical, _physical = plan_gold_from_compile_plans(plans, _PRODUCT)

    roles = {table.name: table.role.value for table in logical.tables}
    assert roles["dim_invoice"] == "dimension"
    assert roles["fact_invoice"] == roles["fact_check"] == "fact"
    to_the_dimension = {
        item.source_table: item.is_active
        for item in logical.relationships
        if item.target_table == "dim_invoice"
    }
    assert to_the_dimension == {"fact_invoice": True, "fact_check": True}
    codes = {code for code, _message, _resource in logical.advisories}
    assert not codes & {"gold.duplicate-dimension", "gold.fact-to-fact"}


def test_one_class_cannot_be_the_fact_and_the_dimension(tmp_path: Path):
    hub = _hub(tmp_path)
    _append(
        hub / "model/extensions/billing-gold-ext.ttl",
        '\nbilling:Invoice kairos-ext:goldTableType "dimension" .\n',
    )
    plan = build_compile_plan(hub, "billing")
    assert plan.blocked and "policy.contradictory-values" in _codes(plan)
