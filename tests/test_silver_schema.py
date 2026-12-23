# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The warehouse schema of Silver and Gold, by layer and domain (#1267, DD-272)."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from kairos_ontology.core.compiler import compile_domain
from kairos_ontology.core.compiler.kernel import build_compile_plan

from .test_compiler_kernel import _hub

_MODEL = "models/silver/party/customer.sql"
_V5_HUB = Path(__file__).parent / "scenarios" / "v5-hub"


def _declare_silver_schema(hub: Path, *values: str) -> Path:
    ontology = hub / "model" / "ontologies" / "party.ttl"
    text = ontology.read_text(encoding="utf-8")
    declared = " , ".join(f'"{value}"' for value in values)
    text = text.replace(
        "@prefix owl:",
        "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n@prefix owl:",
        1,
    ).replace(
        'owl:versionInfo "1.0.0" .',
        f'owl:versionInfo "1.0.0" ; kairos-ext:silverSchema {declared} .',
        1,
    )
    ontology.write_text(text, encoding="utf-8")
    return hub


def test_silver_lands_in_the_silver_schema_by_default(tmp_path):
    result = compile_domain(_hub(tmp_path), "party")

    assert result.succeeded
    artifacts = result.artifact_dict()
    assert "schema='silver'" in artifacts[_MODEL]


def test_a_domain_sets_its_silver_schema_and_keeps_its_folder(tmp_path):
    result = compile_domain(_declare_silver_schema(_hub(tmp_path), "silver_party"), "party")

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    artifacts = result.artifact_dict()
    sql = artifacts[_MODEL]
    assert "schema='silver_party'" in sql
    assert "schema='silver'" not in sql
    assert not any(path.startswith("models/silver_party/") for path in artifacts)


def test_the_silver_schema_reaches_the_ddl(tmp_path):
    result = compile_domain(_declare_silver_schema(_hub(tmp_path), "silver_party"), "party")

    ddl = next(text for path, text in result.artifact_dict().items() if path.endswith("-ddl.sql"))
    assert "silver_party" in ddl


def test_a_hyphenated_silver_schema_is_refused_with_its_spelling_fixed(tmp_path):
    result = compile_domain(_declare_silver_schema(_hub(tmp_path), "silver_party-x"), "party")

    assert not result.succeeded
    assert not result.artifacts
    (diagnostic,) = result.diagnostics.items
    assert diagnostic.code == "silver.schema-invalid"
    assert "'silver_party-x'" in diagnostic.message
    assert "'silver_party_x'" in diagnostic.message
    assert diagnostic.location.path.endswith("party.ttl")


def test_two_silver_schemas_for_one_domain_are_refused(tmp_path):
    result = compile_domain(_declare_silver_schema(_hub(tmp_path), "silver_a", "silver_b"), "party")

    assert not result.succeeded
    (diagnostic,) = result.diagnostics.items
    assert diagnostic.code == "silver.schema-invalid"
    assert "'silver_a'" in diagnostic.message and "'silver_b'" in diagnostic.message


def test_dbt_project_declares_no_schema_the_model_files_override(tmp_path):
    result = compile_domain(_hub(tmp_path), "party")

    project = yaml.safe_load(result.artifact_dict()["dbt_project.yml"])
    (package,) = project["models"].values()
    silver = package["silver"]
    assert "+schema" not in silver["party"]
    assert silver["party"]["+tags"] == ["silver", "party"]
    # Seeds have no config of their own, so their folder schema still applies.
    (seeds,) = project["seeds"].values()
    assert seeds["+schema"] == "reference"


_GOLD_EXT = """
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

<https://example.test/ontology/party>
  kairos-ext:goldSchema "{schema}" ;
  kairos-ext:goldProductProfile "dimensional-powerbi-v1" .

party:Customer
  kairos-ext:goldTableType "dimension" ;
  kairos-ext:goldTableName "dim_customer" ;
  kairos-ext:goldSourceModel "customer" ;
  kairos-ext:goldSourceVersion "1.0.0" ;
  kairos-ext:dimensionExposure "current-only" ;
  kairos-ext:dimensionVersionBinding "current" .
"""


def _gold_plan(tmp_path: Path, schema: str):
    hub = tmp_path / "hub"
    shutil.copytree(_V5_HUB, hub)
    extensions = hub / "model" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / "party-gold-ext.ttl").write_text(
        _GOLD_EXT.replace("{schema}", schema), encoding="utf-8"
    )
    return build_compile_plan(hub, "party")


def test_a_hyphenated_gold_schema_warns_and_does_not_block(tmp_path):
    plan = _gold_plan(tmp_path, "gold_reference-data")

    findings = [item for item in plan.diagnostics.items if item.code == "gold.schema-not-portable"]
    assert len(findings) == 1, [item.render() for item in plan.diagnostics.items]
    (finding,) = findings
    assert finding.severity.value == "warning"
    assert "'gold_reference_data'" in finding.message
    assert plan.blocked is False


def test_a_plain_gold_schema_does_not_warn(tmp_path):
    plan = _gold_plan(tmp_path, "gold_party")

    codes = {item.code for item in plan.diagnostics.items}
    assert "gold.schema-not-portable" not in codes
    assert plan.blocked is False
