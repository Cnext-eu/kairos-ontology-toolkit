# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263: dynamic row-level security generated from entitlement tables."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from tests.rls_synthetic.fixtures import (
    MODEL,
    REPORT,
    ROLES,
    TABLES,
    client_policy,
    client_security_file,
    entitlement_ttl,
    generate_client,
    party_hub,
    party_security_file,
    policy_block,
    table_spec,
    with_policy,
    write_client,
)
from tests.test_gold_projector import _generate, _gold_text, _write_gold

_ROLES, _TABLES, _MODEL, _REPORT = ROLES, TABLES, MODEL, REPORT


def _emit(tmp_path: Path, **kwargs: str) -> dict[str, str]:
    return generate_client(client_policy(tmp_path, **kwargs))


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
    # The retired placeholder's annotations are gone.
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


def test_report_describes_the_entitlements(tmp_path: Path):
    report = json.loads(_emit(tmp_path)[_REPORT])["security"]
    assert report["identity_expression"] == "objectId"
    assert report["filtered_tables"] == ["dim_client"]
    assert report["entitlement_tables"][0]["targets"] == [
        {"table": "dim_client", "columns": ["country"]}
    ]
    for retired in ("entitlement_source", "identity_mapping", "filter_direction", "bindings"):
        assert retired not in report
    assert json.loads(_generate("client")[_REPORT])["security"] is None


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


_OR_LOOKUP = (
    'kairos-ext:lookupTable "Client" ; '
    'kairos-ext:lookupKeyColumn "country" ; '
    'kairos-ext:lookupReturnColumn "city" ; '
    'kairos-ext:lookupConditionColumn "client_type" ; '
    'kairos-ext:lookupConditionValue "CORPORATE"'
)


def test_a_lookup_with_several_target_columns_ors_them(tmp_path: Path):
    """#1189: one reached set, one test per target column, ORed like a direct target."""
    target = f'kairos-ext:targetColumn "Client.city", "Client.client_id" ; {_OR_LOOKUP}'
    artifacts = _emit(tmp_path, target=target)
    roles = artifacts[_ROLES]
    assert roles.count("VAR __reached_1 =") == 1
    assert "|| 'dim_client'[city] IN __reached_1" in roles
    assert "|| 'dim_client'[client_id] IN __reached_1" in roles
    (target_report,) = json.loads(artifacts[_REPORT])["security"]["entitlement_tables"][0][
        "targets"
    ]
    assert target_report["columns"] == ["city", "client_id"]
    assert target_report["lookup"]["return_column"] == "city"


def test_every_target_column_of_a_lookup_must_match_the_return_type(tmp_path: Path):
    target = f'kairos-ext:targetColumn "Client.city", "Client.is_active" ; {_OR_LOOKUP}'
    with pytest.raises(ValueError, match=re.escape("security.key-type-mismatch")) as caught:
        _emit(tmp_path, target=target)
    assert "is_active" in str(caught.value)


def test_a_lookup_target_keeps_its_columns_on_one_table(tmp_path: Path):
    target = f'kairos-ext:targetColumn "Client.city", "Other.city" ; {_OR_LOOKUP}'
    with pytest.raises(ValueError, match="must all be on one table"):
        _emit(tmp_path, target=target)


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


def _edit_security(tmp_path: Path, old: str, new: str = "") -> Path:
    """The default client policy, with *old* replaced in ``model/security/client.ttl``."""
    gold = client_policy(tmp_path)
    security = client_security_file(tmp_path)
    text = security.read_text(encoding="utf-8")
    assert old in text
    security.write_text(text.replace(old, new, 1), encoding="utf-8")
    return gold


def test_missing_identity_expression_fails(tmp_path: Path):
    gold = _edit_security(tmp_path, '    kairos-ext:identityExpression "objectId" ;\n')
    with pytest.raises(ValueError, match="security.identity-expression-missing"):
        generate_client(gold)


def test_policy_without_entitlement_table_is_refused(tmp_path: Path):
    gold = _edit_security(
        tmp_path, "    kairos-ext:entitlementTable acme:CountryPermissions ;\n"
    )
    with pytest.raises(ValueError, match="security.entitlement-table-missing"):
        generate_client(gold)


def test_policy_without_a_product_is_refused(tmp_path: Path):
    gold = _edit_security(tmp_path, '    kairos-ext:securesProduct "client" ;\n')
    with pytest.raises(ValueError, match="security.policy-without-product"):
        generate_client(gold)


def test_two_policies_for_one_product_are_refused(tmp_path: Path):
    gold = client_policy(tmp_path)
    security = client_security_file(tmp_path)
    second = security.read_text(encoding="utf-8").replace("acme:ClientSecurity", "acme:Other")
    security.with_name("other.ttl").write_text(second, encoding="utf-8")
    with pytest.raises(ValueError, match="security.duplicate-product-policy"):
        generate_client(gold)


def test_a_policy_for_another_product_does_not_secure_this_one(tmp_path: Path):
    gold = _edit_security(tmp_path, 'securesProduct "client"', 'securesProduct "invoice"')
    report = json.loads(generate_client(gold)[_REPORT])
    assert report["security"] is None


def test_a_domain_link_left_in_a_policy_file_is_refused(tmp_path: Path):
    gold = client_policy(tmp_path)
    security = client_security_file(tmp_path)
    security.write_text(
        security.read_text(encoding="utf-8")
        + "\n<https://acme.example/ontology/client> kairos-ext:securityPolicy "
        "acme:ClientSecurity .\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="security.retired-term"):
        generate_client(gold)


def test_policy_that_is_not_fail_closed_is_refused(tmp_path: Path):
    gold = _edit_security(tmp_path, "kairos-ext:failClosed true", "kairos-ext:failClosed false")
    with pytest.raises(ValueError, match="security.not-fail-closed"):
        generate_client(gold)


def test_test_labels_evidence_and_fail_closed_are_optional(tmp_path: Path):
    """#1178 review 6: they carry nothing the generator acts on, so none is required."""
    gold = client_policy(tmp_path)
    security = client_security_file(tmp_path)
    text = security.read_text(encoding="utf-8")
    for line in (
        '    kairos-ext:positiveSecurityTest "authorized-client-reader" ;\n',
        '    kairos-ext:negativeSecurityTest "unauthorized-client-reader" ;\n',
        '    kairos-ext:securityTestEvidence "security-run:client-access-v1" ;\n',
    ):
        text = text.replace(line, "")
    text = text.replace(" ;\n    kairos-ext:failClosed true .", " .")
    security.write_text(text, encoding="utf-8")
    report = json.loads(generate_client(gold)[_REPORT])["security"]
    assert report["role"] == "ClientReader"
    assert "positive_tests" not in report and "test_evidence" not in report


def test_given_test_labels_reach_the_report(tmp_path: Path):
    report = json.loads(_emit(tmp_path)[_REPORT])["security"]
    assert report["positive_tests"] == ["authorized-client-reader"]
    assert report["test_evidence"] == ["security-run:client-access-v1"]
    assert report["source"].endswith("client.ttl")


def test_role_defaults_to_reader(tmp_path: Path):
    gold = _edit_security(tmp_path, '    kairos-ext:rolePolicy "ClientReader" ;\n')
    assert "role 'Reader'" in generate_client(gold)[_ROLES]


def test_several_roles_are_refused(tmp_path: Path):
    """#1178 review 7: roles are unioned, so a second role could never differ."""
    gold = _edit_security(
        tmp_path, 'kairos-ext:rolePolicy "ClientReader"', 'kairos-ext:rolePolicy "A", "B"'
    )
    with pytest.raises(ValueError, match="security.several-roles"):
        generate_client(gold)


# --- the retired DD-113 placeholder and security outside model/security/ ---------------


@pytest.mark.parametrize(
    ("term", "value"),
    (
        ("entitlementSource", '"governed-client-entitlements"'),
        ("identityMapping", '"model-user-to-entitlement-subject"'),
        ("filterDirection", '"entitlement-to-product"'),
        ("securityBinding", '"Client.email=ClientReader:OLS"'),
    ),
)
def test_a_retired_placeholder_term_is_refused(tmp_path: Path, term: str, value: str):
    with pytest.raises(ValueError, match=f"security.retired-term: {term}"):
        _emit(tmp_path, extra=f"    kairos-ext:{term} {value} ;\n")


def test_a_policy_in_the_gold_extension_is_refused_not_ignored(tmp_path: Path):
    """Read nowhere, it would ship the product with no row filter at all."""
    gold = _gold_text("client").replace(
        '    kairos-ext:goldSchema "gold" ;\n',
        '    kairos-ext:goldSchema "gold" ;\n    kairos-ext:securityPolicy acme:ClientSecurity ;\n',
        1,
    ) + ("\n" + policy_block())
    with pytest.raises(ValueError, match="security.policy-in-domain-extension") as excinfo:
        _generate("client", gold_path=_write_gold(tmp_path, "client", gold))
    assert "rolePolicy" in str(excinfo.value) and "securityPolicy" in str(excinfo.value)


def test_a_waiver_in_the_gold_extension_is_refused(tmp_path: Path):
    gold = _gold_text("client") + (
        '\n<https://acme.example/ontology/client> kairos-ext:securityNotRequired "public" .\n'
    )
    with pytest.raises(ValueError, match="security.policy-in-domain-extension"):
        _generate("client", gold_path=_write_gold(tmp_path, "client", gold))


def test_a_retired_security_extension_is_refused(tmp_path: Path):
    """The old ``<domain>-security-ext.ttl`` is not read; left in place, it is refused."""
    gold = _write_gold(tmp_path, "client", _gold_text("client"))
    (tmp_path / "client-security-ext.ttl").write_text(with_policy(policy_block()), "utf-8")
    with pytest.raises(ValueError, match="security.policy-in-domain-extension") as excinfo:
        _generate("client", gold_path=gold)
    assert "client-security-ext.ttl" in str(excinfo.value)


def test_databricks_needs_the_security_deviation_for_a_policy(tmp_path: Path):
    """A product policy makes the Databricks security capability gate apply."""
    from tests.test_gold_projector import (
        _DATABRICKS_DEVIATIONS,
        _databricks_gold,
        _databricks_hub,
        _report,
    )

    block = policy_block() + entitlement_ttl(
        "CountryPermissions", "country_reference", 'kairos-ext:targetColumn "Client.country"'
    )
    tmdl_only = _DATABRICKS_DEVIATIONS.split("acme:DatabricksSecurityDeviation")[0]
    gold = write_client(tmp_path, with_policy(block), gold=_gold_text("client") + tmdl_only)
    hub = _databricks_hub(tmp_path)
    shutil.copytree(tmp_path / "model", hub / "model")
    with pytest.raises(ValueError, match="adapter-capability-blocking"):
        _generate("client", gold_path=gold, platform="databricks", hub_root=hub)

    approved = _databricks_gold(tmp_path)  # both deviations
    artifacts = _generate("client", gold_path=approved, platform="databricks", hub_root=hub)
    assert len(_report(artifacts, "client")["adapter"]["approved_deviations"]) == 2


@pytest.mark.skipif(shutil.which("dotnet") is None, reason="needs the .NET SDK (TOM)")
@pytest.mark.parametrize(
    "kwargs",
    (
        {},
        {"target": 'kairos-ext:targetColumn "Client.country", "Client.city"'},
        {"identity": "upnOrObjectId"},
        {
            "target": (
                'kairos-ext:targetColumn "Client.client_id" ; kairos-ext:lookupTable "Client" ; '
                'kairos-ext:lookupKeyColumn "country" ; '
                'kairos-ext:lookupReturnColumn "client_id" ; '
                'kairos-ext:lookupConditionColumn "client_type" ; '
                'kairos-ext:lookupConditionValue "CORPORATE"'
            )
        },
        {"target": f'kairos-ext:targetColumn "Client.city", "Client.client_id" ; {_OR_LOOKUP}'},
    ),
    ids=("default", "direct", "upn-or-object-id", "lookup", "lookup-or"),
)
def test_generated_security_deserializes_with_tom(tmp_path: Path, kwargs: dict):
    from kairos_ontology.core.projections.dbt.tmdl_validate import validate_tmdl_artifacts

    artifacts = _emit(tmp_path, **kwargs)
    results = validate_tmdl_artifacts(artifacts)
    assert results and all(item.status == "pass" for item in results), results


# --- Kernel: a domain compile reads no security; security left in a domain file blocks ---


def test_a_retired_security_extension_blocks_the_domain_and_points_at_it(tmp_path: Path):
    from kairos_ontology.core.compiler import build_compile_plan

    hub = party_hub(tmp_path, security="entitled")
    stale = hub / "model" / "extensions" / "party-security-ext.ttl"
    stale.write_text(party_security_file(hub).read_text(encoding="utf-8"), encoding="utf-8")
    plan = build_compile_plan(hub, "party")

    assert plan.blocked is True
    found = [item for item in plan.diagnostics.items if item.code.startswith("security.")]
    assert [item.code for item in found] == ["security.policy-in-domain-extension"], [
        item.render() for item in plan.diagnostics.items
    ]
    assert found[0].location.path.endswith("party-security-ext.ttl")


def test_a_policy_in_the_gold_extension_points_at_the_gold_extension(tmp_path: Path):
    from kairos_ontology.core.compiler import build_compile_plan

    hub = party_hub(
        tmp_path,
        gold_ext_extra=(
            "\n<https://example.test/ontology/party> kairos-ext:securityPolicy "
            "party:PartySecurity .\nparty:PartySecurity a kairos-ext:SecurityPolicy ;\n"
            '    kairos-ext:rolePolicy "Reader" .\n'
        ),
    )
    plan = build_compile_plan(hub, "party")

    assert plan.blocked is True
    found = [item for item in plan.diagnostics.items if item.code.startswith("security.")]
    assert [item.code for item in found] == ["security.policy-in-domain-extension"], [
        item.render() for item in plan.diagnostics.items
    ]
    assert found[0].location.path.endswith("party-gold-ext.ttl")


def test_a_domain_compile_does_not_read_the_product_policy(tmp_path: Path):
    """The policy belongs to the product, so it is no input of a domain's plan."""
    from kairos_ontology.core.compiler import build_compile_plan

    first = build_compile_plan(
        party_hub(tmp_path / "a", security="overlay", identity="objectId"), "party"
    )
    second = build_compile_plan(
        party_hub(tmp_path / "b", security="overlay", identity="upn"), "party"
    )
    assert first.blocked is False and second.blocked is False
    assert first.provenance_hash == second.provenance_hash


def test_emit_gold_writes_the_product_policy(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli
    from kairos_ontology.core.hub_utils import publish_root

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["emit-gold", "party", "--confirm-emit"])

    assert result.exit_code == 0, result.output
    definition = publish_root(hub) / "powerbi" / "party" / "Party.SemanticModel" / "definition"
    roles = (definition / "roles" / "security.tmdl").read_text(encoding="utf-8")
    assert "'dim_customer'[customer_id] IN __allowed_1" in roles
    assert (definition / "tables" / "entitlement_CustomerPermissions.tmdl").is_file()


def test_compile_check_fails_on_a_product_level_security_finding(tmp_path: Path, monkeypatch):
    """The policy is checked against the product, and the product check blocks."""
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = party_hub(tmp_path, security="entitled", target="Nowhere.code")
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 1, result.output
    assert "security.unknown-target-column" in result.output


def test_protected_table_must_name_a_product_table(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    overlay = party_security_file(hub)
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

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    overlay = party_security_file(hub)
    overlay.write_text(
        overlay.read_text(encoding="utf-8")
        + '\nparty:PartySecurity kairos-ext:securityProtectedTable "dim_customer" .\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 0, result.output


def _compile_emit(hub: Path, monkeypatch, *args: str):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    monkeypatch.chdir(hub)
    return CliRunner().invoke(cli, ["compile", *(args or ("--all",)), "--emit", "--confirm-emit"])


def _emitted_sources(hub: Path) -> dict[str, str]:
    from kairos_ontology.core.hub_utils import publish_root

    folder = publish_root(hub) / "medallion" / "dbt" / "models" / "gold"
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in folder.rglob("*entitlements__sources.yml")
    }


def test_compile_emit_declares_the_entitlement_tables_as_a_dbt_source(
    tmp_path: Path, monkeypatch
):
    import yaml

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    result = _compile_emit(hub, monkeypatch)
    assert result.exit_code == 0, result.output

    sources = _emitted_sources(hub)
    path = "security/_party_entitlements__sources.yml"
    assert list(sources) == [path], sorted(sources)
    text = sources[path]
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


def test_no_entitlement_source_without_entitlement_tables(tmp_path: Path, monkeypatch):
    from kairos_ontology.core.hub_utils import publish_root

    hub = party_hub(tmp_path)
    assert _compile_emit(hub, monkeypatch).exit_code == 0
    assert _emitted_sources(hub) == {}
    manifest = publish_root(hub) / "medallion/dbt/.kairos-compile-manifest.gold-security.json"
    assert not manifest.exists()


def test_compile_emit_fails_on_a_security_finding_and_writes_no_source(
    tmp_path: Path, monkeypatch
):
    """#1178 review 2: the product gate runs on --emit too, not only on --check."""
    hub = party_hub(tmp_path, security="entitled", target="Nowhere.code")
    result = _compile_emit(hub, monkeypatch)

    assert result.exit_code == 1, result.output
    assert "security.unknown-target-column" in result.output
    assert _emitted_sources(hub) == {}


def test_the_source_follows_the_product_and_goes_with_its_policy(tmp_path: Path, monkeypatch):
    """Named after the declared product, not the domain; removed with the policy."""
    hub = party_hub(
        tmp_path,
        security="entitled",
        target="Customer.customer_id",
        gold={"products": [{"name": "customers", "domains": ["party"]}]},
    )
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8").replace(
            'securesProduct "party"', 'securesProduct "customers"'
        ),
        encoding="utf-8",
    )
    assert _compile_emit(hub, monkeypatch).exit_code == 0
    assert list(_emitted_sources(hub)) == ["security/_customers_entitlements__sources.yml"]

    policy.unlink()
    assert _compile_emit(hub, monkeypatch).exit_code == 0
    assert _emitted_sources(hub) == {}


@pytest.mark.parametrize("value", ["fact_rate", "fact_rate:", ": reason", "two words: reason"])
def test_public_table_needs_table_and_reason(tmp_path: Path, value: str):
    extra = f'    kairos-ext:securityPublicTable "{value}" ;\n'
    with pytest.raises(ValueError, match="security.invalid-public-table"):
        _emit(tmp_path, extra=extra)


def test_public_table_on_a_dimension_is_refused(tmp_path: Path):
    extra = '    kairos-ext:securityPublicTable "Client: no personal data" ;\n'
    with pytest.raises(ValueError, match="is a dimension"):
        _emit(tmp_path, extra=extra)


def test_entitlement_key_is_tested_against_the_dimension_it_filters(
    tmp_path: Path, monkeypatch
):
    import yaml

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    assert _compile_emit(hub, monkeypatch).exit_code == 0
    text = _emitted_sources(hub)["security/_party_entitlements__sources.yml"]
    (table,) = yaml.safe_load(text)["sources"][0]["tables"]
    key = next(column for column in table["columns"] if column["name"] == "customer_reference")
    assert key["tests"] == [
        "not_null",
        {
            "relationships": {
                "arguments": {"to": "ref('dim_customer')", "field": "customer_id"},
                "config": {"severity": "warn", "where": "customer_reference <> '*'"},
            }
        },
        {
            "kairos_case_collision": {
                "arguments": {"to": "ref('dim_customer')", "field": "customer_id"},
                "config": {"severity": "warn"},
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
    from kairos_ontology.core.projections.dbt.policy_specs import GoldTableRole

    def entitlement(*targets, key_type="string", wildcard="*"):
        return GoldEntitlementTableSpec(
            "entitlement_X", "permissions", "X", "user_reference", "key", key_type, targets,
            wildcard=wildcard,
        )

    tables = (
        table_spec("fact_job", GoldTableRole.FACT),
        table_spec("dim_customer", GoldTableRole.DIMENSION),
    )
    lookup = GoldEntitlementLookupSpec("dim_customer", "code", "code")
    assert (
        _key_relationships(entitlement(GoldEntitlementTargetSpec("fact_job", ("c",))), tables)
        == []
    )
    assert (
        _key_relationships(
            entitlement(GoldEntitlementTargetSpec("dim_customer", ("a", "b"))), tables
        )
        == []
    )
    assert (
        _key_relationships(
            entitlement(GoldEntitlementTargetSpec("dim_customer", ("code",), lookup)), tables
        )
        == []
    )
    (integer,) = _key_relationships(
        entitlement(
            GoldEntitlementTargetSpec("dim_customer", ("code",)), key_type="int64", wildcard=""
        ),
        tables,
    )
    assert integer["relationships"]["config"] == {"severity": "warn"}  # no integer wildcard
    (minus_one,) = _key_relationships(
        entitlement(
            GoldEntitlementTargetSpec("dim_customer", ("code",)), key_type="int64", wildcard="-1"
        ),
        tables,
    )
    assert minus_one["relationships"]["config"] == {"severity": "warn", "where": "key <> -1"}


def _collision_columns(*entitlements) -> list[tuple[str, str]]:
    from kairos_ontology.core.projections.dbt.gold_security.security_sources import (
        _case_collisions,
    )

    seen: set[tuple[str, str]] = set()
    out = []
    for item in entitlements:
        for test in _case_collisions(item, seen):
            arguments = test["kairos_case_collision"]["arguments"]
            assert test["kairos_case_collision"]["config"] == {"severity": "warn"}
            out.append((arguments["to"], arguments["field"]))
    return out


def _entitlement(name, *targets, key_type="string"):
    from kairos_ontology.core.projections.dbt.gold_specs import GoldEntitlementTableSpec

    return GoldEntitlementTableSpec(
        f"entitlement_{name}", "permissions", name, "user_reference", "key", key_type, targets
    )


def test_case_collision_covers_every_compared_column_once():
    """#1181: direct target columns (ORed ones too) and a lookup's key, each once."""
    from kairos_ontology.core.projections.dbt.gold_specs import (
        GoldEntitlementLookupSpec,
        GoldEntitlementTargetSpec,
    )

    lookup = GoldEntitlementLookupSpec("dim_client", "city", "client_id", "client_type", ("SME",))
    country = _entitlement(
        "Country",
        GoldEntitlementTargetSpec("dim_country", ("country_code",)),
        GoldEntitlementTargetSpec("fact_job", ("origin", "destination")),
    )
    city = _entitlement(
        "City", GoldEntitlementTargetSpec("dim_client", ("client_id",), lookup)
    )
    again = _entitlement("Again", GoldEntitlementTargetSpec("dim_country", ("country_code",)))
    assert _collision_columns(country, city, again) == [
        ("ref('dim_country')", "country_code"),
        ("ref('fact_job')", "origin"),
        ("ref('fact_job')", "destination"),
        ("ref('dim_client')", "city"),  # the lookup's key, not the column it returns into
    ]


def test_case_collision_skips_integer_keys():
    from kairos_ontology.core.projections.dbt.gold_specs import GoldEntitlementTargetSpec

    integer = _entitlement(
        "Branch", GoldEntitlementTargetSpec("dim_branch", ("branch_id",)), key_type="int64"
    )
    assert _collision_columns(integer) == []


def test_case_collision_macro_ships_in_every_emit(tmp_path: Path, monkeypatch):
    """The generic test the source calls must be in the package, or dbt fails to parse."""
    from kairos_ontology.core.hub_utils import publish_root

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    assert _compile_emit(hub, monkeypatch).exit_code == 0
    macro = publish_root(hub) / "medallion/dbt/macros/kairos_security_tests.sql"
    text = macro.read_text(encoding="utf-8")
    assert "{% macro test_kairos_case_collision(model, column_name, to, field) %}" in text
    assert "having count(distinct" in text


# --- #1178 review 1: security is scoped to the Gold product, not the domain ------------


def _two_products(tmp_path: Path) -> Path:
    """``sales`` and ``service`` both read the shared ``party`` domain; one policy."""
    hub = party_hub(
        tmp_path,
        security="entitled",
        target="Customer.customer_id",
        gold={
            "shared_domains": ["party"],
            "products": [
                {"name": "sales", "domains": ["party"]},
                {
                    "name": "service",
                    "domains": ["party"],
                    "security": {"required": False, "reason": "internal service desk"},
                },
            ],
        },
    )
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8").replace(
            'securesProduct "party"', 'securesProduct "sales"'
        ),
        encoding="utf-8",
    )
    return hub


def test_products_sharing_a_domain_are_secured_independently(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli
    from kairos_ontology.core.hub_utils import publish_root

    hub = _two_products(tmp_path)
    monkeypatch.chdir(hub)
    check = CliRunner().invoke(cli, ["compile", "--all", "--check"])
    assert check.exit_code == 0, check.output
    for product in ("sales", "service"):
        result = CliRunner().invoke(cli, ["emit-gold", product, "--confirm-emit"])
        assert result.exit_code == 0, result.output
    powerbi = publish_root(hub) / "powerbi"
    assert (powerbi / "sales" / "Sales.SemanticModel/definition/roles/security.tmdl").is_file()
    assert (powerbi / "service").is_dir()
    assert not list((powerbi / "service").rglob("security.tmdl"))


def test_a_policy_for_an_unknown_product_fails_the_check(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8").replace(
            'securesProduct "party"', 'securesProduct "pary"'
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "--all", "--check"])

    assert result.exit_code == 1, result.output
    assert "security.unknown-product" in result.output
    assert "'pary'" in result.output


def test_two_policies_can_share_an_entitlement_table(tmp_path: Path, monkeypatch):
    """Entitlement tables are resources: declared once, linked by IRI from each policy."""
    import yaml
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli
    from kairos_ontology.core.hub_utils import publish_root

    hub = _two_products(tmp_path)
    (hub / "model" / "security" / "service.ttl").write_text(
        "@prefix party: <https://example.test/ontology/party#> .\n"
        "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n\n"
        "party:ServiceSecurity a kairos-ext:SecurityPolicy ;\n"
        '    kairos-ext:securesProduct "service" ;\n'
        '    kairos-ext:identityExpression "upn" ;\n'
        "    kairos-ext:entitlementTable party:CustomerPermissions .\n",
        encoding="utf-8",
    )
    config_path = hub / "kairos.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    del config["gold"]["products"][1]["security"]
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["emit-gold", "service", "--confirm-emit"])
    assert result.exit_code == 0, result.output
    roles = publish_root(hub) / "powerbi/service/Service.SemanticModel/definition/roles"
    assert "USERPRINCIPALNAME" in (roles / "security.tmdl").read_text(encoding="utf-8")


# --- #1178 review 4/5: all findings at once; coverage in the report -----------------------


def test_compile_check_reports_every_security_finding(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = party_hub(tmp_path, security="entitled", target="Nowhere.code")
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8")
        + '\nparty:PartySecurity kairos-ext:securityProtectedTable "Elsewhere" .\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 1, result.output
    assert "[error] security.unknown-target-column" in result.output
    assert "[error] security.unknown-protected-table" in result.output


def test_emit_gold_lists_every_security_finding(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from kairos_ontology.cli.main import cli

    hub = party_hub(tmp_path, security="entitled", target="Nowhere.code")
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8")
        + '\nparty:PartySecurity kairos-ext:securityProtectedTable "Elsewhere" .\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["emit-gold", "party", "--confirm-emit"])

    assert result.exit_code != 0
    assert "2 findings" in result.output
    assert "Nowhere.code" in result.output and "'Elsewhere'" in result.output


def test_the_report_records_coverage_and_the_policy_file(tmp_path: Path):
    report = json.loads(_emit(tmp_path)[_REPORT])["security"]
    assert report["role"] == "ClientReader"
    assert report["entitlement_tables"][0]["wildcard"] == "*"
    assert isinstance(report["coverage"], list)


# --- #1178 review 10: an integer key can have its own integer wildcard -------------------


def _load(tmp_path: Path, table_extra: str):
    from kairos_ontology.core.projections.dbt.policy_bind import load_product_security

    folder = tmp_path / "security"
    folder.mkdir()
    (folder / "client.ttl").write_text(
        with_policy(
            policy_block()
            + entitlement_ttl(
                "CountryPermissions",
                "country_id",
                'kairos-ext:targetColumn "Client.country_id"',
                extra='    kairos-ext:entitlementKeyType "integer" ;\n' + table_extra,
            )
        ),
        encoding="utf-8",
    )
    return load_product_security(folder)


def test_an_integer_key_has_no_wildcard_unless_its_table_declares_one(tmp_path: Path):
    loaded = _load(tmp_path, "")
    assert loaded.findings == ()
    (table,) = loaded.policies["client"].entitlement_tables
    assert table.wildcard == ""


def test_an_integer_key_takes_an_integer_table_wildcard(tmp_path: Path):
    loaded = _load(tmp_path, '    kairos-ext:entitlementWildcard "-1" ;\n')
    (table,) = loaded.policies["client"].entitlement_tables
    assert table.wildcard == "-1"


def test_a_text_wildcard_on_an_integer_key_is_refused(tmp_path: Path):
    loaded = _load(tmp_path, '    kairos-ext:entitlementWildcard "ALL" ;\n')
    assert [item.code for item in loaded.findings] == ["security.invalid-wildcard"]
    assert loaded.findings[0].source_path.endswith("client.ttl")


def test_an_integer_wildcard_renders_unquoted():
    from kairos_ontology.core.projections.dbt.gold_security.security_render import table_filters
    from kairos_ontology.core.projections.dbt.gold_specs import (
        GoldEntitlementTableSpec,
        GoldEntitlementTargetSpec,
        GoldSecuritySpec,
    )

    def security(wildcard: str) -> GoldSecuritySpec:
        return GoldSecuritySpec(
            resource_uri="urn:test#S",
            identity_expression="upn",
            entitlement_tables=(
                GoldEntitlementTableSpec(
                    "entitlement_CountryPermissions",
                    "permissions",
                    "CountryPermissions",
                    "user_reference",
                    "country_id",
                    "int64",
                    (GoldEntitlementTargetSpec("dim_country", ("country_id",)),),
                    wildcard=wildcard,
                ),
            ),
        )

    (with_wildcard,) = table_filters(security("-1")).values()
    assert "-1 IN __allowed_1" in with_wildcard
    assert '"-1"' not in with_wildcard
    (without,) = table_filters(security("")).values()
    assert " IN __allowed_1" in without and "-1" not in without


def test_policies_of_several_products_report_their_own_errors(tmp_path: Path):
    """Normalization keeps going: each broken policy is reported, not only the first."""
    from kairos_ontology.core.projections.dbt.policy_bind import load_product_security

    folder = tmp_path / "security"
    folder.mkdir()
    for product, identity in (("a", "email"), ("b", "phone")):
        block = policy_block(identity=identity).replace('"client"', f'"{product}"')
        block = block.replace("acme:ClientSecurity", f"acme:Security_{product}")
        (folder / f"{product}.ttl").write_text(
            with_policy(block)
            + entitlement_ttl(
                "CountryPermissions", "country_reference", 'kairos-ext:targetColumn "C.x"'
            ),
            encoding="utf-8",
        )
    loaded = load_product_security(folder)
    assert sorted((item.product, item.code) for item in loaded.findings) == [
        ("a", "security.identity-expression-unknown"),
        ("b", "security.identity-expression-unknown"),
    ]
    assert [item.code for item in loaded.findings_for("a")] == [
        "security.identity-expression-unknown"
    ]
