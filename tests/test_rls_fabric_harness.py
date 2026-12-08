# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The parts of the dev Fabric RLS harness that need no Fabric (DD-263, #1178)."""

from __future__ import annotations

import pytest

from tests.rls_synthetic import generate, rls_hub
from tests.rls_synthetic.fabric import fabric_run

_ENV = {
    "RLS_E2E_TENANT_ID": "tenant",
    "RLS_E2E_WORKSPACE_ID": "workspace",
    "RLS_E2E_WORKSPACE_NAME": "Workspace",
    "RLS_E2E_WAREHOUSE_ID": "warehouse",
    "RLS_E2E_SQL_SERVER": "server.example.test",
    "RLS_E2E_WAREHOUSE_NAME": "wh",
    "RLS_E2E_USER_UPN": "runner@example.test",
    "RLS_E2E_USER_OBJECT_ID": "oid-runner",
}


def test_config_reads_the_environment(tmp_path):
    config = fabric_run.Config.from_env({**_ENV, "RLS_E2E_WORKDIR": str(tmp_path)})
    assert config.tenant == "tenant"
    assert config.workdir == tmp_path
    assert config.pbi_token_file == tmp_path / "pbi.token"
    assert config.model_dir.name == "Sales.SemanticModel"


def test_config_names_every_missing_variable():
    env = {key: value for key, value in _ENV.items() if key != "RLS_E2E_TENANT_ID"}
    env["RLS_E2E_USER_UPN"] = ""
    with pytest.raises(SystemExit, match="RLS_E2E_TENANT_ID, RLS_E2E_USER_UPN"):
        fabric_run.Config.from_env(env)


def test_only_the_persona_under_test_carries_the_runner():
    grants = fabric_run.persona_grants("be-antwerp", "runner@example.test", "oid-runner")
    users = {user for rows in grants.values() for user, _key in rows}
    assert "oid-runner" in users and "oid-bea" not in users
    assert "runner@example.test" not in users  # be-antwerp is stored by object ID
    baseline = fabric_run.persona_grants(None, "runner@example.test", "oid-runner")
    assert baseline == generate.grant_rows()


def test_the_identity_swap_keeps_the_committed_visibility():
    """What the harness compares with must be the committed expectation."""
    rows = rls_hub.product_rows()
    for persona in generate.PERSONAS:
        grants = fabric_run.persona_grants(persona.name, "runner@example.test", "oid-runner")
        runner = generate.Persona(
            persona.name, "runner@example.test", "oid-runner", persona.grants, persona.stored_as
        )
        swapped = rls_hub.expected_for(runner, rows, grants)
        assert swapped["tables"] == rls_hub.expected()[persona.name]["tables"], persona.name


def _expectation():
    return {
        "tables": {"dim_client": ["C001", "C002"]},
        "grants": {"grant_X": [["Runner@Example.test", "BE"]]},
    }


def test_compare_accepts_an_exact_match():
    actual = {
        "tables": {"dim_client": ["C002", "C001"]},
        "grants": {"grant_X": [["runner@example.test", "be"]]},
    }
    assert fabric_run.compare(_expectation(), actual) == []


def test_compare_counts_keys_the_engine_folds_to_one_spelling():
    """#1181: Direct Lake returns rows BE and be both as BE; each row still counts."""
    expectation = {"tables": {"dim_country": ["BE", "be", "NL"]}, "grants": {}}
    assert fabric_run.compare(expectation, {"tables": {"dim_country": ["BE", "NL", "BE"]}}) == []
    (problem,) = fabric_run.compare(expectation, {"tables": {"dim_country": ["BE", "NL"]}})
    assert problem == "OVER-BLOCKED dim_country: ['be'] (1)"


def test_compare_reports_leaks_over_blocking_and_grant_rows():
    actual = {
        "tables": {"dim_client": ["C001", "C999"]},
        "grants": {"grant_X": []},
    }
    problems = fabric_run.compare(_expectation(), actual)
    assert problems[0].startswith("LEAK dim_client: ['c999']")
    assert problems[1].startswith("OVER-BLOCKED dim_client: ['c002']")
    assert problems[2].startswith("GRANTS grant_X")


# --- the grant-table run (DD-265, #1194) ------------------------------------------------


def test_the_grant_run_swaps_only_the_persona_under_test():
    from tests.rls_synthetic import grants_hub

    cast = grants_hub.swapped("be-sme", "runner@example.test", "oid-runner")
    users = {row["user_reference"] for row in grants_hub.grant_rows(cast)}
    assert "oid-runner" in users and "oid-bes" not in users
    assert grants_hub.swapped(None, "runner@example.test", "oid-runner") == grants_hub.PERSONAS


def test_the_grant_run_identity_swap_keeps_visibility():
    from tests.rls_synthetic import grants_hub

    rows = rls_hub.product_rows()
    for persona in grants_hub.PERSONAS:
        cast = grants_hub.swapped(persona.name, "runner@example.test", "oid-runner")
        me = next(item for item in cast if item.name == persona.name)
        assert grants_hub.expected_for(me, rows, cast) == grants_hub.expected_for(
            persona, rows
        ), persona.name
        assert len(grants_hub.own_grants(me, cast)) == len(persona.grants), persona.name


def test_the_grant_run_writes_and_reads_the_same_rows():
    from tests.rls_synthetic import grants_hub
    from tests.rls_synthetic.fabric import grants_run

    rows = grants_hub.grant_rows()
    assert all(len(line) == 5 for line in grants_run.grant_table_rows(rows))
    seen = grants_run.model_rows(rows)
    assert len(seen) == len(rows) and all(len(line) == 4 for line in seen)
    assert ["oid-blank", "nl", "", "*"] in seen  # a null comes back as a blank


def test_the_scale_grants_are_distinct_pairs_some_client_has():
    from tests.rls_synthetic.fabric import grants_scale

    found = grants_scale.pairs(max(grants_scale.GRANT_COUNTS))
    assert len(set(found)) == len(found)
    assert all(country % 10 == city % 10 for country, city in found)
    with pytest.raises(ValueError, match="pairs exist"):
        grants_scale.pairs(grants_scale.COUNTRIES * grants_scale.CITIES)


def test_the_scale_grant_table_holds_the_runner_and_the_background_users():
    from tests.rls_synthetic.fabric import grants_scale

    rows = grants_scale.scale_grants("runner@example.test", 40)
    mine = [row for row in rows if row["user_reference"] == "runner@example.test"]
    assert len(mine) == 40 and len(rows) == 40 + grants_scale.BACKGROUND_GRANTS
    assert len({row["grant_id"] for row in rows}) == len(rows)
    assert all(row["type_reference"] == "*" for row in mine)


def test_the_expected_scale_count_is_what_the_grants_show():
    from tests.rls_synthetic.fabric import grants_scale

    clients = 5_000
    for count in grants_scale.GRANT_COUNTS:
        granted = set(grants_scale.pairs(count))
        shown = sum(
            (index % grants_scale.COUNTRIES, index % grants_scale.CITIES) in granted
            for index in range(clients)
        )
        assert grants_scale.expected_clients(count, clients) == shown, count
    assert grants_scale.expected_clients(1) == 4_762
