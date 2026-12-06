# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 end to end on ``tests/scenarios/rls-hub``, the hub the dev Fabric run deploys.

The hub compiles and emits as committed. Its generated row filters agree with the oracle
for every persona, the relationships the oracle propagates along are the ones emitted, and
the committed ``tests/rls_synthetic/expected/*.json`` (what Fabric is compared with) are
what the oracle computes today.
"""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.compiler import build_compile_plan
from kairos_ontology.core.hub_utils import publish_root
from tests.rls_synthetic import dax_eval, generate, rls_hub

_DEFINITION = Path("powerbi") / "sales" / "Sales.SemanticModel" / "definition"


@pytest.fixture(scope="module")
def hub(tmp_path_factory) -> Path:
    hub = tmp_path_factory.mktemp("rls-hub") / "hub"
    shutil.copytree(rls_hub.HUB, hub)
    return hub


@pytest.fixture(scope="module")
def definition(hub: Path) -> Path:
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(hub)
        patch.setenv("KAIROS_SKILL_CONTEXT", "1")
        result = CliRunner().invoke(cli, ["emit-gold", rls_hub.PRODUCT, "--confirm-emit"])
    assert result.exit_code == 0, result.output
    assert "finding(s)" not in result.output, result.output  # no shape warnings either
    return publish_root(hub) / _DEFINITION


@pytest.fixture(scope="module")
def roles(definition: Path) -> str:
    return (definition / "roles" / "security.tmdl").read_text(encoding="utf-8")


def test_the_hub_compiles_as_committed(hub: Path):
    plan = build_compile_plan(hub, rls_hub.PRODUCT)
    assert not plan.blocked, [item.render() for item in plan.diagnostics.items]


def test_the_entitlement_tables_are_declared_as_a_dbt_source(hub: Path, monkeypatch):
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"])
    assert result.exit_code == 0, result.output
    dbt = publish_root(hub) / "medallion" / "dbt"
    text = (dbt / "models/gold/security/_sales_entitlements__sources.yml").read_text("utf-8")
    assert (dbt / ".kairos-compile-manifest.gold-security.json").is_file()
    (source,) = yaml.safe_load(text)["sources"]
    assert sorted(table["name"] for table in source["tables"]) == sorted(rls_hub.ENTITLEMENT_KEYS)


def test_the_emitted_relationships_are_the_ones_the_oracle_follows(definition: Path):
    relationships = (definition / "relationships.tmdl").read_text(encoding="utf-8")
    edges = [
        (line.split(": ")[1], following.split(": ")[1])
        for line, following in zip(relationships.splitlines(), relationships.splitlines()[1:])
        if line.strip().startswith("fromColumn:")
    ]
    assert edges == [
        (f"{item.many_table}.client_sk", f"{item.one_table}.client_sk")
        for item in rls_hub.RELATIONSHIPS
    ]
    assert rls_hub.FACT_RATE not in relationships


def test_every_product_table_is_one_the_oracle_knows(definition: Path):
    tables = {path.stem for path in (definition / "tables").glob("*.tmdl")}
    hidden = {f"entitlement_{name}" for name in rls_hub.ENTITLEMENT_KEYS}
    hidden.add(f"security_lookup_{rls_hub.DIM_CLIENT}")
    assert tables - hidden == set(rls_hub.ROW_KEYS)


def _context(persona: generate.Persona, rows, grants) -> dax_eval.Context:
    tables = dict(rows)
    for name, key in rls_hub.ENTITLEMENT_KEYS.items():
        tables[f"entitlement_{name}"] = [
            {"user_reference": user, key: value} for user, value in grants.get(name, [])
        ]
    return dax_eval.Context(upn=persona.upn, object_id=persona.object_id, tables=tables)


@pytest.mark.parametrize("persona", generate.PERSONAS, ids=lambda item: item.name)
def test_generated_filters_match_the_committed_expectation(roles: str, persona):
    """The interpreter over the emitted DAX, against the file the Fabric run also reads."""
    rows, grants = rls_hub.product_rows(), generate.entitlement_rows()
    expectation = rls_hub.expected_for(persona, rows, grants)
    filters = dax_eval.table_filters(roles, rls_hub.ROLE)
    ctx = _context(persona, rows, grants)

    clients = dax_eval.visible(filters[rls_hub.DIM_CLIENT], rls_hub.DIM_CLIENT, ctx)
    shown = sorted(row["client_id"] for row in clients)
    assert shown == expectation["tables"][rls_hub.DIM_CLIENT]
    for name in rls_hub.ENTITLEMENT_KEYS:
        table = f"entitlement_{name}"
        own = dax_eval.visible(filters[table], table, ctx)
        key = rls_hub.ENTITLEMENT_KEYS[name]
        assert (
            sorted([row["user_reference"], row[key]] for row in own)
            == (expectation["entitlements"][table])
        )
    # Facts carry no filter of their own: they are reached through relationships only.
    assert set(filters) == {
        rls_hub.DIM_CLIENT,
        *(f"entitlement_{n}" for n in rls_hub.ENTITLEMENT_KEYS),
    }


def test_expected_files_have_not_drifted():
    expected = rls_hub.expected()
    on_disk = {path.stem for path in rls_hub.EXPECTED_DIR.glob("*.json")}
    assert on_disk == set(expected), "run: uv run python -m tests.rls_synthetic.rls_hub --expected"
    for name, expectation in expected.items():
        text = (rls_hub.EXPECTED_DIR / f"{name}.json").read_bytes().decode("utf-8")
        assert text == rls_hub.render_expected(expectation), (
            f"{name}.json is stale; run: uv run python -m tests.rls_synthetic.rls_hub --expected"
        )


def test_expectations_exercise_every_outcome():
    """Guard against a vacuous pass: full, partial and empty visibility all occur."""
    expected = rls_hub.expected()
    every = rls_hub.product_rows()
    invoices = {name: len(item["tables"][rls_hub.FACT_INVOICE]) for name, item in expected.items()}
    assert invoices["global"] == len(every[rls_hub.FACT_INVOICE])
    assert invoices["nobody"] == 0
    assert 0 < invoices["be-antwerp"] < invoices["global"]
    rates = len(every[rls_hub.FACT_RATE])
    assert all(len(item["tables"][rls_hub.FACT_RATE]) == rates for item in expected.values())


def test_seeds_match_the_hub_sources(tmp_path: Path):
    written = rls_hub.write_seeds(tmp_path)
    names = sorted(path.relative_to(tmp_path).as_posix() for path in written)
    assert names == [
        "erp/clients.csv",
        "erp/exchange_rates.csv",
        "erp/invoices.csv",
        "permissions/CityPermissions.csv",
        "permissions/CountryPermissions.csv",
    ]
    with (tmp_path / "erp" / "clients.csv").open(encoding="utf-8", newline="") as handle:
        clients = list(csv.DictReader(handle))
    assert len(clients) == len(generate.clients())
    vocabulary = (rls_hub.HUB / "integration/sources/erp/erp.vocabulary.ttl").read_text(
        encoding="utf-8"
    )
    for column in clients[0]:
        assert f'kb:columnName "{column}"' in vocabulary


def test_seed_cli_needs_an_action():
    with pytest.raises(SystemExit):
        rls_hub.main([])
