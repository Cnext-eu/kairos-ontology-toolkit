# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 coverage: every grant table's filter reaches every table it must secure.

Built from spec objects directly: coverage is a whole-product check, and these cases
(an unreached fact, an inactive-only path, a protected dimension) are about the graph,
not about how a hub authored it.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from kairos_ontology.core.projections.dbt.gold_security.security_coverage import (
    check_security_coverage,
)
from kairos_ontology.core.projections.dbt.gold_specs import (
    GoldCalculationGroupSpec,
    GoldCalculationItemSpec,
    GoldContractError,
    GoldGrantTableSpec,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldSecuritySpec,
)
from kairos_ontology.core.projections.dbt.policy_specs import GoldTableRole, MeasureLifecycle
from tests.rls_synthetic.fixtures import grant_list_spec, table_spec


def _edge(many: str, one: str, *, active: bool = True, column: str = "") -> GoldRelationshipSpec:
    key = column or f"{one}_sk"
    return GoldRelationshipSpec(
        name=f"{many}.{key}",
        source_table=many,
        source_column=key,
        target_table=one,
        target_column=f"{one}_sk",
        cardinality="many-to-one",
        version_binding=None,
        is_active=active,
    )


def _grant_list(name: str, *targets: tuple[str, tuple[str, ...]]) -> GoldGrantTableSpec:
    """A list (one dimension) filtering each of *targets*."""
    return grant_list_spec(name, *targets)


def _security(
    *grants: GoldGrantTableSpec,
    protected: tuple[str, ...] = (),
) -> GoldSecuritySpec:
    return GoldSecuritySpec(
        resource_uri="urn:test#Security",
        identity_expression="objectId",
        grant_tables=grants,
        protected_tables=protected,
    )


def _measure(expression: str) -> GoldMeasureSpec:
    return GoldMeasureSpec(
        resource_uri="urn:test#m",
        measure_id="m",
        definition="",
        expression=expression,
        lifecycle=MeasureLifecycle.APPROVED,
        home_table="fact_job",
        column_dependencies=(),
        measure_dependencies=(),
        data_type="int64",
        format_string="0",
        folder="",
        owner_role="",
        tests=(),
        evidence=(),
        emitted=True,
    )


FACT = table_spec("fact_job", GoldTableRole.FACT)
SHIPMENT = table_spec("fact_shipment", GoldTableRole.FACT)
BRIDGE = table_spec("bridge_job_party", GoldTableRole.BRIDGE)
CUSTOMER = table_spec("dim_customer", GoldTableRole.DIMENSION)
COUNTRY = table_spec("dim_country", GoldTableRole.DIMENSION)
TABLES = (FACT, SHIPMENT, CUSTOMER, COUNTRY)
# job -> customer, shipment -> job: a filter on the job reaches the shipment.
EDGES = (_edge("fact_job", "dim_customer"), _edge("fact_shipment", "fact_job"))


def test_filter_on_the_fact_reaches_the_fact_below_it():
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def test_filter_on_a_dimension_reaches_its_facts():
    security = _security(_grant_list("CustomerPermissions", ("dim_customer", ("code",))))
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def test_unreached_fact_fails():
    security = _security(_grant_list("CustomerPermissions", ("fact_shipment", ("code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    # The filter flows one -> many only: from the shipment it never reaches the job.
    assert "'fact_job'" in str(caught.value)


def test_every_grant_table_must_reach_every_fact():
    security = _security(
        _grant_list("CustomerPermissions", ("fact_job", ("client_code",))),
        _grant_list("CountryPermissions", ("dim_country", ("code",))),
    )
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    assert "CountryPermissions" in str(caught.value)


def test_inactive_relationship_does_not_count():
    edges = (_edge("fact_job", "dim_customer", active=False), EDGES[1])
    security = _security(_grant_list("CustomerPermissions", ("dim_customer", ("code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table"):
        check_security_coverage(security, TABLES, edges, ())


def test_bridge_must_be_reached():
    tables = TABLES + (BRIDGE,)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, tables, EDGES, ())
    assert "bridge 'bridge_job_party'" in str(caught.value)
    reached = EDGES + (_edge("bridge_job_party", "fact_job"),)
    assert check_security_coverage(security, tables, reached, ()) == ()


def test_dimensions_are_public_unless_protected():
    security = _security(
        _grant_list("CustomerPermissions", ("fact_job", ("client_code",))),
        protected=("dim_customer",),
    )
    with pytest.raises(GoldContractError, match="protected dimension 'dim_customer'"):
        check_security_coverage(security, TABLES, EDGES, ())


def test_protected_dimension_filtering_an_or_target_conflicts():
    security = _security(
        _grant_list("CustomerPermissions", ("fact_job", ("client_code", "controlling_code"))),
        _grant_list("CustomerDim", ("dim_customer", ("code",))),
        protected=("dim_customer",),
    )
    with pytest.raises(GoldContractError, match="security.protected-dimension-conflict"):
        check_security_coverage(security, TABLES, EDGES, ())


def test_protected_dimension_filtering_an_or_lookup_target_conflicts():
    """#1189: a lookup over several columns is an OR target like a direct one."""
    from kairos_ontology.core.projections.dbt.gold_specs import (
        GoldGrantLookupSpec,
        GoldGrantTargetSpec,
    )

    lookup = GoldGrantLookupSpec("bridge_party_staff", "staff_code", "party_code")
    staff = grant_list_spec(
        "StaffPermissions",
        GoldGrantTargetSpec("fact_job", ("client_code", "controlling_code"), lookup),
    )
    security = _security(
        staff,
        _grant_list("CustomerDim", ("dim_customer", ("code",))),
        protected=("dim_customer",),
    )
    with pytest.raises(GoldContractError, match="security.protected-dimension-conflict"):
        check_security_coverage(security, TABLES, EDGES, ())


def test_userelationship_against_a_secured_table_fails():
    edges = EDGES + (_edge("fact_job", "dim_customer", active=False, column="billed_sk"),)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    measure = _measure(
        "CALCULATE ( COUNTROWS ( fact_job ), "
        "USERELATIONSHIP ( fact_job[billed_sk], dim_customer[dim_customer_sk] ) )"
    )
    with pytest.raises(GoldContractError, match="security.userelationship-conflict") as caught:
        check_security_coverage(security, TABLES, edges, (measure,))
    # #1205: the advice names what activates the relationship, and the exact measure to
    # write, not just a function name.
    assert "measure 'm' activates fact_job.billed_sk -> dim_customer" in str(caught.value)
    assert (
        "CALCULATE(<measure>, REMOVEFILTERS('dim_customer'), "
        "TREATAS(VALUES('dim_customer'[dim_customer_sk]), 'fact_job'[billed_sk]))"
    ) in str(caught.value)


def _date_basis(expression: str) -> GoldCalculationGroupSpec:
    return GoldCalculationGroupSpec(
        resource_uri="urn:test#DateBasis",
        group_id="date_basis",
        display_name="Date Basis",
        precedence=20,
        items=(
            GoldCalculationItemSpec("Calendar", 0, "SELECTEDMEASURE()", "", ()),
            GoldCalculationItemSpec("Billed", 1, expression, "", ()),
        ),
    )


def test_a_calculation_item_activating_a_relationship_to_a_secured_table_fails():
    """A calculation item rewrites every measure it applies to, so USERELATIONSHIP in it
    fails at query time exactly as in a measure. It used to pass: only measures were read."""
    edges = EDGES + (_edge("fact_job", "dim_customer", active=False, column="billed_sk"),)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    group = _date_basis(
        "CALCULATE ( SELECTEDMEASURE (), "
        "USERELATIONSHIP ( fact_job[billed_sk], dim_customer[dim_customer_sk] ) )"
    )
    with pytest.raises(GoldContractError, match="security.userelationship-conflict") as caught:
        check_security_coverage(security, TABLES, edges, (), calculation_groups=(group,))
    assert "calculation item 'Date Basis'[Billed] activates" in str(caught.value)


def test_a_calculation_item_applying_the_role_with_treatas_is_accepted():
    edges = EDGES + (_edge("fact_job", "dim_customer", active=False, column="billed_sk"),)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    group = _date_basis(
        "CALCULATE ( SELECTEDMEASURE (), REMOVEFILTERS ( dim_customer ), "
        "TREATAS ( VALUES ( dim_customer[dim_customer_sk] ), fact_job[billed_sk] ) )"
    )
    assert check_security_coverage(security, TABLES, edges, (), calculation_groups=(group,)) == ()


def test_treatas_against_a_secured_table_is_the_accepted_rewrite():
    """#1205: TREATAS is what the conflict asks for, so it never is one itself."""
    edges = EDGES + (_edge("fact_job", "dim_customer", active=False, column="billed_sk"),)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    measure = _measure(
        "CALCULATE ( COUNTROWS ( fact_job ), REMOVEFILTERS ( dim_customer ), "
        "TREATAS ( VALUES ( dim_customer[dim_customer_sk] ), fact_job[billed_sk] ) )"
    )
    assert check_security_coverage(security, TABLES, edges, (measure,)) == ()


def test_userelationship_between_public_tables_is_allowed():
    tables = TABLES + (table_spec("dim_date", GoldTableRole.DIMENSION),)
    edges = EDGES + (
        _edge("dim_country", "dim_date", column="d1"),
        _edge("dim_country", "dim_date", active=False, column="d2"),
    )
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    measure = _measure(
        "CALCULATE ( 1, USERELATIONSHIP ( dim_country[d2], dim_date[dim_date_sk] ) )"
    )
    assert check_security_coverage(security, tables, edges, (measure,)) == ()


def test_protected_dimension_needs_only_one_grant_table():
    security = _security(
        _grant_list("CustomerPermissions", ("dim_customer", ("code",))),
        _grant_list("JobPermissions", ("fact_job", ("job_code",))),
        protected=("dim_customer",),
    )
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def _with_public(security: GoldSecuritySpec, *names: str) -> GoldSecuritySpec:
    from dataclasses import replace

    return replace(security, public_tables=tuple((name, "no customer data") for name in names))


def test_a_public_fact_is_exempt_from_coverage():
    tables = TABLES + (table_spec("fact_exchange_rate", GoldTableRole.FACT),)
    security = _security(_grant_list("CustomerPermissions", ("fact_job", ("client_code",))))
    with pytest.raises(GoldContractError, match="'fact_exchange_rate'") as caught:
        check_security_coverage(security, tables, EDGES, ())
    assert "securityPublicTable" in str(caught.value)  # the message names the way out
    assert (
        check_security_coverage(_with_public(security, "fact_exchange_rate"), tables, EDGES, ())
        == ()
    )


def test_public_exemption_does_not_cover_other_facts():
    security = _with_public(
        _security(_grant_list("CustomerPermissions", ("fact_shipment", ("code",)))),
        "fact_exchange_rate",
    )
    with pytest.raises(GoldContractError, match="'fact_job'"):
        check_security_coverage(security, TABLES, EDGES, ())


def _public_source(*values: tuple[str, str]):
    from types import SimpleNamespace

    return SimpleNamespace(public_tables=values, resource_uri="urn:test#Security")


def test_shape_public_rejects_a_dimension_and_a_targeted_fact():
    from kairos_ontology.core.projections.dbt.gold_security.security_shape import _shape_public

    aliases = {table.name.casefold(): table for table in TABLES}
    grants = (_grant_list("CustomerPermissions", ("fact_job", ("client_code",))),)
    findings: list = []
    source = _public_source(
        ("dim_customer", "x"), ("fact_job", "x"), ("fact_nowhere", "x"), ("fact_shipment", "rates")
    )
    assert _shape_public(source, aliases, grants, findings) == (("fact_shipment", "rates"),)
    # Every bad value is reported, not only the first (#1178 review 4).
    messages = [str(item) for item in findings]
    assert len(messages) == 3, messages
    assert "is a dimension" in messages[0]
    assert "filtered or public, not both" in messages[1]
    assert "names no Gold table" in messages[2]


# --- #1178 review 4/5: every hole, each with the nearest reached table and the broken edge


def test_a_wrong_way_edge_is_named_with_the_nearest_reached_table():
    security = _security(_grant_list("CustomerPermissions", ("fact_shipment", ("code",))))
    with pytest.raises(GoldContractError) as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    message = str(caught.value)
    assert "The filter reaches 'fact_shipment' (path fact_shipment -> fact_job)" in message
    assert "fact_shipment.fact_job_sk -> fact_job.fact_job_sk points the wrong way" in message


def test_an_inactive_edge_is_named_as_the_break():
    edges = (_edge("fact_job", "dim_customer", active=False), EDGES[1])
    security = _security(_grant_list("CustomerPermissions", ("dim_customer", ("code",))))
    with pytest.raises(GoldContractError) as caught:
        check_security_coverage(security, TABLES, edges, ())
    assert "fact_job.dim_customer_sk -> dim_customer.dim_customer_sk is inactive" in str(
        caught.value
    )


def test_a_table_with_no_relationship_at_all_says_so():
    security = _security(_grant_list("CountryPermissions", ("dim_country", ("code",))))
    with pytest.raises(GoldContractError) as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    assert "No relationship, in either direction, connects it" in str(caught.value)


def test_every_uncovered_table_is_reported_at_once():
    security = _security(_grant_list("CountryPermissions", ("dim_country", ("code",))))
    with pytest.raises(GoldContractError) as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    uncovered = [item for item in caught.value.findings if item.code == "security.uncovered-table"]
    assert sorted(item.resource_uri for item in uncovered) == [
        "urn:test#fact_job",
        "urn:test#fact_shipment",
    ]


def test_coverage_paths_record_how_each_fact_is_reached():
    from dataclasses import replace

    from kairos_ontology.core.projections.dbt.gold_security.security_coverage import (
        coverage_paths,
    )

    security = replace(
        _security(_grant_list("CustomerPermissions", ("dim_customer", ("code",)))),
        public_tables=(("fact_shipment", "rates"),),
    )
    assert coverage_paths(security, TABLES, EDGES) == (
        ("fact_job", "grant_CustomerPermissions", ("dim_customer", "fact_job")),
        ("fact_shipment", "grant_CustomerPermissions", ("public",)),
    )


def test_an_uncovered_fact_reached_only_through_the_calendar_is_reported():
    """#1188: the calendar is related to the facts but is not a product table, so naming
    the path through it raised ``KeyError: 'dim_date'`` instead of reporting the hole."""
    invoice = table_spec("fact_invoice", GoldTableRole.FACT)
    rate = table_spec("fact_exchange_rate", GoldTableRole.FACT)
    edges = (
        _edge("fact_invoice", "dim_customer"),
        _edge("fact_invoice", "dim_date"),
        _edge("fact_exchange_rate", "dim_date"),
    )
    security = _security(_grant_list("CustomerPermissions", ("dim_customer", ("code",))))
    with pytest.raises(GoldContractError) as caught:
        check_security_coverage(security, (invoice, rate, CUSTOMER), edges, ())
    (finding,) = caught.value.findings
    assert finding.code == "security.uncovered-table"
    assert finding.resource_uri == "urn:test#fact_exchange_rate"
    assert "path dim_customer -> fact_invoice -> dim_date -> fact_exchange_rate" in str(finding)
    assert "fact_invoice.dim_date_sk -> dim_date.dim_date_sk points the wrong way" in str(finding)


# --- #1200 B4: a second, inactive relationship to a filtered dimension -------------------

_SHIPPER = _edge("fact_job", "dim_customer", column="shipper_sk")
_CONSIGNEE = _edge("fact_job", "dim_customer", column="consignee_sk", active=False)
_TWO_ROLES = (_SHIPPER, _CONSIGNEE, _edge("fact_shipment", "fact_job"))
_ON_CUSTOMER = ("dim_customer", ("code",))


def _codes(advisories) -> list[str]:
    return [item.code for item in advisories]


def test_an_inactive_role_to_a_filtered_dimension_warns():
    security = _security(_grant_list("CustomerPermissions", _ON_CUSTOMER))
    (advisory,) = check_security_coverage(security, TABLES, _TWO_ROLES, ())
    assert advisory.code == "security.inactive-role-unfiltered"
    assert advisory.resource_uri == FACT.resource_uri
    assert "fact_job.consignee_sk -> dim_customer is inactive" in advisory.message
    assert "through fact_job.shipper_sk" in advisory.message
    assert "permissions.CustomerPermissions" in advisory.message


def test_an_inactive_role_warns_when_the_dimension_is_filtered_from_above():
    security = _security(_grant_list("CountryPermissions", ("dim_country", ("code",))))
    edges = (*_TWO_ROLES, _edge("dim_customer", "dim_country"))
    assert _codes(check_security_coverage(security, TABLES, edges, ())) == [
        "security.inactive-role-unfiltered"
    ]


def test_each_grant_table_is_judged_on_its_own():
    """One list names the role columns on the fact, the other relies on the relationship."""
    named = _grant_list("Named", ("fact_job", ("shipper_code", "consignee_code")))
    security = _security(named, _grant_list("CustomerPermissions", _ON_CUSTOMER))
    (advisory,) = check_security_coverage(security, TABLES, _TWO_ROLES, ())
    assert "permissions.CustomerPermissions" in advisory.message
    assert check_security_coverage(_security(named), TABLES, _TWO_ROLES, ()) == ()


def test_an_inactive_relationship_to_an_unfiltered_dimension_is_quiet():
    security = _security(_grant_list("CustomerPermissions", _ON_CUSTOMER))
    edges = (
        *EDGES,
        _edge("fact_job", "dim_country", column="origin_sk"),
        _edge("fact_job", "dim_country", column="destination_sk", active=False),
    )
    assert check_security_coverage(security, TABLES, edges, ()) == ()


def test_a_public_fact_does_not_warn():
    security = replace(
        _security(_grant_list("CustomerPermissions", _ON_CUSTOMER)),
        public_tables=(("fact_job", "no restriction"), ("fact_shipment", "no restriction")),
    )
    assert check_security_coverage(security, TABLES, _TWO_ROLES, ()) == ()


def test_emit_gold_prints_the_inactive_role(capsys):
    from kairos_ontology.cli.emit_gold import _report_shape_findings

    security = _security(_grant_list("CustomerPermissions", _ON_CUSTOMER))
    advisories = check_security_coverage(security, TABLES, _TWO_ROLES, ())
    logical = SimpleNamespace(
        advisories=[(item.code, item.message, item.resource_uri) for item in advisories]
    )
    _report_shape_findings(logical, SimpleNamespace(name="sales"))
    printed = capsys.readouterr().out
    assert "1 row-level security finding(s) for 'sales'" in printed
    assert "security.inactive-role-unfiltered: grant table" in printed
    assert "model-shape" not in printed
