# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Pre-flight for the Fabric test kit of DD-274 (#1305): one grant table, two products.

Before a Fabric run is spent on ``fabric/product_grants_run``, this proves that its
expectations are what the generated filters give: each run's hub is emitted through the
CLI, its filters are interpreted over the same rows, and every persona must see what
``product_grants_hub.expected_for`` says, in both products. It also checks that the
personas tell the two products apart, and the harness's pure parts.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.hub_utils import publish_root
from tests.rls_synthetic import dax_eval, oracle, rls_hub
from tests.rls_synthetic import product_grants_hub as kit
from tests.rls_synthetic.fabric import product_grants_run as run_module

_DEFINITION = Path("powerbi") / "sales" / "Sales.SemanticModel" / "definition"


def _emit(hub: Path) -> None:
    for arguments in (
        ("compile", "--all", "--emit", "--confirm-emit"),
        ("emit-gold", rls_hub.PRODUCT, "--confirm-emit"),
    ):
        with pytest.MonkeyPatch.context() as patch:
            patch.chdir(hub)
            patch.setenv("KAIROS_SKILL_CONTEXT", "1")
            result = CliRunner().invoke(cli, list(arguments))
        assert result.exit_code == 0, result.output


@pytest.fixture(scope="module")
def filters(tmp_path_factory) -> dict[str, dict[str, str]]:
    found = {}
    for run in kit.RUNS:
        hub = tmp_path_factory.mktemp(f"product-grants-{run}") / "hub"
        shutil.copytree(rls_hub.HUB, hub)
        (hub / "model" / "security" / "sales.ttl").write_text(kit.policy_ttl(run), "utf-8")
        _emit(hub)
        roles = (publish_root(hub) / _DEFINITION / "roles" / "security.tmdl").read_text("utf-8")
        found[run] = dax_eval.table_filters(roles, rls_hub.ROLE)
    return found


@pytest.fixture(scope="module")
def rows() -> dict[str, list[dict[str, str]]]:
    return rls_hub.product_rows()


@pytest.mark.parametrize("run", kit.RUNS)
@pytest.mark.parametrize("persona", kit.PERSONAS, ids=lambda item: item.name)
def test_the_filters_show_each_persona_what_the_kit_expects(filters, rows, run, persona):
    tables = dict(rows)
    tables[kit.MODEL_TABLE] = [
        {column: row[column] for column in kit.MODEL_COLUMNS} for row in kit.grant_rows()
    ]
    ctx = dax_eval.Context(upn=persona.upn, object_id=persona.object_id, tables=tables)
    shown_filters = filters[run]
    own = {
        table: dax_eval.visible(shown_filters[table], table, ctx)
        if table in shown_filters
        else rows[table]
        for table in rows
    }
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    expectation = kit.expected_for(persona, rows, run)
    for table in rows:
        keys = sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        assert keys == expectation[table], table
    mine = dax_eval.visible(shown_filters[kit.MODEL_TABLE], kit.MODEL_TABLE, ctx)
    assert kit.model_rows(mine) == kit.own_grants(persona, run)


def test_the_personas_tell_the_two_products_apart(rows):
    def clients(name: str, run: str) -> int:
        persona = next(item for item in kit.PERSONAS if item.name == name)
        return len(kit.expected_for(persona, rows, run)[rls_hub.DIM_CLIENT])

    everyone = len(rows[rls_hub.DIM_CLIENT])
    assert 0 < clients("both-products", "sales") < everyone
    assert 0 < clients("both-products", "finance") < everyone
    assert clients("finance-only", "sales") == 0 and clients("finance-only", "finance") == everyone
    assert clients("sales-only", "sales") > 0 and clients("sales-only", "finance") == 0
    assert clients("shared-code", "sales") > 0 and clients("shared-code", "finance") == 0
    assert clients("code-case", "sales") > 0 and clients("code-case", "finance") > 0
    for name in ("bad-code", "nobody"):
        assert clients(name, "sales") == clients(name, "finance") == 0


def test_the_bad_codes_would_open_everything_if_read():
    """What the bad-code persona is for: its rows are open grants, so a filter that read
    them would show every client."""
    persona = next(item for item in kit.PERSONAS if item.name == "bad-code")
    assert all(grant[1:] == ("*", "*", "*") for grant in persona.grants)
    assert kit.for_run(kit.grant_rows((persona,)), "sales") == []


def test_the_harness_writes_the_columns_in_table_order_and_reads_them_back():
    rows = kit.grant_rows()
    assert all(len(line) == len(kit.GRANT_COLUMNS) for line in run_module.grant_table_rows(rows))
    seen = kit.model_rows(rows)
    assert len(seen) == len(rows) and all(len(line) == len(kit.MODEL_COLUMNS) for line in seen)
    assert ["oid-bad", "", "*", "*", "*"] in seen  # a null code comes back as a blank


def test_the_model_is_made_direct_lake_only_once():
    tmdl = "model Model\n\tculture: en-US\n"
    once = run_module.direct_lake_only(tmdl)
    assert once == "model Model\n\tdirectLakeBehavior: directLakeOnly\n\tculture: en-US\n"
    assert run_module.direct_lake_only(once) == once
    with pytest.raises(ValueError):
        run_module.direct_lake_only("table x\n")


def test_a_security_table_read_otherwise_than_gold_is_reported():
    tables = [
        {"[ID]": "1", "[Name]": rls_hub.DIM_CLIENT},
        {"[ID]": "2", "[Name]": kit.MODEL_TABLE},
    ]
    same = [{"[TableID]": "1", "[Mode]": "4"}, {"[TableID]": "2", "[Mode]": "4"}]
    assert run_module.partition_problems(same, tables) == []
    other = [{"[TableID]": "1", "[Mode]": "4"}, {"[TableID]": "2", "[Mode]": "1"}]
    assert run_module.partition_problems(other, tables) == [
        f"PARTITION {kit.MODEL_TABLE} mode 1, {rls_hub.DIM_CLIENT} mode 4"
    ]
    assert run_module.partition_problems(same[:1], tables) == [
        f"no partition for {kit.MODEL_TABLE}"
    ]
