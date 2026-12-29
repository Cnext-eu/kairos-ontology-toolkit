# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The currency of an amount column, and measures that mix currencies (#1310, DD-275)."""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner
from rdflib import Graph

from kairos_ontology.core.projections.dbt.bpa_profile import parse_bpa_ignore
from kairos_ontology.core.projections.dbt.gold_shape_checks import (
    aggregated_columns,
    check_model_shape,
)
from kairos_ontology.core.projections.dbt.gold_specs import (
    GoldColumnSpec,
    GoldContractError,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldTableSpec,
)
from kairos_ontology.core.projections.dbt.policy_bind import bind_policy_facts, bind_product_model
from kairos_ontology.core.projections.dbt.policy_common import PolicyNormalizationError
from kairos_ontology.core.projections.dbt.policy_normalize import (
    _normalize_amount_currencies,
    normalize_product_model,
)
from kairos_ontology.core.projections.dbt.policy_specs import (
    AuthoredValuesFact,
    CanonicalTypeKind,
    CanonicalTypeSpec,
    GoldProductFact,
    GoldTableRole,
    MeasureLifecycle,
)
from kairos_ontology.core.reference_lists import iso_currency_codes
from tests import semantic_baseline

MIXED = "gold.mixed-currency-sum"
UNDECLARED = "gold.amount-currency-undeclared"
PRACTICE = "semantic-model.currency-safe-measure"

_ISO_TTL = """
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix iso: <https://www.kairosflow.ai/ont/iso4217#> .
<https://www.kairosflow.ai/ont/iso4217> a owl:Ontology .
iso:CurrencyCode a owl:Class ; rdfs:label "ISO 4217 currency code" .
iso:EUR a owl:NamedIndividual, iso:CurrencyCode ; rdf:value "EUR" ; rdfs:label "Euro" .
iso:BEF a owl:NamedIndividual, iso:CurrencyCode ; rdf:value "BEF" ; rdfs:label "Franc" ;
  owl:deprecated true .
"""


# --- The declaration -----------------------------------------------------------------


def _read(*values, codes=()):
    fact = GoldProductFact(
        ontology_uri="urn:billing",
        profile=None,
        schema=None,
        measure_refs=None,
        calendar_refs=None,
        tables=(),
        measures=(),
        calendars=(),
        amount_currencies=AuthoredValuesFact("urn:billing", "goldAmountCurrency", values),
        currency_codes=codes,
    )
    return _normalize_amount_currencies(fact)


class TestDeclaration:
    def test_both_forms_are_read(self):
        column, code = _read(
            "fact_invoice.amount=column:Fact_Invoice.currency_code",
            "fact_invoice.amount_reporting = code:USD",
        )
        assert (column.column, column.currency_column, column.code) == (
            "amount",
            "currency_code",
            "",
        )
        assert (code.column, code.currency_column, code.code) == ("amount_reporting", "", "USD")

    @pytest.mark.parametrize(
        ("values", "code"),
        [
            (("fact_invoice.amount",), "gold.invalid-amount-currency"),
            (("amount=code:USD",), "gold.invalid-amount-currency"),
            (("f.amount=USD",), "gold.invalid-amount-currency"),
            (("f.amount=code:usd",), "gold.invalid-amount-currency"),
            (("f.amount=code:EURO",), "gold.invalid-amount-currency"),
            (("f.amount=column:f.amount",), "gold.invalid-amount-currency"),
            (("f.amount=column:dim_company.currency",), "gold.amount-currency-other-table"),
            (("f.amount=code:USD", "F.Amount=code:EUR"), "gold.duplicate-amount-currency"),
        ],
    )
    def test_a_bad_value_fails(self, values, code):
        with pytest.raises(PolicyNormalizationError) as excinfo:
            _read(*values)
        assert excinfo.value.code == code

    def test_a_code_is_checked_against_iso_4217_when_the_list_is_there(self):
        codes = iso_currency_codes(Graph().parse(data=_ISO_TTL, format="turtle"))
        assert codes == (("BEF", True), ("EUR", False))
        assert not _read("f.a=code:EUR", codes=codes)[0].withdrawn
        assert _read("f.a=code:BEF", codes=codes)[0].withdrawn
        with pytest.raises(PolicyNormalizationError, match="not an ISO 4217 code") as excinfo:
            _read("f.a=code:QQQ", codes=codes)
        assert excinfo.value.code == "gold.unknown-currency-code"
        assert _read("f.a=code:QQQ")[0].code == "QQQ"  # no list, only the form is checked
        assert iso_currency_codes(Graph()) == ()

    def test_the_binder_reads_the_list_from_its_graph(self, tmp_path):
        path = tmp_path / "billing-gold-ext.ttl"
        path.write_text(
            "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n"
            '<urn:billing> kairos-ext:goldAmountCurrency "f.a=code:EUR" .\n',
            encoding="utf-8",
        )
        graph = Graph().parse(data=_ISO_TTL, format="turtle")
        facts = bind_policy_facts(graph, ontology_uri="urn:billing", gold_extension=str(path))
        assert facts.gold.amount_currencies.values == ("f.a=code:EUR",)
        assert ("EUR", False) in facts.gold.currency_codes

    def test_a_product_file_refuses_it(self, tmp_path):
        path = tmp_path / "sales.ttl"
        path.write_text(
            "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n"
            "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
            '<urn:sales> a owl:Ontology ; kairos-ext:goldAmountCurrency "f.a=code:EUR" .\n',
            encoding="utf-8",
        )
        with pytest.raises(PolicyNormalizationError) as excinfo:
            normalize_product_model(bind_product_model(path, "sales"))
        assert excinfo.value.code == "gold.data-term-in-product-file"


# --- The checks ----------------------------------------------------------------------


def _column(name, kind=CanonicalTypeKind.DECIMAL, **extra):
    return GoldColumnSpec(
        source_name=name,
        name=name,
        canonical_type=CanonicalTypeSpec(kind),
        nullable=True,
        role="business",
        comment="",
        provenance=(),
        **extra,
    )


def _table(name, role, *columns):
    return GoldTableSpec(
        resource_uri=f"urn:{name}",
        name=name,
        schema_name="gold",
        role=role,
        source_model=name,
        source_version="1",
        columns=columns,
        primary_key="",
    )


TABLES = (
    _table(
        "fact_sale",
        GoldTableRole.FACT,
        _column("amount", currency_column="currency_sk"),
        _column("amount_usd", currency_code="USD"),
        _column("cost"),
        _column("quantity"),
        _column("currency_sk", CanonicalTypeKind.STRING),
        _column("sale_id", CanonicalTypeKind.STRING),
    ),
    _table("dim_currency", GoldTableRole.DIMENSION, _column("code", CanonicalTypeKind.STRING)),
)
JOIN = GoldRelationshipSpec(
    name="currency",
    source_table="fact_sale",
    source_column="currency_sk",
    target_table="dim_currency",
    target_column="currency_sk",
    cardinality="many-to-one",
    version_binding=None,
)


def _measure(expression, name="m", data_type="decimal", **extra):
    return GoldMeasureSpec(
        resource_uri=f"urn:{name}",
        measure_id=name,
        definition="d",
        expression=expression,
        lifecycle=MeasureLifecycle.APPROVED,
        home_table="fact_sale",
        column_dependencies=(("fact_sale", "amount"),),
        measure_dependencies=(),
        data_type=data_type,
        format_string="0",
        folder="",
        owner_role="",
        tests=(),
        evidence=(),
        emitted=True,
        **extra,
    )


def _findings(*measures, join=JOIN, exceptions=()):
    found = check_model_shape(TABLES, (join,), tuple(exceptions), measures=measures)
    return [item for item in found if item.code in (MIXED, UNDECLARED)]


def _codes(expression, **extra):
    join = extra.pop("join", JOIN)
    return [item.code for item in _findings(_measure(expression, **extra), join=join)]


class TestMixedCurrency:
    @pytest.mark.parametrize(
        "expression",
        [
            "SUM(fact_sale[amount])",
            "sum ( 'fact_sale'[Amount] )",
            "SUM([amount])",
            "AVERAGE(fact_sale[amount])",
            "AVERAGEX(fact_sale, fact_sale[amount])",
            "MAX(fact_sale[amount])",
            "PERCENTILEX.INC(fact_sale, fact_sale[amount], 0.9)",
            "TOTALYTD(SUM(fact_sale[amount]), dim_date[full_date])",
            "DIVIDE(SUM(fact_sale[amount]), SUM(fact_sale[quantity]))",
            # The selector is not the currency: its fallback still adds up local amounts.
            "SWITCH(SELECTEDVALUE('Reporting Currency'[Reporting Currency]), "
            '"USD", SUM(fact_sale[amount_usd]), SUM(fact_sale[amount]))',
            # These name the relationship, not a currency.
            "CALCULATE(SUM(fact_sale[amount]), "
            "USERELATIONSHIP(fact_sale[currency_sk], dim_currency[currency_sk]))",
            "CALCULATE(SUM(fact_sale[amount]), "
            "TREATAS(VALUES(dim_currency[currency_sk]), fact_sale[currency_sk]))",
            'SUM(fact_sale[amount]) // HASONEVALUE(dim_currency[code])',
        ],
    )
    def test_an_unguarded_aggregation_is_reported(self, expression):
        assert _codes(expression) == [MIXED]

    @pytest.mark.parametrize(
        "expression",
        [
            "IF(HASONEVALUE(fact_sale[currency_sk]), SUM(fact_sale[amount]))",
            "IF(HASONEVALUE(dim_currency[code]), SUM(fact_sale[amount]))",
            "SUMX(VALUES(dim_currency[code]), CALCULATE(SUM(fact_sale[amount])))",
            "SUM(fact_sale[amount_usd])",
            "CALCULATE(COUNTROWS(fact_sale), fact_sale[amount] > 0)",
            "DISTINCTCOUNT(fact_sale[amount])",
            "[Revenue] - [Cost]",
            "TOTALYTD([Revenue], dim_date[full_date])",
            'SWITCH(SELECTEDVALUE(Picker[Picker]), "Revenue", [Revenue], [Cost])',
        ],
    )
    def test_a_safe_measure_is_not(self, expression):
        assert _codes(expression) == []

    def test_an_inactive_currency_dimension_guards_only_when_applied(self):
        inactive = replace(JOIN, is_active=False)
        guard = "IF(HASONEVALUE(dim_currency[code]), CALCULATE(SUM(fact_sale[amount]){}))"
        applied = ", USERELATIONSHIP(fact_sale[currency_sk], dim_currency[currency_sk])"
        assert _codes(guard.format(""), join=inactive) == [MIXED]
        assert _codes(guard.format(applied), join=inactive) == []

    def test_the_message_names_the_columns(self):
        (finding,) = _findings(_measure("SUM(fact_sale[amount])", name="revenue"))
        assert "'revenue'" in finding.message
        assert "fact_sale[amount] (currency in fact_sale[currency_sk])" in finding.message
        assert f"{PRACTICE} on measure revenue" in finding.message

    def test_an_exception_excuses_it_and_a_stale_one_fails(self):
        excuse = parse_bpa_ignore(f"{PRACTICE} on measure m: only guarded measures read it")
        assert _findings(_measure("SUM(fact_sale[amount])"), exceptions=(excuse,)) == []
        with pytest.raises(GoldContractError, match="gold.bpa-ignore-unused"):
            _findings(_measure("SUM(fact_sale[amount_usd])"), exceptions=(excuse,))

    def test_an_intent_measure_is_not_judged(self):
        measure = replace(_measure("SUM(fact_sale[amount])"), emitted=False)
        assert _findings(measure) == []

    def test_parentheses_in_names_do_not_end_the_call(self):
        measure = _measure("SUMX('Sales (all)', 'Sales (all)'[x)] * fact_sale[amount])")
        assert ("fact_sale", "amount") in aggregated_columns(measure)


class TestUndeclaredCurrency:
    def test_a_currency_measure_on_an_undeclared_amount(self):
        assert _codes("SUM(fact_sale[cost])", data_type="currency") == [UNDECLARED]
        assert _codes("SUM(fact_sale[cost])", data_type="decimal") == []

    @pytest.mark.parametrize(
        "expression",
        [
            "SUMX(fact_sale, fact_sale[quantity] * fact_sale[amount_usd])",
            "DIVIDE(SUM(fact_sale[amount_usd]), SUM(fact_sale[quantity]))",
            "[Revenue]",
            "DISTINCTCOUNT(fact_sale[cost])",
            "MAX(fact_sale[sale_id])",
        ],
    )
    def test_not_reported(self, expression):
        assert _codes(expression, data_type="currency") == []


# --- Through the compiler ---------------------------------------------------------------


def _hub(tmp_path: Path, *values: str, currency_measure: bool = False, iso: bool = False) -> Path:
    hub = tmp_path / "source"
    shutil.copytree(
        semantic_baseline.HUB, hub, ignore=shutil.ignore_patterns("expected", ".kairos")
    )
    path = hub / "model/extensions/billing-gold-ext.ttl"
    text = path.read_text(encoding="utf-8")
    lines = "".join(f'  kairos-ext:goldAmountCurrency "{value}" ;\n' for value in values)
    anchor = '  kairos-ext:goldSchema "gold_billing" ;\n'
    assert anchor in text
    path.write_text(text.replace(anchor, anchor + lines), encoding="utf-8")
    if currency_measure:
        path = hub / "model/products/invoicing.ttl"
        text = path.read_text(encoding="utf-8")
        assert 'measureDataType "decimal"' in text
        path.write_text(
            text.replace('measureDataType "decimal"', 'measureDataType "currency"'),
            encoding="utf-8",
        )
    if iso:
        (hub / "model/iso4217.ttl").write_text(_ISO_TTL, encoding="utf-8")
        catalog = hub / "catalog-v001.xml"
        catalog.write_text(
            catalog.read_text(encoding="utf-8").replace(
                "</catalog>",
                '  <uri name="https://www.kairosflow.ai/ont/iso4217" uri="model/iso4217.ttl"/>\n'
                "</catalog>",
            ),
            encoding="utf-8",
        )
        path = hub / "model/ontologies/billing.ttl"
        path.write_text(
            path.read_text(encoding="utf-8").replace(
                "  owl:imports <https://example.test/ontology/party> ;",
                "  owl:imports <https://example.test/ontology/party> ,\n"
                "    <https://www.kairosflow.ai/ont/iso4217> ;",
            ),
            encoding="utf-8",
        )
    return hub


def _check(hub: Path, monkeypatch):
    from kairos_ontology.cli.main import cli

    monkeypatch.chdir(hub)
    monkeypatch.setitem(os.environ, "KAIROS_SKILL_CONTEXT", "1")
    return CliRunner().invoke(cli, ["compile", "--all", "--check"])


class TestCompile:
    def test_a_declared_local_amount_is_reported_per_product(self, tmp_path, monkeypatch):
        # invoicing-external leaves customer_id out: the declaration is judged on the
        # domain's table, so that product does not fail, and its measure is still reported.
        hub = _hub(tmp_path, "fact_invoice.amount=column:fact_invoice.customer_id")
        result = _check(hub, monkeypatch)
        assert result.exit_code == 0, result.output
        assert MIXED in result.output
        assert "billing.total-invoice-amount" in result.output

    def test_an_amount_a_product_leaves_out_does_not_fail_it(self, tmp_path, monkeypatch):
        hub = _hub(tmp_path, "fact_invoice.cost=code:EUR")
        result = _check(hub, monkeypatch)
        assert result.exit_code == 0, result.output

    def test_a_currency_measure_without_a_declaration(self, tmp_path, monkeypatch):
        result = _check(_hub(tmp_path, currency_measure=True), monkeypatch)
        assert result.exit_code == 0, result.output
        assert UNDECLARED in result.output

    @pytest.mark.parametrize(
        "value",
        [
            "fact_invoice.no_such_amount=code:EUR",
            "fact_invoice.amount=column:fact_invoice.no_such_currency",
            "fact_nowhere.amount=code:EUR",
            "fact_invoice.internal_note=code:EUR",  # excluded from Gold
        ],
    )
    def test_a_column_gold_does_not_emit_fails(self, tmp_path, monkeypatch, value):
        result = _check(_hub(tmp_path, value), monkeypatch)
        assert result.exit_code != 0
        assert "gold.unknown-amount-currency-column" in result.output

    def test_the_closures_iso_list_reaches_the_check(self, tmp_path, monkeypatch):
        """The compiler binds the Gold extension without the closure's graph."""
        withdrawn = _check(
            _hub(tmp_path / "a", "fact_invoice.amount=code:BEF", iso=True), monkeypatch
        )
        assert withdrawn.exit_code == 0, withdrawn.output
        assert "gold.withdrawn-currency-code" in withdrawn.output
        unknown = _check(
            _hub(tmp_path / "b", "fact_invoice.amount=code:QQQ", iso=True), monkeypatch
        )
        assert unknown.exit_code != 0
        assert "gold.unknown-currency-code" in unknown.output

    def test_a_declaration_changes_no_generated_file(self, tmp_path):
        hub = _hub(tmp_path, "fact_invoice.amount=column:fact_invoice.customer_id")
        emitted = semantic_baseline.emit(tmp_path / "out", hub)
        expected = {
            path.relative_to(semantic_baseline.EXPECTED).as_posix(): path.read_bytes()
            for path in semantic_baseline.EXPECTED.rglob("*")
            if path.is_file() and "digest" not in path.parts
        }
        assert emitted.files == expected
