# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-265: a grant table is authored, checked, rendered and declared.

Policy-level tests over small authored policies: what binds and normalizes, every
``security.*`` code the grant form adds, the row filter (interpreted and compared with
the independent oracle in ``tests/rls_synthetic/grant_oracle``), the hidden table and
the dbt source. The end-to-end run through the CLI is ``test_gold_security_grants_hub``.
"""

from __future__ import annotations

import json
import random
from dataclasses import replace

import pytest
import yaml
from rdflib import Graph

from kairos_ontology.core.projections.dbt.gold_security.security_bind import (
    bind_security,
    misplaced_security_terms,
)
from kairos_ontology.core.projections.dbt.gold_security.security_coverage import (
    check_security_coverage,
    coverage_paths,
)
from kairos_ontology.core.projections.dbt.gold_security.security_normalize import (
    normalize_security,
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
from kairos_ontology.core.projections.dbt.gold_specs import (
    GoldColumnSpec,
    GoldContractError,
    GoldGrantLookupSpec,
    GoldGrantTargetSpec,
    GoldRelationshipSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from kairos_ontology.core.projections.dbt.policy_common import PolicyNormalizationError
from kairos_ontology.core.projections.dbt.policy_specs import (
    CanonicalTypeKind,
    CanonicalTypeSpec,
    GoldTableRole,
)
from tests.rls_synthetic import dax_eval, grant_oracle, oracle
from tests.rls_synthetic.fixtures import grant_list_spec
from tests.rls_synthetic.grant_oracle import Dimension, GrantPolicy

_HEADER = """@prefix tms: <https://example.test/security/tms#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .
"""

_DIMENSIONS = """
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:targetColumn "dim_job.company_code" ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:grantColumnType "integer" ;
        kairos-ext:grantWildcard "-1" ;
        kairos-ext:targetColumn "dim_job.branch_id" ] ,
      [ kairos-ext:grantColumn "party_reference" ;
        kairos-ext:targetColumn "dim_job.local_client", "dim_job.controlling_customer" ]"""

#: A second grant table with one dimension: a list of companies per user.
_COMPANY_PERMISSIONS = """
tms:CompanyPermissions a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "CompanyPermissions" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension [
        kairos-ext:grantColumn "company_reference" ;
        kairos-ext:targetColumn "dim_job.company_code" ] .
"""


def policy_ttl(
    *,
    dimensions: str = _DIMENSIONS,
    grant_id: str = 'kairos-ext:grantIdColumn "grant_id" ;',
    policy_extra: str = "",
    tail: str = "",
    identity: str = "objectId",
) -> str:
    return f"""{_HEADER}
tms:Security a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "tms" ;
    kairos-ext:identityExpression "{identity}" ;
{policy_extra}    kairos-ext:grantTable tms:StaffGrants .

tms:StaffGrants a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "StaffGrants" ;
    kairos-ext:grantUserColumn "user_reference" ;
    {grant_id}
    kairos-ext:grantDimension {dimensions} .
{tail}"""


def bind(text: str):
    graph = Graph()
    graph.parse(data=text, format="turtle")
    return bind_security(graph, {})


def normalize(text: str):
    (fact,) = bind(text)
    return normalize_security(fact)


def _column(name: str, kind=CanonicalTypeKind.STRING, role: str = "attribute") -> GoldColumnSpec:
    return GoldColumnSpec(
        source_name=name,
        name=name,
        canonical_type=CanonicalTypeSpec(kind),
        nullable=True,
        role=role,
        comment="",
        provenance=(),
    )


def _table(name: str, role: GoldTableRole, *columns: GoldColumnSpec) -> GoldTableSpec:
    return GoldTableSpec(
        resource_uri=f"urn:test#{name}",
        name=name,
        schema_name="gold",
        role=role,
        source_model=name,
        source_version="1.0.0",
        columns=columns,
        primary_key=f"{name}_sk",
    )


def _relationship(many: str, one: str, column: str = "") -> GoldRelationshipSpec:
    return GoldRelationshipSpec(
        name=f"{many}.{one}",
        source_table=many,
        source_column=column or f"{one}_sk",
        target_table=one,
        target_column=f"{one}_sk",
        cardinality="many-to-one",
        version_binding=None,
    )


TABLES = (
    _table(
        "dim_job",
        GoldTableRole.DIMENSION,
        _column("job_no"),
        _column("company_code"),
        _column("local_client"),
        _column("controlling_customer"),
        _column("branch_id", CanonicalTypeKind.INT32),
        _column("job_sk", role="surrogate-join-key"),
    ),
    _table("dim_company", GoldTableRole.DIMENSION, _column("company_code")),
    _table("fact_consignment", GoldTableRole.FACT, _column("job_no"), _column("mode")),
)
ALIASES = {table.name.casefold(): table for table in TABLES}
RELATIONSHIPS = (_relationship("fact_consignment", "dim_job"),)


def shape(text: str):
    return shape_security(normalize(text), TABLES, ALIASES)


def shape_codes(text: str) -> list[str]:
    with pytest.raises(GoldContractError) as raised:
        shape(text)
    return sorted({item.code for item in raised.value.findings})


# --- what is authored is what is read ---------------------------------------------------


def test_a_grant_table_binds_and_normalizes():
    policy = normalize(policy_ttl())
    (grant,) = policy.grant_tables
    assert (grant.schema, grant.table_name) == ("permissions", "StaffGrants")
    assert (grant.user_column, grant.grant_id_column) == ("user_reference", "grant_id")
    assert [(item.column, item.wildcard) for item in grant.dimensions] == [
        ("branch_reference", "-1"),
        ("company_reference", "*"),
        ("party_reference", "*"),
    ]
    assert grant.dimensions[2].targets[0].columns == (
        "dim_job.controlling_customer",
        "dim_job.local_client",
    )


def test_the_policy_wildcard_is_the_default_of_a_text_dimension():
    text = policy_ttl(policy_extra='    kairos-ext:grantWildcard "ALL" ;\n')
    grant = normalize(text).grant_tables[0]
    assert {item.column: item.wildcard for item in grant.dimensions} == {
        "branch_reference": "-1",
        "company_reference": "ALL",
        "party_reference": "ALL",
    }


def test_the_shaped_policy_is_stable_across_parses():
    """Dimensions are blank nodes, whose identifiers change on every parse."""
    assert normalize(policy_ttl()) == normalize(policy_ttl())
    assert table_filters(shape(policy_ttl())) == table_filters(shape(policy_ttl()))


def test_grant_terms_in_a_domain_file_are_refused_as_security():
    graph = Graph()
    graph.parse(data=policy_ttl(), format="turtle")
    found = misplaced_security_terms(graph)
    assert {"GrantTable", "grantDimension", "grantIdColumn", "grantTable"} <= set(found)


def test_a_policy_needs_a_grant_table():
    text = _HEADER + (
        'tms:Security a kairos-ext:SecurityPolicy ; kairos-ext:securesProduct "tms" ; '
        'kairos-ext:identityExpression "objectId" .'
    )
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(text)
    assert raised.value.code == "security.grant-table-missing"


# --- authoring errors, one code each ----------------------------------------------------

_ONE = '[ kairos-ext:grantColumn "{column}" ; {rest} ]'
_MODE_LOOKUP = _ONE.format(
    column="mode_reference",
    rest='kairos-ext:targetColumn "dim_job.job_no" ; '
    'kairos-ext:lookupTable "fact_consignment" ; '
    'kairos-ext:lookupKeyColumn "mode" ; kairos-ext:lookupReturnColumn "job_no"',
)
_COMPANY = _ONE.format(
    column="company_reference", rest='kairos-ext:targetColumn "dim_job.company_code"'
)


@pytest.mark.parametrize(
    ("change", "code", "says"),
    [
        (
            {"grant_id": 'kairos-ext:grantIdColumn "a", "b" ;'},
            "security.invalid-grant-table",
            "grantIdColumn",
        ),
        (
            {"grant_id": 'kairos-ext:grantIdColumn "user_reference" ;'},
            "security.invalid-grant-table",
            "must differ",
        ),
        (
            {"dimensions": '[ kairos-ext:targetColumn "dim_job.company_code" ]'},
            "security.invalid-grant-table",
            "grantColumn",
        ),
        (
            {
                "dimensions": _ONE.format(
                    column="grant_id", rest='kairos-ext:targetColumn "dim_job.company_code"'
                )
            },
            "security.invalid-grant-table",
            "twice",
        ),
        (
            {
                "dimensions": _ONE.format(
                    column="x", rest='kairos-ext:targetColumn "dim_job.company_code"'
                )
                + " , "
                + _ONE.format(column="X", rest='kairos-ext:targetColumn "dim_job.local_client"')
            },
            "security.invalid-grant-table",
            "twice",
        ),
        (
            {
                "dimensions": _COMPANY
                + " , "
                + _ONE.format(
                    column="branch_reference",
                    rest='kairos-ext:grantColumnType "integer" ; '
                    'kairos-ext:targetColumn "dim_job.branch_id"',
                )
            },
            "security.grant-wildcard-missing",
            "branch_reference",
        ),
        (
            {"dimensions": _ONE.format(column="x", rest='kairos-ext:targetColumn "company_code"')},
            "security.invalid-target",
            "Table.column",
        ),
        # A lookup is for a list. Beside another dimension it would be evaluated for every
        # row and every grant, so it is refused and the message says what to do instead.
        (
            {"dimensions": _MODE_LOOKUP + " , " + _COMPANY},
            "security.grant-lookup-with-other-dimensions",
            "Bring the value onto the table in Gold",
        ),
    ],
)
def test_a_malformed_grant_table_is_refused(change, code, says):
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(policy_ttl(**change))
    assert raised.value.code == code
    assert says in str(raised.value)


def test_a_grant_table_without_dimensions_is_refused():
    text = policy_ttl().split("    kairos-ext:grantDimension")[0].rstrip().rstrip(";") + " .\n"
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(text)
    assert raised.value.code == "security.grant-dimension-missing"


def test_one_warehouse_table_is_declared_once():
    clash = _COMPANY_PERMISSIONS.replace('"CompanyPermissions"', '"StaffGrants"')
    text = policy_ttl(
        policy_extra="    kairos-ext:grantTable tms:CompanyPermissions ;\n", tail=clash
    )
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(text)
    assert raised.value.code == "security.duplicate-grant-table"
    assert "declared twice" in str(raised.value)


@pytest.mark.parametrize(
    ("dimensions", "code"),
    [
        # a grant is matched on one row: every dimension on the same table
        (
            _DIMENSIONS
            + " ,\n      "
            + _ONE.format(
                column="other", rest='kairos-ext:targetColumn "dim_company.company_code"'
            ),
            "security.grant-dimension-table-mismatch",
        ),
        # dimensions obey the rules of any target
        (
            _ONE.format(column="x", rest='kairos-ext:targetColumn "dim_job.no_such_column"'),
            "security.unknown-target-column",
        ),
        (
            _ONE.format(column="x", rest='kairos-ext:targetColumn "dim_job.job_sk"'),
            "security.surrogate-target",
        ),
        (
            _ONE.format(column="x", rest='kairos-ext:targetColumn "dim_job.branch_id"'),
            "security.key-type-mismatch",
        ),
    ],
)
def test_a_grant_table_that_does_not_fit_the_product_is_refused(dimensions, code):
    assert shape_codes(policy_ttl(dimensions=dimensions)) == [code]


def test_a_grant_table_and_a_gold_table_cannot_share_a_model_name():
    tables = (*TABLES, _table("grant_StaffGrants", GoldTableRole.DIMENSION, _column("x")))
    with pytest.raises(GoldContractError) as raised:
        shape_security(normalize(policy_ttl()), tables, ALIASES)
    assert [item.code for item in raised.value.findings] == ["security.grant-name-collision"]


# --- coverage ---------------------------------------------------------------------------


def test_a_grant_table_must_reach_every_fact():
    security = shape(policy_ttl())
    assert check_security_coverage(security, TABLES, RELATIONSHIPS, ()) == ()
    assert coverage_paths(security, TABLES, RELATIONSHIPS) == (
        ("fact_consignment", "grant_StaffGrants", ("dim_job", "fact_consignment")),
    )
    with pytest.raises(GoldContractError) as raised:
        check_security_coverage(security, TABLES, (), ())
    (finding,) = raised.value.findings
    assert finding.code == "security.uncovered-table"
    assert "grant table permissions.StaffGrants" in str(finding)


def test_a_protected_dimension_conflicts_with_a_dimension_over_several_columns():
    party = _table("dim_party", GoldTableRole.DIMENSION, _column("party_code"))
    tables = (*TABLES, party)
    aliases = {table.name.casefold(): table for table in tables}
    party_permissions = _COMPANY_PERMISSIONS.replace("Company", "Party").replace(
        "dim_job.company_code", "dim_party.party_code"
    )
    text = policy_ttl(
        policy_extra=(
            "    kairos-ext:grantTable tms:PartyPermissions ;\n"
            '    kairos-ext:securityProtectedTable "dim_party" ;\n'
        ),
        tail=party_permissions.replace("company_reference", "party_reference"),
    )
    security = shape_security(normalize(text), tables, aliases)
    relationships = (
        *RELATIONSHIPS,
        _relationship("dim_job", "dim_party", "local_client"),
    )
    with pytest.raises(GoldContractError) as raised:
        check_security_coverage(security, tables, relationships, ())
    assert "security.protected-dimension-conflict" in {item.code for item in raised.value.findings}


# --- the row filter ---------------------------------------------------------------------

POLICY = GrantPolicy(
    identity="objectId",
    user_column="user_reference",
    dimensions=(
        Dimension("company_reference", ("company_code",)),
        Dimension("branch_reference", ("branch_id",), wildcard=-1),
        Dimension("party_reference", ("local_client", "controlling_customer")),
    ),
)

_JOB = ("job_no", "company_code", "branch_id", "local_client", "controlling_customer")
JOBS = [
    dict(zip(_JOB, item))
    for item in (
        ("J1", "ACME BE", 10, "P1", "P2"),
        ("J2", "ACME BE", 20, "P3", None),
        ("J3", "ACME US", 30, "P1", "CUSTOMER X"),
        ("J4", "ACME US", 40, "CUSTOMER X", "P4"),
        ("J5", "ACME US", 30, "P5", "P6"),
        ("J6", "ACME FR", 10, "P7", "P8"),
        ("J7", "acme be", 0, "", "P2"),  # case, zero and blank variants of real values
        ("J8", None, None, None, None),
    )
]


def _grant(user, **values) -> dict:
    row = {
        "user_reference": user,
        "company_reference": "*",
        "branch_reference": -1,
        "party_reference": "*",
    }
    row.update(values)
    return row


GRANTS = [
    # anna: everything of ACME BE, and branch 30 of ACME US
    _grant("anna", company_reference="ACME BE"),
    _grant("anna", company_reference="ACME US", branch_reference=30),
    # bob: CUSTOMER X jobs of ACME US (either party column), and everything of ACME FR
    _grant("bob", company_reference="ACME US", party_reference="CUSTOMER X"),
    _grant("bob", company_reference="ACME FR"),
    _grant("carl"),  # the wildcard everywhere
    # a blank is not "any", and matches no blank or zero column either
    _grant("eve", company_reference="ACME BE", party_reference=""),
    _grant("eve", company_reference="ACME BE", party_reference="  "),
    _grant("eve", company_reference="ACME BE", branch_reference=None),
    _grant("eve", company_reference=None),
    _grant("fay", company_reference="Acme be"),  # case-insensitive, like the engine
    _grant("gus", company_reference="NO SUCH COMPANY"),
    _grant(None, company_reference="ACME BE"),
    _grant("hal", branch_reference=0),  # a real zero, not a blank
]


def _visible(security, grants, jobs, user: str) -> set[str]:
    filters = table_filters(security)
    ctx = dax_eval.Context(
        upn=f"{user}@example.test",
        object_id=user,
        tables={"dim_job": jobs, "grant_StaffGrants": grants},
    )
    return {row["job_no"] for row in dax_eval.visible(filters["dim_job"], "dim_job", ctx)}


def _expected(grants, jobs, user: str, policy: GrantPolicy = POLICY) -> set[str]:
    shown = grant_oracle.visible(policy, grants, jobs, f"{user}@example.test", user)
    return {row["job_no"] for row in shown}


@pytest.mark.parametrize(
    ("user", "jobs"),
    [
        ("anna", {"J1", "J2", "J3", "J5", "J7"}),  # not J4: ACME US, but branch 40
        ("bob", {"J3", "J4", "J6"}),  # not J5: ACME US without CUSTOMER X
        ("carl", {"J1", "J2", "J3", "J4", "J5", "J6", "J7", "J8"}),
        ("dora", set()),
        ("eve", set()),
        ("fay", {"J1", "J2", "J7"}),
        ("gus", set()),
        ("hal", {"J7"}),
    ],
)
def test_the_row_filter_shows_what_the_grants_give(user, jobs):
    security = shape(policy_ttl())
    assert _visible(security, GRANTS, JOBS, user) == jobs
    assert _expected(GRANTS, JOBS, user) == jobs


def test_a_user_sees_only_their_own_grants():
    """Hidden is not secured: the role filters the grant table to the user's own rows."""
    security = shape(policy_ttl())
    own_rows = "'grant_StaffGrants'[user_reference] = USEROBJECTID ()"
    permissions = _role_permissions(security, table_filters(security))
    assert f"\ttablePermission grant_StaffGrants = {own_rows}" in permissions
    ctx = dax_eval.Context("anna@example.test", "anna", {"grant_StaffGrants": GRANTS})
    assert dax_eval.visible(own_rows, "grant_StaffGrants", ctx) == GRANTS[:2]


def test_the_filter_text_is_the_reviewed_shape():
    """The exact DAX: a change here is a change to what every hub with grants ships."""
    assert table_filters(shape(policy_ttl()))["dim_job"] == "\n".join(
        [
            "VAR __grants_1 =",
            "    CALCULATETABLE (",
            "        'grant_StaffGrants',",
            "        'grant_StaffGrants'[user_reference] = USEROBJECTID ()",
            "    )",
            "RETURN",
            "    NOT ISEMPTY (",
            "            FILTER (",
            "                __grants_1,",
            "                ( 'grant_StaffGrants'[branch_reference] == -1"
            " || ( NOT ISBLANK ( 'grant_StaffGrants'[branch_reference] )"
            " && ( 'grant_StaffGrants'[branch_reference] == 'dim_job'[branch_id] ) ) )",
            "                    && ( 'grant_StaffGrants'[company_reference] == \"*\""
            " || ( TRIM ( 'grant_StaffGrants'[company_reference] ) <> \"\""
            " && ( 'grant_StaffGrants'[company_reference] == 'dim_job'[company_code] ) ) )",
            "                    && ( 'grant_StaffGrants'[party_reference] == \"*\""
            " || ( TRIM ( 'grant_StaffGrants'[party_reference] ) <> \"\""
            " && ( 'grant_StaffGrants'[party_reference]"
            " == 'dim_job'[controlling_customer]"
            " || 'grant_StaffGrants'[party_reference] == 'dim_job'[local_client] ) ) )",
            "            )",
            "        )",
        ]
    )


def test_grant_tables_are_anded():
    text = policy_ttl(
        policy_extra="    kairos-ext:grantTable tms:CompanyPermissions ;\n",
        tail=_COMPANY_PERMISSIONS,
    )
    security = shape(text)
    body = table_filters(security)["dim_job"]
    assert "VAR __allowed_1 =" in body and "VAR __grants_1 =" in body
    ctx = dax_eval.Context(
        upn="anna@example.test",
        object_id="anna",
        tables={
            "dim_job": JOBS[:-1],  # the entitlement interpreter reads text keys only
            "grant_StaffGrants": GRANTS,
            "grant_CompanyPermissions": [
                {"user_reference": "anna", "company_reference": "ACME US"}
            ],
        },
    )
    shown = {row["job_no"] for row in dax_eval.visible(body, "dim_job", ctx)}
    assert shown == {"J3", "J5"}  # anna's grants, narrowed to ACME US


def test_the_harness_catches_a_filter_without_the_blank_guard():
    """Without the guard a blank grant value equals a blank column: eve would see J7."""
    security = shape(policy_ttl())
    body = table_filters(security)["dim_job"].replace(
        "TRIM ( 'grant_StaffGrants'[party_reference] ) <> \"\" && ", ""
    )
    assert body != table_filters(security)["dim_job"]
    ctx = dax_eval.Context(
        "eve@example.test", "eve", {"dim_job": JOBS, "grant_StaffGrants": GRANTS}
    )
    leaked = {row["job_no"] for row in dax_eval.visible(body, "dim_job", ctx)}
    assert leaked == {"J7"}
    assert _expected(GRANTS, JOBS, "eve") == set()


def test_the_harness_catches_a_filter_written_with_the_loose_equals():
    """With ``=`` a blank equals zero: hal's grant for branch 0 would show J8 (no branch)."""
    security = shape(policy_ttl())
    body = table_filters(security)["dim_job"].replace(" == ", " = ")
    ctx = dax_eval.Context(
        "hal@example.test", "hal", {"dim_job": JOBS, "grant_StaffGrants": GRANTS}
    )
    leaked = {row["job_no"] for row in dax_eval.visible(body, "dim_job", ctx)}
    assert leaked == {"J7", "J8"}
    assert _expected(GRANTS, JOBS, "hal") == {"J7"}


def _random_case(seed: int):
    rng = random.Random(seed)
    companies = ["ACME BE", "ACME US", "acme be", None]
    parties = ["P1", "P2", "CUSTOMER X", "", None]
    branches = [0, 10, 20, None]
    jobs = [
        dict(
            zip(
                _JOB,
                (
                    f"J{index}",
                    rng.choice(companies),
                    rng.choice(branches),
                    rng.choice(parties),
                    rng.choice(parties),
                ),
            )
        )
        for index in range(rng.randint(1, 25))
    ]

    def pick(values, wildcard, blanks):
        roll = rng.random()
        if roll < 0.5:
            return wildcard
        if roll < 0.6:
            return rng.choice(blanks)
        return rng.choice(values)

    grants = [
        _grant(
            rng.choice(["u1", "u2", "u3"]),
            company_reference=pick(["ACME BE", "ACME US", "Acme Be"], "*", (None, "", " ")),
            branch_reference=pick([0, 10, 20], -1, (None,)),
            party_reference=pick(["P1", "P2", "customer x"], "*", (None, "", " ")),
        )
        for _ in range(rng.randint(0, 10))
    ]
    return grants, jobs


@pytest.mark.parametrize("seed", range(60))
def test_random_grants_match_the_oracle(seed):
    grants, jobs = _random_case(seed)
    security = shape(policy_ttl())
    for user in ("u1", "u2", "u3"):
        assert _visible(security, grants, jobs, user) == _expected(grants, jobs, user), user


@pytest.mark.parametrize("seed", range(20))
def test_removing_a_grant_never_widens_visibility(seed):
    grants, jobs = _random_case(seed)
    security = shape(policy_ttl())
    for user in ("u1", "u2", "u3"):
        before = _visible(security, grants, jobs, user)
        for index in range(len(grants)):
            fewer = grants[:index] + grants[index + 1 :]
            assert _visible(security, fewer, jobs, user) <= before


# --- one dimension: a plain list --------------------------------------------------------

_COMPANY_ONLY = '[ kairos-ext:grantColumn "company_reference" ; ' + (
    'kairos-ext:targetColumn "dim_job.company_code" ]'
)
_BRANCH_ONLY = (
    '[ kairos-ext:grantColumn "branch_reference" ; kairos-ext:grantColumnType "integer" ; '
    'kairos-ext:grantWildcard "-1" ; kairos-ext:targetColumn "dim_job.branch_id" ]'
)
_PARTY_ONLY = '[ kairos-ext:grantColumn "party_reference" ; ' + (
    'kairos-ext:targetColumn "dim_job.local_client", "dim_job.controlling_customer" ]'
)


def test_a_one_dimension_grant_table_gets_the_set_based_filter():
    """A list of values per user: read once, tested with IN, blanks dropped."""
    security = shape(policy_ttl(dimensions=_COMPANY_ONLY, grant_id=""))
    assert table_filters(security)["dim_job"] == "\n".join(
        [
            "VAR __allowed_1 =",
            "    CALCULATETABLE (",
            "        VALUES ( 'grant_StaffGrants'[company_reference] ),",
            "        'grant_StaffGrants'[user_reference] = USEROBJECTID (),",
            "        TRIM ( 'grant_StaffGrants'[company_reference] ) <> \"\"",
            "    )",
            "RETURN",
            '    ( "*" IN __allowed_1',
            "        || 'dim_job'[company_code] IN __allowed_1 )",
        ]
    )


@pytest.mark.parametrize(
    ("dimensions", "dimension", "values"),
    [
        (
            _COMPANY_ONLY,
            Dimension("company_reference", ("company_code",)),
            ["ACME BE", "Acme us", "*", "", " ", None, "NO SUCH"],
        ),
        (
            _BRANCH_ONLY,
            Dimension("branch_reference", ("branch_id",), wildcard=-1),
            [0, 10, 30, -1, None, 99],
        ),
        (
            _PARTY_ONLY,
            Dimension("party_reference", ("local_client", "controlling_customer")),
            ["P1", "customer x", "*", "", None],
        ),
    ],
)
def test_a_one_dimension_grant_table_matches_the_oracle(dimensions, dimension, values):
    """Every single value, and every pair of values, as one user's list."""
    security = shape(policy_ttl(dimensions=dimensions, grant_id=""))
    policy = GrantPolicy("objectId", "user_reference", (dimension,))
    lists = [[value] for value in values]
    lists += [[first, second] for first in values for second in values]
    for granted in lists:
        grants = [{"user_reference": "u", dimension.column: value} for value in granted]
        shown = _visible(security, grants, JOBS, "u")
        assert shown == _expected(grants, JOBS, "u", policy), granted


def test_the_harness_catches_a_list_that_keeps_its_blank_values():
    """Without the filter a blank in the list matches every job whose company is blank."""
    security = shape(policy_ttl(dimensions=_COMPANY_ONLY, grant_id=""))
    body = table_filters(security)["dim_job"].replace(
        ",\n        TRIM ( 'grant_StaffGrants'[company_reference] ) <> \"\"", ""
    )
    assert body != table_filters(security)["dim_job"]
    grants = [{"user_reference": "u", "company_reference": None}]
    ctx = dax_eval.Context("u@example.test", "u", {"dim_job": JOBS, "grant_StaffGrants": grants})
    assert {row["job_no"] for row in dax_eval.visible(body, "dim_job", ctx)} == {"J8"}
    assert _visible(security, grants, JOBS, "u") == set()


def test_a_grant_table_without_a_grant_id_is_tested_for_duplicate_rows():
    security = shape(policy_ttl(grant_id=""))
    assert security.grant_tables[0].grant_id_column == ""
    (source,) = yaml.safe_load(grant_sources_yaml("tms", security, TABLES))["sources"]
    (table,) = source["tables"]
    assert [column["name"] for column in table["columns"]] == [
        "user_reference",
        "branch_reference",
        "company_reference",
        "party_reference",
    ]
    (unique,) = table["tests"]
    assert unique["dbt_utils.unique_combination_of_columns"]["arguments"] == {
        "combination_of_columns": [
            "user_reference",
            "branch_reference",
            "company_reference",
            "party_reference",
        ]
    }
    assert security_report(security)["grant_tables"][0]["grant_id_column"] is None


# --- a list may look its values up; a grant with several conditions may not -------------

CONSIGNMENTS = [
    {"job_no": "J1", "mode": "ROAD"},
    {"job_no": "J1", "mode": "RAIL"},
    {"job_no": "J3", "mode": "Rail"},
    {"job_no": "J5", "mode": "SEA"},
    {"job_no": "J9", "mode": "ROAD"},  # a job the product does not have
]
_MODE_POLICY = GrantPolicy(
    "objectId",
    "user_reference",
    (
        Dimension(
            "mode_reference",
            ("job_no",),
            lookup=oracle.Lookup("fact_consignment", "mode", "job_no"),
        ),
    ),
)


def test_a_list_may_look_its_values_up():
    """The looked-up list is the set-based lookup of DD-263, with blanks dropped."""
    security = shape(policy_ttl(dimensions=_MODE_LOOKUP, grant_id=""))
    assert table_filters(security)["dim_job"] == "\n".join(
        [
            "VAR __allowed_1 =",
            "    CALCULATETABLE (",
            "        VALUES ( 'grant_StaffGrants'[mode_reference] ),",
            "        'grant_StaffGrants'[user_reference] = USEROBJECTID (),",
            "        TRIM ( 'grant_StaffGrants'[mode_reference] ) <> \"\"",
            "    )",
            "VAR __reached_1 =",
            "    CALCULATETABLE (",
            "        VALUES ( 'security_lookup_fact_consignment'[job_no] ),",
            "        TREATAS ( __allowed_1, 'security_lookup_fact_consignment'[mode] )",
            "    )",
            "RETURN",
            '    ( "*" IN __allowed_1',
            "        || 'dim_job'[job_no] IN __reached_1 )",
        ]
    )
    report = security_report(security)["grant_tables"][0]
    assert report["dimensions"][0]["targets"][0]["lookup"]["table"] == "fact_consignment"
    (source,) = yaml.safe_load(grant_sources_yaml("tms", security, TABLES))["sources"]
    tests = source["tables"][0]["columns"][1]["tests"]
    # Compared with the lookup's key column; no relationships test, as for any lookup.
    assert [list(test)[0] for test in tests] == [
        "not_null",
        "kairos_not_blank",
        "kairos_not_padded",
        "kairos_case_collision",
    ]
    assert tests[3]["kairos_case_collision"]["arguments"] == {
        "to": "ref('fact_consignment')",
        "field": "mode",
    }


def _shared_copy(*lists) -> GoldSecuritySpec:
    """Lists that all read ``security_lookup_link``: ``(name, key, condition, type)``."""
    return GoldSecuritySpec(
        resource_uri="urn:test#S",
        identity_expression="objectId",
        grant_tables=tuple(
            grant_list_spec(
                name,
                *(
                    GoldGrantTargetSpec(
                        table,
                        ("job_no",),
                        GoldGrantLookupSpec(
                            "link", key, "job_no", "role" if roles else "", tuple(roles)
                        ),
                    )
                    for table in ("dim_job", "fact_claim")
                ),
                tmdl_type=kind,
                wildcard="" if kind == "int64" else "*",
            )
            for name, key, roles, kind in lists
        ),
    )


_LINKS = [
    {"job_no": "J1", "party": "ACME", "staff": 0, "role": "CONSIGNEE"},
    {"job_no": "J2", "party": "ACME", "staff": 7, "role": "SHIPPER"},
    {"job_no": "J3", "party": "OTHER", "staff": 7, "role": "SHIPPER"},
    {"job_no": "J4", "party": "OTHER", "staff": None, "role": "CONSIGNEE"},
]


@pytest.mark.parametrize(
    ("parties", "staff", "copy", "jobs"),
    [
        (["ACME"], [7], ["J1", "J2", "J3"], set()),  # party reaches J1 only, staff J2 and J3
        (["OTHER"], [0], ["J1", "J4"], set()),
        (["ACME"], [0], ["J1"], {"J1"}),
        (["*"], [7], ["J2", "J3"], {"J2", "J3"}),  # the wildcard opens no lookup row
        (["*"], [], [], set()),
        ([], [None], [], set()),  # a blank grant does not match the blank staff of J4
    ],
)
def test_two_lists_sharing_a_lookup_copy_each_keep_their_rows(parties, staff, copy, jobs):
    """#1200: the copy's filter is the OR of its readers, each with its own key,
    condition and type. It never takes a row from a lookup, and adds none beyond them."""
    security = _shared_copy(
        ("Parties", "party", ("CONSIGNEE",), "string"), ("Staff", "staff", (), "int64")
    )
    (body,) = lookup_filters(security).values()
    # Two targets read the copy in the same way: one term per reader, not per target.
    assert body.count("[party] IN") == body.count("[staff] IN") == 1
    ctx = dax_eval.Context(
        "u@example.test",
        "u",
        {
            "link": _LINKS,
            "dim_job": [{"job_no": f"J{n}"} for n in range(1, 5)],
            "grant_Parties": [{"user_reference": "u", "key_reference": v} for v in parties],
            "grant_Staff": [{"user_reference": "u", "key_reference": v} for v in staff],
        },
        lookup_filters(security),
    )
    seen = dax_eval.visible(body, "security_lookup_link", ctx)
    assert [row["job_no"] for row in seen] == copy
    shown = dax_eval.visible(table_filters(security)["dim_job"], "dim_job", ctx)
    assert {row["job_no"] for row in shown} == jobs


def test_a_lookup_copy_is_filtered_in_the_role_and_listed_in_the_report():
    security = shape(policy_ttl(dimensions=_MODE_LOOKUP, grant_id=""))
    copy = "security_lookup_fact_consignment"
    assert lookup_filters(security) == {
        copy: "\n".join(
            [
                "VAR __allowed_1 =",
                "    CALCULATETABLE (",
                "        VALUES ( 'grant_StaffGrants'[mode_reference] ),",
                "        'grant_StaffGrants'[user_reference] = USEROBJECTID (),",
                "        TRIM ( 'grant_StaffGrants'[mode_reference] ) <> \"\"",
                "    )",
                "RETURN",
                f"    '{copy}'[mode] IN __allowed_1",
            ]
        )
    }
    assert f"\ttablePermission {copy} = ```" in _role_permissions(
        security, table_filters(security)
    )
    report = security_report(security)
    assert report["filtered_lookups"] == [copy]
    assert copy not in report["filtered_tables"]


@pytest.mark.parametrize(
    ("modes", "jobs"),
    [
        (["ROAD"], {"J1"}),
        (["rail"], {"J1", "J3"}),  # case-insensitive, like the engine
        (["SEA", "ROAD"], {"J1", "J5"}),
        (["*"], {"J1", "J2", "J3", "J4", "J5", "J6", "J7"}),
        (["", None, " "], set()),
        (["AIR"], set()),
    ],
)
def test_a_looked_up_list_matches_the_oracle(modes, jobs):
    security = shape(policy_ttl(dimensions=_MODE_LOOKUP, grant_id=""))
    grants = [{"user_reference": "u", "mode_reference": mode} for mode in modes]
    rows = JOBS[:-1]  # the lookup interpreter reads text keys only
    ctx = dax_eval.Context(
        "u@example.test",
        "u",
        {"dim_job": rows, "fact_consignment": CONSIGNMENTS, "grant_StaffGrants": grants},
        lookup_filters(security),
    )
    shown = dax_eval.visible(table_filters(security)["dim_job"], "dim_job", ctx)
    assert {row["job_no"] for row in shown} == jobs
    expected = grant_oracle.visible(
        _MODE_POLICY, grants, rows, "u@example.test", "u", {"fact_consignment": CONSIGNMENTS}
    )
    assert {row["job_no"] for row in expected} == jobs


def test_a_lookup_beside_another_dimension_says_what_to_do_instead():
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(policy_ttl(dimensions=_MODE_LOOKUP + " , " + _COMPANY))
    message = str(raised.value)
    assert raised.value.code == "security.grant-lookup-with-other-dimensions"
    assert "'mode_reference'" in message
    assert "a grant table of its own" in message and "ANDed" in message


# --- one grant table, several filtered tables -------------------------------------------

_CLAIM = _table(
    "fact_claim",
    GoldTableRole.FACT,
    _column("claim_no"),
    _column("job_company"),
    _column("job_branch", CanonicalTypeKind.INT32),
    _column("claimant"),
)
TABLES_WITH_CLAIM = (*TABLES, _CLAIM)
ALIASES_WITH_CLAIM = {table.name.casefold(): table for table in TABLES_WITH_CLAIM}

_TWO_TABLES = """
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "dim_job.company_code" ] ,
                               [ kairos-ext:targetColumn "fact_claim.job_company" ] ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:grantColumnType "integer" ;
        kairos-ext:grantWildcard "-1" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "dim_job.branch_id" ] ,
                               [ kairos-ext:targetColumn "fact_claim.job_branch" ] ]"""

CLAIMS = [
    {"claim_no": "C1", "job_company": "ACME BE", "job_branch": 10, "claimant": "P1"},
    {"claim_no": "C2", "job_company": "ACME US", "job_branch": 30, "claimant": "P1"},
    {"claim_no": "C3", "job_company": "ACME US", "job_branch": 40, "claimant": "P2"},
    {"claim_no": "C4", "job_company": None, "job_branch": None, "claimant": None},
]


def _shape_with_claim(text: str):
    return shape_security(normalize(text), TABLES_WITH_CLAIM, ALIASES_WITH_CLAIM)


def test_one_grant_table_can_filter_several_tables():
    """A claim carries the job's company and branch: the same grants filter both tables."""
    security = _shape_with_claim(policy_ttl(dimensions=_TWO_TABLES))
    (grant,) = security.grant_tables
    assert grant.target_tables == ("dim_job", "fact_claim")
    filters = table_filters(security)
    assert set(filters) == {"dim_job", "fact_claim"}
    assert "'dim_job'[company_code]" in filters["dim_job"]
    assert "'fact_claim'[job_company]" in filters["fact_claim"]
    assert "'dim_job'" not in filters["fact_claim"]
    # anna: all of ACME BE, and branch 30 of ACME US
    tables = {"dim_job": JOBS, "fact_claim": CLAIMS, "grant_StaffGrants": GRANTS[:2]}
    ctx = dax_eval.Context("anna@example.test", "anna", tables)
    jobs = dax_eval.visible(filters["dim_job"], "dim_job", ctx)
    claims = dax_eval.visible(filters["fact_claim"], "fact_claim", ctx)
    assert {row["job_no"] for row in jobs} == {"J1", "J2", "J3", "J5", "J7"}
    assert {row["claim_no"] for row in claims} == {"C1", "C2"}
    claim_policy = GrantPolicy(
        "objectId",
        "user_reference",
        (
            Dimension("company_reference", ("job_company",)),
            Dimension("branch_reference", ("job_branch",), wildcard=-1),
        ),
    )
    expected = grant_oracle.visible(claim_policy, GRANTS[:2], CLAIMS, "", "anna")
    assert {row["claim_no"] for row in expected} == {"C1", "C2"}
    # Coverage is seeded from every table the grant table filters.
    assert check_security_coverage(security, TABLES_WITH_CLAIM, RELATIONSHIPS, ()) == ()
    report = security_report(security)["grant_tables"][0]
    assert report["target_tables"] == ["dim_job", "fact_claim"]
    assert [target["table"] for target in report["dimensions"][0]["targets"]] == [
        "dim_job",
        "fact_claim",
    ]


def test_a_list_can_filter_several_tables():
    dimensions = (
        '[ kairos-ext:grantColumn "company_reference" ; kairos-ext:grantTarget '
        '[ kairos-ext:targetColumn "dim_job.company_code" ] , '
        '[ kairos-ext:targetColumn "fact_claim.job_company" ] ]'
    )
    security = _shape_with_claim(policy_ttl(dimensions=dimensions, grant_id=""))
    filters = table_filters(security)
    assert "'dim_job'[company_code] IN __allowed_1" in filters["dim_job"]
    assert "'fact_claim'[job_company] IN __allowed_1" in filters["fact_claim"]


@pytest.mark.parametrize(
    ("dimensions", "code", "says"),
    [
        # one dimension is on both tables, the other on the job table only
        (
            '[ kairos-ext:grantColumn "company_reference" ; kairos-ext:grantTarget '
            '[ kairos-ext:targetColumn "dim_job.company_code" ] , '
            '[ kairos-ext:targetColumn "fact_claim.job_company" ] ] , '
            '[ kairos-ext:grantColumn "party_reference" ; '
            'kairos-ext:targetColumn "dim_job.local_client" ]',
            "security.grant-dimension-table-mismatch",
            "company_reference: dim_job, fact_claim; party_reference: dim_job",
        ),
        # a target on the dimension and grantTarget nodes
        (
            '[ kairos-ext:grantColumn "company_reference" ; '
            'kairos-ext:targetColumn "dim_job.company_code" ; kairos-ext:grantTarget '
            '[ kairos-ext:targetColumn "fact_claim.job_company" ] ]',
            "security.invalid-grant-table",
            "not both",
        ),
        # the same table in two targets
        (
            '[ kairos-ext:grantColumn "party_reference" ; kairos-ext:grantTarget '
            '[ kairos-ext:targetColumn "dim_job.local_client" ] , '
            '[ kairos-ext:targetColumn "dim_job.controlling_customer" ] ]',
            "security.invalid-target",
            "targets one table twice",
        ),
    ],
)
def test_several_tables_must_be_declared_consistently(dimensions, code, says):
    with pytest.raises((PolicyNormalizationError, GoldContractError)) as raised:
        _shape_with_claim(policy_ttl(dimensions=dimensions, grant_id=""))
    error = raised.value
    codes = [item.code for item in getattr(error, "findings", ())] or [error.code]
    assert codes == [code]
    assert says in str(error)


# --- a dimension that does not apply to one table (#1197) -------------------------------

_PARTY_REASON = "a claim records no party"

#: Company and branch are on jobs and claims; a claim has no party, so the party
#: dimension is not matched on claims.
_PARTIAL = f"""
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "dim_job.company_code" ] ,
                               [ kairos-ext:targetColumn "fact_claim.job_company" ] ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:grantColumnType "integer" ;
        kairos-ext:grantWildcard "-1" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "dim_job.branch_id" ] ,
                               [ kairos-ext:targetColumn "fact_claim.job_branch" ] ] ,
      [ kairos-ext:grantColumn "party_reference" ;
        kairos-ext:targetColumn "dim_job.local_client", "dim_job.controlling_customer" ;
        kairos-ext:grantNotApplicable "fact_claim: {_PARTY_REASON}" ]"""

#: The claim table as the oracle reads it; the party columns are never read there.
_CLAIM_POLICY = GrantPolicy(
    "objectId",
    "user_reference",
    (
        Dimension("company_reference", ("job_company",)),
        Dimension("branch_reference", ("job_branch",), wildcard=-1),
        Dimension("party_reference", ()),
    ),
)


def _partial():
    return _shape_with_claim(policy_ttl(dimensions=_PARTIAL))


def _visible_claims(security, grants, claims, user: str) -> set[str]:
    filters = table_filters(security)
    ctx = dax_eval.Context(
        upn=f"{user}@example.test",
        object_id=user,
        tables={"fact_claim": claims, "grant_StaffGrants": grants},
    )
    return {row["claim_no"] for row in dax_eval.visible(filters["fact_claim"], "fact_claim", ctx)}


def _expected_claims(grants, claims, user: str) -> set[str]:
    policy, rows = grant_oracle.projected(_CLAIM_POLICY, grants, ("party_reference",))
    shown = grant_oracle.visible(policy, rows, claims, f"{user}@example.test", user)
    return {row["claim_no"] for row in shown}


def test_a_dimension_can_be_declared_not_applicable_on_one_table():
    security = _partial()
    (grant,) = security.grant_tables
    assert grant.target_tables == ("dim_job", "fact_claim")
    party = next(item for item in grant.dimensions if item.column == "party_reference")
    assert party.not_applicable == (("fact_claim", _PARTY_REASON),)
    assert party.applies_on("dim_job") and not party.applies_on("fact_claim")
    # The claim is filtered on company and branch, and coverage counts it as reached.
    assert check_security_coverage(security, TABLES_WITH_CLAIM, RELATIONSHIPS, ()) == ()
    filters = table_filters(security)
    claim = filters["fact_claim"]
    assert "'fact_claim'[job_company]" in claim and "'fact_claim'[job_branch]" in claim
    # Party is not compared on claims, but a blank party is still a broken grant.
    assert "'grant_StaffGrants'[party_reference] ==" not in claim
    assert "TRIM ( 'grant_StaffGrants'[party_reference] ) <> \"\"" in claim
    # Jobs are filtered exactly as without the declaration.
    assert filters["dim_job"] == table_filters(shape(policy_ttl()))["dim_job"]


@pytest.mark.parametrize(
    ("user", "claims"),
    [
        ("anna", {"C1", "C2"}),  # all of ACME BE, and branch 30 of ACME US
        # ACME US with CUSTOMER X: the party restriction does not apply to claims, so
        # every ACME US claim is shown. The fail-open reading #1197 chose, on purpose.
        ("bob", {"C2", "C3"}),
        ("carl", {"C1", "C2", "C3", "C4"}),
        ("dora", set()),  # no grants
        ("eve", set()),  # blank party, blank branch, blank company: broken everywhere
        ("fay", {"C1"}),
        ("gus", set()),  # does not match on company, which applies
        ("hal", set()),  # branch 0, and no claim has it
    ],
)
def test_a_skipped_dimension_is_matched_as_the_projected_grant_table(user, claims):
    security = _partial()
    assert _visible_claims(security, GRANTS, CLAIMS, user) == claims
    assert _expected_claims(GRANTS, CLAIMS, user) == claims


def test_a_grant_blank_in_a_skipped_dimension_grants_nothing():
    """The blank guard stays on a skipped dimension: eve's blank party grant shows no
    claim, as it shows no job."""
    security = _partial()
    blank = [
        _grant("eve", company_reference="ACME BE", party_reference=value)
        for value in ("", "  ", None)
    ]
    assert _visible_claims(security, blank, CLAIMS, "eve") == set()
    assert _visible(security, blank, JOBS, "eve") == set()
    # The same grant with a real party shows the claim.
    real = [_grant("eve", company_reference="ACME BE", party_reference="P1")]
    assert _visible_claims(security, real, CLAIMS, "eve") == {"C1"}


@pytest.mark.parametrize("seed", range(40))
def test_random_grants_on_a_partial_table_match_the_projected_oracle(seed):
    grants, jobs = _random_case(seed)
    claims = [
        {
            "claim_no": f"C{index}",
            "job_company": job["company_code"],
            "job_branch": job["branch_id"],
            "claimant": job["local_client"],
        }
        for index, job in enumerate(jobs)
    ]
    security = _partial()
    for user in ("u1", "u2", "u3"):
        assert _visible_claims(security, grants, claims, user) == _expected_claims(
            grants, claims, user
        ), user
        assert _visible(security, grants, jobs, user) == _expected(grants, jobs, user), user


_COMPANY_AND_BRANCH_ON_JOBS = """
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:targetColumn "dim_job.company_code" ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:grantColumnType "integer" ;
        kairos-ext:grantWildcard "-1" ;
        kairos-ext:targetColumn "dim_job.branch_id" ] ,"""


def _party(*declared: str) -> str:
    values = ", ".join(f'"{value}"' for value in declared)
    return (
        '[ kairos-ext:grantColumn "party_reference" ; '
        'kairos-ext:targetColumn "dim_job.local_client" ; '
        f"kairos-ext:grantNotApplicable {values} ]"
    )


@pytest.mark.parametrize(
    ("dimensions", "code", "says"),
    [
        # explicit only: a dimension without a target on the claim, and no declaration
        (
            _PARTIAL.replace(f'kairos-ext:grantNotApplicable "fact_claim: {_PARTY_REASON}"', "")
            .replace('"dim_job.controlling_customer" ;', '"dim_job.controlling_customer"'),
            "security.grant-dimension-table-mismatch",
            "grantNotApplicable",
        ),
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("fact_nothing: no such table"),
            "security.invalid-grant-not-applicable",
            "names no Gold table",
        ),
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("dim_job: it has a party after all"),
            "security.invalid-grant-not-applicable",
            "not both",
        ),
        # a table the grant table does not filter: no other dimension targets it
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("fact_consignment: no party"),
            "security.invalid-grant-not-applicable",
            "does not filter",
        ),
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("fact_claim"),
            "security.invalid-grant-not-applicable",
            '"<table>: <reason>"',
        ),
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("fact_claim:   "),
            "security.invalid-grant-not-applicable",
            '"<table>: <reason>"',
        ),
        (
            _COMPANY_AND_BRANCH_ON_JOBS + _party("fact_claim: one", "FACT_CLAIM: two"),
            "security.invalid-grant-not-applicable",
            "twice",
        ),
    ],
)
def test_a_not_applicable_declaration_is_refused_when_it_cannot_hold(dimensions, code, says):
    with pytest.raises((PolicyNormalizationError, GoldContractError)) as raised:
        _shape_with_claim(policy_ttl(dimensions=dimensions, grant_id=""))
    error = raised.value
    codes = [item.code for item in getattr(error, "findings", ())] or [error.code]
    assert codes == [code]
    assert says in str(error)


# --- a grant table none of whose dimensions applies to a table (#1273) -----------------

_NO_COMPANY = "claims have no company"

#: A list on the company, filtering jobs; a claim is not related to a job and has no
#: company of its own, so the list does not apply to claims.
_LIST_SKIPPING_CLAIMS = (
    '[ kairos-ext:grantColumn "company_reference" ; '
    'kairos-ext:targetColumn "dim_job.company_code" ; '
    f'kairos-ext:grantNotApplicable "fact_claim: {_NO_COMPANY}" ]'
)

_LIST_POLICY = GrantPolicy(
    "objectId", "user_reference", (Dimension("company_reference", ()),)
)


def _skipping_list():
    return _shape_with_claim(policy_ttl(dimensions=_LIST_SKIPPING_CLAIMS, grant_id=""))


def _expected_claims_of(policy: GrantPolicy, grants, claims, user: str) -> set[str]:
    skipped = tuple(item.column for item in policy.dimensions)
    kept, rows = grant_oracle.projected(policy, grants, skipped)
    shown = grant_oracle.visible(kept, rows, claims, f"{user}@example.test", user)
    return {row["claim_no"] for row in shown}


def test_a_list_can_be_declared_not_applicable_on_a_table_it_does_not_reach():
    security = _skipping_list()
    (grant,) = security.grant_tables
    assert grant.target_tables == ("dim_job", "fact_claim")
    assert grant.matched_on("dim_job") and not grant.matched_on("fact_claim")
    # The claim is now covered: the list's filter starts on it.
    assert check_security_coverage(security, TABLES_WITH_CLAIM, RELATIONSHIPS, ()) == ()
    filters = table_filters(security)
    claim = filters["fact_claim"]
    # No column of the claim is compared; the user must still hold a usable value.
    assert "'fact_claim'" not in claim
    assert "NOT ISEMPTY ( __allowed_1 )" in claim
    assert "TRIM ( 'grant_StaffGrants'[company_reference] ) <> \"\"" in claim
    # Jobs are filtered as by any list.
    assert "'dim_job'[company_code] IN __allowed_1" in filters["dim_job"]


@pytest.mark.parametrize(
    ("user", "claims"),
    [
        ("anna", {"C1", "C2", "C3", "C4"}),
        ("carl", {"C1", "C2", "C3", "C4"}),  # the wildcard is a usable value
        # a value no job has still shows every claim: the list does not restrict claims
        ("gus", {"C1", "C2", "C3", "C4"}),
        ("eve", {"C1", "C2", "C3", "C4"}),  # one usable company among the blank ones
        ("dora", set()),  # no row in the list: nothing, on claims as on jobs
    ],
)
def test_a_skipped_list_shows_claims_to_users_who_hold_a_usable_value(user, claims):
    security = _skipping_list()
    assert _visible_claims(security, GRANTS, CLAIMS, user) == claims
    assert _expected_claims_of(_LIST_POLICY, GRANTS, CLAIMS, user) == claims


def test_a_skipped_list_shows_nothing_to_a_user_whose_values_are_all_blank():
    security = _skipping_list()
    blank = [_grant("ivy", company_reference=value) for value in ("", "  ", None)]
    assert _visible_claims(security, blank, CLAIMS, "ivy") == set()
    assert _expected_claims_of(_LIST_POLICY, blank, CLAIMS, "ivy") == set()


def test_a_grant_table_whose_every_dimension_is_skipped_keeps_only_the_blank_guards():
    dimensions = (
        _COMPANY_AND_BRANCH_ON_JOBS.replace(
            '"dim_job.company_code" ]',
            '"dim_job.company_code" ; kairos-ext:grantNotApplicable "fact_claim: x" ]',
        ).replace(
            '"dim_job.branch_id" ]',
            '"dim_job.branch_id" ; kairos-ext:grantNotApplicable "fact_claim: x" ]',
        )
        + _party("fact_claim: x")
    )
    security = _shape_with_claim(policy_ttl(dimensions=dimensions, grant_id=""))
    (grant,) = security.grant_tables
    assert grant.target_tables == ("dim_job", "fact_claim")
    claim = table_filters(security)["fact_claim"]
    assert "'fact_claim'" not in claim and " == " not in claim
    policy = GrantPolicy(
        "objectId",
        "user_reference",
        (
            Dimension("branch_reference", (), wildcard=-1),
            Dimension("company_reference", ()),
            Dimension("party_reference", ()),
        ),
    )
    for user in ("anna", "bob", "carl", "dora", "eve", "fay", "gus", "hal"):
        assert _visible_claims(security, GRANTS, CLAIMS, user) == _expected_claims_of(
            policy, GRANTS, CLAIMS, user
        ), user


def test_a_list_without_the_declaration_still_leaves_the_claim_uncovered():
    text = policy_ttl(
        dimensions=_LIST_SKIPPING_CLAIMS.replace(
            f' ; kairos-ext:grantNotApplicable "fact_claim: {_NO_COMPANY}"', ""
        ),
        grant_id="",
    )
    security = _shape_with_claim(text)
    with pytest.raises(GoldContractError) as raised:
        check_security_coverage(security, TABLES_WITH_CLAIM, RELATIONSHIPS, ())
    codes = {item.code for item in raised.value.findings}
    assert codes == {"security.uncovered-table"}
    assert "'fact_claim'" in str(raised.value)


def test_a_skipped_table_the_filter_reaches_anyway_is_refused():
    """A consignment is reached from the job, so skipping the list there changes nothing."""
    text = policy_ttl(
        dimensions=(
            '[ kairos-ext:grantColumn "company_reference" ; '
            'kairos-ext:targetColumn "dim_job.company_code" ; '
            'kairos-ext:grantNotApplicable "fact_consignment: consignments have no company" ]'
        ),
        grant_id="",
    )
    security = _shape_with_claim(text)
    with pytest.raises(GoldContractError) as raised:
        check_security_coverage(security, TABLES_WITH_CLAIM, RELATIONSHIPS, ())
    (finding,) = [
        item
        for item in raised.value.findings
        if item.code == "security.invalid-grant-not-applicable"
    ]
    assert "'fact_consignment'" in str(finding)
    assert "dim_job -> fact_consignment" in str(finding)


def test_some_dimensions_skipping_a_table_none_targets_is_still_refused():
    """Only every dimension together may skip a table no dimension targets."""
    dimensions = (
        _COMPANY_AND_BRANCH_ON_JOBS.replace(
            '"dim_job.company_code" ]',
            '"dim_job.company_code" ; kairos-ext:grantNotApplicable "fact_claim: x" ]',
        )
        + _party("fact_claim: x")
    )
    with pytest.raises(GoldContractError) as raised:
        _shape_with_claim(policy_ttl(dimensions=dimensions, grant_id=""))
    codes = [item.code for item in raised.value.findings]
    assert codes == ["security.invalid-grant-not-applicable"]
    assert "not every dimension" in str(raised.value)


def test_the_report_lists_the_skipped_list_under_its_table():
    security = _skipping_list()
    security = replace(
        security, coverage=coverage_paths(security, TABLES_WITH_CLAIM, RELATIONSHIPS)
    )
    (grant,) = security_report(security)["grant_tables"]
    assert grant["target_tables"] == ["dim_job", "fact_claim"]
    assert grant["partial_tables"] == {
        "fact_claim": [{"dimension": "company_reference", "reason": _NO_COMPANY}]
    }


def test_the_report_groups_the_skipped_dimensions_by_table():
    security = _partial()
    security = replace(
        security, coverage=coverage_paths(security, TABLES_WITH_CLAIM, RELATIONSHIPS)
    )
    report = security_report(security)
    (grant,) = report["grant_tables"]
    assert grant["partial_tables"] == {
        "fact_claim": [{"dimension": "party_reference", "reason": _PARTY_REASON}]
    }
    party = next(item for item in grant["dimensions"] if item["column"] == "party_reference")
    assert party["not_applicable"] == [{"table": "fact_claim", "reason": _PARTY_REASON}]
    coverage = {item["table"]: item for item in report["coverage"]}
    assert coverage["fact_claim"]["partial"] is True
    assert "partial" not in coverage["fact_consignment"]


def test_a_policy_without_the_term_reports_nothing_new():
    security = shape(policy_ttl())
    security = replace(security, coverage=coverage_paths(security, TABLES, RELATIONSHIPS))
    text = json.dumps(security_report(security))
    for key in ("not_applicable", "partial_tables", '"partial"'):
        assert key not in text


def test_grant_not_applicable_in_a_domain_file_is_refused_as_security():
    graph = Graph()
    graph.parse(data=policy_ttl(dimensions=_PARTIAL), format="turtle")
    assert "grantNotApplicable" in misplaced_security_terms(graph)


# --- what is emitted --------------------------------------------------------------------


def test_the_grant_table_is_a_source_and_blank_dimensions_only_warn():
    security = shape(policy_ttl())
    (source,) = yaml.safe_load(grant_sources_yaml("tms", security, TABLES))["sources"]
    (table,) = source["tables"]
    assert table["name"] == "StaffGrants"
    assert table["meta"]["kairos_grant_schema"] == "permissions"
    columns = {column["name"]: column["tests"] for column in table["columns"]}
    assert list(columns) == [
        "user_reference",
        "grant_id",
        "branch_reference",
        "company_reference",
        "party_reference",
    ]
    assert columns["user_reference"][0] == "not_null"  # a grant without a user is an error
    assert all(
        body["config"] == {"severity": "warn"}
        for test in columns["user_reference"][1:]
        for body in test.values()
    )
    assert columns["grant_id"] == ["not_null"]
    warn = {"config": {"severity": "warn"}}
    # A blank grants nothing; the filter ignores it, so the build reports it and goes on.
    assert columns["company_reference"][:3] == [
        {"not_null": warn},
        {"kairos_not_blank": warn},
        {"kairos_not_padded": warn},
    ]
    assert columns["branch_reference"][0] == {"not_null": warn}
    assert all("kairos_not_blank" not in test for test in columns["branch_reference"])
    assert all("kairos_not_padded" not in test for test in columns["branch_reference"])
    assert columns["company_reference"][3] == {
        "relationships": {
            "arguments": {"to": "ref('dim_job')", "field": "company_code"},
            "config": {"severity": "warn", "where": "company_reference <> '*'"},
        }
    }
    assert columns["branch_reference"][1]["relationships"]["config"]["where"] == (
        "branch_reference <> -1"
    )
    collisions = [
        test["kairos_case_collision"]["arguments"]["field"]
        for tests in columns.values()
        for test in tests
        if isinstance(test, dict) and "kairos_case_collision" in test
    ]
    assert collisions == ["company_code", "controlling_customer", "local_client"]
    for tests in [table["tests"], *columns.values()]:
        for test in tests:
            if isinstance(test, dict):  # dbt 1.10+ (#789): arguments nest under `arguments`
                ((_name, body),) = test.items()
                assert set(body) <= {"arguments", "config"}, test


def test_the_product_report_lists_the_grant_table():
    report = security_report(shape(policy_ttl()))
    (grant,) = report["grant_tables"]
    assert grant["model_table"] == "grant_StaffGrants"
    assert grant["target_tables"] == ["dim_job"]
    assert [item["column"] for item in grant["dimensions"]] == [
        "branch_reference",
        "company_reference",
        "party_reference",
    ]
    assert report["filtered_tables"] == ["dim_job"]


def test_a_policy_with_only_a_list_has_no_per_row_grant_filter():
    text = policy_ttl(
        policy_extra="    kairos-ext:grantTable tms:CompanyPermissions ;\n",
        tail=_COMPANY_PERMISSIONS,
    ).replace("    kairos-ext:grantTable tms:StaffGrants .", "    kairos-ext:failClosed true .")
    security = shape(text)
    (grant,) = security.grant_tables
    assert grant.table_name == "CompanyPermissions"
    assert security_report(security)["grant_tables"][0]["filter"] == "list"
    assert "__grants" not in table_filters(security)["dim_job"]
    (source,) = yaml.safe_load(grant_sources_yaml("tms", security, TABLES))["sources"]
    assert [table["name"] for table in source["tables"]] == ["CompanyPermissions"]


def test_the_entitlement_vocabulary_is_refused_with_the_way_to_rewrite_it():
    """5.36 shipped entitlement tables; grant tables replaced them."""
    text = (
        _HEADER
        + """
tms:Security a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "tms" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:entitlementWildcard "ALL" ;
    kairos-ext:entitlementTable tms:CompanyPermissions .

tms:CompanyPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CompanyPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "company_reference" ;
    kairos-ext:entitlementTarget [ kairos-ext:targetColumn "dim_job.company_code" ] .
"""
    )
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(text)
    message = str(raised.value)
    assert raised.value.code == "security.retired-term"
    for term in ("EntitlementTable", "entitlementKeyColumn", "entitlementTable"):
        assert term in message
    assert "kairos-ext:GrantTable" in message and "grantDimension" in message
    assert "entitlementWildcard becomes grantWildcard" in message


def test_a_leftover_entitlement_table_blocks_a_policy_that_no_longer_links_it():
    """An unlinked resource would otherwise be dropped without a word."""
    text = (
        policy_ttl()
        + """
tms:Old a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" .
"""
    )
    with pytest.raises(PolicyNormalizationError) as raised:
        normalize(text)
    assert raised.value.code == "security.retired-term"
