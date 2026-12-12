# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-112/DD-113 profile-driven data product tests."""

from __future__ import annotations

import dataclasses
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from kairos_ontology.core.projections.dbt import (
    DimensionalGoldSpec,
    GoldContractError,
    GoldPhysicalPlan,
)
from kairos_ontology.core.projections.dbt.gold_specs import GoldCalendarSpec
from kairos_ontology.core.projections.dbt import gold_materialize
from kairos_ontology.core.projections.dbt.gold_render import (
    _dbt_calendar_sql,
    render_gold_dbt_artifacts,
)
from kairos_ontology.core.projections.dbt.policy_normalize import (
    PolicyNormalizationError,
)
from kairos_ontology.core.projections.medallion_gold_projector import (
    generate_gold_artifacts,
    plan_gold_projection,
)
from tests.scenarios.conftest import (
    EXTENSIONS_DIR,
    MAPPINGS_DIR,
    SHAPES_DIR,
    SOURCES_DIR,
    TEMPLATE_DIR,
    _load_ontology,
)


def _metadata(domain: str) -> dict[str, str]:
    return {
        "iri": f"https://acme.example/ontology/{domain}",
        "version": "1.0.0",
        "toolkit_version": "test",
    }


def _write_gold(tmp_path: Path, domain: str, content: str) -> Path:
    path = tmp_path / f"{domain}-gold-ext.ttl"
    path.write_text(content, encoding="utf-8")
    return path


def _gold_text(domain: str) -> str:
    return (EXTENSIONS_DIR / f"{domain}-gold-ext.ttl").read_text(encoding="utf-8")


# #619 Bugs 4/6: every Direct Lake product now requires gold.direct_lake_connection
# (mirroring the existing databricks_connection fail-closed requirement, issue #283).
# Every "fabric-warehouse" test in this module (the default *platform*) needs one authored
# somewhere, so this stands in for a hub whenever a test doesn't author its own.
_DIRECT_LAKE_HUB_ROOT = Path(tempfile.mkdtemp(prefix="kairos-gold-direct-lake-hub-"))
(_DIRECT_LAKE_HUB_ROOT / "kairos.yaml").write_text(
    "gold:\n"
    "  direct_lake_connection:\n"
    "    environments:\n"
    "      DEV:\n"
    "        workspace_id: 11111111-1111-1111-1111-111111111111\n"
    "        item_id: 22222222-2222-2222-2222-222222222222\n",
    encoding="utf-8",
)


def _generate(
    domain: str,
    *,
    gold_path: Path | None = None,
    platform: str = "fabric-warehouse",
    hub_root: Path | None = None,
) -> dict[str, str]:
    graph, namespace, classes = _load_ontology(domain)
    peers = [EXTENSIONS_DIR / "client-silver-ext.ttl"] if domain == "invoice" else []
    return generate_gold_artifacts(
        classes=classes,
        graph=graph,
        template_dir=TEMPLATE_DIR,
        namespace=namespace,
        shapes_dir=SHAPES_DIR,
        ontology_name=domain,
        ontology_metadata=_metadata(domain),
        sources_dir=SOURCES_DIR,
        mappings_dir=MAPPINGS_DIR,
        gold_ext_path=(
            gold_path if gold_path is not None else EXTENSIONS_DIR / f"{domain}-gold-ext.ttl"
        ),
        silver_ext_path=EXTENSIONS_DIR / f"{domain}-silver-ext.ttl",
        peer_ext_paths=peers,
        target_platform=platform,
        hub_root=hub_root if hub_root is not None else _DIRECT_LAKE_HUB_ROOT,
    )


# Databricks Gold is capability-gated: Power BI TMDL (and, for a product with a security
# extension, security) is downstream of Databricks SQL, so each deviation must be approved
# before the product projects. The acme client authors no security, so only the TMDL one
# applies here; tests/test_gold_security_dynamic.py covers the security one.
_DATABRICKS_DEVIATIONS = """
acme:DatabricksTmdlDeviation a kairos-ext:Deviation ;
    kairos-ext:adapterName "databricks" ;
    kairos-ext:policyReference "DD-113-tmdl" ;
    kairos-ext:deviationScope "gold" ;
    kairos-ext:deviationRationale "Power BI is downstream of Databricks SQL." ;
    kairos-ext:deviationOwnerRole "Platform Owner" ;
    kairos-ext:approvalStatus "approved" ;
    kairos-ext:reviewDate "2026-07-25" ;
    kairos-ext:expiryDate "2099-12-31" ;
    kairos-ext:deviationEvidence "review:databricks-tmdl" .

acme:DatabricksSecurityDeviation a kairos-ext:Deviation ;
    kairos-ext:adapterName "databricks" ;
    kairos-ext:policyReference "DD-113-security" ;
    kairos-ext:deviationScope "gold" ;
    kairos-ext:deviationRationale "Security enforcement is in downstream Power BI." ;
    kairos-ext:deviationOwnerRole "Security Owner" ;
    kairos-ext:approvalStatus "approved" ;
    kairos-ext:reviewDate "2026-07-25" ;
    kairos-ext:expiryDate "2099-12-31" ;
    kairos-ext:deviationEvidence "review:databricks-security" .
"""

_DEV_HOSTNAME = "adb-1111111111111111.11.azuredatabricks.net"
_DEV_HTTP_PATH = "/sql/1.0/warehouses/dev0000000000000"
_PROD_HOSTNAME = "adb-2222222222222222.22.azuredatabricks.net"
_PROD_HTTP_PATH = "/sql/1.0/warehouses/prod000000000000"


def _databricks_hub(tmp_path: Path, *, connection: bool = True) -> Path:
    """Write a hub ``kairos.yaml``, optionally with the Gold connection block."""
    hub_root = tmp_path / "hub"
    hub_root.mkdir(parents=True, exist_ok=True)
    config: dict = {"version": 5, "name": "acme-hub", "adapter": "databricks"}
    if connection:
        config["gold"] = {
            "databricks_connection": {
                "default_environment": "DEV",
                "environments": {
                    "DEV": {
                        "server_hostname": _DEV_HOSTNAME,
                        "http_path": _DEV_HTTP_PATH,
                    },
                    "PROD": {
                        "server_hostname": _PROD_HOSTNAME,
                        "http_path": _PROD_HTTP_PATH,
                    },
                },
            }
        }
    (hub_root / "kairos.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return hub_root


def _databricks_gold(tmp_path: Path) -> Path:
    return _write_gold(tmp_path, "client", _gold_text("client") + _DATABRICKS_DEVIATIONS)


def _gold_dbt(
    domain: str,
    *,
    gold_path: Path | None = None,
    target_platform: str = "fabric-warehouse",
) -> dict[str, str]:
    """Render the Gold dbt models for *domain* at their real, unprefixed paths.

    These used to be asserted through `generate_gold_artifacts`, which re-emitted them
    under `<domain>/dbt/` inside the Power BI bundle. That directory has no
    `dbt_project.yml`, so nothing could install it and the copies could only be
    hand-copied downstream (issue #665). They now ship in the medallion dbt package via
    `compile --emit`; this renders the same artifacts directly so the SQL/YAML
    assertions below keep their coverage.
    """
    graph, namespace, classes = _load_ontology(domain)
    peers = [EXTENSIONS_DIR / "client-silver-ext.ttl"] if domain == "invoice" else []
    shaped, plan = plan_gold_projection(
        classes=classes,
        graph=graph,
        template_dir=TEMPLATE_DIR,
        namespace=namespace,
        shapes_dir=SHAPES_DIR,
        ontology_name=domain,
        ontology_metadata=_metadata(domain),
        sources_dir=SOURCES_DIR,
        mappings_dir=MAPPINGS_DIR,
        gold_ext_path=(
            gold_path if gold_path is not None else EXTENSIONS_DIR / f"{domain}-gold-ext.ttl"
        ),
        silver_ext_path=EXTENSIONS_DIR / f"{domain}-silver-ext.ttl",
        peer_ext_paths=peers,
        target_platform=target_platform,
    )
    return render_gold_dbt_artifacts(shaped.gold_product, plan.gold)


@pytest.fixture(scope="module")
def client_gold() -> dict[str, str]:
    return _generate("client")


@pytest.fixture(scope="module")
def invoice_gold() -> dict[str, str]:
    return _generate("invoice")


def _report(artifacts: dict[str, str], domain: str) -> dict:
    return json.loads(artifacts[f"{domain}/{domain}-gold-product.json"])


def test_profile_registry_is_authoritative_and_absent_profile_blocks():
    graph, namespace, classes = _load_ontology("client")
    with pytest.raises(GoldContractError, match="gold.profile-missing"):
        generate_gold_artifacts(
            classes=classes,
            graph=graph,
            template_dir=TEMPLATE_DIR,
            namespace=namespace,
            ontology_name="client",
            ontology_metadata=_metadata("client"),
            sources_dir=SOURCES_DIR,
            mappings_dir=MAPPINGS_DIR,
            silver_ext_path=EXTENSIONS_DIR / "client-silver-ext.ttl",
        )


def test_unknown_profile_fails_closed(tmp_path: Path):
    text = _gold_text("client").replace(
        "dimensional-powerbi-v1",
        "wide-feature-product-v1",
    )
    with pytest.raises(PolicyNormalizationError, match="unsupported Gold product profile"):
        _generate("client", gold_path=_write_gold(tmp_path, "client", text))


def test_profile_specs_and_plans_are_frozen_slotted_dataclasses():
    for record in (DimensionalGoldSpec, GoldPhysicalPlan):
        assert dataclasses.is_dataclass(record)
        assert record.__dataclass_params__.frozen
        assert "__slots__" in record.__dict__


def test_profile_materializer_registry_accepts_future_logical_spec_types(monkeypatch):
    logical = SimpleNamespace(
        profile=gold_materialize.GoldProfileName.DIMENSIONAL_POWERBI_V1,
        profile_version="future-v1",
        ontology_name="future",
        ontology_version="1.0.0",
        adapter="fabric-warehouse",
    )
    physical = SimpleNamespace(
        profile=logical.profile,
        profile_version=logical.profile_version,
        adapter=logical.adapter,
        adapter_version="1",
    )

    def materializer(spec, *, adapter_version, capability_results):
        assert spec is logical
        assert adapter_version == "1"
        assert capability_results == ()
        return physical

    monkeypatch.setitem(
        gold_materialize._PROFILE_MATERIALIZERS,
        logical.profile,
        materializer,
    )

    assert (
        gold_materialize.materialize_gold_product(
            logical,
            adapter_version="1",
            capability_results=(),
        )
        is physical
    )


def test_explicit_zero_dimension_facts_are_not_inferred(invoice_gold):
    report = _report(invoice_gold, "invoice")
    assert {table["role"] for table in report["tables"]} == {"fact"}
    assert {table["name"] for table in report["tables"]} == {
        "fact_invoice",
        "fact_invoice_line",
    }
    assert all(table["fact_grain"] for table in report["tables"])
    assert all(table["fact_type"] == "transaction" for table in report["tables"])
    assert all(not table["incremental_policy"] for table in report["tables"])
    assert all(not table["correction_policy"] for table in report["tables"])
    assert all(not table["late_arrival_policy"] for table in report["tables"])


@pytest.mark.parametrize(
    "fact_type",
    ("transaction", "periodic-snapshot", "accumulating-snapshot"),
)
def test_all_fact_types_preserve_explicit_grain(
    tmp_path: Path,
    fact_type: str,
):
    text = _gold_text("invoice").replace(
        'factType "transaction"',
        f'factType "{fact_type}"',
        1,
    )
    report = _report(
        _generate(
            "invoice",
            gold_path=_write_gold(tmp_path, "invoice", text),
        ),
        "invoice",
    )
    fact = next(item for item in report["tables"] if item["name"] == "fact_invoice")
    assert fact["fact_type"] == fact_type
    assert fact["fact_grain"] == "one invoice or credit-note source record"


def test_dimension_exposure_and_source_version_are_explicit(client_gold):
    report = _report(client_gold, "client")
    table = report["tables"][0]
    assert table["role"] == "dimension"
    assert table["dimension_exposure"] == "dual"
    assert table["version_binding"] == "current"
    assert table["source_model"] == "client"
    assert table["source_version"] == "1.0.0"
    assert report["silver_authority"]["parity"]["status"] == "pass"


@pytest.mark.parametrize(
    ("exposure", "current_view", "current_filter"),
    (
        ("current-only", False, False),
        ("history-only", False, False),
        ("dual", True, False),
    ),
)
def test_dimension_exposure_modes_are_physical(
    tmp_path: Path,
    exposure: str,
    current_view: bool,
    current_filter: bool,
):
    text = _gold_text("client").replace(
        'dimensionExposure "dual"',
        f'dimensionExposure "{exposure}"',
    )
    gold_path = _write_gold(tmp_path, "client", text)
    artifacts = _generate("client", gold_path=gold_path)
    gold_dbt = _gold_dbt("client", gold_path=gold_path)
    sql = gold_dbt["models/gold/client/dim_client.sql"]
    assert ("where is_current = 1" in sql) is current_filter
    assert ("models/gold/client/dim_client_current.sql" in gold_dbt) is current_view


def test_source_model_and_version_drift_block(tmp_path: Path):
    original = _gold_text("client")
    for old, new, code in (
        ('goldSourceModel "client"', 'goldSourceModel "missing"', "source-model-drift"),
        ('goldSourceVersion "1.0.0"', 'goldSourceVersion "9.0"', "source-version-drift"),
    ):
        path = _write_gold(tmp_path, "client", original.replace(old, new))
        with pytest.raises(GoldContractError, match=code):
            _generate("client", gold_path=path)


def test_missing_silver_measure_column_blocks(tmp_path: Path):
    text = _gold_text("invoice").replace(
        "measureColumnDependency acme-inv:totalAmount",
        "measureColumnDependency acme-inv:notMaterialized",
        1,
    )
    with pytest.raises(GoldContractError, match="missing-column-dependency"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))


def test_measure_dax_referencing_unemitted_table_blocks(tmp_path: Path):
    # #619 Bug 11: a measureExpression naming a table that isn't actually emitted (e.g. a
    # stale `dim_`-prefixed name) used to render silently instead of failing closed.
    text = _gold_text("invoice").replace(
        'kairos-ext:measureExpression "SUM(fact_invoice[total_amount])" ;',
        "kairos-ext:measureExpression \"SUM(fact_invoice[total_amount]) + COUNTROWS('dim_acmeparty')\" ;",
        1,
    )
    with pytest.raises(GoldContractError, match="unresolved-dax-table-reference"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))


_USERELATIONSHIP_MEASURE = """
acme-inv:InvoicesByDate a kairos-ext:Measure ;
    kairos-ext:measureId "invoice.total-by-invoice-date" ;
    kairos-ext:measureDisplayName "Total Invoice Amount by Invoice Date" ;
    kairos-ext:measureDefinition "The total amount, filtered through the invoice-date role." ;
    kairos-ext:measureExpression "CALCULATE([Total Invoice Amount], USERELATIONSHIP(fact_invoice[invoice_date], dim_date[full_date]))" ;
    kairos-ext:measureColumnDependency "fact_invoice.invoice_date" ;
    kairos-ext:measureColumnDependency "dim_date.full_date" ;
    kairos-ext:measureDependency acme-inv:TotalInvoiceAmount ;
    kairos-ext:measureLifecycleState "provisional" ;
    kairos-ext:measureDataType "decimal" ;
    kairos-ext:measureFormatString "#,##0.00" ;
    kairos-ext:measureFolder "Finance" .
"""


def _with_userelationship_measure(
    text: str, *, expression: str | None = None, fact_column: str | None = None
) -> str:
    measure = _USERELATIONSHIP_MEASURE
    if fact_column is not None:
        measure = measure.replace('"fact_invoice.invoice_date"', f'"fact_invoice.{fact_column}"')
    if expression is not None:
        measure = measure.replace(
            "CALCULATE([Total Invoice Amount], USERELATIONSHIP(fact_invoice[invoice_date], "
            "dim_date[full_date]))",
            expression,
        )
    registered = text.replace(
        "kairos-ext:measure acme-inv:TotalInvoiceAmount, acme-inv:TotalLineAmount ;",
        "kairos-ext:measure acme-inv:TotalInvoiceAmount, acme-inv:TotalLineAmount, "
        "acme-inv:InvoicesByDate ;",
        1,
    )
    assert registered != text
    return registered + measure


def test_a_userelationship_measure_keeps_the_fact_as_its_home_table(tmp_path: Path):
    """#1089: USERELATIONSHIP names both ends of a relationship, and the far end --
    dim_date[full_date] here -- used to count as a second home table, failing
    measure.ambiguous-home-table. That made the measure the role-playing and
    ambiguous-path checks recommend impossible to author."""
    text = _with_userelationship_measure(_gold_text("invoice"))
    artifacts = _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))

    measure = next(
        item
        for item in _report(artifacts, "invoice")["measures"]
        if item["id"] == "invoice.total-by-invoice-date"
    )
    assert measure["home_table"] == "fact_invoice"


def test_a_calendar_column_read_as_a_value_still_counts_as_a_home_table(tmp_path: Path):
    """Only a column used solely as a USERELATIONSHIP endpoint is set aside; the same
    column read as a value elsewhere in the expression still decides the home table."""
    text = _with_userelationship_measure(
        _gold_text("invoice"),
        expression=(
            "CALCULATE([Total Invoice Amount], USERELATIONSHIP(fact_invoice[invoice_date], "
            "dim_date[full_date])) + COUNTROWS(VALUES(dim_date[full_date]))"
        ),
    )
    with pytest.raises(GoldContractError, match="ambiguous-home-table"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))


def _home_table(artifacts, measure_id: str = "invoice.total-by-invoice-date") -> str:
    return next(
        item["home_table"]
        for item in _report(artifacts, "invoice")["measures"]
        if item["id"] == measure_id
    )


def test_a_treatas_over_a_modelled_relationship_keeps_the_fact_as_its_home_table(
    tmp_path: Path,
):
    """#1205: security.userelationship-conflict asks for this rewrite. A TREATAS over the
    calendar relationship names its endpoints, as USERELATIONSHIP does (#1089), so the
    rewrite must be authorable."""
    text = _with_userelationship_measure(
        _gold_text("invoice"),
        expression=(
            "CALCULATE([Total Invoice Amount], REMOVEFILTERS('dim_date'), "
            "TREATAS(VALUES('dim_date'[full_date]), 'fact_invoice'[invoice_date]))"
        ),
    )
    artifacts = _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
    assert _home_table(artifacts) == "fact_invoice"


def test_a_treatas_over_a_pair_the_model_does_not_relate_still_spans_two_tables(
    tmp_path: Path,
):
    """A TREATAS that invents a filter path is not a relationship endpoint: its columns
    stay values the measure reads, so the home table is still ambiguous."""
    text = _with_userelationship_measure(
        _gold_text("invoice"),
        expression=(
            "CALCULATE([Total Invoice Amount], "
            "TREATAS(VALUES(dim_date[full_date]), fact_invoice[total_amount]))"
        ),
        fact_column="total_amount",
    )
    with pytest.raises(GoldContractError, match="ambiguous-home-table"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))


def test_a_crossfilter_measure_keeps_the_fact_as_its_home_table(tmp_path: Path):
    """#1205: CROSSFILTER names a relationship's endpoints exactly as USERELATIONSHIP does,
    and used to fail measure.ambiguous-home-table the way #1089 did."""
    text = _with_userelationship_measure(
        _gold_text("invoice"),
        expression=(
            "CALCULATE([Total Invoice Amount], "
            "CROSSFILTER(fact_invoice[invoice_date], dim_date[full_date], NONE))"
        ),
    )
    artifacts = _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
    assert _home_table(artifacts) == "fact_invoice"


def test_approved_measure_keeps_base_column_and_emits_dax(invoice_gold):
    fact_sql = _gold_dbt("invoice")["models/gold/invoice/fact_invoice.sql"]
    ddl = invoice_gold["invoice/invoice-gold-ddl.sql"]
    dax = invoice_gold["invoice/measures/invoice-measures.dax"]
    assert "total_amount as total_amount" in fact_sql
    assert "total_amount" in ddl
    assert "[Total Invoice Amount] = SUM(fact_invoice[total_amount])" in dax
    assert "not data validation" in dax
    measure = next(
        item
        for item in _report(invoice_gold, "invoice")["measures"]
        if item["id"] == "invoice.total-amount"
    )
    assert measure["data_type"] == "decimal"
    assert measure["format_string"] == "#,##0.00"
    assert measure["folder"] == "Finance"


@pytest.mark.parametrize(
    ("lifecycle", "emitted", "release_state"),
    (
        ("intent", False, "blocking"),
        ("provisional", True, "blocking"),
        ("validated", True, "blocking"),
        ("approved", True, "ready"),
    ),
)
def test_measure_lifecycle_controls_emission_and_release(
    tmp_path: Path,
    lifecycle: str,
    emitted: bool,
    release_state: str,
):
    text = _gold_text("invoice").replace(
        'measureLifecycleState "approved"',
        f'measureLifecycleState "{lifecycle}"',
        1,
    )
    if lifecycle == "intent":
        text = text.replace(
            '    kairos-ext:measureExpression "SUM(fact_invoice[total_amount])" ;\n',
            "",
            1,
        )
    artifacts = _generate(
        "invoice",
        gold_path=_write_gold(tmp_path, "invoice", text),
    )
    report = _report(artifacts, "invoice")
    measure = next(item for item in report["measures"] if item["id"] == "invoice.total-amount")
    assert measure["emitted"] is emitted
    dax = artifacts.get("invoice/measures/invoice-measures.dax", "")
    assert ("[Total Invoice Amount]" in dax) is emitted
    assert artifacts["__release_data__"]["gold_status"]["measures"] == release_state
    assert measure["data_validated_by_projection"] is False


def test_measure_cycle_and_missing_measure_dependency_block(tmp_path: Path):
    cycle = (
        _gold_text("invoice")
        + """
acme-inv:TotalInvoiceAmount
    kairos-ext:measureDependency acme-inv:TotalLineAmount .
acme-inv:TotalLineAmount
    kairos-ext:measureDependency acme-inv:TotalInvoiceAmount .
"""
    )
    with pytest.raises(PolicyNormalizationError, match="dependency cycle"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", cycle))

    missing = (
        _gold_text("invoice")
        + """
acme-inv:TotalInvoiceAmount
    kairos-ext:measureDependency acme-inv:MissingMeasure .
"""
    )
    with pytest.raises(PolicyNormalizationError, match="do not resolve"):
        _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", missing))


def test_approved_measure_requires_owner_tests_and_evidence(tmp_path: Path):
    original = _gold_text("invoice")
    cases = (
        (
            original.replace(
                '    kairos-ext:measureOwnerRole "Finance Data Owner" ;\n',
                "",
                1,
            ),
            "owner",
        ),
        (
            original.replace(
                '    kairos-ext:measureValidationTest "invoice-total-reconciliation" ;\n',
                "",
                1,
            ),
            "tests and validation evidence",
        ),
        (
            original.replace(
                '    kairos-ext:measureValidationTest "invoice-total-reconciliation" ;\n',
                '    kairos-ext:measureValidationTest "invoice-total-reconciliation" .\n',
                1,
            ).replace(
                '    kairos-ext:measureValidationEvidence "dq-run:invoice-total-v1" .\n',
                "",
                1,
            ),
            "tests and validation evidence",
        ),
    )
    for text, message in cases:
        with pytest.raises((PolicyNormalizationError, ValueError), match=message):
            _generate(
                "invoice",
                gold_path=_write_gold(
                    tmp_path,
                    "invoice",
                    text,
                ),
            )


def test_calendar_is_only_generated_when_explicit_and_approved(
    client_gold,
    invoice_gold,
):
    assert not any("dim_date" in path for path in client_gold)
    assert "models/gold/shared/dim_date.sql" in _gold_dbt("invoice")
    assert (
        "invoice/Invoice.SemanticModel/definition/calculationGroups/time-intelligence.tmdl"
    ) in invoice_gold
    calendar = _report(invoice_gold, "invoice")["calendar"]
    assert calendar["bounds"] == ["2020-01-01", "2035-12-31"]
    assert calendar["week_pattern"] == "iso-8601-monday"
    assert calendar["locale"] == "en-BE"
    assert calendar["holiday_source"] == "none-approved"
    assert calendar["time_zone"] == "Europe/Brussels"
    assert calendar["period_closure"] == "finance-approved-period-status"
    assert calendar["roles"][0]["binding"] == "fact_invoice.invoice_date"


def test_calendar_model_is_rendered_for_the_declared_adapter(tmp_path: Path):
    """#776: dim_date was emitted as one adapter-neutral file that built on neither.

    Four constructs, none portable: `dbt_utils.date_spine` puts `ORDER BY` in a CTE and
    dbt-fabric routes `materialized="table"` through a view; `EXTRACT` is not T-SQL;
    `CAST(<date> AS VARCHAR)` is style 0 on T-SQL and needs a length on Databricks, so
    `date_key` was wrong on both; and Fabric has no `boolean`.
    """
    # Fabric end-to-end through the real projection; Databricks through the renderer
    # directly, because the invoice Gold profile needs approved capability deviations on
    # that adapter and this is a pure function of (calendar, adapter).
    fabric = _gold_dbt("invoice")["models/gold/shared/dim_date.sql"]
    calendar = GoldCalendarSpec(
        resource_uri="https://example.test/gold#calendar",
        start_date="2020-01-01",
        end_date="2035-12-31",
        fiscal_year_start_month=1,
        week_pattern="iso-8601-monday",
        locale="en-BE",
        holiday_source="none-approved",
        time_zone="Europe/Brussels",
        period_closure="finance-approved-period-status",
        roles=(),
        approved=True,
    )
    assert _dbt_calendar_sql(calendar, "fabric-warehouse") == fabric
    databricks = _dbt_calendar_sql(calendar, "databricks")

    # A trailing ORDER BY anywhere is fatal inside dbt-fabric's intermediate view.
    assert "dbt_utils.date_spine" not in fabric
    assert "order by" not in fabric.lower()
    assert "generate_series(0, 5843)" in fabric  # 2020-01-01..2035-12-31, inclusive
    assert "extract(" not in fabric
    assert "datepart(year, date_day)" in fabric
    assert "convert(varchar(8), date_day, 112)" in fabric
    # `none-approved` takes the literal branch; bare `false` is not a Fabric literal.
    assert "boolean" not in fabric
    assert "cast(0 as bit) as is_holiday" in fabric
    # The other branch is the one #776 reported: an unresolved holiday source is NULL.
    sourced = dataclasses.replace(calendar, holiday_source="external-approved")
    assert "cast(null as bit) as is_holiday" in _dbt_calendar_sql(sourced, "fabric-warehouse")
    assert "cast(null as boolean) as is_holiday" in _dbt_calendar_sql(sourced, "databricks")

    # Databricks keeps the portable spine and its own native spellings.
    assert "dbt_utils.date_spine" in databricks
    assert "extract(year from date_day)" in databricks
    assert "date_format(date_day, 'yyyyMMdd')" in databricks
    assert "bit" not in databricks

    # The dbt model and the DDL for the same table must agree on is_holiday (they did not).
    ddl = _generate("invoice")["invoice/invoice-gold-ddl.sql"]
    assert "is_holiday BIT" in ddl


def test_draft_calendar_blocks_time_intelligence(tmp_path: Path):
    text = _gold_text("invoice").replace(
        'calendarApprovalStatus "approved"',
        'calendarApprovalStatus "draft"',
    )
    artifacts = _generate(
        "invoice",
        gold_path=_write_gold(tmp_path, "invoice", text),
    )
    assert not any("dim_date" in path for path in artifacts)
    assert artifacts["__release_data__"]["gold_status"]["calendar"] == "blocking"


def test_calendar_bounds_and_role_bindings_are_validated(tmp_path: Path):
    invalid_range = _gold_text("invoice").replace("2020-01-01", "2040-01-01")
    with pytest.raises(PolicyNormalizationError, match="start date"):
        _generate(
            "invoice",
            gold_path=_write_gold(tmp_path, "invoice", invalid_range),
        )
    invalid_role = _gold_text("invoice").replace(
        "Invoice.invoice_date",
        "Invoice.not_materialized",
    )
    with pytest.raises(GoldContractError, match="missing-role-column"):
        _generate(
            "invoice",
            gold_path=_write_gold(tmp_path, "invoice", invalid_role),
        )


def test_perspectives_are_navigation_only_and_no_security_means_no_roles(client_gold):
    """Row-level security is authored in a security extension (DD-263); acme has none."""
    report = _report(client_gold, "client")
    assert report["security"] is None
    assert not [path for path in client_gold if path.endswith("roles/security.tmdl")]
    assert all(perspective["security_boundary"] is False for perspective in report["perspectives"])


def test_databricks_requires_declared_downstream_powerbi_deviations(tmp_path: Path):
    with pytest.raises(GoldContractError, match="adapter-capability-blocking"):
        _generate("client", platform="databricks")

    artifacts = _generate(
        "client",
        gold_path=_databricks_gold(tmp_path),
        platform="databricks",
        hub_root=_databricks_hub(tmp_path),
    )
    report = _report(artifacts, "client")
    assert report["adapter"]["semantic_mode"] == "directQuery"
    assert len(report["adapter"]["approved_deviations"]) == 1
    ddl = artifacts["client/client-gold-ddl.sql"]
    assert "USING DELTA" in ddl
    # An approved deviation only permits the directQuery TMDL; it must still be a
    # connectable one. Asserting on the report alone walked straight past #283.
    tmdl = artifacts["client/Client.SemanticModel/definition/tables/dim_client.tmdl"]
    assert "mode: directQuery" in tmdl
    assert "{{DATABRICKS_" not in tmdl


def test_databricks_directquery_partition_is_connectable_and_parameterised(tmp_path: Path):
    """The emitted model must name a warehouse and carry its deploy-time rewrite.

    Issue #283: the partition used to emit ``{{DATABRICKS_SERVER_HOSTNAME}}`` /
    ``{{DATABRICKS_HTTP_PATH}}`` with nothing anywhere to substitute them.
    """
    artifacts = _generate(
        "client",
        gold_path=_databricks_gold(tmp_path),
        platform="databricks",
        hub_root=_databricks_hub(tmp_path),
    )

    tmdl_paths = [path for path in artifacts if path.endswith(".tmdl")]
    assert tmdl_paths
    for path in tmdl_paths:
        assert "{{DATABRICKS_" not in artifacts[path], path
    partition = artifacts["client/Client.SemanticModel/definition/tables/dim_client.tmdl"]
    assert f'Source = Databricks.Catalogs("{_DEV_HOSTNAME}", "{_DEV_HTTP_PATH}")' in partition

    # fabric-cicd reads parameter.yml from the root of its repository_directory.
    assert "parameter.yml" in artifacts
    parameter = yaml.safe_load(artifacts["parameter.yml"])
    assert [entry["find_value"] for entry in parameter["find_replace"]] == [
        _DEV_HOSTNAME,
        _DEV_HTTP_PATH,
    ]
    assert [entry["replace_value"] for entry in parameter["find_replace"]] == [
        {"dev": _DEV_HOSTNAME, "prod": _PROD_HOSTNAME},
        {"dev": _DEV_HTTP_PATH, "prod": _PROD_HTTP_PATH},
    ]
    assert {entry["item_type"] for entry in parameter["find_replace"]} == {"SemanticModel"}
    # find_replace accepts exactly these keys (fabric-cicd Parameter.PARAMETER_KEYS).
    assert all(
        set(entry) <= {"find_value", "replace_value", "is_regex", "ignore_case", "item_type"}
        for entry in parameter["find_replace"]
    )


def test_databricks_gold_without_connection_emits_unresolved_placeholders(tmp_path: Path):
    """DD-255: the hub may declare no environment; the deploy supplies it from dbt."""
    from kairos_ontology.core.projections.dbt.gold_connection import (
        UNRESOLVED_DATABRICKS_HOSTNAME,
        UNRESOLVED_DATABRICKS_HTTP_PATH,
        hub_declares_no_environments,
    )

    artifacts = _generate(
        "client",
        gold_path=_databricks_gold(tmp_path),
        platform="databricks",
        hub_root=_databricks_hub(tmp_path, connection=False),
    )

    partitions = [
        text for path, text in artifacts.items() if "/tables/" in path and "partition" in text
    ]
    assert partitions
    for text in partitions:
        assert (
            f'Databricks.Catalogs("{UNRESOLVED_DATABRICKS_HOSTNAME}", '
            f'"{UNRESOLVED_DATABRICKS_HTTP_PATH}")'
        ) in text
    parameter_text = artifacts["parameter.yml"]
    parameter = yaml.safe_load(parameter_text)
    assert [entry["find_value"] for entry in parameter["find_replace"]] == [
        UNRESOLVED_DATABRICKS_HOSTNAME,
        UNRESOLVED_DATABRICKS_HTTP_PATH,
    ]
    assert all(entry["replace_value"] == {} for entry in parameter["find_replace"])
    assert hub_declares_no_environments(parameter_text)
    assert "declares no environment (DD-255)" in parameter_text


def test_malformed_gold_connection_block_never_partially_applies(tmp_path: Path):
    hub_root = tmp_path / "hub"
    hub_root.mkdir(parents=True, exist_ok=True)
    (hub_root / "kairos.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "databricks",
                "gold": {
                    "databricks_connection": {
                        "environments": {
                            "DEV": {"server_hostname": _DEV_HOSTNAME},
                            "PROD": {
                                "server_hostname": _PROD_HOSTNAME,
                                "http_path": _PROD_HTTP_PATH,
                            },
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(GoldContractError, match="gold.databricks-connection-invalid"):
        _generate(
            "client",
            gold_path=_databricks_gold(tmp_path),
            platform="databricks",
            hub_root=hub_root,
        )


def test_fabric_direct_lake_partition_carries_no_databricks_connection(client_gold):
    """Direct Lake has no per-table connection string; it binds via the named expression.

    Renamed from `..._needs_no_connection_and_emits_no_parameter_file`: that name was
    wrong twice over. Direct Lake *does* require `gold.direct_lake_connection` (the
    projector fail-closes without it), and it now emits `parameter.yml` too, because a
    model whose OneLake GUIDs cannot be rewritten at deploy time cannot be promoted
    between Fabric workspaces (#623).
    """
    partition = client_gold["client/Client.SemanticModel/definition/tables/dim_client.tmdl"]
    assert "mode: directLake" in partition
    assert "Databricks.Catalogs" not in partition


def test_direct_lake_emits_promotable_parameterisation(client_gold):
    """The OneLake URL in the TMDL must be exactly what fabric-cicd is told to find.

    fabric-cicd does a literal substring replacement, so a find_value that differs
    from the emitted TMDL by even a character silently leaves the model bound to the
    environment it was emitted for.
    """
    import yaml as _yaml

    assert "parameter.yml" in client_gold
    document = _yaml.safe_load(client_gold["parameter.yml"])
    entries = document["find_replace"]
    assert len(entries) == 1
    entry = entries[0]

    expression = client_gold[
        "client/Client.SemanticModel/definition/expressions/DirectLake - Kairos Gold.tmdl"
    ]
    assert entry["find_value"] in expression, "find_value must match the emitted TMDL verbatim"
    assert entry["item_type"] == "SemanticModel"

    # Every declared environment is a promotion target, and each is a distinct URL.
    replacements = entry["replace_value"]
    assert len(replacements) >= 1
    assert len(set(replacements.values())) == len(replacements)
    for url in replacements.values():
        assert url.startswith("https://onelake.dfs.fabric.microsoft.com/")

    # One entry on the whole URL, not two on the bare GUIDs: a GUID also appears in
    # lineageTags, where rewriting it would be wrong.
    assert entry["find_value"].count("/") >= 4


def test_direct_lake_named_expression_is_emitted_and_referenced(client_gold):
    # #619 Bugs 4/6: Direct Lake has no per-table connection string -- every partition
    # resolves through one shared OneLake named expression, quoted wherever referenced
    # since its name contains spaces/a hyphen.
    expression = client_gold[
        "client/Client.SemanticModel/definition/expressions/DirectLake - Kairos Gold.tmdl"
    ]
    assert "AzureStorage.DataLake(" in expression
    assert "onelake.dfs.fabric.microsoft.com/11111111-1111-1111-1111-111111111111/" in expression
    assert "22222222-2222-2222-2222-222222222222" in expression

    model = client_gold["client/Client.SemanticModel/definition/model.tmdl"]
    assert "ref expression 'DirectLake - Kairos Gold'" in model

    partition = client_gold["client/Client.SemanticModel/definition/tables/dim_client.tmdl"]
    assert "expressionSource: 'DirectLake - Kairos Gold'" in partition


def test_direct_lake_without_connection_emits_the_unresolved_placeholder(tmp_path: Path):
    """DD-255: no hub connection -> the OneLake placeholder, and no declared environment."""
    from kairos_ontology.core.projections.dbt.gold_connection import (
        UNRESOLVED_ONELAKE_URL,
        hub_declares_no_environments,
    )

    artifacts = _generate("client", hub_root=tmp_path)

    expression = artifacts[
        "client/Client.SemanticModel/definition/expressions/DirectLake - Kairos Gold.tmdl"
    ]
    assert f'AzureStorage.DataLake("{UNRESOLVED_ONELAKE_URL}"' in expression
    parameter = yaml.safe_load(artifacts["parameter.yml"])
    assert parameter["find_replace"] == [
        {"find_value": UNRESOLVED_ONELAKE_URL, "replace_value": {}, "item_type": "SemanticModel"}
    ]
    assert hub_declares_no_environments(artifacts["parameter.yml"])
    # A hub that does declare one is not mistaken for the placeholder.
    assert not hub_declares_no_environments(_generate("client")["parameter.yml"])


def test_direct_lake_connection_rejects_non_guid_placeholder(tmp_path: Path):
    # The exact failure mode #619 reported: a template placeholder like "WORKSPACE_ID"
    # left unresolved instead of a real GUID.
    hub_root = tmp_path / "hub"
    hub_root.mkdir(parents=True, exist_ok=True)
    (hub_root / "kairos.yaml").write_text(
        "gold:\n"
        "  direct_lake_connection:\n"
        "    environments:\n"
        "      DEV:\n"
        "        workspace_id: WORKSPACE_ID\n"
        "        item_id: 22222222-2222-2222-2222-222222222222\n",
        encoding="utf-8",
    )
    with pytest.raises(GoldContractError, match="direct-lake-connection-invalid"):
        _generate("client", hub_root=hub_root)


def test_model_tmdl_declares_ref_tables_and_datasource_version(client_gold):
    model = client_gold["client/Client.SemanticModel/definition/model.tmdl"]
    assert "ref table dim_client" in model
    assert "defaultPowerBIDataSourceVersion: powerBI_V3" in model
    assert "sourceQueryCulture: en-US" in model


def test_direct_lake_partition_entity_name_is_bare_table_name(client_gold):
    partition = client_gold["client/Client.SemanticModel/definition/tables/dim_client.tmdl"]
    assert 'entityName: "dim_client"' in partition
    assert 'entityName: "gold.dim_client"' not in partition


def test_table_tmdl_places_measures_before_columns_with_doc_comment(invoice_gold):
    table = invoice_gold["invoice/Invoice.SemanticModel/definition/tables/fact_invoice.tmdl"]
    assert table.index("\tmeasure ") < table.index("\tcolumn ")
    assert "/// " in table
    assert "description: " not in table


def test_direct_lake_and_directquery_partitions_need_no_post_processing(
    client_gold, tmp_path: Path
):
    """DD-206 #12 item 10: TMDL normalization used to run a second time, at Power BI
    deploy time, in a dataplatform script (``package_fabric_semantic_model.py``, now
    deleted) that rewrote ``partition ... = m`` to ``= entity`` by sniffing the text of
    every ``.tmdl`` file for a Direct Lake partition older projector releases
    mislabelled. The hub must emit the correct keyword the first time so no downstream
    rewrite is ever needed: ``= entity`` for Direct Lake, and an untouched ``= m`` for a
    genuine Power Query (directQuery) partition.
    """
    direct_lake_partition = client_gold[
        "client/Client.SemanticModel/definition/tables/dim_client.tmdl"
    ]
    assert "partition dim_client = entity" in direct_lake_partition
    assert " = m" not in direct_lake_partition

    directquery_artifacts = _generate(
        "client",
        gold_path=_databricks_gold(tmp_path),
        platform="databricks",
        hub_root=_databricks_hub(tmp_path),
    )
    directquery_partition = directquery_artifacts[
        "client/Client.SemanticModel/definition/tables/dim_client.tmdl"
    ]
    assert "partition dim_client = m" in directquery_partition
    assert "source =" in directquery_partition
    assert "= entity" not in directquery_partition


def test_pbip_wrapper_never_needs_dataplatform_backfill(invoice_gold):
    """DD-206 #12 item 10: ``.platform``, ``definition.pbism``, and ``database.tmdl``
    used to be backfilled only when absent by a dataplatform-side script -- a case that
    could arise because the projector's own emission was not guaranteed complete. The
    projector is now the sole, unconditional writer of all three, so a domain's Gold
    emission is deployable exactly as emitted; there is no "missing wrapper" case left
    for anything downstream to fill in.
    """
    prefix = "invoice/Invoice.SemanticModel"
    assert f"{prefix}/.platform" in invoice_gold
    assert f"{prefix}/definition.pbism" in invoice_gold
    assert f"{prefix}/definition/database.tmdl" in invoice_gold
    # Every one of these is schema-valid or fixed-content on its own -- covered by
    # test_pbip_wrapper_is_complete_and_schema_stamped and
    # test_every_emitted_package_file_validates_against_its_declared_schema.


def test_measure_doc_comments_are_intentional_output_not_debris(invoice_gold):
    """DD-206 #12 item 10: the deleted dataplatform script stripped every ``///`` line
    from every ``.tmdl`` file unconditionally. That was safe only because no measure
    doc comment existed yet; #617/#619 later added one deliberately
    (``_table_tmdl``'s ``/// {measure.definition}``), so that blind strip would now
    destroy real content on the way to Fabric. Normalization moving into the hub means
    this text is emitted once, correctly, and never touched again downstream.
    """
    table = invoice_gold["invoice/Invoice.SemanticModel/definition/tables/fact_invoice.tmdl"]
    assert "\t/// " in table
    doc_line = next(line for line in table.splitlines() if line.strip().startswith("///"))
    assert doc_line.strip() != "///"  # carries real measure-definition text, not a bare marker


def test_ddl_tmdl_dax_erd_and_report_are_deterministic(invoice_gold):
    second = _generate("invoice")
    comparable = {
        path: content for path, content in invoice_gold.items() if path != "__release_data__"
    }
    assert comparable == {
        path: content for path, content in second.items() if path != "__release_data__"
    }
    assert "CREATE TABLE" in invoice_gold["invoice/invoice-gold-ddl.sql"]
    assert "erDiagram" in invoice_gold["invoice/invoice-gold-erd.mmd"]
    schema = yaml.safe_load(_gold_dbt("invoice")["models/gold/invoice/_invoice__gold_models.yml"])
    assert {item["name"] for item in schema["models"]} == {
        "fact_invoice",
        "fact_invoice_line",
    }


def test_pbip_wrapper_is_complete_and_schema_stamped(invoice_gold):
    """The projector owns the full PBIP wrapper, not a bare marker file.

    ``package_fabric_semantic_model.py`` used to write a richer
    ``definition.pbism`` than the projector, so the two writers disagreed on
    the same file. The projector is now authoritative.
    """
    prefix = "invoice/Invoice.SemanticModel"

    platform = json.loads(invoice_gold[f"{prefix}/.platform"])
    assert platform["metadata"] == {"displayName": "Invoice", "type": "SemanticModel"}
    assert platform["config"]["version"] == "2.0"
    assert "gitIntegration/platformProperties" in platform["$schema"]

    pbism = json.loads(invoice_gold[f"{prefix}/definition.pbism"])
    assert pbism["version"] == "4.2"
    assert pbism["settings"] == {}
    assert "semanticModel/definitionProperties" in pbism["$schema"]

    assert invoice_gold[f"{prefix}/definition/database.tmdl"] == (
        "database\n\tcompatibilityLevel: 1702\n\tcompatibilityMode: powerBI\n\tlanguage: 1033\n"
    )


def test_pbip_project_and_report_wrapper_resolve_to_the_local_model(invoice_gold):
    """Desktop opens a report, so the project points at .Report which binds the model.

    Asserts the two relative references actually line up with emitted folders —
    a wrapper whose paths dangle is worse than no wrapper.
    """
    pbip = json.loads(invoice_gold["invoice/Invoice.pbip"])
    assert pbip["version"] == "1.0"
    assert pbip["artifacts"] == [{"report": {"path": "Invoice.Report"}}]

    # The referenced .Report folder exists.
    report_dir = f"invoice/{pbip['artifacts'][0]['report']['path']}"
    assert f"{report_dir}/definition.pbir" in invoice_gold
    assert json.loads(invoice_gold[f"{report_dir}/.platform"])["metadata"]["type"] == "Report"

    # …and its dataset reference resolves back to the emitted SemanticModel.
    pbir = json.loads(invoice_gold[f"{report_dir}/definition.pbir"])
    target = pbir["datasetReference"]["byPath"]["path"]
    assert target == "../Invoice.SemanticModel"
    resolved = f"invoice/{target.removeprefix('../')}"
    assert f"{resolved}/definition.pbism" in invoice_gold
    assert f"{resolved}/definition/model.tmdl" in invoice_gold


def test_blank_report_has_exactly_one_page_and_is_deterministic(invoice_gold):
    """Kairos generates the model, not visuals — the report is an empty bound canvas."""
    report_dir = "invoice/Invoice.Report"
    pages = json.loads(invoice_gold[f"{report_dir}/definition/pages/pages.json"])
    assert len(pages["pageOrder"]) == 1
    page_name = pages["pageOrder"][0]
    assert pages["activePageName"] == page_name

    # The page folder named in pages.json is the one actually emitted.
    page = json.loads(invoice_gold[f"{report_dir}/definition/pages/{page_name}/page.json"])
    assert page["name"] == page_name

    page_files = [p for p in invoice_gold if p.startswith(f"{report_dir}/definition/pages/")]
    assert len(page_files) == 2  # pages.json + the single page.json

    # versionMetadata constrains this to major.minor.0, so the "4.0" emitted
    # before #623 could never validate.
    version = json.loads(invoice_gold[f"{report_dir}/definition/version.json"])
    assert version["version"] == "2.0.0"
    assert re.fullmatch(r"[1-9][0-9]*\.(0|[1-9][0-9]*)\.0", version["version"])
    assert version["$schema"].endswith("definition/versionMetadata/1.0.0/schema.json")


def test_every_pbir_entry_point_is_schema_stamped(invoice_gold):
    """#623: each PBIR schema lists `$schema` in `required` with
    `additionalProperties: false`, so an unstamped file is invalid on its face —
    Desktop and Fabric both read these before the model.
    """
    report_dir = "invoice/Invoice.Report"
    expected = {
        "definition/report.json": "definition/report/2.0.0/schema.json",
        "definition/version.json": "definition/versionMetadata/1.0.0/schema.json",
        "definition/pages/pages.json": "definition/pagesMetadata/1.0.0/schema.json",
    }
    for relative, suffix in expected.items():
        payload = json.loads(invoice_gold[f"{report_dir}/{relative}"])
        assert payload["$schema"].endswith(suffix), relative

    page_name = json.loads(invoice_gold[f"{report_dir}/definition/pages/pages.json"])["pageOrder"][
        0
    ]
    page = json.loads(invoice_gold[f"{report_dir}/definition/pages/{page_name}/page.json"])
    assert page["$schema"].endswith("definition/page/1.0.0/schema.json")


def test_report_json_matches_the_schema_version_it_declares(invoice_gold):
    """report/1.0.0 *requires* `layoutOptimization`; 2.0.0 removed the property and
    forbids extras. The stamp and the field set have to agree, so this pins both.
    """
    report = json.loads(invoice_gold["invoice/Invoice.Report/definition/report.json"])
    assert report["$schema"].endswith("definition/report/2.0.0/schema.json")
    assert "layoutOptimization" not in report
    # ThemeMetadata requires all three fields and forbids extras, so `name` alone
    # (what was emitted before #623) is invalid under either report version.
    assert report["themeCollection"] == {
        "baseTheme": {
            "name": "CY24SU10",
            "reportVersionAtImport": "5.55",
            "type": "SharedResources",
        }
    }


def test_pbip_declares_the_published_schema_uri_exactly(invoice_gold):
    """The `/fabric/item/pbipProperties/...` form 404s and Desktop refuses to open
    the project before reading anything else (#623). A substring check would not
    have caught it, so this asserts the whole URI.
    """
    pbip = json.loads(invoice_gold["invoice/Invoice.pbip"])
    assert pbip["$schema"] == (
        "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json"
    )
    assert "/fabric/item/pbipProperties/" not in pbip["$schema"]


def test_report_and_semantic_model_get_distinct_non_zero_logical_ids(invoice_gold):
    """Both items carried the all-zero placeholder, so nothing keying on logicalId
    could tell the report from the model (#623). Deterministic, so re-projection
    stays a no-op.
    """
    report = json.loads(invoice_gold["invoice/Invoice.Report/.platform"])
    model = json.loads(invoice_gold["invoice/Invoice.SemanticModel/.platform"])

    report_id = report["config"]["logicalId"]
    model_id = model["config"]["logicalId"]
    zero = "00000000-0000-0000-0000-000000000000"

    assert report_id != zero
    assert model_id != zero
    assert report_id != model_id
    for value in (report_id, model_id):
        assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value)


def test_relationships_use_the_canonical_definition_layout(invoice_gold):
    """Desktop and Fabric emit `definition/relationships.tmdl`; the projector used a
    `relationships/` subfolder (#623).
    """
    prefix = "invoice/Invoice.SemanticModel/definition"
    assert f"{prefix}/relationships.tmdl" in invoice_gold
    assert f"{prefix}/relationships/relationships.tmdl" not in invoice_gold


def test_every_emitted_package_file_validates_against_its_declared_schema(invoice_gold):
    """The gate #623 was missing: TOM reads only the TMDL, so every Fabric package
    file went unchecked and the schema URLs were literals nothing dereferenced.

    Validating each document against the schema *it declares* also catches a wrong
    URI for free -- an unknown schema is a failure, which is how the 404 `.pbip`
    URI would have been caught at emit time.
    """
    from kairos_ontology.core.projections.dbt.pbip_validate import validate_package_artifacts

    results = validate_package_artifacts(invoice_gold)
    failures = [item for item in results if item.status != "pass"]
    detail = [f"{item.artifact_path}: {item.message}" for item in failures]
    assert not failures, detail
    # Guard against the gate silently checking nothing.
    checked = {item.artifact_path.rsplit("/", 1)[-1] for item in results}
    assert {"report.json", "version.json", "pages.json", "page.json"} <= checked
    assert any(name.endswith(".pbip") for name in checked)
    assert any(name.endswith(".platform") for name in checked)
    assert any(name.endswith(".pbir") for name in checked)
    assert any(name.endswith(".pbism") for name in checked)


class TestCalculationGroupIsALoadableTomObject:
    """#790/#791: both offline gates passed and Fabric refused to create the model.

    A calculation group is a table. The engine enforces rules on it that
    `TmdlSerializer.DeserializeDatabaseFromFolder` does not, so a group carrying nothing
    but `calculationItem` lines parsed cleanly, shipped, and was rejected at create time.
    """

    def _group(self, artifacts: dict[str, str]) -> str:
        path = next(path for path in artifacts if "/calculationGroups/" in path)
        return artifacts[path]

    def _model(self, artifacts: dict[str, str]) -> str:
        return artifacts[next(path for path in artifacts if path.endswith("/model.tmdl"))]

    def test_the_group_declares_its_name_and_ordinal_columns(self, invoice_gold):
        group = self._group(invoice_gold)
        columns = re.findall(r"^\tcolumn (.+)$", group, re.MULTILINE)
        assert columns == ["'Time Calculation'", "Ordinal"], group

    def test_the_name_column_sorts_by_the_ordinal_not_alphabetically(self, invoice_gold):
        group = self._group(invoice_gold)
        assert "\t\tsortByColumn: Ordinal" in group
        assert "\t\tsourceColumn: Name" in group
        # The sort target has to exist, or the reference dangles and the model is
        # rejected for a second, less obvious reason.
        assert "\tcolumn Ordinal" in group

    def test_the_ordinal_column_is_hidden_from_the_field_list(self, invoice_gold):
        group = self._group(invoice_gold)
        ordinal = group.split("\tcolumn Ordinal")[1]
        assert "\t\tisHidden" in ordinal

    def test_every_calculation_item_carries_a_deterministic_ordinal(self, invoice_gold):
        group = self._group(invoice_gold)
        items = re.findall(r"^\t\tcalculationItem ('[^']+'|\S+) =", group, re.MULTILINE)
        ordinals = re.findall(r"^\t\t\tordinal: (\d+)$", group, re.MULTILINE)
        assert items == [
            "Current",
            "YTD",
            "QTD",
            "MTD",
            "PM",
            "PY",
            "'MoM %'",
            "'YoY %'",
            "'PY-2'",
            "'QoQ %'",
            "'YoY Δ'",
            "PQ",
        ]
        assert ordinals == [str(index) for index in range(12)]

    def test_the_comparison_items_compare_against_the_prior_period(self, invoice_gold):
        """#1098: every number needs a comparison, and confirmed insights name one."""
        group = self._group(invoice_gold)
        prior_month = "DATEADD('dim_date'[full_date], -1, MONTH)"
        prior_year = "DATEADD('dim_date'[full_date], -1, YEAR)"
        assert f"calculationItem PM = CALCULATE(SELECTEDMEASURE(), {prior_month})" in group
        assert f"calculationItem PY = CALCULATE(SELECTEDMEASURE(), {prior_year})" in group
        mom = group.split("calculationItem 'MoM %' = ")[1].split("\n\t\tcalculationItem")[0]
        assert "DIVIDE(_current - _prior, ABS(_prior))" in mom
        assert 'formatStringDefinition = "0.0%"' in mom
        # The value items keep the measure's own format.
        pm = group.split("calculationItem PM = ")[1].split("\n\t\tcalculationItem")[0]
        assert "formatStringDefinition" not in pm

    def test_the_1110_items_are_appended_and_compare_as_asked(self, invoice_gold):
        """#1110: two years ago, quarter-on-quarter and the year-on-year difference."""
        group = self._group(invoice_gold)

        def item(name):
            return group.split(f"calculationItem {name} = ")[1].split("\n\t\tcalculationItem")[0]

        two_years = item("'PY-2'")
        assert "DATEADD('dim_date'[full_date], -2, YEAR)" in two_years
        assert "formatStringDefinition" not in two_years
        qoq = item("'QoQ %'")
        assert "DATEADD('dim_date'[full_date], -1, QUARTER)" in qoq
        assert "DIVIDE(_current - _prior, ABS(_prior))" in qoq
        assert 'formatStringDefinition = "0.0%"' in qoq
        delta = item("'YoY Δ'")
        assert "DATEADD('dim_date'[full_date], -1, YEAR)" in delta
        assert "_current - _prior" in delta
        # The difference is in the measure's own unit, so it keeps the measure's format.
        assert "formatStringDefinition" not in delta

    def test_the_group_has_a_partition(self, invoice_gold):
        assert "\tpartition 'Time Intelligence' = calculationGroup" in self._group(invoice_gold)

    def test_the_model_discourages_implicit_measures(self, invoice_gold):
        """The engine will not create *any* calculation group without it (#791)."""
        assert "\tdiscourageImplicitMeasures" in self._model(invoice_gold)

    def test_the_model_refs_the_calculation_group_table(self, invoice_gold):
        assert "ref table 'Time Intelligence'" in self._model(invoice_gold)

    def test_a_model_without_a_calendar_discourages_nothing(self, client_gold):
        """`client` has no approved calendar, so it emits no group and needs no flag."""
        assert not any("/calculationGroups/" in path for path in client_gold)
        assert "discourageImplicitMeasures" not in self._model(client_gold)


class TestGoldSemanticGate:
    """The gate #623 asked for and never got: checks TOM deserialization cannot make."""

    def test_a_column_less_calculation_group_is_rejected(self):
        from kairos_ontology.core.projections.dbt.gold_assert import assert_gold_semantics

        artifacts = {
            "x.SemanticModel/definition/model.tmdl": (
                "model Model\n\tdiscourageImplicitMeasures\n"
            ),
            "x.SemanticModel/definition/calculationGroups/t.tmdl": (
                "table 'Time Intelligence'\n"
                "\tcalculationGroup\n"
                "\t\tcalculationItem Current = SELECTEDMEASURE()\n"
            ),
        }
        with pytest.raises(GoldContractError, match="gold.calculation-group-columns"):
            assert_gold_semantics(artifacts)

    def test_a_calculation_group_without_discouraged_implicit_measures_is_rejected(self):
        from kairos_ontology.core.projections.dbt.gold_assert import assert_gold_semantics

        group = (
            "table 'Time Intelligence'\n"
            "\tcalculationGroup\n"
            "\t\tcalculationItem Current = SELECTEDMEASURE()\n"
            "\t\t\tordinal: 0\n"
            "\tcolumn 'Time Calculation'\n"
            "\t\tsortByColumn: Ordinal\n"
            "\tcolumn Ordinal\n"
            "\tpartition 'Time Intelligence' = calculationGroup\n"
        )
        artifacts = {
            "x.SemanticModel/definition/model.tmdl": "model Model\n\tculture: en-GB\n",
            "x.SemanticModel/definition/calculationGroups/t.tmdl": group,
        }
        with pytest.raises(GoldContractError, match="gold.implicit-measures-not-discouraged"):
            assert_gold_semantics(artifacts)

    def test_a_model_with_no_calculation_group_is_not_asked_for_the_flag(self):
        from kairos_ontology.core.projections.dbt.gold_assert import assert_gold_semantics

        assert_gold_semantics({"x.SemanticModel/definition/model.tmdl": "model Model\n"})


# ---------------------------------------------------------------------------
# DD-238 / #978: measure dataType, display name, and multi-line DAX
# ---------------------------------------------------------------------------

_MULTI_LINE = '''"""VAR total = SUM(fact_invoice[total_amount])

RETURN
    total"""'''


def _fact_invoice_tmdl(artifacts: dict[str, str]) -> str:
    return next(
        content for path, content in artifacts.items() if path.endswith("/tables/fact_invoice.tmdl")
    )


def _with_multi_line(tmp_path: Path) -> dict[str, str]:
    text = _gold_text("invoice").replace(
        'kairos-ext:measureExpression "SUM(fact_invoice[total_amount])" ;',
        f"kairos-ext:measureExpression {_MULTI_LINE} ;",
        1,
    )
    return _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))


class TestMeasureRendering:
    def test_the_data_type_reaches_the_tmdl(self, invoice_gold):
        tmdl = _fact_invoice_tmdl(invoice_gold)
        header = tmdl.index("measure 'Total Invoice Amount'")
        assert "\t\tdataType: decimal" in tmdl[header : tmdl.index("lineageTag", header)]

    @pytest.mark.parametrize(
        ("authored", "rendered"),
        [("currency", "decimal"), ("percentage", "double"), ("datetime", "dateTime")],
    )
    def test_semantic_types_map_to_tmdl_types(self, tmp_path, authored, rendered):
        text = _gold_text("invoice").replace(
            'kairos-ext:measureDataType "decimal"', f'kairos-ext:measureDataType "{authored}"', 1
        )
        tmdl = _fact_invoice_tmdl(
            _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
        )
        assert f"\t\tdataType: {rendered}" in tmdl

    def test_the_display_name_names_the_measure_and_the_id_keeps_the_lineage(self, invoice_gold):
        from kairos_ontology.core.projections.dbt.gold_render import _guid

        tmdl = _fact_invoice_tmdl(invoice_gold)
        assert "\tmeasure 'Total Invoice Amount' = SUM(fact_invoice[total_amount])" in tmdl
        assert "measure 'invoice.total-amount'" not in tmdl
        # Seeded from the measureId, as before: a rename is an edit in Fabric, not a new object.
        assert f"lineageTag: {_guid('fact_invoice.invoice.total-amount')}" in tmdl

    def test_without_a_display_name_the_id_is_the_name(self, tmp_path):
        text = _gold_text("invoice").replace(
            '    kairos-ext:measureDisplayName "Total Invoice Amount" ;\n', "", 1
        )
        artifacts = _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
        assert "\tmeasure 'invoice.total-amount' = " in _fact_invoice_tmdl(artifacts)
        measure = next(
            item
            for item in _report(artifacts, "invoice")["measures"]
            if item["id"] == "invoice.total-amount"
        )
        assert "name" not in measure

    def test_the_report_carries_the_display_name(self, invoice_gold):
        measure = next(
            item
            for item in _report(invoice_gold, "invoice")["measures"]
            if item["id"] == "invoice.total-amount"
        )
        assert measure["name"] == "Total Invoice Amount"

    def test_a_multi_line_expression_is_fenced(self, tmp_path):
        tmdl = _fact_invoice_tmdl(_with_multi_line(tmp_path))
        assert (
            "\tmeasure 'Total Invoice Amount' = ```\n"
            "\t\t\tVAR total = SUM(fact_invoice[total_amount])\n"
            "\n"
            "\t\t\tRETURN\n"
            "\t\t\t    total\n"
            "\t\t\t```\n"
        ) in tmdl

    def test_a_multi_line_expression_round_trips_through_the_parser(self, tmp_path):
        """DD-224: harvesting the re-emitted model must show no difference."""
        from kairos_ontology.core.gold_harvest import diff_models
        from kairos_ontology.core.tmdl_parser import parse_model_folder

        artifacts = _with_multi_line(tmp_path)
        root = tmp_path / "model"
        for path, content in artifacts.items():
            if "/definition/" in path:
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        definition = next(root.glob("*/*.SemanticModel/definition"))
        model = parse_model_folder(definition)
        table = next(item for item in model.tables if item.name == "fact_invoice")
        measure = next(item for item in table.measures if item.name == "Total Invoice Amount")
        assert measure.expression.splitlines()[0] == "VAR total = SUM(fact_invoice[total_amount])"
        assert "```" not in measure.expression
        assert measure.format_string == "#,##0.00"
        assert diff_models(model, parse_model_folder(definition), product="invoice").empty

    @pytest.mark.skipif(
        __import__("shutil").which("dotnet") is None, reason="dotnet SDK not installed"
    )
    def test_the_rendered_measures_deserialize_in_tom(self, tmp_path):
        from kairos_ontology.core.projections.dbt.tmdl_validate import validate_tmdl_artifacts

        results = validate_tmdl_artifacts(_with_multi_line(tmp_path))
        assert results and all(item.status == "pass" for item in results), [
            item.message for item in results
        ]


class TestMeasureNaming:
    _DEPENDENT = """
<https://acme.example/ontology/invoice> kairos-ext:measure acme-inv:DoubledInvoiceAmount .

acme-inv:DoubledInvoiceAmount a kairos-ext:Measure ;
    kairos-ext:measureId "invoice.doubled-amount" ;
    kairos-ext:measureDefinition "Twice the invoice total." ;
    kairos-ext:measureExpression "{expression}" ;
    kairos-ext:measureDependency acme-inv:TotalInvoiceAmount ;
    kairos-ext:measureLifecycleState "provisional" ;
    kairos-ext:measureDataType "decimal" ;
    kairos-ext:measureFormatString "#,##0.00" ;
    kairos-ext:measureFolder "Finance" .
"""

    def _generate_with(self, tmp_path, extra: str):
        return _generate(
            "invoice", gold_path=_write_gold(tmp_path, "invoice", _gold_text("invoice") + extra)
        )

    def test_a_dependency_is_referenced_by_its_display_name(self, tmp_path):
        artifacts = self._generate_with(
            tmp_path, self._DEPENDENT.format(expression="[Total Invoice Amount] * 2")
        )
        assert (
            "measure 'invoice.doubled-amount' = [Total Invoice Amount] * 2"
            in _fact_invoice_tmdl(artifacts)
        )

    def test_a_reference_by_id_to_a_renamed_measure_fails(self, tmp_path):
        with pytest.raises(GoldContractError) as excinfo:
            self._generate_with(
                tmp_path, self._DEPENDENT.format(expression="[invoice.total-amount] * 2")
            )
        assert excinfo.value.code == "gold.dax-measure-reference-by-id"
        assert "[Total Invoice Amount]" in str(excinfo.value)

    # Leading and trailing whitespace never gets this far: normalization trims authored
    # text, so a name is clean of it by construction.
    @pytest.mark.parametrize("name", ["Has [brackets]", "Tab\\there"])
    def test_an_invalid_display_name_fails(self, tmp_path, name):
        text = _gold_text("invoice").replace(
            'kairos-ext:measureDisplayName "Total Invoice Amount"',
            f'kairos-ext:measureDisplayName "{name}"',
            1,
        )
        with pytest.raises(GoldContractError) as excinfo:
            _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
        assert excinfo.value.code == "gold.measure-display-name-invalid"

    def test_two_measures_may_not_share_a_name(self, tmp_path):
        text = _gold_text("invoice").replace(
            'kairos-ext:measureDisplayName "Total Line Amount"',
            'kairos-ext:measureDisplayName "total invoice amount"',
            1,
        )
        with pytest.raises(GoldContractError) as excinfo:
            _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
        assert excinfo.value.code == "gold.measure-display-name-collision"

    def test_a_measure_may_not_shadow_a_home_table_column(self, tmp_path):
        text = _gold_text("invoice").replace(
            'kairos-ext:measureDisplayName "Total Invoice Amount"',
            'kairos-ext:measureDisplayName "total_amount"',
            1,
        )
        with pytest.raises(GoldContractError) as excinfo:
            _generate("invoice", gold_path=_write_gold(tmp_path, "invoice", text))
        assert excinfo.value.code == "gold.measure-display-name-collision"
