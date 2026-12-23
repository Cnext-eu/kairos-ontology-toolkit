# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-265 end to end on ``rls-hub`` secured by a grant table.

The hub compiles and emits through the CLI. The emitted row filters, interpreted over the
synthetic rows and the personas' grants, must show each persona what the oracle expects.
The oracle never sees DAX.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.hub_utils import publish_root
from tests.rls_synthetic import dax_eval, grant_oracle, grants_hub, oracle, rls_hub

_DEFINITION = Path("powerbi") / "sales" / "Sales.SemanticModel" / "definition"
_SOURCES = "models/gold/security/_sales_grants__sources.yml"


def _invoke(hub: Path, *args: str) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(hub)
        patch.setenv("KAIROS_SKILL_CONTEXT", "1")
        result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output


@pytest.fixture(scope="module")
def hub(tmp_path_factory) -> Path:
    hub = grants_hub.make_hub(tmp_path_factory.mktemp("grants-hub") / "hub")
    _invoke(hub, "compile", "--all", "--emit", "--confirm-emit")
    _invoke(hub, "emit-gold", grants_hub.PRODUCT, "--confirm-emit")
    return hub


@pytest.fixture(scope="module")
def definition(hub: Path) -> Path:
    return publish_root(hub) / _DEFINITION


@pytest.fixture(scope="module")
def filters(definition: Path) -> dict[str, str]:
    roles = (definition / "roles" / "security.tmdl").read_text(encoding="utf-8")
    return dax_eval.table_filters(roles, grants_hub.ROLE)


@pytest.fixture(scope="module")
def rows() -> dict[str, list[dict[str, str]]]:
    return rls_hub.product_rows()


def test_the_grant_table_is_a_hidden_table_of_the_model(definition: Path):
    table = (definition / "tables" / f"{grants_hub.MODEL_TABLE}.tmdl").read_text("utf-8")
    assert "isHidden" in table
    assert 'annotation Kairos_TableRole = "grant"' in table
    assert 'schemaName: "permissions"' in table and 'entityName: "ClientGrants"' in table
    for column in grants_hub.MODEL_COLUMNS:
        assert f"\tcolumn {column}\n" in table
    assert "grant_id" not in table  # the model needs the user and the dimensions only
    assert f"ref table {grants_hub.MODEL_TABLE}" in (definition / "model.tmdl").read_text("utf-8")
    relationships = (definition / "relationships.tmdl").read_text(encoding="utf-8")
    assert grants_hub.MODEL_TABLE not in relationships


def test_the_role_filters_the_client_table_and_the_grant_table(filters):
    assert set(filters) == {rls_hub.DIM_CLIENT, grants_hub.MODEL_TABLE}
    assert "NOT ISEMPTY (" in filters[rls_hub.DIM_CLIENT]
    assert "USERPRINCIPALNAME ()" in filters[grants_hub.MODEL_TABLE]
    assert "USEROBJECTID ()" in filters[grants_hub.MODEL_TABLE]


def test_the_grant_table_is_declared_as_a_dbt_source(hub: Path):
    dbt = publish_root(hub) / "medallion" / "dbt"
    (source,) = yaml.safe_load((dbt / _SOURCES).read_text(encoding="utf-8"))["sources"]
    (table,) = source["tables"]
    assert table["name"] == grants_hub.GRANTS
    assert sorted(column["name"] for column in table["columns"]) == sorted(grants_hub.GRANT_COLUMNS)
    macros = (dbt / "macros" / "kairos_security_tests.sql").read_text(encoding="utf-8")
    assert "macro test_kairos_not_blank(" in macros
    # Nothing is built in dbt for a grant table: the model reads it as it is.
    assert not list((dbt / "models" / "gold" / "security").glob("*.sql"))


def test_the_report_names_the_grant_table_and_its_reach(hub: Path):
    report = json.loads(
        (publish_root(hub) / "powerbi" / "sales" / "sales-gold-product.json").read_text("utf-8")
    )
    security = report["security"]
    (grant,) = security["grant_tables"]
    assert grant["table"] == grants_hub.GRANTS and grant["target_tables"] == [rls_hub.DIM_CLIENT]
    assert {"table": "fact_invoice", "grant_table": grants_hub.MODEL_TABLE} == {
        key: value
        for key, value in next(
            item for item in security["coverage"] if item["table"] == "fact_invoice"
        ).items()
        if key != "path"
    }


def _context(persona: grants_hub.Persona, rows) -> dax_eval.Context:
    tables = dict(rows)
    tables[grants_hub.MODEL_TABLE] = [
        {column: row[column] for column in grants_hub.MODEL_COLUMNS}
        for row in grants_hub.grant_rows()
    ]
    return dax_eval.Context(upn=persona.upn, object_id=persona.object_id, tables=tables)


@pytest.mark.parametrize("persona", grants_hub.PERSONAS, ids=lambda item: item.name)
def test_each_persona_sees_what_its_grants_give(filters, rows, persona):
    ctx = _context(persona, rows)
    own = {
        table: dax_eval.visible(filters[table], table, ctx) if table in filters else rows[table]
        for table in rows
    }
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    expectation = grants_hub.expected_for(persona, rows)
    for table in rows:
        keys = sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        assert keys == expectation[table], table
    mine = dax_eval.visible(filters[grants_hub.MODEL_TABLE], grants_hub.MODEL_TABLE, ctx)
    assert sorted(
        [("" if row[c] is None else str(row[c])).casefold() for c in grants_hub.MODEL_COLUMNS]
        for row in mine
    ) == grants_hub.own_grants(persona)


def test_the_personas_exercise_every_outcome(rows):
    seen = {
        persona.name: set(grants_hub.expected_for(persona, rows)[rls_hub.DIM_CLIENT])
        for persona in grants_hub.PERSONAS
    }
    everyone = {row["client_id"] for row in rows[rls_hub.DIM_CLIENT]}
    assert seen["global"] == seen["open-and-narrow"] == everyone
    for name in ("nobody", "blank-grant", "unknown-keys"):
        assert not seen[name], name
    for name in ("two-lanes", "de-or-corporate", "be-sme", "by-upn", "lower-be"):
        assert seen[name] and seen[name] < everyone, name
    by_id = {row["client_id"]: row for row in rows[rls_hub.DIM_CLIENT]}
    # The case the per-dimension policy leaks: BE with Rotterdam, NL with Antwerp.
    crossed = {
        key
        for key, row in by_id.items()
        if (row["country"].casefold(), row["city"].casefold())
        in {("be", "rotterdam"), ("nl", "antwerp")}
    }
    assert crossed, "the synthetic rows must hold the crossed combinations"
    assert not seen["two-lanes"] & crossed
    # Grants that leave different columns open do not add up to everything.
    assert any(
        row["country"].casefold() != "de" and row["client_type"] != "CORPORATE"
        for row in by_id.values()
    )
    assert all(
        by_id[key]["country"].casefold() == "de" or by_id[key]["client_type"] == "CORPORATE"
        for key in seen["de-or-corporate"]
    )
    # Only a user who sees every client sees the invoices that name no client.
    invoices = {
        persona.name: set(grants_hub.expected_for(persona, rows)[rls_hub.FACT_INVOICE])
        for persona in grants_hub.PERSONAS
    }
    assert invoices["de-or-corporate"] < invoices["global"]


def test_the_source_goes_back_when_the_policy_drops_the_grant_table(tmp_path: Path):
    hub = grants_hub.make_hub(tmp_path / "hub")
    _invoke(hub, "compile", "--all", "--emit", "--confirm-emit")
    dbt = publish_root(hub) / "medallion" / "dbt"
    assert "ClientGrants" in (dbt / _SOURCES).read_text(encoding="utf-8")
    original = (rls_hub.HUB / "model" / "security" / "sales.ttl").read_text(encoding="utf-8")
    (hub / "model" / "security" / "sales.ttl").write_text(original, encoding="utf-8")
    _invoke(hub, "compile", "--all", "--emit", "--confirm-emit")
    text = (dbt / _SOURCES).read_text(encoding="utf-8")
    assert "ClientGrants" not in text and "CountryPermissions" in text


# --- the same grant table filtering the country table, where two dimensions do not apply


@pytest.fixture(scope="module")
def partial_hub(tmp_path_factory) -> Path:
    hub = grants_hub.make_hub(tmp_path_factory.mktemp("grants-partial") / "hub", partial=True)
    _invoke(hub, "compile", "--all", "--emit", "--confirm-emit")
    _invoke(hub, "emit-gold", grants_hub.PRODUCT, "--confirm-emit")
    return hub


@pytest.fixture(scope="module")
def partial_filters(partial_hub: Path) -> dict[str, str]:
    roles = (publish_root(partial_hub) / _DEFINITION / "roles" / "security.tmdl").read_text(
        encoding="utf-8"
    )
    return dax_eval.table_filters(roles, grants_hub.ROLE)


def test_the_partial_policy_filters_the_country_on_the_country_alone(partial_filters, filters):
    assert set(partial_filters) == {
        rls_hub.DIM_CLIENT,
        rls_hub.DIM_COUNTRY,
        grants_hub.MODEL_TABLE,
    }
    country = partial_filters[rls_hub.DIM_COUNTRY]
    assert "'dim_country'[country_code]" in country
    for column in ("city_reference", "type_reference"):
        assert f"[{column}] ==" not in country  # not compared,
        assert f"TRIM ( '{grants_hub.MODEL_TABLE}'[{column}] ) <> \"\"" in country  # guarded
    assert partial_filters[rls_hub.DIM_CLIENT] == filters[rls_hub.DIM_CLIENT]


def test_the_partial_report_lists_the_skipped_dimensions(partial_hub: Path):
    report = json.loads(
        (publish_root(partial_hub) / "powerbi" / "sales" / "sales-gold-product.json").read_text(
            "utf-8"
        )
    )
    (grant,) = report["security"]["grant_tables"]
    assert grant["target_tables"] == [rls_hub.DIM_CLIENT, rls_hub.DIM_COUNTRY]
    assert grant["partial_tables"] == {
        rls_hub.DIM_COUNTRY: [
            {"dimension": "city_reference", "reason": "a country has no city"},
            {"dimension": "type_reference", "reason": "a country has no client type"},
        ]
    }


@pytest.mark.parametrize("persona", grants_hub.PERSONAS, ids=lambda item: item.name)
def test_each_persona_sees_what_the_partial_policy_gives(partial_filters, rows, persona):
    ctx = _context(persona, rows)
    own = {
        table: dax_eval.visible(partial_filters[table], table, ctx)
        if table in partial_filters
        else rows[table]
        for table in rows
    }
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    expectation = grants_hub.expected_for(persona, rows, partial=True)
    for table in rows:
        keys = sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        assert keys == expectation[table], table


def test_the_partial_personas_exercise_the_skipped_dimensions(rows):
    countries = {
        persona.name: grants_hub.expected_for(persona, rows, partial=True)[rls_hub.DIM_COUNTRY]
        for persona in grants_hub.PERSONAS
    }
    everyone = sorted(row["country_code"] for row in rows[rls_hub.DIM_COUNTRY])
    assert countries["global"] == everyone
    # Every grant of blank-grant is blank somewhere: in the country, or in a city the
    # country table does not compare. A blank is a broken grant on every table.
    assert countries["blank-grant"] == []
    # Grants restricted on the client type only still open every country.
    assert countries["de-or-corporate"] == everyone
    assert 0 < len(countries["be-sme"]) < len(everyone)


# --- a list that does not apply to the exchange rates (#1273) ----------------------------


@pytest.fixture(scope="module")
def list_hub(tmp_path_factory) -> Path:
    hub = grants_hub.make_hub(
        tmp_path_factory.mktemp("grants-list") / "hub", policy_ttl=grants_hub.LIST_POLICY_TTL
    )
    _invoke(hub, "compile", "--all", "--emit", "--confirm-emit")
    _invoke(hub, "emit-gold", grants_hub.PRODUCT, "--confirm-emit")
    return hub


@pytest.fixture(scope="module")
def list_filters(list_hub: Path) -> dict[str, str]:
    roles = (publish_root(list_hub) / _DEFINITION / "roles" / "security.tmdl").read_text(
        encoding="utf-8"
    )
    return dax_eval.table_filters(roles, grants_hub.ROLE)


def _list_expected(persona, rows) -> dict[str, list[str]]:
    grants = grants_hub.grant_rows()
    own = dict(rows)
    own[rls_hub.DIM_CLIENT] = grant_oracle.visible(
        grants_hub.LIST_POLICY, grants, rows[rls_hub.DIM_CLIENT], persona.upn, persona.object_id
    )
    policy, projected = grant_oracle.projected(
        grants_hub.LIST_POLICY, grants, ("country_reference",)
    )
    own[rls_hub.FACT_RATE] = grant_oracle.visible(
        policy, projected, rows[rls_hub.FACT_RATE], persona.upn, persona.object_id
    )
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    return {
        table: sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        for table in sorted(shown)
    }


def test_the_list_filters_the_rates_on_holding_a_country_only(list_filters):
    assert set(list_filters) == {rls_hub.DIM_CLIENT, rls_hub.FACT_RATE, grants_hub.MODEL_TABLE}
    rates = list_filters[rls_hub.FACT_RATE]
    assert f"'{rls_hub.FACT_RATE}'" not in rates
    assert "NOT ISEMPTY ( __allowed_1 )" in rates


@pytest.mark.parametrize("persona", grants_hub.PERSONAS, ids=lambda item: item.name)
def test_each_persona_sees_what_the_list_gives(list_filters, rows, persona):
    ctx = _context(persona, rows)
    own = {
        table: dax_eval.visible(list_filters[table], table, ctx)
        if table in list_filters
        else rows[table]
        for table in rows
    }
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    expectation = _list_expected(persona, rows)
    for table in rows:
        keys = sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        assert keys == expectation[table], table


def test_the_list_personas_split_on_the_rates(rows):
    rates = {
        persona.name: _list_expected(persona, rows)[rls_hub.FACT_RATE]
        for persona in grants_hub.PERSONAS
    }
    everything = sorted(
        "|".join(row[c] for c in rls_hub.ROW_KEYS[rls_hub.FACT_RATE])
        for row in rows[rls_hub.FACT_RATE]
    )
    assert rates["nobody"] == []  # no row in the list
    assert rates["unknown-keys"] == everything  # a usable value, though it opens no client
    assert rates["global"] == everything
