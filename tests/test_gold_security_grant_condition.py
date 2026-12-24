# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-274 (#1305): a grant table is read by data product.

The grant table names the column that says which product a row is for
(``grantConditionColumn``); the policy names the values its product reads
(``grantConditionValue``). What is covered: what binds and is refused, the row filter in
both forms and through a lookup, the grant table's own filter, the dbt source, the
report, the warning for a table left unscoped, and one grant table shared by two
products. The filters are interpreted and compared with the grant oracle, which is given
only the rows written for the product and never sees the DAX.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from rdflib import Graph

from kairos_ontology.cli.main import cli
from kairos_ontology.core.hub_utils import publish_root
from kairos_ontology.core.projections.dbt.gold_security.security_bind import (
    bind_security,
    misplaced_security_terms,
)
from kairos_ontology.core.projections.dbt.gold_security.security_coverage import (
    check_security_coverage,
)
from kairos_ontology.core.projections.dbt.gold_security.security_normalize import (
    normalize_product_policies,
)
from kairos_ontology.core.projections.dbt.gold_security.security_render import (
    _role_permissions,
    lookup_filters,
    security_report,
    table_filters,
)
from kairos_ontology.core.projections.dbt.gold_security.security_shape import shape_security
from kairos_ontology.core.projections.dbt.gold_security.security_sources import (
    grant_sources_yaml,
)
from kairos_ontology.core.projections.dbt.policy_common import PolicyNormalizationError
from tests.rls_synthetic import dax_eval, grant_oracle, grants_hub, rls_hub
from tests.rls_synthetic.grant_oracle import Dimension, GrantPolicy
from tests.test_gold_security_grants import (
    _COMPANY_ONLY,
    _COMPANY_PERMISSIONS,
    _MODE_LOOKUP,
    _MODE_POLICY,
    ALIASES,
    CONSIGNMENTS,
    JOBS,
    POLICY,
    RELATIONSHIPS,
    TABLES,
    normalize,
    policy_ttl,
    shape,
)

_COLUMN = 'kairos-ext:grantConditionColumn "data_product_code" ;'
_VALUE = '    kairos-ext:grantConditionValue "sales-360" ;\n'
_ACCEPTED = {"sales-360"}


def scoped_ttl(*, value: str = _VALUE, column: str = _COLUMN, **change) -> str:
    """``policy_ttl`` whose grant table has a condition column and whose policy a value."""
    change["policy_extra"] = value + change.get("policy_extra", "")
    change["grant_id"] = change.get("grant_id", 'kairos-ext:grantIdColumn "grant_id" ;')
    change["grant_id"] += f"\n    {column}"
    return policy_ttl(**change)


def _for_product(grants: list[dict], accepted=frozenset(_ACCEPTED)) -> list[dict]:
    """The rows written for the product: the model the filter must agree with."""
    return [
        row
        for row in grants
        if isinstance(row["data_product_code"], str)
        and row["data_product_code"].casefold() in accepted
    ]


def _visible(security, grants, user: str, jobs=JOBS, **tables) -> set[str]:
    filters = {**table_filters(security), **lookup_filters(security)}
    ctx = dax_eval.Context(
        upn=f"{user}@example.test",
        object_id=user,
        tables={"dim_job": jobs, "grant_StaffGrants": grants, **tables},
        filters=filters,
    )
    return {row["job_no"] for row in dax_eval.visible(filters["dim_job"], "dim_job", ctx)}


def _expected(grants, user: str, policy: GrantPolicy = POLICY, jobs=JOBS, **lookups) -> set[str]:
    shown = grant_oracle.visible(
        policy, _for_product(grants), jobs, f"{user}@example.test", user, **lookups
    )
    return {row["job_no"] for row in shown}


# --- what is authored is what is read ---------------------------------------------------


def test_the_column_is_read_from_the_table_and_the_values_from_the_policy():
    value = '    kairos-ext:grantConditionValue "sales-360", "all-products", "SALES-360" ;\n'
    policy = normalize(scoped_ttl(value=value))
    assert policy.grant_tables[0].condition_column == "data_product_code"
    # Compared ignoring case, so two spellings are one value.
    assert [item.casefold() for item in policy.condition_values] == ["all-products", "sales-360"]
    security = shape(scoped_ttl(value=value))
    assert security.grant_tables[0].condition_column == "data_product_code"
    assert security.condition_values == policy.condition_values


def test_a_policy_without_a_condition_reads_every_row_as_before():
    policy = normalize(policy_ttl())
    assert policy.condition_values == ()
    assert policy.grant_tables[0].condition_column == ""
    security = shape(policy_ttl())
    text = json.dumps(security_report(security)) + grant_sources_yaml("tms", security, TABLES)
    assert "condition" not in text and "where: lower" not in text
    assert check_security_coverage(security, TABLES, RELATIONSHIPS, ()) == ()


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"value": ""}, "declares no grantConditionValue"),
        (
            {"value": '    kairos-ext:grantConditionValue "  " ;\n'},
            "declares no grantConditionValue",
        ),
        ({"column": ""}, "none of its grant tables has a grantConditionColumn"),
    ],
)
def test_the_column_and_the_value_go_together(change, says):
    """A column without a value is never read whole: that is every other product's grants."""
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(scoped_ttl(**change))
    assert raised.value.code == "security.invalid-grant-condition"
    assert says in str(raised.value)


@pytest.mark.parametrize(
    ("column", "says"),
    [
        ('kairos-ext:grantConditionColumn "a", "b" ;', "grantConditionColumn"),
        ('kairos-ext:grantConditionColumn "model reference" ;', "not a plain identifier"),
        ('kairos-ext:grantConditionColumn "user_reference" ;', "twice"),
        ('kairos-ext:grantConditionColumn "GRANT_ID" ;', "twice"),
        ('kairos-ext:grantConditionColumn "company_reference" ;', "twice"),
    ],
)
def test_a_malformed_condition_column_is_refused(column, says):
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(scoped_ttl(column=column))
    assert raised.value.code == "security.invalid-grant-table"
    assert says in str(raised.value)


def test_the_condition_terms_in_a_domain_file_are_refused_as_security():
    graph = Graph()
    graph.parse(data=scoped_ttl(), format="turtle")
    assert {"grantConditionColumn", "grantConditionValue"} <= set(misplaced_security_terms(graph))


# --- the row filter ---------------------------------------------------------------------


def _grant(user, product, **values) -> dict:
    row = {
        "user_reference": user,
        "data_product_code": product,
        "company_reference": "*",
        "branch_reference": -1,
        "party_reference": "*",
    }
    row.update(values)
    return row


_ROWS = [
    _grant("anna", "sales-360", company_reference="ACME BE"),
    _grant("anna", "finance", company_reference="ACME US"),  # another product's grant
    _grant("bob", "finance"),  # open in finance only
    _grant("carl", "Sales-360", company_reference="ACME FR"),  # case, like the engine
    _grant("dora", "", company_reference="ACME BE"),  # a blank is no product
    _grant("dora", None, company_reference="ACME BE"),
    _grant("dora", "sales-360 extra", company_reference="ACME BE"),
    _grant("eve", "sales-360"),
]


@pytest.mark.parametrize(
    ("user", "jobs"),
    [
        ("anna", {"J1", "J2", "J7"}),  # not ACME US: that grant is for finance
        ("bob", set()),
        ("carl", {"J6"}),
        ("dora", set()),
        ("eve", {row["job_no"] for row in JOBS}),
    ],
)
def test_a_grant_for_another_product_has_no_effect(user, jobs):
    security = shape(scoped_ttl())
    assert _visible(security, _ROWS, user) == jobs
    assert _expected(_ROWS, user) == jobs


def test_without_the_condition_the_same_rows_show_the_other_products_grants():
    """What the term is for: read whole, the table opens bob on every job."""
    whole = shape(policy_ttl())
    assert _visible(whole, _ROWS, "bob") == {row["job_no"] for row in JOBS}
    assert _visible(shape(scoped_ttl()), _ROWS, "bob") == set()


def test_the_grants_form_reads_only_the_products_rows():
    body = table_filters(shape(scoped_ttl()))["dim_job"]
    assert body.startswith(
        "\n".join(
            [
                "VAR __grants_1 =",
                "    CALCULATETABLE (",
                "        'grant_StaffGrants',",
                "        'grant_StaffGrants'[user_reference] = USEROBJECTID (),",
                "        'grant_StaffGrants'[data_product_code] IN { \"sales-360\" }",
                "    )",
                "RETURN",
            ]
        )
    )
    # Past the user's rows nothing changes: the test of a row is the one without a condition.
    assert (
        body.split("RETURN")[1] == table_filters(shape(policy_ttl()))["dim_job"].split("RETURN")[1]
    )


def test_the_list_form_reads_only_the_products_rows():
    value = '    kairos-ext:grantConditionValue "sales-360", "all-products" ;\n'
    security = shape(scoped_ttl(value=value, dimensions=_COMPANY_ONLY, grant_id=""))
    assert table_filters(security)["dim_job"] == "\n".join(
        [
            "VAR __allowed_1 =",
            "    CALCULATETABLE (",
            "        VALUES ( 'grant_StaffGrants'[company_reference] ),",
            "        'grant_StaffGrants'[user_reference] = USEROBJECTID (),",
            '        \'grant_StaffGrants\'[data_product_code] IN { "all-products", "sales-360" },',
            "        TRIM ( 'grant_StaffGrants'[company_reference] ) <> \"\"",
            "    )",
            "RETURN",
            '    ( "*" IN __allowed_1',
            "        || 'dim_job'[company_code] IN __allowed_1 )",
        ]
    )
    policy = GrantPolicy(
        "objectId", "user_reference", (Dimension("company_reference", ("company_code",)),)
    )
    rows = [
        {
            "user_reference": "u",
            "data_product_code": "all-products",
            "company_reference": "ACME BE",
        },
        {"user_reference": "u", "data_product_code": "sales-360", "company_reference": "ACME FR"},
        {"user_reference": "u", "data_product_code": "finance", "company_reference": "*"},
    ]
    accepted = frozenset({"sales-360", "all-products"})
    shown = _visible(security, rows, "u")
    assert shown == {"J1", "J2", "J6", "J7"}  # the wildcard is finance's, and stays there
    expected = grant_oracle.visible(
        policy, _for_product(rows, accepted), JOBS, "u@example.test", "u"
    )
    assert shown == {row["job_no"] for row in expected}


def test_a_looked_up_list_and_its_lookup_copy_read_only_the_products_rows():
    security = shape(scoped_ttl(dimensions=_MODE_LOOKUP, grant_id=""))
    condition = "'grant_StaffGrants'[data_product_code] IN { \"sales-360\" }"
    copy = lookup_filters(security)["security_lookup_fact_consignment"]
    assert condition in table_filters(security)["dim_job"] and condition in copy
    rows = [
        {"user_reference": "u", "data_product_code": "sales-360", "mode_reference": "RAIL"},
        {"user_reference": "u", "data_product_code": "finance", "mode_reference": "SEA"},
    ]
    shown = _visible(security, rows, "u", fact_consignment=CONSIGNMENTS)
    assert shown == {"J1", "J3"}  # not J5: the SEA grant is for finance
    assert shown == _expected(rows, "u", _MODE_POLICY, lookups={"fact_consignment": CONSIGNMENTS})
    # A user with Build access reads the copy directly: finance's SEA rows are not shown.
    ctx = dax_eval.Context(
        "u@example.test", "u", {"grant_StaffGrants": rows, "fact_consignment": CONSIGNMENTS}
    )
    seen = dax_eval.visible(copy, "security_lookup_fact_consignment", ctx)
    assert {row["mode"].casefold() for row in seen} == {"rail"}


def _random_rows(seed: int) -> list[dict]:
    rng = random.Random(seed)
    products = ["sales-360", "SALES-360", "finance", "", " ", None, "sales"]
    return [
        _grant(
            rng.choice(["u1", "u2"]),
            rng.choice(products),
            company_reference=rng.choice(["ACME BE", "ACME US", "*", None]),
            branch_reference=rng.choice([10, 30, -1]),
            party_reference=rng.choice(["P1", "CUSTOMER X", "*", ""]),
        )
        for _ in range(rng.randint(0, 12))
    ]


@pytest.mark.parametrize("seed", range(40))
def test_random_rows_of_several_products_match_the_oracle(seed):
    rows = _random_rows(seed)
    security = shape(scoped_ttl())
    for user in ("u1", "u2"):
        assert _visible(security, rows, user) == _expected(rows, user), user


@pytest.mark.parametrize("seed", range(20))
def test_a_row_of_another_product_never_changes_what_a_user_sees(seed):
    rows = _random_rows(seed)
    security = shape(scoped_ttl())
    for user in ("u1", "u2"):
        assert _visible(security, rows, user) == _visible(security, _for_product(rows), user)


def test_the_harness_catches_a_filter_that_lost_the_condition():
    security = shape(scoped_ttl())
    body = table_filters(security)["dim_job"].replace(
        ",\n        'grant_StaffGrants'[data_product_code] IN { \"sales-360\" }", ""
    )
    assert body != table_filters(security)["dim_job"]
    ctx = dax_eval.Context("bob@example.test", "bob", {"dim_job": JOBS, "grant_StaffGrants": _ROWS})
    assert len(dax_eval.visible(body, "dim_job", ctx)) == len(JOBS)
    assert _expected(_ROWS, "bob") == set()


# --- the grant table itself -------------------------------------------------------------


@pytest.mark.parametrize(
    ("identity", "own"),
    [
        ("objectId", "( 'grant_StaffGrants'[user_reference] = USEROBJECTID () )"),
        (
            "upnOrObjectId",
            "( 'grant_StaffGrants'[user_reference] = USERPRINCIPALNAME ()"
            " || 'grant_StaffGrants'[user_reference] = USEROBJECTID () )",
        ),
    ],
)
def test_a_user_sees_only_their_own_rows_for_this_product(identity, own):
    """Hidden is not secured: with Build access a user would read their other products' rows."""
    security = shape(scoped_ttl(identity=identity))
    expected = f"{own} && 'grant_StaffGrants'[data_product_code] IN {{ \"sales-360\" }}"
    permissions = _role_permissions(security, table_filters(security))
    assert f"\ttablePermission grant_StaffGrants = {expected}" in permissions
    ctx = dax_eval.Context("anna@example.test", "anna", {"grant_StaffGrants": _ROWS})
    assert dax_eval.visible(expected, "grant_StaffGrants", ctx) == _ROWS[:1]


# --- a table left unscoped --------------------------------------------------------------


def _with_company_list(condition: str = "") -> str:
    companies = _COMPANY_PERMISSIONS.replace(
        "    kairos-ext:grantDimension [", f"    {condition}\n    kairos-ext:grantDimension ["
    )
    return scoped_ttl(
        policy_extra="    kairos-ext:grantTable tms:CompanyPermissions ;\n", tail=companies
    )


def test_a_grant_table_without_the_column_is_read_whole_and_warned_about():
    security = shape(_with_company_list())
    body = table_filters(security)["dim_job"]
    assert body.count("[data_product_code] IN") == 1  # StaffGrants only
    (advisory,) = check_security_coverage(security, TABLES, RELATIONSHIPS, ())
    assert advisory.code == "security.grant-table-unscoped"
    assert "permissions.CompanyPermissions has no grantConditionColumn" in advisory.message
    report = {item["table"]: item for item in security_report(security)["grant_tables"]}
    assert report["CompanyPermissions"]["condition_column"] is None
    assert report["StaffGrants"]["condition_column"] == "data_product_code"
    assert security_report(security)["grant_condition_values"] == ["sales-360"]


def test_every_grant_table_scoped_warns_about_nothing():
    security = shape(_with_company_list('kairos-ext:grantConditionColumn "product_code" ;'))
    assert check_security_coverage(security, TABLES, RELATIONSHIPS, ()) == ()
    body = table_filters(security)["dim_job"]
    # Each table is compared on its own column, with the policy's one set of values.
    assert "'grant_CompanyPermissions'[product_code] IN { \"sales-360\" }" in body
    assert "'grant_StaffGrants'[data_product_code] IN { \"sales-360\" }" in body


# --- one grant table, two products ------------------------------------------------------

_TWO_PRODUCTS = """@prefix tms: <https://example.test/security/tms#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

tms:SalesSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "sales-360" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:grantConditionValue "sales-360" ;
    kairos-ext:grantTable tms:CompanyPermissions .

tms:FinanceSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "finance" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:grantConditionValue "finance" ;
    kairos-ext:grantTable tms:CompanyPermissions .
""" + _COMPANY_PERMISSIONS.replace(
    "    kairos-ext:grantDimension [",
    '    kairos-ext:grantConditionColumn "data_product_code" ;\n    kairos-ext:grantDimension [',
)


def _products(text: str):
    graph = Graph()
    graph.parse(data=text, format="turtle")
    return normalize_product_policies(bind_security(graph, {}))


def test_two_products_share_one_grant_table_and_each_reads_its_own_rows():
    """The table is declared once; `security.duplicate-grant-table` is per policy."""
    products = _products(_TWO_PRODUCTS)
    assert products.findings == ()
    rows = [
        {"user_reference": "u", "data_product_code": "sales-360", "company_reference": "ACME BE"},
        {"user_reference": "u", "data_product_code": "finance", "company_reference": "ACME US"},
    ]
    shown = {}
    for product, policy in products.policies.items():
        security = shape_security(policy, TABLES, ALIASES)
        ctx = dax_eval.Context(
            "u@example.test", "u", {"dim_job": JOBS, "grant_CompanyPermissions": rows}
        )
        body = table_filters(security)["dim_job"]
        shown[product] = {row["job_no"] for row in dax_eval.visible(body, "dim_job", ctx)}
    assert shown == {"sales-360": {"J1", "J2", "J7"}, "finance": {"J3", "J4", "J5"}}


def test_a_product_that_shares_a_scoped_table_must_name_its_value():
    """The second product cannot link the table and read every product's rows by omission."""
    text = _TWO_PRODUCTS.replace('    kairos-ext:grantConditionValue "finance" ;\n', "")
    products = _products(text)
    assert set(products.policies) == {"sales-360"}
    (finding,) = products.findings
    assert (finding.product, finding.code) == ("finance", "security.invalid-grant-condition")


# --- the dbt source ---------------------------------------------------------------------


def _source_table(security) -> dict:
    (source,) = yaml.safe_load(grant_sources_yaml("tms", security, TABLES))["sources"]
    (table,) = source["tables"]
    return table


def test_the_generated_tests_judge_this_products_rows_only():
    value = '    kairos-ext:grantConditionValue "Sales-360", "it\'s" ;\n'
    table = _source_table(shape(scoped_ttl(value=value)))
    # Lowered on both sides: the model ignores case and a Fabric warehouse does not.
    where = "lower(data_product_code) in ('it''s', 'sales-360')"
    columns = {column["name"]: column["tests"] for column in table["columns"]}
    assert list(columns) == [
        "user_reference",
        "grant_id",
        "data_product_code",
        "branch_reference",
        "company_reference",
        "party_reference",
    ]
    assert columns["user_reference"][0] == {"not_null": {"config": {"where": where}}}
    assert columns["grant_id"] == [{"not_null": {"config": {"where": where}}}]
    warn = {"config": {"severity": "warn", "where": where}}
    assert columns["company_reference"][:3] == [
        {"not_null": warn},
        {"kairos_not_blank": warn},
        {"kairos_not_padded": warn},
    ]
    assert columns["company_reference"][3]["relationships"]["config"] == {
        "severity": "warn",
        "where": f"{where} and company_reference <> '*'",
    }
    # It reads Gold, not the grant table, so there is nothing of the product to keep.
    collision = columns["company_reference"][4]["kairos_case_collision"]
    assert collision["config"] == {"severity": "warn"}
    (unique,) = table["tests"]
    assert unique["dbt_utils.unique_combination_of_columns"]["config"] == warn["config"]


def test_the_condition_column_is_tested_on_every_row():
    table = _source_table(shape(scoped_ttl()))
    (column,) = [item for item in table["columns"] if item["name"] == "data_product_code"]
    warn = {"config": {"severity": "warn"}}
    assert column["tests"] == [
        {"not_null": warn},
        {"kairos_not_blank": warn},
        {"kairos_not_padded": warn},
        # No row for this product: a value misspelled in the policy closes it for everyone.
        {"kairos_condition_value_present": {"arguments": {"values": ["sales-360"]}, **warn}},
    ]


# --- end to end -------------------------------------------------------------------------

_HUB_POLICY = grants_hub.POLICY_TTL.replace(
    "    kairos-ext:grantTable sales:ClientGrants ;",
    '    kairos-ext:grantConditionValue "sales" ;\n    kairos-ext:grantTable sales:ClientGrants ;',
).replace(
    '    kairos-ext:grantIdColumn "grant_id" ;',
    '    kairos-ext:grantIdColumn "grant_id" ;\n'
    '    kairos-ext:grantConditionColumn "data_product_code" ;',
)


def test_the_hub_emits_the_condition_in_the_model_the_role_and_the_source(tmp_path: Path):
    hub = grants_hub.make_hub(tmp_path / "hub", policy_ttl=_HUB_POLICY)
    for arguments in (
        ("compile", "--all", "--emit", "--confirm-emit"),
        ("emit-gold", grants_hub.PRODUCT, "--confirm-emit"),
    ):
        with pytest.MonkeyPatch.context() as patch:
            patch.chdir(hub)
            patch.setenv("KAIROS_SKILL_CONTEXT", "1")
            result = CliRunner().invoke(cli, list(arguments))
        assert result.exit_code == 0, result.output
    root = publish_root(hub)
    definition = root / "powerbi" / "sales" / "Sales.SemanticModel" / "definition"
    table = (definition / "tables" / f"{grants_hub.MODEL_TABLE}.tmdl").read_text("utf-8")
    assert "\tcolumn data_product_code\n\t\tdataType: string\n\t\tisHidden\n" in table
    roles = (definition / "roles" / "security.tmdl").read_text(encoding="utf-8")
    filters = dax_eval.table_filters(roles, grants_hub.ROLE)
    condition = f"'{grants_hub.MODEL_TABLE}'[data_product_code] IN {{ \"sales\" }}"
    assert condition in filters[rls_hub.DIM_CLIENT]
    assert filters[grants_hub.MODEL_TABLE].endswith(f"&& {condition}")
    dbt = root / "medallion" / "dbt"
    source = (dbt / "models/gold/security/_sales_grants__sources.yml").read_text("utf-8")
    assert "where: lower(data_product_code) in ('sales')" in source
    macros = (dbt / "macros" / "kairos_security_tests.sql").read_text(encoding="utf-8")
    assert "macro test_kairos_condition_value_present(" in macros
    report = json.loads((root / "powerbi/sales/sales-gold-product.json").read_text("utf-8"))
    assert report["security"]["grant_condition_values"] == ["sales"]
    assert report["security"]["grant_tables"][0]["condition_column"] == "data_product_code"
