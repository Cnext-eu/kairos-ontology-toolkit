# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Tests for the standalone hand-authored dbt contract lint (issue #504)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml

from kairos_ontology.core.dbt_contract_lint import run_dbt_contract_lint
from kairos_ontology.core.dbt_contracts import DbtContractError, scan_dbt_contracts

_TARGET_CLASS = "https://example.test/party#Customer"


def _models_dir(hub: Path) -> Path:
    models = hub / "integration" / "transforms" / "dbt" / "models" / "intermediate"
    models.mkdir(parents=True, exist_ok=True)
    return models


def _contract(name: str, **overrides) -> dict:
    model = {
        "name": name,
        "description": f"Contracted {name}.",
        "config": {"materialized": "view", "contract": {"enforced": True}},
        "meta": {
            "kairos": {
                "target_class": _TARGET_CLASS,
                "virtual_source_iri": f"https://example.test/virtual/{name}",
                "grain": "one row per customer",
                "grain_key": ["customer_id"],
                "supported_adapters": ["fabric-warehouse"],
            }
        },
        "columns": [
            {"name": "customer_id", "data_type": "string", "data_tests": ["not_null"]},
            {"name": "customer_name", "data_type": "string"},
        ],
    }
    model["meta"]["kairos"].update(overrides)
    return model


def _write(hub: Path, *models: dict, stem: str = "schema", write_sql: bool = True) -> Path:
    models_dir = _models_dir(hub)
    for model in models:
        if write_sql:
            (models_dir / f"{model['name']}.sql").write_text("select 1\n", encoding="utf-8")
    path = models_dir / f"{stem}.yml"
    path.write_text(
        yaml.safe_dump({"version": 2, "models": list(models)}, sort_keys=False), encoding="utf-8"
    )
    return path


def _bind(hub: Path, model_name: str) -> None:
    bindings = hub / "integration" / "bindings"
    bindings.mkdir(parents=True, exist_ok=True)
    (bindings / f"{model_name}.binding.yaml").write_text(
        textwrap.dedent(f"""
            apiVersion: kairos.eu/v5
            kind: EntityBinding
            metadata:
              name: {model_name}-customer
              domain: party
            source:
              dbtModel:
                name: {model_name}
                sqlPath: integration/transforms/dbt/models/intermediate/{model_name}.sql
                contractPath: integration/transforms/dbt/models/intermediate/schema.yml
            target:
              class: party:Customer
            """).strip(),
        encoding="utf-8",
    )


def _codes(report) -> set[str]:
    return {finding.code for finding in report.findings}


def _resolver(*known: str):
    return lambda iri: iri in set(known or (_TARGET_CLASS,))


# ---------------------------------------------------------------------------
# scan_dbt_contracts -- the non-raising split that makes a lint possible
# ---------------------------------------------------------------------------


def test_scan_collects_every_error_where_discover_would_raise_on_the_first(tmp_path: Path) -> None:
    """The whole reason the lint cannot reuse discover_dbt_contracts directly."""
    hub = tmp_path
    broken_a = _contract("int_a")
    broken_a["config"]["contract"]["enforced"] = False
    broken_b = _contract("int_b")
    broken_b["meta"]["kairos"]["grain_key"] = ["not_a_column"]
    _write(hub, broken_a, broken_b)

    scan = scan_dbt_contracts(hub / "integration" / "transforms" / "dbt", hub)

    assert len(scan.errors) == 2
    assert scan.models == ()


def test_scan_inventory_includes_models_without_a_kairos_block(tmp_path: Path) -> None:
    hub = tmp_path
    stage = {
        "name": "stg_crm__customer",
        "description": "Stage.",
        "config": {"materialized": "view", "contract": {"enforced": True}},
        "columns": [{"name": "customer_id", "data_type": "string"}],
    }
    _write(hub, stage, _contract("int_merged__customer"))

    scan = scan_dbt_contracts(hub / "integration" / "transforms" / "dbt", hub)

    assert {stub.name: stub.has_kairos_meta for stub in scan.inventory} == {
        "stg_crm__customer": False,
        "int_merged__customer": True,
    }


def test_scan_rejects_a_transforms_dir_outside_the_hub(tmp_path: Path) -> None:
    with pytest.raises(DbtContractError):
        scan_dbt_contracts(tmp_path / "elsewhere" / "dbt", tmp_path / "hub")


# ---------------------------------------------------------------------------
# run_dbt_contract_lint
# ---------------------------------------------------------------------------


def test_absent_transforms_tree_is_reported_not_silently_clean(tmp_path: Path) -> None:
    report = run_dbt_contract_lint(tmp_path)

    assert report.passed
    assert not report.transforms_present
    assert report.notes


def test_valid_contract_passes(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__customer"))
    _bind(hub, "int_merged__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert report.passed, [f.message for f in report.findings]
    assert report.contracted_models == ("int_merged__customer",)
    assert report.findings == ()


def test_duplicate_virtual_source_iri_is_reported_against_both_models(tmp_path: Path) -> None:
    """#503 item 5: hub-wide uniqueness, which a per-domain compile can never prove."""
    hub = tmp_path
    shared = "https://example.test/virtual/shared"
    _write(
        hub,
        _contract("int_merged__customer", virtual_source_iri=shared),
        _contract("int_merged__party", virtual_source_iri=shared),
    )

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    duplicates = [f for f in report.findings if f.code == "dbt-contract.virtual-source-duplicate"]
    assert len(duplicates) == 2
    assert {f.model for f in duplicates} == {"int_merged__customer", "int_merged__party"}
    assert not report.passed


def test_unresolvable_target_class_is_an_error(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__customer", target_class="https://example.test/party#Ghost"))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.target-class-unresolved" in _codes(report)
    assert not report.passed


def test_skipped_target_class_resolution_is_noted_not_silently_passed(tmp_path: Path) -> None:
    """An empty findings list must never be mistaken for 'target classes were verified'."""
    hub = tmp_path
    _write(hub, _contract("int_merged__customer", target_class="https://example.test/party#Ghost"))
    _bind(hub, "int_merged__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=None)

    assert report.passed
    assert any("target_class resolution was not run" in note for note in report.notes)


def test_unconfirmed_scaffold_sentinel_is_named_field_by_field(tmp_path: Path) -> None:
    """scaffold-staging writes these; nothing rejected an unedited target_class before #503."""
    hub = tmp_path
    _write(hub, _contract("int_merged__customer", target_class="<CONFIRM_TARGET_CLASS>"))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    sentinels = [f for f in report.findings if f.code == "dbt-contract.unconfirmed-sentinel"]
    assert len(sentinels) == 1
    assert "target_class" in sentinels[0].message
    # Not *also* reported as an unresolvable class -- one root cause, one finding.
    assert "dbt-contract.target-class-unresolved" not in _codes(report)


def test_stage_declaring_kairos_meta_warns_without_blocking(tmp_path: Path) -> None:
    """#504 item 7. A stage is internal to one transform, never a bindable virtual source."""
    hub = tmp_path
    _write(hub, _contract("stg_crm__customer"))
    _bind(hub, "stg_crm__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.stage-declares-kairos-meta" in _codes(report)
    assert report.passed, "a layering-convention warning must not block the author"


def test_intermediate_without_kairos_meta_warns_without_blocking(tmp_path: Path) -> None:
    """#504 item 8."""
    hub = tmp_path
    _write(
        hub,
        {
            "name": "int_merged__customer",
            "description": "Merged.",
            "config": {"materialized": "view", "contract": {"enforced": True}},
            "columns": [{"name": "customer_id", "data_type": "string"}],
        },
    )

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.intermediate-missing-kairos-meta" in _codes(report)
    assert report.passed


def test_contracted_model_no_binding_selects_warns(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__customer"))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.model-unbound" in _codes(report)
    assert report.passed


def test_malformed_contract_does_not_hide_the_next_model(tmp_path: Path) -> None:
    """The behaviour difference from `discover_dbt_contracts`, asserted end to end."""
    hub = tmp_path
    broken = _contract("int_a")
    broken["config"]["contract"]["enforced"] = False
    _write(hub, broken, _contract("int_b", virtual_source_iri="not-an-iri"))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert len([f for f in report.findings if f.code == "dbt-contract.invalid"]) == 2
    assert not report.passed


def test_report_dict_is_json_shaped_and_versioned(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__customer"))

    payload = run_dbt_contract_lint(hub, resolve_target_class=_resolver()).to_dict()

    assert payload["schema_version"] == 1
    assert payload["passed"] is True
    assert payload["contracted_models"] == ["int_merged__customer"]
    assert all({"code", "severity", "message", "path"} <= set(f) for f in payload["findings"])


# ---------------------------------------------------------------------------
# Authored seeds (#586 stage b)
# ---------------------------------------------------------------------------


def _seeds_dir(hub: Path) -> Path:
    seeds = hub / "integration" / "transforms" / "dbt" / "seeds"
    seeds.mkdir(parents=True, exist_ok=True)
    return seeds


def test_seeds_only_hub_reports_transforms_present(tmp_path: Path) -> None:
    """A hub whose entire authored transform layer is one reference seed HAS transforms."""
    seeds = _seeds_dir(tmp_path)
    (seeds / "country_codes.csv").write_text("code,label\nBE,Belgium\n", encoding="utf-8")

    report = run_dbt_contract_lint(tmp_path)

    assert report.transforms_present is True
    assert report.passed is True
    assert _codes(report) == set()
    assert any("only authored seeds" in note for note in report.notes)


def test_empty_transforms_tree_still_reports_nothing_authored(tmp_path: Path) -> None:
    _seeds_dir(tmp_path)

    report = run_dbt_contract_lint(tmp_path)

    assert report.transforms_present is False


def test_seed_colliding_with_a_model_name_is_an_error(tmp_path: Path) -> None:
    """Blocking, unlike the other seed findings: dbt has ONE ref() namespace."""
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    (_seeds_dir(hub) / "int_customer.csv").write_text("customer_id\n1\n", encoding="utf-8")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    collisions = [f for f in report.findings if f.code == "dbt-contract.seed-model-collision"]
    assert [f.severity for f in collisions] == ["error"]
    assert collisions[0].model == "int_customer"
    assert report.passed is False


def test_seed_that_is_not_utf8_is_an_advisory_finding(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    (_seeds_dir(hub) / "regions.csv").write_bytes(b"code,label\r\nBE,Belgi\xeb\r\n")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    unreadable = [f for f in report.findings if f.code == "dbt-contract.seed-unreadable"]
    assert [f.severity for f in unreadable] == ["warning"]
    assert report.passed is True


def test_headerless_seed_is_an_advisory_finding(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    (_seeds_dir(hub) / "regions.csv").write_text("\n\n", encoding="utf-8")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.seed-unreadable" in _codes(report)
    assert report.passed is True


def test_seed_docs_naming_a_nonexistent_seed_is_an_advisory_finding(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    seeds = _seeds_dir(hub)
    (seeds / "regions.csv").write_text("code,label\nBE,Belgium\n", encoding="utf-8")
    (seeds / "regions.yml").write_text(
        yaml.safe_dump({"version": 2, "seeds": [{"name": "reigons"}]}, sort_keys=False),
        encoding="utf-8",
    )

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    unmatched = [f for f in report.findings if f.code == "dbt-contract.seed-docs-unmatched"]
    assert [f.severity for f in unmatched] == ["warning"]
    assert "reigons" in unmatched[0].message
    assert report.passed is True


def test_matching_seed_docs_produce_no_findings(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    seeds = _seeds_dir(hub)
    (seeds / "regions.csv").write_text("code,label\nBE,Belgium\n", encoding="utf-8")
    (seeds / "regions.yml").write_text(
        yaml.safe_dump(
            {"version": 2, "seeds": [{"name": "regions", "columns": [{"name": "code"}]}]},
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert not {code for code in _codes(report) if code.startswith("dbt-contract.seed-")}


# --- DD-215: adapter dialect rules over authored SQL ---------------------------------


def _write_sql(hub: Path, name: str, body: str) -> None:
    (_models_dir(hub) / f"{name}.sql").write_text(body, encoding="utf-8")


def test_fabric_nested_cte_substring_is_reported(tmp_path):
    """dbt-fabric counts the substring, comments included -- it does not parse."""
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(
        tmp_path,
        "int_merged__customer",
        "-- joins customers with orders, with care\nselect 1\n",
    )
    report = run_dbt_contract_lint(tmp_path)
    assert "dbt-contract.dialect-fabric-nested-cte" in _codes(report)
    assert not report.passed


def test_one_occurrence_is_allowed(tmp_path):
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(tmp_path, "int_merged__customer", "with base as (select 1)\nselect * from base\n")
    assert "dbt-contract.dialect-fabric-nested-cte" not in _codes(run_dbt_contract_lint(tmp_path))


def test_rule_does_not_apply_to_a_databricks_only_model(tmp_path):
    """It is a property of dbt-fabric's macro, not of SQL."""
    _write(tmp_path, _contract("int_merged__customer", supported_adapters=["databricks"]))
    _write_sql(
        tmp_path,
        "int_merged__customer",
        "-- joins customers with orders, with care\nselect 1\n",
    )
    assert "dbt-contract.dialect-fabric-nested-cte" not in _codes(run_dbt_contract_lint(tmp_path))


def test_canonical_type_in_a_cast_is_reported(tmp_path):
    """#778: `cast(x as timestamp)` parses cleanly and dies against a real warehouse."""
    _write(tmp_path, _contract("int_cargowise__maritime_port_call"))
    _write_sql(
        tmp_path,
        "int_cargowise__maritime_port_call",
        "select cast(destination.JB_A_ARV as timestamp) as actual_time_of_arrival\n",
    )
    report = run_dbt_contract_lint(tmp_path)
    assert "dbt-contract.dialect-uncastable-type" in _codes(report)
    assert not report.passed
    finding = next(
        item for item in report.findings if item.code == "dbt-contract.dialect-uncastable-type"
    )
    assert "line 1" in finding.message
    assert "datetime2(6)" in finding.message
    # The neighbouring contract field takes the *canonical* name and is likely fine; saying
    # so is the whole point, since conflating the two is what produced the bug.
    assert "data_type" in finding.message


def test_uncastable_boolean_is_reported_and_names_bit(tmp_path):
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(tmp_path, "int_merged__customer", "select cast(flag as boolean) as is_active\n")
    finding = next(
        item
        for item in run_dbt_contract_lint(tmp_path).findings
        if item.code == "dbt-contract.dialect-uncastable-type"
    )
    assert "'bit'" in finding.message


@pytest.mark.parametrize(
    "expression",
    [
        "cast(a as datetime2)",
        "cast(a as nvarchar(50))",
        "cast(a as uniqueidentifier)",
        "cast(a as tinyint)",
        "cast(a as decimal(18,2))",
        "cast(a as varchar(8000))",
        "sum(a) as timestamp_total",
    ],
)
def test_valid_tsql_types_are_not_reported(tmp_path, expression):
    """The false-positive guard: T-SQL has many valid types the registry never names."""
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(tmp_path, "int_merged__customer", f"select {expression} as value\n")
    assert "dbt-contract.dialect-uncastable-type" not in _codes(run_dbt_contract_lint(tmp_path))


def test_uncastable_rule_does_not_apply_to_a_databricks_only_model(tmp_path):
    """`boolean` and `timestamp` are real Databricks types; only Fabric has an opinion."""
    _write(tmp_path, _contract("int_merged__customer", supported_adapters=["databricks"]))
    _write_sql(tmp_path, "int_merged__customer", "select cast(a as timestamp) as ts\n")
    assert "dbt-contract.dialect-uncastable-type" not in _codes(run_dbt_contract_lint(tmp_path))


def test_uncastable_type_is_found_inside_a_nested_cast(tmp_path):
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(tmp_path, "int_merged__customer", "select cast(cast(a as string) as int) as v\n")
    assert "dbt-contract.dialect-uncastable-type" in _codes(run_dbt_contract_lint(tmp_path))


def test_rule_still_applies_to_the_deprecated_fabric_spelling(tmp_path):
    """Authored contracts in the field still say `supported_adapters: [fabric]`."""
    _write(tmp_path, _contract("int_merged__customer", supported_adapters=["fabric"]))
    _write_sql(
        tmp_path,
        "int_merged__customer",
        "-- joins customers with orders, with care\nselect 1\n",
    )
    assert "dbt-contract.dialect-fabric-nested-cte" in _codes(run_dbt_contract_lint(tmp_path))


def test_fabric_nested_cte_message_names_each_line_and_says_comments_count(tmp_path):
    """#758: a bare count sent authors hunting for a CTE that was a comment."""
    _write(tmp_path, _contract("int_merged__customer"))
    _write_sql(
        tmp_path,
        "int_merged__customer",
        textwrap.dedent(
            """
            -- joins customers with orders
            with base as (select 1)
            select * from base
            """
        ).lstrip(),
    )
    report = run_dbt_contract_lint(tmp_path)
    [finding] = [
        f for f in report.findings if f.code == "dbt-contract.dialect-fabric-nested-cte"
    ]
    assert "'with' appears 2 times (lines 1, 2)" in finding.message
    assert "allows one CTE opener" in finding.message
    assert "the scan includes comments" in finding.message


def test_scaffolded_passthrough_staging_sql_passes_the_fabric_rule(tmp_path):
    """The scaffold's privacy header (#758) must not spend the one allowed `with `."""
    from kairos_ontology.core.scaffold_binding import SourceColumn, render_staging_sql

    columns = tuple(
        SourceColumn(
            name=name,
            data_type="varchar(50)",
            nullable=True,
            samples=(),
            distinct_count=None,
            is_primary_key=False,
        )
        for name in ("customer_id", "customer_name", "customer_email", "password_hash")
    )
    _write(tmp_path, _contract("int_merged__customer"))
    for include_pii in (False, True):
        _write_sql(
            tmp_path,
            "int_merged__customer",
            render_staging_sql("crm", "customers", columns, include_pii=include_pii),
        )
        report = run_dbt_contract_lint(tmp_path)
        assert "dbt-contract.dialect-fabric-nested-cte" not in _codes(report), include_pii


# ---------------------------------------------------------------------------
# The stg_ / int_<source>__ / int_merged__ layering rule (#949)
# ---------------------------------------------------------------------------


def _sql(hub: Path, name: str, body: str) -> None:
    (_models_dir(hub) / f"{name}.sql").write_text(body, encoding="utf-8")


def test_a_merge_model_calling_source_is_warned(tmp_path: Path) -> None:
    """21 of 26 merge models on one hub read raw tables beside the union."""
    hub = tmp_path
    _write(hub, _contract("int_merged__party"))
    _bind(hub, "int_merged__party")
    _sql(hub, "int_merged__party", (
        "select * from {{ source('tms', 'org_address') }}\n"
        "union all select * from {{ ref('int_erp__party') }}\n"
    ))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    finding = next(f for f in report.findings if f.code == "dbt-contract.merge-model-reads-source")
    assert finding.severity == "warning", "existing hubs must be able to migrate"
    assert "tms.org_address" in finding.message
    assert report.passed


def test_a_merge_model_built_from_refs_only_is_clean(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__party"))
    _bind(hub, "int_merged__party")
    _sql(hub, "int_merged__party", (
        "-- the source() calls live in the per-source models\n"
        "select * from {{ ref('int_tms__party') }}\n"
        "union all select * from {{ ref('int_erp__party') }}\n"
    ))

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.merge-model-reads-source" not in _codes(report)


def test_a_staging_model_that_joins_is_warned_and_a_comment_is_not_a_join(
    tmp_path: Path,
) -> None:
    hub = tmp_path
    _write(hub, _contract("int_merged__party"))
    _bind(hub, "int_merged__party")
    _sql(hub, "stg_tms__address", (
        "select a.* from {{ source('tms', 'address') }} a\n"
        "left join {{ source('tms', 'country') }} c on c.code = a.country\n"
    ))
    _sql(hub, "stg_tms__party", "-- no join here, just a cast\nselect cast(id as int) as id\n")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    joins = [f.model for f in report.findings if f.code == "dbt-contract.staging-model-joins"]
    assert joins == ["stg_tms__address"]


# ---------------------------------------------------------------------------------------------
# Crosswalk seeds against the reference seed they map to (#1126 P3, DD-257)
# ---------------------------------------------------------------------------------------------


def _crosswalk_hub(tmp_path: Path, crosswalk_rows: str, test: dict | None = None) -> Path:
    seeds = _seeds_dir(tmp_path)
    (seeds / "transport_mode_code.csv").write_text(
        "code_list,code,name,iri\n"
        "TransportModeCodeList,1,Maritime transport,https://example.org/m#1\n"
        "TransportModeCodeList,4,Air transport,https://example.org/m#4\n",
        encoding="utf-8",
    )
    (seeds / "tms_transport_mode_rec19_map.csv").write_text(
        "source_mode_code,rec19_code\n" + crosswalk_rows, encoding="utf-8"
    )
    relationship = test or {"relationships": {"to": "ref('transport_mode_code')", "field": "code"}}
    docs = {
        "version": 2,
        "seeds": [
            {
                "name": "tms_transport_mode_rec19_map",
                "columns": [{"name": "rec19_code", "data_tests": [relationship]}],
            }
        ],
    }
    (seeds / "tms_transport_mode_rec19_map.yml").write_text(yaml.safe_dump(docs), encoding="utf-8")
    return tmp_path


def _findings(report, code: str) -> list:
    return [finding for finding in report.findings if finding.code == code]


def test_a_crosswalk_whose_codes_all_exist_is_clean(tmp_path: Path) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\nAIR,4\nCOU,\n")
    report = run_dbt_contract_lint(hub)
    assert not _findings(report, "dbt-contract.crosswalk-unknown-code")
    assert not _findings(report, "dbt-contract.crosswalk-unresolved")


def test_a_crosswalk_code_missing_from_the_reference_seed_is_an_error(tmp_path: Path) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\nAIR,l\nROA,3\n")
    [finding] = _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unknown-code")
    assert finding.severity == "error"
    assert "'l' (line 3)" in finding.message
    assert "'3' (line 4)" in finding.message
    assert "transport_mode_code.code" in finding.message
    assert finding.path.endswith("tms_transport_mode_rec19_map.csv")


def test_the_dbt_1_10_arguments_spelling_is_read_too(tmp_path: Path) -> None:
    test = {"relationships": {"arguments": {"to": 'ref("transport_mode_code")', "field": "code"}}}
    hub = _crosswalk_hub(tmp_path, "SEA,9\n", test)
    assert _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unknown-code")


def test_a_target_that_names_nothing_is_a_warning(tmp_path: Path) -> None:
    test = {"relationships": {"to": "ref('transport_mode')", "field": "code"}}
    hub = _crosswalk_hub(tmp_path, "SEA,1\n", test)
    [finding] = _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unresolved")
    assert finding.severity == "warning"
    assert "no authored seed or model" in finding.message


def test_a_target_field_the_reference_seed_lacks_is_a_warning(tmp_path: Path) -> None:
    test = {"relationships": {"to": "ref('transport_mode_code')", "field": "rec19"}}
    hub = _crosswalk_hub(tmp_path, "SEA,1\n", test)
    [finding] = _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unresolved")
    assert "transport_mode_code.csv has no column 'rec19'" in finding.message


def test_a_target_that_is_a_model_is_left_to_dbt(tmp_path: Path) -> None:
    test = {"relationships": {"to": "ref('int_customer')", "field": "code"}}
    hub = _crosswalk_hub(tmp_path, "SEA,anything\n", test)
    models = _models_dir(hub)
    (models / "int_customer.sql").write_text("select 1 as code\n", encoding="utf-8")
    report = run_dbt_contract_lint(hub)
    assert not _findings(report, "dbt-contract.crosswalk-unknown-code")
    assert not _findings(report, "dbt-contract.crosswalk-unresolved")


# --- the governed list is shipped plus local (#1156) -----------------------------------------


def _local_seed(hub: Path, rows: str, header: str = "code,name") -> None:
    (_seeds_dir(hub) / "transport_mode_code_local.csv").write_text(
        f"{header}\n{rows}", encoding="utf-8"
    )


_UNION_MODEL = (
    "-- the list as Silver sees it: shipped plus local\n"
    "select code, name from {{ ref('transport_mode_code') }}\n"
    "union all\n"
    "select code, name from {{ ref('transport_mode_code_local') }}\n"
)


def test_a_code_in_the_local_extension_is_known_but_the_seed_target_is_flagged(
    tmp_path: Path,
) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\nPIP,7\n")
    _local_seed(hub, "7,Pipeline\n")

    report = run_dbt_contract_lint(hub)

    assert not _findings(report, "dbt-contract.crosswalk-unknown-code")
    [finding] = _findings(report, "dbt-contract.crosswalk-targets-shipped-only")
    assert finding.severity == "warning"
    assert "'7' (line 3)" in finding.message
    assert "transport_mode_code_local" in finding.message
    assert report.passed is True


def test_a_code_in_neither_seed_is_still_an_error(tmp_path: Path) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\nPIP,8\n")
    _local_seed(hub, "7,Pipeline\n")

    [finding] = _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unknown-code")

    assert "'8' (line 3)" in finding.message
    assert "transport_mode_code.code + transport_mode_code_local.code" in finding.message


def test_a_local_extension_lacking_the_field_is_a_warning(tmp_path: Path) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\n")
    _local_seed(hub, "7,Pipeline\n", header="mode,name")

    [finding] = _findings(run_dbt_contract_lint(hub), "dbt-contract.crosswalk-unresolved")

    assert "transport_mode_code_local.csv has no column 'code'" in finding.message


def test_a_union_model_target_is_read_through_its_seeds(tmp_path: Path) -> None:
    test = {"relationships": {"to": "ref('int_reference__transport_mode_code')", "field": "code"}}
    hub = _crosswalk_hub(tmp_path, "SEA,1\nPIP,7\nROA,3\n", test)
    _local_seed(hub, "7,Pipeline\n")
    (_models_dir(hub) / "int_reference__transport_mode_code.sql").write_text(
        _UNION_MODEL, encoding="utf-8"
    )

    report = run_dbt_contract_lint(hub)

    [finding] = _findings(report, "dbt-contract.crosswalk-unknown-code")
    assert "'3' (line 4)" in finding.message
    assert "'7'" not in finding.message
    assert not _findings(report, "dbt-contract.crosswalk-targets-shipped-only")


def test_a_model_reading_a_source_or_renaming_the_field_is_left_to_dbt(tmp_path: Path) -> None:
    test = {"relationships": {"to": "ref('int_reference__transport_mode_code')", "field": "code"}}
    hub = _crosswalk_hub(tmp_path, "SEA,anything\n", test)
    model = _models_dir(hub) / "int_reference__transport_mode_code.sql"
    for sql in (
        _UNION_MODEL + "union all\nselect code, name from {{ source('tms', 'mode') }}\n",
        "select mode as code from {{ ref('transport_mode_code_local') }}\n",
    ):
        _local_seed(hub, "7,Pipeline\n", header="mode,name")
        model.write_text(sql, encoding="utf-8")
        report = run_dbt_contract_lint(hub)
        assert not _findings(report, "dbt-contract.crosswalk-unknown-code")
        assert not _findings(report, "dbt-contract.crosswalk-unresolved")


# ---------------------------------------------------------------------------------------------
# Seeds in subfolders (#1145): dbt names a seed by its file name, whatever its folder
# ---------------------------------------------------------------------------------------------


def test_two_seeds_of_one_name_in_different_folders_are_an_error(tmp_path: Path) -> None:
    seeds = _seeds_dir(tmp_path)
    (seeds / "reference").mkdir()
    (seeds / "currency_code.csv").write_text("code\nEUR\n", encoding="utf-8")
    (seeds / "reference" / "currency_code.csv").write_text("code\nEUR\n", encoding="utf-8")

    report = run_dbt_contract_lint(tmp_path)

    [finding] = _findings(report, "dbt-contract.seed-duplicate-name")
    assert finding.severity == "error"
    assert finding.model == "currency_code"
    assert "seeds/currency_code.csv" in finding.message
    assert "seeds/reference/currency_code.csv" in finding.message
    assert report.passed is False


def test_seeds_in_subfolders_lint_clean_and_report_their_real_path(tmp_path: Path) -> None:
    hub = _crosswalk_hub(tmp_path, "SEA,1\nAIR,9\n")
    seeds = _seeds_dir(hub)
    for folder, names in (("reference", ["transport_mode_code"]),
                          ("crosswalks", ["tms_transport_mode_rec19_map"])):
        (seeds / folder).mkdir()
        for name in names:
            for suffix in (".csv", ".yml"):
                if (seeds / f"{name}{suffix}").is_file():
                    (seeds / f"{name}{suffix}").rename(seeds / folder / f"{name}{suffix}")

    report = run_dbt_contract_lint(hub)

    assert not _findings(report, "dbt-contract.seed-duplicate-name")
    assert not _findings(report, "dbt-contract.seed-docs-unmatched")
    [finding] = _findings(report, "dbt-contract.crosswalk-unknown-code")
    assert finding.path.endswith("seeds/crosswalks/tms_transport_mode_rec19_map.csv")


def test_a_seed_model_collision_reports_the_seed_in_its_folder(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _contract("int_customer"))
    (_seeds_dir(hub) / "lists").mkdir()
    (_seeds_dir(hub) / "lists" / "int_customer.csv").write_text("id\n1\n", encoding="utf-8")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    [finding] = _findings(report, "dbt-contract.seed-model-collision")
    assert finding.path.endswith("seeds/lists/int_customer.csv")


# ---------------------------------------------------------------------------
# DD-271: one null test per model instead of one per column
# ---------------------------------------------------------------------------


def _with_column_tests(name: str, customer_name_tests: list) -> dict:
    model = _contract(name)
    model["columns"][1]["data_tests"] = customer_name_tests
    return model


def test_two_per_column_not_null_tests_are_advised_into_one(tmp_path: Path) -> None:
    hub = tmp_path
    _write(hub, _with_column_tests("int_merged__customer", ["not_null"]))
    _bind(hub, "int_merged__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert report.passed
    [finding] = report.findings
    assert finding.code == "dbt-contract.not-null-per-column"
    assert finding.severity == "warning"
    assert "customer_id, customer_name" in finding.message
    assert "kairos_not_null_columns" in finding.message


@pytest.mark.parametrize(
    "tests",
    [[], [{"not_null": {"config": {"severity": "warn"}}}]],
    ids=["one-column", "configured"],
)
def test_one_plain_not_null_or_a_configured_one_is_not_advised(tmp_path: Path, tests) -> None:
    """A configured not_null cannot move: one query cannot apply a config per column."""
    hub = tmp_path
    _write(hub, _with_column_tests("int_merged__customer", tests))
    _bind(hub, "int_merged__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())

    assert "dbt-contract.not-null-per-column" not in _codes(report)


def test_the_combined_test_parses_as_not_null_and_is_not_advised(tmp_path: Path) -> None:
    hub = tmp_path
    model = _contract("int_merged__customer")
    del model["columns"][0]["data_tests"]
    model["data_tests"] = [
        {"kairos_not_null_columns": {"arguments": {"columns": ["customer_id", "customer_name"]}}}
    ]
    _write(hub, model)
    _bind(hub, "int_merged__customer")

    report = run_dbt_contract_lint(hub, resolve_target_class=_resolver())
    scan = scan_dbt_contracts(hub / "integration" / "transforms" / "dbt", hub)

    assert report.findings == ()
    assert [column.not_null for column in scan.models[0].columns] == [True, True]
