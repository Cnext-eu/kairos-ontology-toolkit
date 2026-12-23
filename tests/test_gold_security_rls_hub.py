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
from tests.rls_synthetic import dax_eval, generate, oracle, rls_hub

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


def test_the_grant_tables_are_declared_as_a_dbt_source(hub: Path, monkeypatch):
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"])
    assert result.exit_code == 0, result.output
    dbt = publish_root(hub) / "medallion" / "dbt"
    text = (dbt / "models/gold/security/_sales_grants__sources.yml").read_text("utf-8")
    assert (dbt / ".kairos-compile-manifest.gold-security.json").is_file()
    (source,) = yaml.safe_load(text)["sources"]
    assert sorted(table["name"] for table in source["tables"]) == sorted(rls_hub.GRANT_KEYS)
    collisions = sorted(
        (
            test["kairos_case_collision"]["arguments"]["to"],
            test["kairos_case_collision"]["arguments"]["field"],
        )
        for table in source["tables"]
        for column in table["columns"]
        for test in column["tests"]
        if isinstance(test, dict) and "kairos_case_collision" in test
    )
    # dbt 1.10+ (#789): a generic test's arguments nest under `arguments`, never top level.
    for table in source["tables"]:
        for test in [*table["tests"], *(t for c in table["columns"] for t in c["tests"])]:
            if isinstance(test, dict):
                ((_name, body),) = test.items()
                assert set(body) <= {"arguments", "config"}, test
    # Both are adversarial in the seeds: BE/be and Antwerp/ANTWERP. The Fabric build warns.
    assert collisions == [("ref('dim_client')", "city"), ("ref('dim_country')", "country_code")]


def test_the_emitted_relationships_are_the_ones_the_oracle_follows(definition: Path):
    relationships = (definition / "relationships.tmdl").read_text(encoding="utf-8")
    edges = [
        (line.split(": ")[1], following.split(": ")[1])
        for line, following in zip(relationships.splitlines(), relationships.splitlines()[1:])
        if line.strip().startswith("fromColumn:")
    ]

    def key(table: str) -> str:
        return f"{table.removeprefix('dim_')}_sk"

    assert sorted(edges) == sorted(
        (f"{item.many_table}.{key(item.one_table)}", f"{item.one_table}.{key(item.one_table)}")
        for item in rls_hub.RELATIONSHIPS
    )
    assert rls_hub.FACT_RATE not in relationships


def test_country_permissions_reach_invoices_only_through_the_snowflake(roles: str):
    """#1178 review: a filter two dimensions up must still reach the fact."""
    filters = dax_eval.table_filters(roles, rls_hub.ROLE)
    assert "CountryPermissions" in filters[rls_hub.DIM_COUNTRY]
    assert "CountryPermissions" not in filters[rls_hub.DIM_CLIENT]
    assert rls_hub.FACT_INVOICE not in filters


def test_every_product_table_is_one_the_oracle_knows(definition: Path):
    tables = {path.stem for path in (definition / "tables").glob("*.tmdl")}
    hidden = {f"grant_{name}" for name in rls_hub.GRANT_KEYS}
    hidden.add(rls_hub.LOOKUP_COPY)
    assert tables - hidden == set(rls_hub.ROW_KEYS)


def _context(persona: generate.Persona, rows, grants, filters) -> dax_eval.Context:
    tables = dict(rows)
    for name, key in rls_hub.GRANT_KEYS.items():
        tables[f"grant_{name}"] = [
            {"user_reference": user, key: value} for user, value in grants.get(name, [])
        ]
    return dax_eval.Context(persona.upn, persona.object_id, tables, filters)


@pytest.mark.parametrize("persona", generate.PERSONAS, ids=lambda item: item.name)
def test_generated_filters_match_the_committed_expectation(roles: str, persona):
    """The interpreter over the emitted DAX, against the file the Fabric run also reads."""
    rows, grants = rls_hub.product_rows(), generate.grant_rows()
    expectation = rls_hub.expected_for(persona, rows, grants)
    filters = dax_eval.table_filters(roles, rls_hub.ROLE)
    ctx = _context(persona, rows, grants, filters)

    own = {
        table: dax_eval.visible(filters[table], table, ctx) if table in filters else rows[table]
        for table in rows
    }
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    for table in (rls_hub.DIM_COUNTRY, rls_hub.DIM_CLIENT, rls_hub.FACT_INVOICE):
        keys = sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        assert keys == expectation["tables"][table], table
    for name in rls_hub.GRANT_KEYS:
        table = f"grant_{name}"
        own = dax_eval.visible(filters[table], table, ctx)
        key = rls_hub.GRANT_KEYS[name]
        assert (
            sorted([row["user_reference"], row[key]] for row in own)
            == (expectation["grants"][table])
        )
    copy = dax_eval.visible(filters[rls_hub.LOOKUP_COPY], rls_hub.LOOKUP_COPY, ctx)
    assert sorted(row["client_id"] for row in copy) == (
        rls_hub.expected_lookup(persona, rows, grants)
    )
    # Facts carry no filter of their own: they are reached through relationships only.
    assert set(filters) == {
        rls_hub.LOOKUP_COPY,
        rls_hub.DIM_COUNTRY,
        rls_hub.DIM_CLIENT,
        *(f"grant_{n}" for n in rls_hub.GRANT_KEYS),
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
    assert invoices["global"] == len(every[rls_hub.FACT_INVOICE])  # orphans included
    assert invoices["nobody"] == 0
    assert 0 < invoices["be-antwerp"] < invoices["global"]
    rates = len(every[rls_hub.FACT_RATE])
    assert all(len(item["tables"][rls_hub.FACT_RATE]) == rates for item in expected.values())


def test_orphan_invoices_are_visible_only_to_whoever_sees_every_client():
    """An invoice whose client does not exist hangs off dim_client's blank row.

    The engine keeps a table's blank row only under a filter that keeps every real row
    (dev Fabric run, 2026-12-06): ``global`` sees the orphans; ``by-upn``, whose own
    dim_client filter is the city wildcard but whose countries are cut, does not.
    """
    every = rls_hub.product_rows()
    orphans = {
        row["invoice_id"]
        for row in every[rls_hub.FACT_INVOICE]
        if row["client_id"] in generate.ORPHAN_CLIENTS
    }
    client_ids = {row["client_id"] for row in every[rls_hub.DIM_CLIENT]}
    assert orphans and not set(generate.ORPHAN_CLIENTS) & client_ids
    seeing = {
        name
        for name, item in rls_hub.expected().items()
        if orphans & set(item["tables"][rls_hub.FACT_INVOICE])
    }
    assert seeing == {"global"}
    for name, item in rls_hub.expected().items():
        whole = len(item["tables"][rls_hub.DIM_CLIENT]) == len(every[rls_hub.DIM_CLIENT])
        assert whole == (name in seeing), name


def test_the_blank_row_survives_only_a_filter_that_keeps_every_row():
    one = [{"k": "a"}, {"k": "b"}]
    many = [{"id": "1", "k": "a"}, {"id": "2", "k": "zz"}]  # 2 is an orphan
    edge = (oracle.Relationship("many", "k", "one", "k"),)
    tables = {"one": one, "many": many}
    kept_all = oracle.propagate({"one": one, "many": many}, edge, tables)
    assert [row["id"] for row in kept_all["many"]] == ["1", "2"]
    cut = oracle.propagate({"one": one[:1], "many": many}, edge, tables)
    assert [row["id"] for row in cut["many"]] == ["1"]


def test_a_country_no_client_has_is_still_a_row_the_wildcard_shows():
    expected = rls_hub.expected()
    assert "LU" in expected["global"]["tables"][rls_hub.DIM_COUNTRY]
    assert "LU" not in expected["country-only"]["tables"][rls_hub.DIM_COUNTRY]


def test_seeds_match_the_hub_sources(tmp_path: Path):
    written = rls_hub.write_seeds(tmp_path)
    names = sorted(path.relative_to(tmp_path).as_posix() for path in written)
    assert names == [
        "erp/clients.csv",
        "erp/countries.csv",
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
    with (tmp_path / "erp" / "countries.csv").open(encoding="utf-8", newline="") as handle:
        countries = list(csv.DictReader(handle))
    for column in countries[0]:
        assert f'kb:columnName "{column}"' in vocabulary


def test_seed_cli_needs_an_action():
    with pytest.raises(SystemExit):
        rls_hub.main([])
