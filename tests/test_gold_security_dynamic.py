# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263: dynamic row-level security generated from entitlement tables."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from tests.test_gold_projector import _generate, _gold_text, _write_gold

_ROLES = "client/Client.SemanticModel/definition/roles/security.tmdl"
_TABLES = "client/Client.SemanticModel/definition/tables"
_MODEL = "client/Client.SemanticModel/definition/model.tmdl"
_REPORT = "client/client-gold-product.json"

_POLICY = re.compile(
    r"acme:ClientSecurity a kairos-ext:SecurityPolicy ;.*?kairos-ext:failClosed true \.\n",
    re.DOTALL,
)

_DYNAMIC = """acme:ClientSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:rolePolicy "ClientReader" ;
    kairos-ext:identityExpression "{identity}" ;
{extra}    kairos-ext:entitlementTable acme:CountryPermissions ;
    kairos-ext:positiveSecurityTest "authorized-client-reader" ;
    kairos-ext:negativeSecurityTest "unauthorized-client-reader" ;
    kairos-ext:securityTestEvidence "security-run:client-access-v1" ;
    kairos-ext:failClosed true .

acme:CountryPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CountryPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "country_reference" ;
{table_extra}    kairos-ext:entitlementTarget [ {target} ] .
"""


def _policy(
    tmp_path: Path,
    *,
    identity: str = "objectId",
    extra: str = "",
    table_extra: str = "",
    target: str = 'kairos-ext:targetColumn "Client.country"',
) -> Path:
    text = _gold_text("client")
    block = _DYNAMIC.format(identity=identity, extra=extra, table_extra=table_extra, target=target)
    assert _POLICY.search(text)
    return _write_gold(tmp_path, "client", _POLICY.sub(lambda _m: block, text, count=1))


def _emit(tmp_path: Path, **kwargs: str) -> dict[str, str]:
    return _generate("client", gold_path=_policy(tmp_path, **kwargs))


def test_dynamic_policy_filters_the_target_and_the_entitlement_table(tmp_path: Path):
    artifacts = _emit(tmp_path)
    roles = artifacts[_ROLES]
    assert "FALSE()" not in roles
    assert "role 'ClientReader'" in roles
    assert 'annotation Kairos_IdentityExpression = "objectId"' in roles
    # The fact-side filter: wildcard OR the column, with the identity lookup.
    assert "\ttablePermission dim_client = ```" in roles
    assert "VALUES ( 'entitlement_CountryPermissions'[country_reference] )" in roles
    assert "'entitlement_CountryPermissions'[user_reference] = USEROBJECTID ()" in roles
    assert '"*" IN __allowed_1' in roles
    assert "'dim_client'[country] IN __allowed_1" in roles
    # Hidden is not secured: the entitlement table is filtered to the user's own rows.
    assert (
        "\ttablePermission entitlement_CountryPermissions = "
        "'entitlement_CountryPermissions'[user_reference] = USEROBJECTID ()"
    ) in roles
    # No placeholder-only annotations when the author wrote none.
    assert "Kairos_EntitlementSource" not in roles


def test_entitlement_table_is_hidden_direct_lake_without_relationships(tmp_path: Path):
    artifacts = _emit(tmp_path)
    table = artifacts[f"{_TABLES}/entitlement_CountryPermissions.tmdl"]
    assert table.startswith("table entitlement_CountryPermissions\n\tisHidden\n")
    assert table.count("\t\tisHidden") == 2
    assert 'entityName: "CountryPermissions"' in table
    assert 'schemaName: "permissions"' in table
    assert "partition entitlement_CountryPermissions = entity" in table
    assert "ref table entitlement_CountryPermissions" in artifacts[_MODEL]
    assert (
        "entitlement_CountryPermissions"
        not in artifacts["client/Client.SemanticModel/definition/relationships.tmdl"]
    )


def test_report_describes_the_entitlements_only_for_a_dynamic_policy(tmp_path: Path):
    report = json.loads(_emit(tmp_path)[_REPORT])["security"]
    assert report["identity_expression"] == "objectId"
    assert report["filtered_tables"] == ["dim_client"]
    assert report["entitlement_tables"][0]["targets"] == [
        {"table": "dim_client", "columns": ["country"]}
    ]
    placeholder = json.loads(_generate("client")[_REPORT])["security"]
    assert "entitlement_tables" not in placeholder


@pytest.mark.parametrize(
    ("identity", "functions"),
    (
        ("upn", ["USERPRINCIPALNAME ()"]),
        ("upnOrObjectId", ["USERPRINCIPALNAME ()", "USEROBJECTID ()"]),
    ),
)
def test_identity_expression_is_a_closed_list(tmp_path: Path, identity: str, functions: list):
    roles = _emit(tmp_path, identity=identity)[_ROLES]
    for function in functions:
        assert f"[user_reference] = {function}" in roles


def test_several_columns_on_one_table_are_ored(tmp_path: Path):
    roles = _emit(tmp_path, target='kairos-ext:targetColumn "Client.country", "Client.city"')[
        _ROLES
    ]
    assert "'dim_client'[city] IN __allowed_1\n" in roles
    assert "|| 'dim_client'[country] IN __allowed_1" in roles


def test_custom_wildcard(tmp_path: Path):
    roles = _emit(tmp_path, extra='    kairos-ext:entitlementWildcard "ALL" ;\n')[_ROLES]
    assert '"ALL" IN __allowed_1' in roles


def test_lookup_reads_a_hidden_copy_with_its_condition(tmp_path: Path):
    target = (
        'kairos-ext:targetColumn "Client.client_id" ; '
        'kairos-ext:lookupTable "Client" ; '
        'kairos-ext:lookupKeyColumn "country" ; '
        'kairos-ext:lookupReturnColumn "client_id" ; '
        'kairos-ext:lookupConditionColumn "client_type" ; '
        'kairos-ext:lookupConditionValue "CORPORATE", "PUBLIC"'
    )
    artifacts = _emit(tmp_path, target=target)
    roles = artifacts[_ROLES]
    assert "VALUES ( 'security_lookup_dim_client'[client_id] )" in roles
    assert '\'security_lookup_dim_client\'[client_type] IN { "CORPORATE", "PUBLIC" }' in roles
    assert "TREATAS ( __allowed_1, 'security_lookup_dim_client'[country] )" in roles
    assert "'dim_client'[client_id] IN __reached_1" in roles
    copy = artifacts[f"{_TABLES}/security_lookup_dim_client.tmdl"]
    assert copy.startswith("table security_lookup_dim_client\n\tisHidden\n")
    assert 'entityName: "dim_client"' in copy
    assert "ref table security_lookup_dim_client" in artifacts[_MODEL]


def test_rendering_is_deterministic(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = _emit(tmp_path / "a", target='kairos-ext:targetColumn "Client.country", "Client.city"')
    second = _emit(tmp_path / "b", target='kairos-ext:targetColumn "Client.city", "Client.country"')
    assert first[_ROLES] == second[_ROLES]


# --- fail-closed codes -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "code"),
    (
        ({"identity": "email"}, "security.identity-expression-unknown"),
        ({"target": 'kairos-ext:targetColumn "Client.nope"'}, "security.unknown-target-column"),
        ({"target": 'kairos-ext:targetColumn "Nowhere.country"'}, "security.unknown-target-column"),
        (
            {"target": 'kairos-ext:targetColumn "Client.client_type_sk"'},
            "security.surrogate-target",
        ),
        ({"target": 'kairos-ext:targetColumn "Client.is_active"'}, "security.key-type-mismatch"),
        ({"target": 'kairos-ext:targetColumn "country"'}, "security.invalid-target"),
        (
            {
                "target": 'kairos-ext:targetColumn "Client.country" ; kairos-ext:lookupTable "Client"'
            },
            "security.invalid-lookup",
        ),
        (
            {"table_extra": '    kairos-ext:entitlementKeyType "uuid" ;\n'},
            "security.invalid-entitlement-table",
        ),
        (
            {"table_extra": '    kairos-ext:entitlementKeyType "integer" ;\n'},
            "security.key-type-mismatch",
        ),
    ),
)
def test_dynamic_policy_fails_closed(tmp_path: Path, kwargs: dict, code: str):
    with pytest.raises(ValueError, match=re.escape(code)):
        _emit(tmp_path, **kwargs)


def test_missing_identity_expression_fails(tmp_path: Path):
    path = _policy(tmp_path)
    text = path.read_text(encoding="utf-8").replace(
        '    kairos-ext:identityExpression "objectId" ;\n', ""
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="security.identity-expression-missing"):
        _generate("client", gold_path=path)


def test_placeholder_binding_and_entitlement_on_one_table_is_refused(tmp_path: Path):
    extra = '    kairos-ext:securityBinding "Client.client_id=ClientReader:RLS" ;\n'
    with pytest.raises(ValueError, match="security.double-rls"):
        _emit(tmp_path, extra=extra)


def test_identity_expression_without_entitlement_table_is_refused(tmp_path: Path):
    text = _gold_text("client").replace(
        "    kairos-ext:failClosed true .",
        '    kairos-ext:identityExpression "upn" ;\n    kairos-ext:failClosed true .',
        1,
    )
    with pytest.raises(ValueError, match="security.entitlement-table-missing"):
        _generate("client", gold_path=_write_gold(tmp_path, "client", text))


def test_unlinked_dynamic_policy_is_refused(tmp_path: Path):
    path = _policy(tmp_path)
    text = path.read_text(encoding="utf-8").replace(
        "    kairos-ext:securityPolicy acme:ClientSecurity ;\n", ""
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="security.unlinked-policy"):
        _generate("client", gold_path=path)


@pytest.mark.skipif(shutil.which("dotnet") is None, reason="needs the .NET SDK (TOM)")
@pytest.mark.parametrize(
    "kwargs",
    (
        None,
        {"target": 'kairos-ext:targetColumn "Client.country", "Client.city"'},
        {"identity": "upnOrObjectId"},
        {"extra": '    kairos-ext:securityBinding "Client.email=ClientReader:OLS" ;\n'},
        {
            "target": (
                'kairos-ext:targetColumn "Client.client_id" ; kairos-ext:lookupTable "Client" ; '
                'kairos-ext:lookupKeyColumn "country" ; '
                'kairos-ext:lookupReturnColumn "client_id" ; '
                'kairos-ext:lookupConditionColumn "client_type" ; '
                'kairos-ext:lookupConditionValue "CORPORATE"'
            )
        },
    ),
    ids=("placeholder", "direct", "upn-or-object-id", "dynamic-with-ols", "lookup"),
)
def test_generated_security_deserializes_with_tom(tmp_path: Path, kwargs: dict | None):
    from kairos_ontology.core.projections.dbt.tmdl_validate import validate_tmdl_artifacts

    artifacts = _generate("client") if kwargs is None else _emit(tmp_path, **kwargs)
    results = validate_tmdl_artifacts(artifacts)
    assert results and all(item.status == "pass" for item in results), results


# --- Kernel: the optional `<domain>-security-ext.ttl` overlay (DD-263) -------------------

_V5_HUB = Path(__file__).parent / "scenarios" / "v5-hub"

_PARTY_GOLD_EXT = """
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

<https://example.test/ontology/party>
  kairos-ext:goldSchema "gold" ;
  kairos-ext:goldProductProfile "dimensional-powerbi-v1" .

party:Customer
  kairos-ext:goldTableType "dimension" ;
  kairos-ext:goldTableName "dim_customer" ;
  kairos-ext:goldSourceModel "customer" ;
  kairos-ext:goldSourceVersion "1.0.0" ;
  kairos-ext:dimensionExposure "current-only" ;
  kairos-ext:dimensionVersionBinding "current" .
"""

_PARTY_SECURITY_EXT = """
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

<https://example.test/ontology/party> kairos-ext:securityPolicy party:PartySecurity .

party:PartySecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:rolePolicy "Reader" ;
    kairos-ext:identityExpression "{identity}" ;
    kairos-ext:positiveSecurityTest "authorized-reader" ;
    kairos-ext:negativeSecurityTest "unauthorized-reader" ;
    kairos-ext:securityTestEvidence "security-run:party-v1" ;
    kairos-ext:failClosed true .
"""


def _overlay_hub(tmp_path: Path, identity: str = "objectId") -> Path:
    hub = tmp_path / "hub"
    shutil.copytree(_V5_HUB, hub)
    extensions = hub / "model" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / "party-gold-ext.ttl").write_text(_PARTY_GOLD_EXT, encoding="utf-8")
    (extensions / "party-security-ext.ttl").write_text(
        _PARTY_SECURITY_EXT.format(identity=identity), encoding="utf-8"
    )
    return hub


def test_security_overlay_finding_points_at_the_overlay_file(tmp_path: Path):
    from kairos_ontology.core.compiler import build_compile_plan

    # identityExpression without an entitlement table: fail closed, in the overlay.
    plan = build_compile_plan(_overlay_hub(tmp_path), "party")

    assert plan.blocked is True
    found = [item for item in plan.diagnostics.items if item.code.startswith("security.")]
    assert found, [item.render() for item in plan.diagnostics.items]
    assert found[0].code == "security.entitlement-table-missing"
    assert found[0].location.path.endswith("party-security-ext.ttl")


def test_security_overlay_is_a_provenance_input(tmp_path: Path):
    from kairos_ontology.core.compiler import build_compile_plan

    first = build_compile_plan(_overlay_hub(tmp_path / "a", "objectId"), "party")
    second = build_compile_plan(_overlay_hub(tmp_path / "b", "upn"), "party")
    assert first.provenance_hash != second.provenance_hash


_PARTY_ENTITLEMENT = """
party:PartySecurity kairos-ext:entitlementTable party:CustomerPermissions .

party:CustomerPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CustomerPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "customer_reference" ;
    kairos-ext:entitlementTarget [ kairos-ext:targetColumn "{target}" ] .
"""


def _entitled_hub(tmp_path: Path, target: str) -> Path:
    hub = _overlay_hub(tmp_path)
    overlay = hub / "model" / "extensions" / "party-security-ext.ttl"
    overlay.write_text(
        overlay.read_text(encoding="utf-8") + _PARTY_ENTITLEMENT.format(target=target),
        encoding="utf-8",
    )
    return hub


def test_emit_gold_writes_the_overlay_policy(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli
    from kairos_ontology.core.hub_utils import publish_root

    hub = _entitled_hub(tmp_path, "Customer.customer_id")
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["emit-gold", "party", "--confirm-emit"])

    assert result.exit_code == 0, result.output
    definition = publish_root(hub) / "powerbi" / "party" / "Party.SemanticModel" / "definition"
    roles = (definition / "roles" / "security.tmdl").read_text(encoding="utf-8")
    assert "'dim_customer'[customer_id] IN __allowed_1" in roles
    assert (definition / "tables" / "entitlement_CustomerPermissions.tmdl").is_file()


def test_compile_check_fails_on_a_product_level_security_finding(tmp_path: Path, monkeypatch):
    """A per-domain compile defers a target it cannot see; the product check blocks."""
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = _entitled_hub(tmp_path, "Nowhere.code")
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 1, result.output
    assert "security.unknown-target-column" in result.output


def test_protected_table_must_name_a_product_table(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = _entitled_hub(tmp_path, "Customer.customer_id")
    overlay = hub / "model" / "extensions" / "party-security-ext.ttl"
    overlay.write_text(
        overlay.read_text(encoding="utf-8")
        + '\nparty:PartySecurity kairos-ext:securityProtectedTable "Nowhere" .\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["emit-gold", "party", "--confirm-emit"])

    assert result.exit_code != 0
    assert "security.unknown-protected-table" in result.output


def test_protected_dimension_reached_by_its_entitlement_passes(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = _entitled_hub(tmp_path, "Customer.customer_id")
    overlay = hub / "model" / "extensions" / "party-security-ext.ttl"
    overlay.write_text(
        overlay.read_text(encoding="utf-8")
        + '\nparty:PartySecurity kairos-ext:securityProtectedTable "dim_customer" .\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 0, result.output


def test_compile_emit_declares_the_entitlement_tables_as_a_dbt_source(tmp_path: Path):
    import yaml

    from kairos_ontology.core.compiler import CompileMode, build_compile_plan, compile_plan_result

    plan = build_compile_plan(_entitled_hub(tmp_path, "Customer.customer_id"), "party")
    artifacts = dict(compile_plan_result(plan, CompileMode.EMIT).artifacts)

    path = "models/gold/party/_party_entitlements__sources.yml"
    assert path in artifacts, sorted(artifacts)
    text = artifacts[path]
    assert text.startswith("# Physical database/schema binding is defined in the dataplatform")
    (source,) = yaml.safe_load(text)["sources"]
    assert source["name"] == "party_entitlements"
    assert "schema" not in source  # logical only: the dataplatform binds it
    (table,) = source["tables"]
    assert table["name"] == "CustomerPermissions"
    assert table["meta"]["kairos_entitlement_schema"] == "permissions"
    assert [column["name"] for column in table["columns"]] == [
        "user_reference",
        "customer_reference",
    ]
    assert all(column["tests"][0] == "not_null" for column in table["columns"])


def test_no_entitlement_source_without_entitlement_tables(tmp_path: Path):
    from kairos_ontology.core.compiler import CompileMode, build_compile_plan, compile_plan_result

    hub = tmp_path / "hub"
    shutil.copytree(_V5_HUB, hub)
    extensions = hub / "model" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / "party-gold-ext.ttl").write_text(_PARTY_GOLD_EXT, encoding="utf-8")
    artifacts = dict(
        compile_plan_result(build_compile_plan(hub, "party"), CompileMode.EMIT).artifacts
    )
    assert not [path for path in artifacts if "entitlements__sources" in path]


@pytest.mark.parametrize("value", ["fact_rate", "fact_rate:", ": reason", "two words: reason"])
def test_public_table_needs_table_and_reason(tmp_path: Path, value: str):
    extra = f'    kairos-ext:securityPublicTable "{value}" ;\n'
    with pytest.raises(ValueError, match="security.invalid-public-table"):
        _emit(tmp_path, extra=extra)


def test_public_table_on_a_dimension_is_refused(tmp_path: Path):
    extra = '    kairos-ext:securityPublicTable "Client: no personal data" ;\n'
    with pytest.raises(ValueError, match="is a dimension"):
        _emit(tmp_path, extra=extra)


def test_entitlement_key_is_tested_against_the_dimension_it_filters(tmp_path: Path):
    import yaml

    from kairos_ontology.core.compiler import CompileMode, build_compile_plan, compile_plan_result

    plan = build_compile_plan(_entitled_hub(tmp_path, "Customer.customer_id"), "party")
    artifacts = dict(compile_plan_result(plan, CompileMode.EMIT).artifacts)
    text = artifacts["models/gold/party/_party_entitlements__sources.yml"]
    (table,) = yaml.safe_load(text)["sources"][0]["tables"]
    key = next(column for column in table["columns"] if column["name"] == "customer_reference")
    assert key["tests"] == [
        "not_null",
        {
            "relationships": {
                "to": "ref('dim_customer')",
                "field": "customer_id",
                "config": {"severity": "warn", "where": "customer_reference <> '*'"},
            }
        },
    ]


def test_key_relationships_skip_facts_lookups_and_or_targets():
    from kairos_ontology.core.projections.dbt.gold_security.security_sources import (
        _key_relationships,
    )
    from kairos_ontology.core.projections.dbt.gold_specs import (
        GoldEntitlementLookupSpec,
        GoldEntitlementTableSpec,
        GoldEntitlementTargetSpec,
    )
    from tests.test_gold_security_coverage import CUSTOMER, FACT

    def entitlement(*targets, key_type="string"):
        return GoldEntitlementTableSpec(
            "entitlement_X", "permissions", "X", "user_reference", "key", key_type, targets
        )

    tables = (FACT, CUSTOMER)
    lookup = GoldEntitlementLookupSpec("dim_customer", "code", "code")
    assert (
        _key_relationships(entitlement(GoldEntitlementTargetSpec("fact_job", ("c",))), "*", tables)
        == []
    )
    assert (
        _key_relationships(
            entitlement(GoldEntitlementTargetSpec("dim_customer", ("a", "b"))), "*", tables
        )
        == []
    )
    assert (
        _key_relationships(
            entitlement(GoldEntitlementTargetSpec("dim_customer", ("code",), lookup)), "*", tables
        )
        == []
    )
    (integer,) = _key_relationships(
        entitlement(GoldEntitlementTargetSpec("dim_customer", ("code",)), key_type="int64"),
        "*",
        tables,
    )
    assert integer["relationships"]["config"] == {"severity": "warn"}  # no wildcard on numbers
