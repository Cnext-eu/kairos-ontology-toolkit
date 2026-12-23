# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Fresh-hub acceptance scenario for the v5 compiler."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.compiler import CompileMode, compile_domain
from kairos_ontology.core.compiler.emit import emit_artifacts
from kairos_ontology.core.compiler.quality import SAFETY_RULE_CODES
from kairos_ontology.core.dbt_validation import validate_dbt_project

_HUB = Path(__file__).parent / "v5-hub"


def _copy_hub(tmp_path: Path, *, adapter: str = "fabric-warehouse") -> Path:
    hub = tmp_path / "hub"
    shutil.copytree(_HUB, hub)
    (hub / "kairos.yaml").write_text(f"adapter: {adapter}\n", encoding="utf-8")
    return hub


def _binding(hub: Path, name: str) -> tuple[Path, dict]:
    path = hub / "integration" / "bindings" / f"{name}.binding.yaml"
    return path, yaml.safe_load(path.read_text(encoding="utf-8"))


def _write_binding(path: Path, document: dict) -> None:
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _add_billing_domain(hub: Path) -> None:
    (hub / "model" / "ontologies" / "billing.ttl").write_text(
        """@prefix billing: <https://example.test/ontology/billing#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

<https://example.test/ontology/billing> a owl:Ontology ;
  owl:versionInfo "1.0.0" ;
  rdfs:label "Synthetic billing slice" .

billing:Account a owl:Class ; rdfs:label "Account" .
billing:account_id a owl:DatatypeProperty ;
  rdfs:domain billing:Account ; rdfs:range xsd:string .
billing:account_name a owl:DatatypeProperty ;
  rdfs:domain billing:Account ; rdfs:range xsd:string .
""",
        encoding="utf-8",
    )
    _write_binding(
        hub / "integration" / "bindings" / "account.binding.yaml",
        {
            "apiVersion": "kairos.eu/v5",
            "kind": "EntityBinding",
            "metadata": {"name": "erp-account", "domain": "billing"},
            "source": {"relation": "erp.customers"},
            "target": {"class": "billing:Account"},
            "grain": {"columns": ["customer_id"]},
            "identity": {"strategy": "source-natural", "sourceKey": ["customer_id"]},
            "load": {"mode": "full-refresh"},
            "fields": [
                {"property": "billing:account_id", "expression": "customer_id"},
                {"property": "billing:account_name", "expression": "customer_name"},
            ],
        },
    )


def _add_contracted_multi_domain_fixture(hub: Path) -> tuple[Path, dict, Path, str]:
    _add_billing_domain(hub)
    party_binding, party_document = _binding(hub, "customer")
    party_document["source"] = {
        "dbtModel": {
            "name": "customer_stage",
            "sqlPath": "integration/transforms/dbt/models/customer_stage.sql",
            "contractPath": "integration/transforms/dbt/models/schema.yml",
        }
    }
    _write_binding(party_binding, party_document)

    models = hub / "integration" / "transforms" / "dbt" / "models"
    shared = models / "intermediate" / "shared" / "stg_shared.sql"
    shared.parent.mkdir(parents=True)
    shared_sql = (
        "select customer_id, customer_name, country_code from {{ source('erp', 'customers') }}\n"
    )
    shared.write_text(shared_sql, encoding="utf-8")
    (models / "customer_stage.sql").write_text(
        "select customer_id, customer_name, country_code from {{ ref('stg_shared') }}\n",
        encoding="utf-8",
    )

    billing_binding, billing_document = _binding(hub, "account")
    billing_document["source"] = {
        "dbtModel": {
            "name": "account_stage",
            "sqlPath": ("integration/transforms/dbt/models/intermediate/billing/account_stage.sql"),
            "contractPath": (
                "integration/transforms/dbt/models/intermediate/billing/account_stage.yml"
            ),
        }
    }
    _write_binding(billing_binding, billing_document)
    billing_models = models / "intermediate" / "billing"
    billing_models.mkdir(parents=True)
    (billing_models / "account_stage.sql").write_text(
        "select customer_id, customer_name from {{ ref('stg_shared') }}\n",
        encoding="utf-8",
    )
    (billing_models / "account_stage.yml").write_text(
        """version: 2
models:
  - name: account_stage
    config:
      contract:
        enforced: true
    meta:
      kairos:
        target_class: https://example.test/ontology/billing#Account
        virtual_source_iri: https://example.test/source/dbt#account-stage
        grain: one row per account
        grain_key: [customer_id]
        supported_adapters: [fabric]
    columns:
      - {name: customer_id, data_type: string, data_tests: [not_null]}
      - {name: customer_name, data_type: string}
""",
        encoding="utf-8",
    )
    return party_binding, party_document, shared, shared_sql


def _add_external_reference_fixture(hub: Path, *, composite: bool = False) -> None:
    _add_billing_domain(hub)
    (hub / "catalog-v001.xml").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">
  <uri name="https://example.test/ontology/billing" uri="model/ontologies/billing.ttl"/>
</catalog>
""",
        encoding="utf-8",
    )
    (hub / "model" / "ontologies" / "billing.ttl").write_text(
        """@prefix billing: <https://example.test/ontology/billing#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

<https://example.test/ontology/billing> a owl:Ontology ;
  owl:versionInfo "1.0.0" ;
  rdfs:label "Synthetic billing slice" .

billing:Account a owl:Class ; rdfs:label "Account" .
billing:account_id a owl:DatatypeProperty ;
  rdfs:domain billing:Account ; rdfs:range xsd:string .
billing:account_region a owl:DatatypeProperty ;
  rdfs:domain billing:Account ; rdfs:range xsd:string .
""",
        encoding="utf-8",
    )
    ontology = hub / "model" / "ontologies" / "party.ttl"
    ontology.write_text(
        ontology.read_text(encoding="utf-8")
        .replace(
            "@prefix party: <https://example.test/ontology/party#> .",
            "@prefix party: <https://example.test/ontology/party#> .\n"
            "@prefix billing: <https://example.test/ontology/billing#> .",
        )
        .replace(
            "<https://example.test/ontology/party> a owl:Ontology ;",
            "<https://example.test/ontology/party> a owl:Ontology ;\n"
            "  owl:imports <https://example.test/ontology/billing> ;",
        )
        + "\nparty:billingAccount a owl:ObjectProperty ;\n"
        "  rdfs:domain party:Customer ; rdfs:range billing:Account .\n"
        "party:billing_account_id a owl:DatatypeProperty ;\n"
        "  rdfs:domain party:Customer ; rdfs:range xsd:string .\n",
        encoding="utf-8",
    )
    source = hub / "integration" / "sources" / "crm" / "crm.vocabulary.ttl"
    source.write_text(
        source.read_text(encoding="utf-8")
        + """
src:customer_account_id a kb:SourceColumn ; kb:sourceTable src:customers ;
  kb:columnName "billing_account_id" ; kb:dataType "varchar(30)" ;
  kb:nullable "false"^^xsd:boolean .
""",
        encoding="utf-8",
    )
    customer_path, customer = _binding(hub, "customer")
    customer["fields"].append(
        {"property": "party:billing_account_id", "expression": "billing_account_id"}
    )
    key = [{"column": "account_id", "type": "string"}]
    join = [{"local": "billing_account_id", "foreign": "account_id"}]
    if composite:
        key.append({"column": "account_region", "type": "string"})
        join.append({"local": "country_code", "foreign": "account_region"})
    customer["relationships"] = [
        {
            "property": "party:billingAccount",
            "target": "billing:Account",
            "externalReference": {
                "name": "account",
                "domain": "billing",
                "key": key,
            },
            "join": join,
            "cardinality": "many-to-one",
            "mode": "non-temporal",
            "missingParent": "error",
            "ambiguousParent": "error",
        }
    ]
    customer["quality"] = [
        item for item in customer["quality"] if item.get("kind") != "referential"
    ]
    customer["quality"].append({"kind": "referential", "columns": [item["local"] for item in join]})
    _write_binding(customer_path, customer)
    account_path, account = _binding(hub, "account")
    account["source"] = {"relation": "crm.countries"}
    account["grain"] = {"columns": ["code"]}
    account["identity"] = {"strategy": "source-natural", "sourceKey": ["code"]}
    account["fields"] = [
        {"property": "billing:account_id", "expression": "code"},
        {"property": "billing:account_region", "expression": "country_name"},
    ]
    _write_binding(account_path, account)


def _incremental(scd: int) -> dict:
    return {
        "mode": "incremental",
        "scd": scd,
        "incremental": {
            "mergeIdentity": ["customer_id"],
            "canonicalHashInputs": ["customer_id", "customer_name"],
            "cdcOperation": {
                "column": "operation",
                "insertValues": ["I"],
                "updateValues": ["U"],
                "deleteValues": ["D"],
            },
            "sourceUpdatedAt": "source_updated_at",
            "businessEffectiveAt": "effective_at",
            "ingestedAt": "ingested_at",
            "totalOrder": ["source_updated_at", "sequence_number"],
            "lookback": {"value": 2, "unit": "days"},
            "delete": "soft-delete",
            "lateArrival": "accept",
            "correction": "overwrite" if scd == 1 else "new-version",
            "replay": "idempotent",
            "backfill": "merge",
            "schemaEvolution": "append-compatible",
        },
    }


def _incremental_customer(hub: Path, scd: int, *, temporal_mode: str | None = None) -> None:
    path, document = _binding(hub, "customer")
    document["load"] = _incremental(scd)
    if temporal_mode:
        document["load"]["incremental"]["canonicalHashInputs"].append("party:country")
        relationship = document["relationships"][0]
        relationship["mode"] = temporal_mode
        relationship["temporal"] = {
            **({"childEventTime": "effective_at"} if temporal_mode == "as-of" else {}),
            "parentValidFrom": "_business_valid_from",
            "parentValidTo": "_business_valid_to",
            "openEnded": None,
            "overlap": "error",
            "lateParent": "error",
            "changeDetection": "include",
        }
    _write_binding(path, document)


def _incremental_country(hub: Path) -> None:
    path, document = _binding(hub, "country")
    policy = _incremental(2)
    policy["incremental"].update(
        {
            "mergeIdentity": ["code"],
            "canonicalHashInputs": ["code", "country_name"],
            "businessEffectiveAt": "valid_from",
        }
    )
    document["load"] = policy
    _write_binding(path, document)


def _add_conformance(hub: Path, *, compatible: bool = True) -> None:
    crm_path, crm = _binding(hub, "customer")
    policy = {
        "group": "party-customer",
        "sourcePrecedence": 1,
        "conflict": "prefer-precedence",
        "union": {
            "mode": "deduplicate",
            "deduplicateBy": ["customer_id"],
            "orderBy": [{"column": "customer_id", "direction": "ascending"}],
        },
    }
    crm["conformance"] = policy
    _write_binding(crm_path, crm)
    erp = {
        **crm,
        "metadata": {**crm["metadata"], "name": "erp-customer"},
        "source": {"relation": "erp.customers"},
        "conformance": {
            **policy,
            "group": "party-customer" if compatible else "incompatible-customer",
            "sourcePrecedence": 2,
        },
    }
    _write_binding(
        hub / "integration" / "bindings" / "erp-customer.binding.yaml",
        erp,
    )


def _add_billing_contract(hub: Path, *, column_name: str = "account_id") -> None:
    """Declare the parent domain's Silver interface (DD-213).

    `column_name` pins what the parent actually materializes for `billing:account_id`, so a
    test can make the child's `externalReference.key` name a column that does not exist --
    exactly the #775 shape, where the parent renamed a column on the way out and the child
    kept quoting the source-side name.
    """
    contracts = hub / "model" / "contracts"
    contracts.mkdir(parents=True, exist_ok=True)
    (contracts / "billing.contract.yaml").write_text(
        textwrap.dedent(f"""
            apiVersion: kairos.eu/v5
            kind: SilverContract
            metadata:
              domain: billing
            entities:
              - class: billing:Account
                modelName: account
                stability: stable
                closed: true
                grain:
                  columns: [{column_name}]
                identity:
                  strategy: source-natural
                  businessKey: [{column_name}]
                properties:
                  - property: billing:account_id
                    type: string(64)
                    requirement: required
                    nullable: false
                    columnName: {column_name}
                  - property: billing:account_region
                    type: string(64)
                    requirement: required
                    nullable: false
            """).strip()
        + "\n",
        encoding="utf-8",
    )


def _codes(result) -> set[str]:
    return {item.code for item in result.diagnostics.items}


def test_v5_scenario_check_explain_and_deterministic_plan():
    checked = compile_domain(_HUB, "party", CompileMode.CHECK)
    explained = compile_domain(_HUB, "party", CompileMode.EXPLAIN)
    repeated = compile_domain(_HUB, "party", CompileMode.EXPLAIN)
    assert checked.succeeded, [item.render() for item in checked.diagnostics.items]
    assert explained.succeeded
    assert len(explained.explain.entities) == 2
    assert explained.artifacts == repeated.artifacts
    artifacts = explained.artifact_dict()
    assert set(explained.plan.artifact_paths) == set(artifacts)
    assert "models/silver/party/customer.sql" in artifacts
    assert "models/silver/party/country.sql" in artifacts
    assert "upper(" in artifacts["models/silver/party/customer.sql"].lower()
    assert "left join {{ ref('country') }}" in artifacts["models/silver/party/customer.sql"].lower()
    assert "_match_count" in artifacts["models/silver/party/customer.sql"]
    assert "tests/party/customer__reconcile_rowcount.sql" in artifacts
    forbidden = ("preparation", "stub", "release", "dq-runtime", "runtime-result")
    assert not any(token in path.lower() for path in artifacts for token in forbidden)
    schema = yaml.safe_load(artifacts["models/silver/party/_party__models.yml"])
    customer = next(model for model in schema["models"] if model["name"] == "customer")
    customer_name = next(
        column for column in customer["columns"] if column["name"] == "customer_name"
    )
    # DD-271: checked by the model's one null test, not by a test of its own.
    assert "not_null" not in customer_name.get("tests", [])
    null_tests = [
        test["kairos_not_null_columns"]["arguments"]["columns"]
        for test in customer["data_tests"]
        if isinstance(test, dict) and "kairos_not_null_columns" in test
    ]
    assert len(null_tests) == 1
    assert "customer_name" in null_tests[0]


def test_v5_external_reference_resolves_cross_domain_parent_and_emits_ref(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    artifacts = result.artifact_dict()
    sql = artifacts["models/silver/party/customer.sql"].lower()
    assert "left join {{ ref('account') }}" in sql
    assert "[src].[billing_account_id] = [account].[account_id]" in sql
    assert "account_sk" in sql
    assert "tests/party/customer__referential.sql" in artifacts
    assert (
        'left join {{ ref("account") }} as parent'
        in artifacts["tests/party/customer__referential.sql"].lower()
    )
    schema = yaml.safe_load(artifacts["models/silver/party/_party__models.yml"])
    customer = next(model for model in schema["models"] if model["name"] == "customer")
    dumped = yaml.safe_dump(customer, sort_keys=True)
    assert "kairos_temporal_fk_cardinality" in dumped
    assert "account_sk" in dumped
    assert all("account.binding.yaml" not in path for path in result.explain.binding_paths)


def test_v5_external_reference_composite_key_uses_ordered_tuple(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub, composite=True)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    sql = result.artifact_dict()["models/silver/party/customer.sql"].lower()
    assert "[src].[billing_account_id] = [account].[account_id]" in sql
    assert "[src].[country_code] = [account].[account_region]" in sql


def test_external_reference_key_column_is_checked_against_the_parent_contract(tmp_path):
    """#775: the key names the parent's *output* column, and nothing enforced it.

    `compile --check` passed, `--emit` rendered the join, and the failure surfaced only
    when a downstream dataplatform ran `dbt run` against a real warehouse. The parent
    contract that answers the question was already a provenance input of this very compile.
    """
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub)
    # The parent materializes `billing:account_id` as `account_ref`, not `account_id`.
    _add_billing_contract(hub, column_name="account_ref")

    result = compile_domain(hub, "party", CompileMode.CHECK)

    assert not result.succeeded
    assert "relationship.external-reference-key-column-unknown" in _codes(result)
    failure = next(
        item
        for item in result.diagnostics.items
        if item.code == "relationship.external-reference-key-column-unknown"
    )
    # The message must name what is actually available, or the author cannot act on it.
    assert "account_ref" in failure.message
    assert "account_region" in failure.message
    assert failure.location.pointer == "/relationships/0/externalReference/key/0/column"
    # Entity-local: the offending binding is blocked, its peers still emit.
    assert "models/silver/party/country.sql" in result.artifact_dict()


def test_external_reference_key_column_matching_the_parent_contract_compiles(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub)
    _add_billing_contract(hub)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    sql = result.artifact_dict()["models/silver/party/customer.sql"]
    assert "left join {{ ref('account') }}" in sql
    assert "[src].[billing_account_id] = [account].[account_id]" in sql


def test_external_reference_is_unchecked_when_the_parent_is_ungoverned(tmp_path):
    """DD-213 §6: a domain without a contract compiles exactly as it did before.

    The regression guard that matters most -- this check may only ever reject a reference
    that a contract positively contradicts, never one it simply cannot speak to.
    """
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub)

    result = compile_domain(hub, "party", CompileMode.CHECK)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    assert "relationship.external-reference-key-column-unknown" not in _codes(result)
    # ...but "could not check" is said, not left to read as "checked and fine" (#934).
    note = next(
        item
        for item in result.diagnostics.items
        if item.code == "relationship.external-reference-key-unverified"
    )
    assert note.severity.value == "info"
    assert "validate" in note.message


def test_a_contracted_parent_leaves_no_unverified_note(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub)
    _add_billing_contract(hub)

    result = compile_domain(hub, "party", CompileMode.CHECK)

    assert "relationship.external-reference-key-unverified" not in _codes(result)


@pytest.mark.parametrize(
    ("mutate", "code", "message"),
    [
        (
            lambda relationship: relationship["join"][0].update({"foreign": "missing_key"}),
            "safety.relationship-endpoint",
            "key mismatch",
        ),
        (
            lambda relationship: relationship["externalReference"]["key"].append(
                {"column": "extra_key", "type": "string"}
            ),
            "safety.relationship-endpoint",
            "key mismatch",
        ),
        (
            lambda relationship: relationship["externalReference"]["key"].reverse(),
            "safety.relationship-endpoint",
            "key mismatch",
        ),
        (
            lambda relationship: relationship["externalReference"]["key"][0].update(
                {"type": "bigint"}
            ),
            "safety.type-incompatible",
            "incompatible",
        ),
    ],
)
def test_v5_external_reference_key_errors_are_fail_closed(tmp_path, mutate, code, message):
    hub = _copy_hub(tmp_path)
    _add_external_reference_fixture(hub, composite=True)
    path, customer = _binding(hub, "customer")
    mutate(customer["relationships"][0])
    _write_binding(path, customer)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert not result.succeeded
    diagnostic = next(item for item in result.diagnostics.items if item.code == code)
    assert message in diagnostic.message
    assert diagnostic.location.path.endswith("customer.binding.yaml")


def test_v5_scenario_is_stateless_and_layered():
    before = {path.relative_to(_HUB) for path in _HUB.rglob("*")}
    compile_domain(_HUB, "party")
    after = {path.relative_to(_HUB) for path in _HUB.rglob("*")}
    assert before == after
    forbidden = (
        ".kairos-state",
        "readiness",
        "proposal",
        "virtual-source",
        "preparation",
        "mapping.ttl",
        "silver-ext",
        "release",
    )
    assert not any(any(token in str(path).lower() for token in forbidden) for path in after)
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import kairos_ontology.core.compiler; "
                "assert 'kairos_ontology.mdm' not in sys.modules"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, probe.stderr


def test_v5_scenario_emit_is_byte_deterministic_and_manifest_owned(tmp_path):
    plan = compile_domain(_HUB, "party", CompileMode.EMIT)
    first = emit_artifacts(plan.artifact_dict(), tmp_path, owned_subtree="party")
    first_bytes = {
        path.relative_to(first.target_dir): path.read_bytes()
        for path in first.target_dir.rglob("*")
        if path.is_file()
    }
    second = emit_artifacts(plan.artifact_dict(), tmp_path, owned_subtree="party")
    second_bytes = {
        path.relative_to(second.target_dir): path.read_bytes()
        for path in second.target_dir.rglob("*")
        if path.is_file()
    }
    assert first_bytes == second_bytes
    manifest = json.loads(second.manifest_path.read_text(encoding="utf-8"))
    manifest_paths = tuple(item["path"] for item in manifest["files"])
    assert tuple(plan.plan.artifact_paths) == tuple(sorted(plan.artifact_dict()))
    assert manifest_paths == tuple(plan.plan.artifact_paths)
    assert (second.target_dir / "models/silver/party/customer.sql").is_file()


def test_v5_cli_bare_emit_defaults_to_unified_medallion_dbt(tmp_path, monkeypatch):
    hub = _copy_hub(tmp_path)
    monkeypatch.chdir(hub)

    result = CliRunner().invoke(
        cli,
        ["compile", "party", "--emit", "--confirm-emit"],
        env={"KAIROS_SKILL_CONTEXT": "1"},
    )

    assert result.exit_code == 0, result.output
    target = hub.parent / "ontology-hub-publish" / "medallion" / "dbt"
    assert (target / "dbt_project.yml").is_file()
    assert (target / "models/silver/party/customer.sql").is_file()
    assert not (target / "party").exists()


def test_v5_cli_emit_builds_one_order_independent_multi_domain_dbt_project(
    tmp_path,
    monkeypatch,
):
    hub_ab = _copy_hub(tmp_path / "ab")
    _add_contracted_multi_domain_fixture(hub_ab)
    hub_ba = _copy_hub(tmp_path / "ba")
    _add_contracted_multi_domain_fixture(hub_ba)
    target_ab = hub_ab.parent / "ontology-hub-publish" / "medallion" / "dbt"
    target_ba = hub_ba.parent / "ontology-hub-publish" / "medallion" / "dbt"
    runner = CliRunner()

    monkeypatch.chdir(hub_ab)
    for domain in ("party", "billing"):
        result = runner.invoke(
            cli,
            ["compile", domain, "--emit", "--confirm-emit"],
            env={"KAIROS_SKILL_CONTEXT": "1"},
        )
        assert result.exit_code == 0, result.output
    monkeypatch.chdir(hub_ba)
    for domain in ("billing", "party"):
        result = runner.invoke(
            cli,
            ["compile", domain, "--emit", "--confirm-emit"],
            env={"KAIROS_SKILL_CONTEXT": "1"},
        )
        assert result.exit_code == 0, result.output

    assert (target_ab / "models/silver/party/customer.sql").is_file()
    assert (target_ab / "models/silver/billing/account.sql").is_file()
    assert (target_ab / "models/customer_stage.sql").is_file()
    assert (target_ab / "models/intermediate/billing/account_stage.sql").is_file()
    assert (target_ab / "models/intermediate/shared/stg_shared.sql").is_file()
    assert not (target_ab / "party").exists()
    assert not (target_ab / "billing").exists()
    # Emit is a sibling of the hub, never nested inside it.
    assert not (hub_ab / "ontology-hub-publish").exists()
    project = (target_ab / "dbt_project.yml").read_text(encoding="utf-8")
    assert "name: 'kairos_medallion_project'" in project
    assert "      billing:" in project
    assert "      party:" in project

    # #584: both domains' contracted closures read source('erp', 'customers') through
    # stg_shared; the shared catalog must declare that physical table exactly once.
    erp_catalog = yaml.safe_load(
        (target_ab / "models/silver/_erp__sources.yml").read_text(encoding="utf-8")
    )
    erp = next(source for source in erp_catalog["sources"] if source["name"] == "erp")
    assert [table["name"] for table in erp["tables"]] == ["customers"]

    bytes_ab = {
        path.relative_to(target_ab).as_posix(): path.read_bytes()
        for path in target_ab.rglob("*")
        if path.is_file()
    }
    bytes_ba = {
        path.relative_to(target_ba).as_posix(): path.read_bytes()
        for path in target_ba.rglob("*")
        if path.is_file()
    }
    assert bytes_ab == bytes_ba


@pytest.mark.parametrize("domains", (("party",), ("party", "billing"), ("billing", "party")))
def test_v5_reemit_of_an_unchanged_hub_is_byte_identical(tmp_path, monkeypatch, domains):
    """#1009: a second emit must not rewrite the shared source catalog in another layout."""
    hub = _copy_hub(tmp_path)
    if len(domains) > 1:
        # Both domains read source('erp', 'customers'): one shared catalog, two writers.
        _add_contracted_multi_domain_fixture(hub)
    target = hub.parent / "ontology-hub-publish" / "medallion" / "dbt"
    runner = CliRunner()
    monkeypatch.chdir(hub)

    def emit_all() -> dict[str, bytes]:
        for domain in domains:
            result = runner.invoke(
                cli,
                ["compile", domain, "--emit", "--confirm-emit"],
                env={"KAIROS_SKILL_CONTEXT": "1"},
            )
            assert result.exit_code == 0, result.output
        return {
            path.relative_to(target).as_posix(): path.read_bytes()
            for path in target.rglob("*")
            if path.is_file()
        }

    first = emit_all()
    assert any(path.endswith("__sources.yml") for path in first)
    second = emit_all()
    assert {path for path in first if first[path] != second.get(path)} == set()
    assert first.keys() == second.keys()


def test_v5_reemit_prunes_stale_noncanonical_manifest_artifacts(tmp_path):
    result = compile_domain(_HUB, "party", CompileMode.EMIT)
    obsolete = {
        **result.artifact_dict(),
        "contracts/dq-runtime-result-contract.schema.json": "{}\n",
        "metadata/party-release-review.json": "{}\n",
        "models/preparation/party/customer.sql": "select 1\n",
    }
    emit_artifacts(obsolete, tmp_path, owned_subtree="party")

    reemitted = emit_artifacts(result.artifact_dict(), tmp_path, owned_subtree="party")

    assert reemitted.removed == (
        "contracts/dq-runtime-result-contract.schema.json",
        "metadata/party-release-review.json",
        "models/preparation/party/customer.sql",
    )
    manifest = json.loads(reemitted.manifest_path.read_text(encoding="utf-8"))
    manifest_paths = {item["path"] for item in manifest["files"]}
    assert not manifest_paths.intersection(obsolete.keys() - result.artifact_dict().keys())


@pytest.mark.parametrize("adapter", ["fabric-warehouse", "databricks"])
def test_stage2_full_refresh_remains_unchanged_on_both_adapters(tmp_path, adapter):
    result = compile_domain(_copy_hub(tmp_path, adapter=adapter), "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    customer_sql = result.artifact_dict()["models/silver/party/customer.sql"].lower()
    # DD-627: no inline `materialized=`; relies on dbt_project.yml cascade default.
    assert "materialized=" not in customer_sql
    assert "schema='silver'" in customer_sql
    assert "dd-109 scd" not in customer_sql
    assert "kairos_canonical_hash_v1" not in customer_sql
    assert all(entity.load.mode == "full-refresh" for entity in result.explain.entities)
    if adapter == "databricks":
        assert "`src`.`country_code`" in customer_sql
        assert "[src]" not in customer_sql
    else:
        assert "[src].[country_code]" in customer_sql
        assert "`src`" not in customer_sql


@pytest.mark.parametrize(("adapter", "scd"), [("fabric-warehouse", 1), ("databricks", 2)])
def test_stage2_incremental_scd_contract_reaches_adapter_sql(tmp_path, adapter, scd):
    hub = _copy_hub(tmp_path, adapter=adapter)
    _incremental_customer(hub, scd)

    first = compile_domain(hub, "party", CompileMode.EXPLAIN)
    repeated = compile_domain(hub, "party", CompileMode.EMIT)

    assert first.succeeded, [item.render() for item in first.diagnostics.items]
    assert first.artifacts == repeated.artifacts
    sql = first.artifact_dict()["models/silver/party/customer.sql"].lower()
    assert f"dd-109 scd{scd} runtime" in sql
    # DD-627 only drops the inline `materialized=` for non-runtime ENTITY/UNION
    # models; SCD1/SCD2 runtime models still hardcode `materialized='incremental'`.
    assert "materialized='incremental'" in sql
    assert "kairos_canonical_hash_v1" in sql
    assert "_cdc_operation" in sql
    assert "_cdc_sequence" in sql
    assert "row_number() over" in sql
    assert "soft-delete" in sql
    if scd == 2:
        assert "_business_valid_from" in sql
        assert "_business_valid_to" in sql
    explained = next(item for item in first.explain.entities if item.name == "crm-customer")
    assert explained.load.scd == scd
    assert explained.load.merge_identity == ("customer_id",)
    assert explained.load.canonical_hash_inputs == ("customer_id", "customer_name")


@pytest.mark.parametrize("mode", ["current", "as-of"])
def test_stage2_temporal_fk_has_match_count_and_fail_closed_time_semantics(tmp_path, mode):
    hub = _copy_hub(tmp_path)
    _incremental_country(hub)
    _incremental_customer(hub, 2, temporal_mode=mode)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    sql = result.artifact_dict()["models/silver/party/customer.sql"].lower()
    assert "_match_count" in sql
    assert "count([country].[country_sk]) over" in sql
    assert "_business_valid_from" in sql
    assert "_business_valid_to" in sql
    if mode == "as-of":
        assert "effective_at" in sql
    schema = yaml.safe_load(result.artifact_dict()["models/silver/party/_party__models.yml"])
    customer = next(model for model in schema["models"] if model["name"] == "customer")
    country = next(model for model in schema["models"] if model["name"] == "country")
    customer_tests = yaml.safe_dump(customer["data_tests"], sort_keys=True)
    country_tests = yaml.safe_dump(country["data_tests"], sort_keys=True)
    assert "kairos_temporal_fk_cardinality" in customer_tests
    assert "missing_action: fail" in customer_tests
    assert "ambiguous_action: fail" in customer_tests
    assert "kairos_runtime_half_open_intervals" in country_tests
    column_names = [column["name"] for column in customer["columns"]]
    assert len(column_names) == len(set(column_names))
    match_count = next(
        column for column in customer["columns"] if column["name"].endswith("_match_count")
    )
    assert match_count["data_type"].lower() in {"bigint", "long"}
    relationship = next(
        item for item in result.explain.entities if item.name == "crm-customer"
    ).relationship_shapes[0]
    assert relationship.mode == mode
    assert relationship.temporal


def test_stage2_conformance_is_explicit_precedence_union_and_dedup(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_conformance(hub)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    artifacts = result.artifact_dict()
    sql = artifacts["models/silver/party/customer.sql"].lower()
    assert "union all" in sql
    assert "row_number() over" in sql
    assert sql.index("customer__from_crm__customers") < sql.index("customer__from_erp__customers")
    branches = sorted(path for path in artifacts if "customer__from_" in path)
    assert len(branches) == 2
    entities = {item.name: item for item in result.explain.entities}
    assert entities["crm-customer"].conformance.source_precedence == 1
    assert entities["erp-customer"].conformance.source_precedence == 2
    assert all(
        item.conformance.union_mode == "deduplicate"
        for item in entities.values()
        if item.conformance is not None
    )
    inputs = {item.name.replace("\\", "/") for item in result.ir.scope.inputs}
    assert "integration/sources/crm/crm.vocabulary.ttl" in inputs
    assert "integration/sources/erp/erp.vocabulary.ttl" in inputs


def test_conformance_group_emits_each_relationship_test_once_per_model(tmp_path):
    """#777/#779: a conformance group emitted one FK test per member, not per model.

    Three members x three relationships produced nine byte-identical
    ``kairos_temporal_fk_cardinality`` entries, and dbt refuses to parse a project whose
    resources collide on name -- so the emitted package was unusable downstream. The same
    multiplication also reached the runtime model's ``*_match_count`` columns and the
    branch SQL, which is why this asserts on all three rather than only the schema YAML.
    """
    hub = _copy_hub(tmp_path)
    _incremental_country(hub)
    # `current`, not `as-of`: the erp clone has no event-time column, and the temporal
    # mode is orthogonal to the per-member duplication this covers.
    _incremental_customer(hub, 2, temporal_mode="current")
    _add_conformance(hub)
    # A third member, so the assertion below distinguishes "one per model" from "two".
    # The reported hub had three, all contracted dbt models.
    _, crm = _binding(hub, "customer")
    third = {
        **crm,
        "metadata": {**crm["metadata"], "name": "dbt-customer"},
        "source": {
            "dbtModel": {
                "name": "customer_stage",
                "sqlPath": "integration/transforms/dbt/models/customer_stage.sql",
                "contractPath": "integration/transforms/dbt/models/schema.yml",
            }
        },
        "conformance": {**crm["conformance"], "sourcePrecedence": 3},
    }
    _write_binding(hub / "integration" / "bindings" / "dbt-customer.binding.yaml", third)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    artifacts = result.artifact_dict()
    assert len([path for path in artifacts if "customer__from_" in path]) == 3
    schema = yaml.safe_load(artifacts["models/silver/party/_party__models.yml"])
    customer = next(model for model in schema["models"] if model["name"] == "customer")

    fk_tests = [
        test
        for test in customer["data_tests"]
        if "kairos_temporal_fk_cardinality" in yaml.safe_dump(test, sort_keys=True)
    ]
    assert fk_tests, "expected the conformance union to carry its relationship FK test"
    rendered = [yaml.safe_dump(test, sort_keys=True) for test in fk_tests]
    assert len(rendered) == len(set(rendered)), rendered
    # One per relationship on the class, regardless of how many bindings contribute.
    assert len(fk_tests) == 1

    # The same tuple feeds the runtime model's columns and the branch SQL (#777/#779),
    # where a duplicate is not merely noisy -- it breaks DD-110 Silver output parity and
    # blocks the compile outright.
    column_names = [column["name"] for column in customer["columns"]]
    assert len(column_names) == len(set(column_names)), column_names
    for path, text in artifacts.items():
        if "customer__from_" not in path or not path.endswith(".sql"):
            continue
        marker = next(line for line in text.splitlines() if line.startswith("-- DD-110-COLUMNS: "))
        emitted = json.loads(marker.removeprefix("-- DD-110-COLUMNS: "))
        assert len(emitted) == len(set(emitted)), (path, emitted)
        assert sum(1 for name in emitted if name.endswith("_match_count")) == 1, emitted
        # One window function defining the match count, not one per contributing binding.
        assert text.count(") as _kairos_fk_") == 1, (path, text)


def test_stage2_conformance_incompatible_group_blocks_only_group(tmp_path):
    hub = _copy_hub(tmp_path)
    _add_conformance(hub, compatible=False)

    result = compile_domain(hub, "party")

    assert not result.succeeded
    assert "conformance.group-mismatch" in _codes(result)
    blocked = {item.name: item.blocked for item in result.explain.entities}
    assert blocked["crm-customer"] and blocked["erp-customer"]
    assert not blocked["crm-country"]
    assert "models/silver/party/country.sql" in result.artifact_dict()
    assert "models/silver/party/customer.sql" not in result.artifact_dict()


def test_stage2_contracted_dbt_model_uses_sql_yaml_and_provenance(tmp_path):
    hub = _copy_hub(tmp_path)
    path, document = _binding(hub, "customer")
    document["source"] = {
        "dbtModel": {
            "name": "customer_stage",
            "sqlPath": "integration/transforms/dbt/models/customer_stage.sql",
            "contractPath": "integration/transforms/dbt/models/schema.yml",
        }
    }
    _write_binding(path, document)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert result.succeeded, [item.render() for item in result.diagnostics.items]
    artifacts = result.artifact_dict()
    sql = artifacts["models/silver/party/customer.sql"]
    assert "ref('customer_stage')" in sql
    assert "source('dbt'" not in sql
    # The managed virtual source must not leak back out as a raw dbt source, even
    # though a relation-sourced binding (country) is merged ahead of this one.
    assert "models/silver/_dbt__sources.yml" not in artifacts
    customer = next(item for item in result.explain.entities if item.name == "crm-customer")
    assert customer.source_kind == "dbt-model"
    inputs = {item.name for item in result.ir.scope.inputs}
    assert "integration/transforms/dbt/models/customer_stage.sql" in inputs
    assert "integration/transforms/dbt/models/stg_customer.sql" in inputs
    assert "integration/transforms/dbt/models/schema.yml" in inputs
    dependencies = {item.path: item for item in result.plan.dbt_dependencies}
    assert set(dependencies) == {
        "models/customer_stage.sql",
        "models/schema.yml",
        "models/stg_customer.sql",
    }
    assert dependencies["models/customer_stage.sql"].binding_names == ("crm-customer",)
    assert dependencies["models/schema.yml"].kind == "properties"


def test_stage5_emit_reconciles_contracted_dependencies_across_domains(tmp_path, monkeypatch):
    hub = _copy_hub(tmp_path)
    party_binding, party_document, shared, shared_sql = _add_contracted_multi_domain_fixture(hub)

    monkeypatch.chdir(hub)
    runner = CliRunner()
    for domain in ("party", "billing"):
        emitted = runner.invoke(
            cli,
            ["compile", domain, "--emit", "--confirm-emit"],
            env={"KAIROS_SKILL_CONTEXT": "1"},
        )
        assert emitted.exit_code == 0, emitted.output

    target = hub.parent / "ontology-hub-publish" / "medallion" / "dbt"
    expected_dependencies = {
        "models/customer_stage.sql",
        "models/schema.yml",
        "models/intermediate/billing/account_stage.sql",
        "models/intermediate/billing/account_stage.yml",
        "models/intermediate/shared/stg_shared.sql",
    }
    assert all(target.joinpath(*path.split("/")).is_file() for path in expected_dependencies)
    validate_dbt_project(target, "fabric-warehouse", structural_only=True)

    shared.write_text(
        shared_sql.replace("customer_name", "customer_name as name"), encoding="utf-8"
    )
    conflict = runner.invoke(
        cli,
        ["compile", "party", "--emit", "--confirm-emit"],
        env={"KAIROS_SKILL_CONTEXT": "1"},
    )
    assert conflict.exit_code != 0
    assert "conflicting bytes" in conflict.output
    shared.write_text(shared_sql, encoding="utf-8")

    party_document["source"] = {"relation": "crm.customers"}
    _write_binding(party_binding, party_document)
    reemitted = runner.invoke(
        cli,
        ["compile", "party", "--emit", "--confirm-emit"],
        env={"KAIROS_SKILL_CONTEXT": "1"},
    )
    assert reemitted.exit_code == 0, reemitted.output
    assert not (target / "models" / "customer_stage.sql").exists()
    assert not (target / "models" / "schema.yml").exists()
    assert (target / "models" / "intermediate" / "shared" / "stg_shared.sql").is_file()
    assert (target / "models" / "intermediate" / "billing" / "account_stage.sql").is_file()
    validate_dbt_project(target, "fabric-warehouse", structural_only=True)


def test_all_emit_publishes_a_change_to_a_dbt_model_several_domains_share(
    tmp_path, monkeypatch
):
    """#1083: a partial emit still refuses a changed shared model (test above), but a
    whole-hub run re-emits every domain, so it must publish the change instead of
    colliding with the not-yet-re-emitted domains' prior state."""
    hub = _copy_hub(tmp_path)
    _, _, shared, shared_sql = _add_contracted_multi_domain_fixture(hub)
    monkeypatch.chdir(hub)
    runner = CliRunner()
    env = {"KAIROS_SKILL_CONTEXT": "1"}
    first = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert first.exit_code == 0, first.output

    changed = shared_sql.replace("customer_name", "customer_name as name")
    shared.write_text(changed, encoding="utf-8")
    second = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert second.exit_code == 0, second.output

    target = hub.parent / "ontology-hub-publish" / "medallion" / "dbt"
    emitted = target / "models" / "intermediate" / "shared" / "stg_shared.sql"
    assert emitted.read_text(encoding="utf-8") == changed
    snapshot = {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    }

    # Every domain's state now agrees with the published bytes: a repeat is a no-op and a
    # partial emit of one sharing domain is accepted again.
    third = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert third.exit_code == 0, third.output
    assert {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    } == snapshot
    partial = runner.invoke(cli, ["compile", "party", "--emit", "--confirm-emit"], env=env)
    assert partial.exit_code == 0, partial.output
    validate_dbt_project(target, "fabric-warehouse", structural_only=True)


@pytest.mark.parametrize("moved", ["model", "seed"])
def test_all_emit_publishes_a_dependency_moved_to_another_folder(tmp_path, monkeypatch, moved):
    """#1153: moving a shared dbt model or a seed to another folder (the DD-260 seed layout)
    must not collide with the path the other domains recorded. A whole-hub run re-emits
    every domain, so the old path is retired and the file is published at its new path."""
    hub = _copy_hub(tmp_path)
    _, _, shared, shared_sql = _add_contracted_multi_domain_fixture(hub)
    transforms = hub / "integration" / "transforms" / "dbt"
    if moved == "seed":
        seed = transforms / "seeds" / "country_codes.csv"
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text("code,name\nBE,Belgium\n", encoding="utf-8")
        shared.write_text(
            shared_sql.rstrip("\n")
            + "\nwhere country_code in (select code from {{ ref('country_codes') }})\n",
            encoding="utf-8",
        )
        old, new = seed, transforms / "seeds" / "reference" / "country_codes.csv"
        old_key, new_key = "seeds/country_codes.csv", "seeds/reference/country_codes.csv"
    else:
        old, new = shared, transforms / "models" / "intermediate" / "common" / "stg_shared.sql"
        old_key = "models/intermediate/shared/stg_shared.sql"
        new_key = "models/intermediate/common/stg_shared.sql"
    monkeypatch.chdir(hub)
    runner = CliRunner()
    env = {"KAIROS_SKILL_CONTEXT": "1"}
    first = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert first.exit_code == 0, first.output
    target = hub.parent / "ontology-hub-publish" / "medallion" / "dbt"
    assert target.joinpath(*old_key.split("/")).is_file()

    new.parent.mkdir(parents=True, exist_ok=True)
    old.replace(new)
    # A partial emit still refuses: the other domain's state names the old path. Its
    # message says how to retire it.
    refused = runner.invoke(cli, ["compile", "party", "--emit", "--confirm-emit"], env=env)
    assert refused.exit_code != 0
    assert "compile --all --emit" in refused.output
    second = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert second.exit_code == 0, second.output

    assert target.joinpath(*new_key.split("/")).is_file()
    assert not target.joinpath(*old_key.split("/")).exists()
    validate_dbt_project(target, "fabric-warehouse", structural_only=True)
    snapshot = {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    }
    third = runner.invoke(cli, ["compile", "--all", "--emit", "--confirm-emit"], env=env)
    assert third.exit_code == 0, third.output
    assert {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    } == snapshot
    partial = runner.invoke(cli, ["compile", "party", "--emit", "--confirm-emit"], env=env)
    assert partial.exit_code == 0, partial.output


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("missing", "dbt-source.path-unresolved"),
        ("bad-contract", "dbt-source.contract-not-enforced"),
    ],
)
def test_stage2_contracted_dbt_model_missing_or_bad_contract_blocks_entity(
    tmp_path, mutation, expected
):
    hub = _copy_hub(tmp_path)
    path, document = _binding(hub, "customer")
    document["source"] = {
        "dbtModel": {
            "name": "customer_stage",
            "sqlPath": "integration/transforms/dbt/models/customer_stage.sql",
            "contractPath": "integration/transforms/dbt/models/schema.yml",
        }
    }
    if mutation == "missing":
        document["source"]["dbtModel"]["sqlPath"] = "integration/transforms/dbt/models/missing.sql"
    else:
        contract = hub / "integration" / "transforms" / "dbt" / "models" / "schema.yml"
        contract.write_text(
            contract.read_text(encoding="utf-8").replace("enforced: true", "enforced: false"),
            encoding="utf-8",
        )
    _write_binding(path, document)

    result = compile_domain(hub, "party")

    assert expected in _codes(result)
    assert result.can_emit
    assert "models/silver/party/country.sql" in result.artifact_dict()
    assert "models/silver/party/customer.sql" not in result.artifact_dict()


def test_stage2_scope_provenance_is_source_scoped_and_stateless(tmp_path):
    hub = _copy_hub(tmp_path)
    before = {path.relative_to(hub): path.read_bytes() for path in hub.rglob("*") if path.is_file()}
    first = compile_domain(hub, "party", CompileMode.EXPLAIN)
    erp = hub / "integration" / "sources" / "erp" / "erp.vocabulary.ttl"
    erp.write_text(erp.read_text(encoding="utf-8") + "\n# unrelated change\n", encoding="utf-8")
    second = compile_domain(hub, "party", CompileMode.EXPLAIN)
    after = {
        path.relative_to(hub): path.read_bytes()
        for path in hub.rglob("*")
        if path.is_file() and path != erp
    }

    assert first.provenance_hash == second.provenance_hash
    assert first.artifacts == second.artifacts
    assert {
        path: content for path, content in before.items() if path != erp.relative_to(hub)
    } == after
    assert not any(".kairos-state" in str(path) for path in hub.rglob("*"))


def test_stage2_forbids_retired_runtime_release_artifacts(tmp_path):
    result = compile_domain(_copy_hub(tmp_path), "party", CompileMode.EMIT)

    forbidden = (
        "dq-runtime-result-contract",
        "mapping.ttl",
        "silver-ext",
        "virtual-source",
        "readiness",
        "release",
        "proposal",
    )
    assert result.succeeded
    assert not any(
        token in path.lower() or token in content.lower()
        for path, content in result.artifacts
        for token in forbidden
    )
    assert set(SAFETY_RULE_CODES) == {
        "safety.source-unresolved",
        "safety.column-unresolved",
        "safety.class-unresolved",
        "safety.property-unresolved",
        "safety.type-incompatible",
        "safety.expression-unsafe",
        "safety.grain-missing",
        "safety.identity-incomplete",
        "safety.identity-role-collision",
        "safety.incremental-identity-incomplete",
        "safety.relationship-endpoint",
        "safety.adapter-unsupported",
        "safety.artifact-collision",
    }


@pytest.mark.parametrize(
    "safety_code",
    SAFETY_RULE_CODES,
)
def test_stage2_each_non_suppressible_safety_family_blocks_in_a_fresh_hub(tmp_path, safety_code):
    hub = _copy_hub(tmp_path / safety_code.replace(".", "-"))
    customer_path, customer = _binding(hub, "customer")

    if safety_code == "safety.source-unresolved":
        customer["source"]["relation"] = "missing.customers"
    elif safety_code == "safety.column-unresolved":
        customer["fields"][1]["expression"] = "missing_name"
    elif safety_code == "safety.class-unresolved":
        customer["target"]["class"] = "party:Missing"
    elif safety_code == "safety.property-unresolved":
        customer["fields"][1]["property"] = "party:missingName"
    elif safety_code == "safety.type-incompatible":
        source = hub / "integration" / "sources" / "crm" / "crm.vocabulary.ttl"
        source.write_text(
            source.read_text(encoding="utf-8").replace(
                'kb:columnName "country_code" ; kb:dataType "char(2)"',
                'kb:columnName "country_code" ; kb:dataType "bigint"',
            ),
            encoding="utf-8",
        )
    elif safety_code == "safety.expression-unsafe":
        customer["fields"][1]["expression"] = {
            "fn": "trim",
            "args": [{"column": "customer_name"}],
        }
    elif safety_code == "safety.grain-missing":
        del customer["grain"]
    elif safety_code == "safety.identity-incomplete":
        del customer["identity"]
    elif safety_code == "safety.identity-role-collision":
        ontology = hub / "model" / "ontologies" / "party.ttl"
        ontology.write_text(
            ontology.read_text(encoding="utf-8").replace(
                "party:customer_id a owl:DatatypeProperty",
                "party:customer_sk a owl:DatatypeProperty",
            ),
            encoding="utf-8",
        )
        customer["fields"][0]["property"] = "party:customer_sk"
    elif safety_code == "safety.incremental-identity-incomplete":
        customer["load"] = _incremental(1)
        customer["load"]["incremental"]["mergeIdentity"] = ["missing_id"]
    elif safety_code == "safety.relationship-endpoint":
        customer["relationships"][0]["target"] = "party:Missing"
    elif safety_code == "safety.adapter-unsupported":
        (hub / "kairos.yaml").write_text("adapter: unsupported\n", encoding="utf-8")
    elif safety_code == "safety.artifact-collision":
        duplicate = hub / "integration" / "bindings" / "duplicate.binding.yaml"
        _write_binding(duplicate, customer)

    if safety_code != "safety.artifact-collision":
        _write_binding(customer_path, customer)
    result = compile_domain(hub, "party", CompileMode.EMIT)

    assert not result.succeeded
    assert safety_code in _codes(result), [item.render() for item in result.diagnostics.items]
    assert all(path != "models/silver/party/customer.sql" for path in result.artifact_dict())


@pytest.mark.parametrize(
    ("section", "key", "pointer"),
    [
        ("grain", "columns", "/grain/columns"),
        ("identity", "sourceKey", "/identity/sourceKey"),
    ],
)
def test_stage2_unknown_key_columns_are_source_located_and_block(tmp_path, section, key, pointer):
    hub = _copy_hub(tmp_path / section)
    customer_path, customer = _binding(hub, "customer")
    customer[section][key] = ["missing_id"]
    _write_binding(customer_path, customer)

    result = compile_domain(hub, "party", CompileMode.EMIT)

    assert not result.succeeded
    diagnostic = next(
        item for item in result.diagnostics.items if item.code == "safety.column-unresolved"
    )
    assert diagnostic.location.path.endswith("customer.binding.yaml")
    assert diagnostic.location.pointer == pointer
    assert all(path != "models/silver/party/customer.sql" for path in result.artifact_dict())


def test_stage2_policy_failures_are_source_located_deterministic_and_non_suppressible(tmp_path):
    hub = _copy_hub(tmp_path)
    _incremental_customer(hub, 2)
    path, customer = _binding(hub, "customer")
    customer["load"]["incremental"]["cdcOperation"]["updateValues"] = ["I"]
    _write_binding(path, customer)

    first = compile_domain(hub, "party", CompileMode.CHECK)
    second = compile_domain(hub, "party", CompileMode.EXPLAIN)

    assert not first.succeeded and not second.succeeded
    assert [item.render() for item in first.diagnostics.items] == [
        item.render() for item in second.diagnostics.items
    ]
    assert "binding.cdc-operation-ambiguous" in _codes(first)
    diagnostic = next(
        item for item in first.diagnostics.items if item.code == "binding.cdc-operation-ambiguous"
    )
    assert diagnostic.location.path.endswith("customer.binding.yaml")
    assert diagnostic.location.pointer.endswith("/cdcOperation/updateValues")
    assert "models/silver/party/country.sql" in first.artifact_dict()
    assert "models/silver/party/customer.sql" not in first.artifact_dict()


_DQ_RULES_TTL = """
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

party:Customer kairos-ext:dataQualityRule party:CustomerCountryDistribution ,
    party:CustomerLoadFreshness ,
    party:CustomerNameRequired .

party:CustomerCountryDistribution a kairos-ext:DataQualityRule ;
    kairos-ext:dqRuleId "customer.country-distribution" ;
    kairos-ext:dqRuleVersion "1" ;
    kairos-ext:dqCategory "business" ;
    kairos-ext:dqScope party:Customer ;
    kairos-ext:dqCheckType "distribution" ;
    kairos-ext:dqCheckExpression "column=country_code;allowed=BE|NL" ;
    kairos-ext:dqSeverity "warning" ;
    kairos-ext:dqTolerance "0" ;
    kairos-ext:dqAction "warn" ;
    kairos-ext:dqOwnerRole "Domain Data Owner" ;
    kairos-ext:dqEvidence "distribution policy" ;
    kairos-ext:dqTestRef "kairos.dq.distribution.v1" .

party:CustomerLoadFreshness a kairos-ext:DataQualityRule ;
    kairos-ext:dqRuleId "customer.load-freshness" ;
    kairos-ext:dqRuleVersion "1" ;
    kairos-ext:dqCategory "operational" ;
    kairos-ext:dqScope party:Customer ;
    kairos-ext:dqCheckType "freshness" ;
    kairos-ext:dqCheckExpression "column=_loaded_at;unit=hours" ;
    kairos-ext:dqSeverity "warning" ;
    kairos-ext:dqTolerance "24" ;
    kairos-ext:dqAction "warn" ;
    kairos-ext:dqOwnerRole "Domain Data Owner" ;
    kairos-ext:dqEvidence "freshness policy" ;
    kairos-ext:dqTestRef "kairos.dq.freshness.v1" .

party:CustomerNameRequired a kairos-ext:DataQualityRule ;
    kairos-ext:dqRuleId "customer.name-required" ;
    kairos-ext:dqRuleVersion "1" ;
    kairos-ext:dqCategory "business" ;
    kairos-ext:dqScope party:Customer ;
    kairos-ext:dqCheckType "contract-shape" ;
    kairos-ext:dqCheckExpression "required=customer_name" ;
    kairos-ext:dqSeverity "error" ;
    kairos-ext:dqTolerance "0" ;
    kairos-ext:dqAction "warn" ;
    kairos-ext:dqOwnerRole "Domain Data Owner" ;
    kairos-ext:dqEvidence "contract policy" ;
    kairos-ext:dqTestRef "kairos.dq.contract-shape.v1" .
"""


def _attach_class_data_quality(hub: Path) -> None:
    ontology = hub / "model" / "ontologies" / "party.ttl"
    ontology.write_text(
        ontology.read_text(encoding="utf-8") + _DQ_RULES_TTL,
        encoding="utf-8",
    )


def test_class_attached_data_quality_rules_emit_dd115_artifacts(tmp_path):
    hub = _copy_hub(tmp_path)
    _attach_class_data_quality(hub)

    plan = compile_domain(hub, "party", CompileMode.EMIT)
    assert plan.succeeded, [item.render() for item in plan.diagnostics.items]

    artifacts = plan.artifact_dict()
    quality_models = [
        path for path in artifacts if path.startswith("models/quality/party/customer__dq__")
    ]
    quality_tests = [
        path for path in artifacts if path.startswith("tests/quality/party/test_customer__dq__")
    ]
    assert len(quality_models) == 3
    assert len(quality_tests) == 3
    assert "contracts/dq-runtime-result-contract.schema.json" in artifacts

    for path in quality_tests:
        assert "{{ config(" in artifacts[path]
        assert "status in ('fail', 'error', 'not-evaluated')" in artifacts[path]
    for path in quality_models:
        assert "ref('customer')" in artifacts[path]

    # Plan and emitted artifact sets stay in exact parity.
    assert tuple(plan.plan.artifact_paths) == tuple(sorted(artifacts))


def test_class_attached_data_quality_surfaces_in_explain(tmp_path):
    hub = _copy_hub(tmp_path)
    _attach_class_data_quality(hub)

    result = compile_domain(hub, "party", CompileMode.EXPLAIN)
    assert result.succeeded, [item.render() for item in result.diagnostics.items]

    customer = next(
        entity for entity in result.explain.entities if entity.target_class == "party:Customer"
    )
    rules = {rule.rule_id: rule for rule in customer.data_quality}
    assert set(rules) == {
        "customer.country-distribution",
        "customer.load-freshness",
        "customer.name-required",
    }
    assert rules["customer.country-distribution"].kind == "distribution"
    assert rules["customer.load-freshness"].kind == "freshness"
    assert rules["customer.name-required"].kind == "contract-shape"
    for rule in customer.data_quality:
        assert rule.action == "warn"
        assert rule.result_model.startswith("models/quality/party/customer__dq__")
        assert rule.result_test.startswith("tests/quality/party/test_customer__dq__")
        assert rule.quarantine == ""


_MACRO_TEMPLATE_DIR = (
    Path(__file__).resolve().parents[2] / "src" / "kairos_ontology" / "templates" / "dbt" / "macros"
)


@pytest.mark.parametrize("hub_name", ("v5-hub", "v5-governed-hub"))
def test_v5_compile_emits_every_packaged_macro(hub_name: str) -> None:
    """The canonical ``compile`` path ships the whole macro pack (issue #660).

    ``_assemble_bound_sources`` hard-coded ``macro_names=()``, so ``compile --emit``
    wrote *zero* macros while ``tests/test_cr3_macros.py`` stayed green -- that test
    drives ``bind_sources()``, the other path into ``BoundSources``. A realized
    cross-domain relationship therefore compiled a ``kairos_temporal_fk_cardinality``
    generic test whose macro was never shipped, so ``dbt build`` failed with
    "'test_kairos_temporal_fk_cardinality' is undefined" and the referential-integrity
    guarantee the relationship was authored for silently could not run.

    Asserted against the packaged directory rather than a hard-coded list so a newly
    added macro is covered without touching this test.
    """
    packaged = {path.name for path in _MACRO_TEMPLATE_DIR.glob("*.sql")}
    assert packaged, "no packaged macros found; the fixture path is wrong"

    artifacts = compile_domain(
        Path(__file__).parent / hub_name, "party", CompileMode.EXPLAIN
    ).artifact_dict()

    emitted = {path[len("macros/") :] for path in artifacts if path.startswith("macros/")}
    assert emitted == packaged

    # The specific macro whose absence broke the reported live `dbt build`.
    assert "macros/kairos_runtime_tests.sql" in artifacts
    assert "test_kairos_temporal_fk_cardinality" in artifacts["macros/kairos_runtime_tests.sql"]


def test_v5_planned_artifact_paths_cover_emitted_macros() -> None:
    """Planned and rendered artifact sets must agree, or emit filters macros back out.

    ``compile`` intersects rendered artifacts with ``_planned_artifact_paths``; a macro
    that renders but is not planned is silently dropped before anything is written.
    """
    result = compile_domain(_HUB, "party", CompileMode.EXPLAIN)
    assert set(result.plan.artifact_paths) == set(result.artifact_dict())
