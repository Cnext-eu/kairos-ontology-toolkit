# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 coverage: every entitlement filter reaches every table it must secure.

Built from spec objects directly: coverage is a whole-product check, and these cases
(an unreached fact, an inactive-only path, a protected dimension) are about the graph,
not about how a hub authored it.
"""

from __future__ import annotations

import pytest

from kairos_ontology.core.projections.dbt.gold_security.security_coverage import (
    check_security_coverage,
)
from kairos_ontology.core.projections.dbt.gold_specs import (
    GoldContractError,
    GoldEntitlementTableSpec,
    GoldEntitlementTargetSpec,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldSecurityBindingSpec,
    GoldSecurityKind,
    GoldSecuritySpec,
    GoldTableSpec,
)
from kairos_ontology.core.projections.dbt.policy_specs import GoldTableRole, MeasureLifecycle


def _table(name: str, role: GoldTableRole) -> GoldTableSpec:
    return GoldTableSpec(
        resource_uri=f"urn:test#{name}",
        name=name,
        schema_name="gold",
        role=role,
        source_model=name,
        source_version="1.0.0",
        columns=(),
        primary_key=f"{name}_sk",
    )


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


def _entitlement(name: str, *targets: tuple[str, tuple[str, ...]]) -> GoldEntitlementTableSpec:
    return GoldEntitlementTableSpec(
        model_name=f"entitlement_{name}",
        schema="permissions",
        table_name=name,
        user_column="user_reference",
        key_column="key_reference",
        key_tmdl_type="string",
        targets=tuple(
            GoldEntitlementTargetSpec(table_name=table, columns=columns)
            for table, columns in targets
        ),
    )


def _security(
    *entitlements: GoldEntitlementTableSpec,
    protected: tuple[str, ...] = (),
    roles: tuple[str, ...] = ("Reader",),
    bindings: tuple[GoldSecurityBindingSpec, ...] = (),
) -> GoldSecuritySpec:
    return GoldSecuritySpec(
        resource_uri="urn:test#Security",
        entitlement_source="",
        identity_mapping="",
        roles=roles,
        filter_direction="",
        bindings=bindings,
        positive_tests=("p",),
        negative_tests=("n",),
        test_evidence=("e",),
        fail_closed=True,
        identity_expression="objectId",
        entitlement_tables=entitlements,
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


FACT = _table("fact_job", GoldTableRole.FACT)
SHIPMENT = _table("fact_shipment", GoldTableRole.FACT)
BRIDGE = _table("bridge_job_party", GoldTableRole.BRIDGE)
CUSTOMER = _table("dim_customer", GoldTableRole.DIMENSION)
COUNTRY = _table("dim_country", GoldTableRole.DIMENSION)
TABLES = (FACT, SHIPMENT, CUSTOMER, COUNTRY)
# job -> customer, shipment -> job: a filter on the job reaches the shipment.
EDGES = (_edge("fact_job", "dim_customer"), _edge("fact_shipment", "fact_job"))


def test_filter_on_the_fact_reaches_the_fact_below_it():
    security = _security(_entitlement("CustomerPermissions", ("fact_job", ("client_code",))))
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def test_filter_on_a_dimension_reaches_its_facts():
    security = _security(_entitlement("CustomerPermissions", ("dim_customer", ("code",))))
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def test_unreached_fact_fails():
    security = _security(_entitlement("CustomerPermissions", ("fact_shipment", ("code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    # The filter flows one -> many only: from the shipment it never reaches the job.
    assert "'fact_job'" in str(caught.value)


def test_every_entitlement_table_must_reach_every_fact():
    security = _security(
        _entitlement("CustomerPermissions", ("fact_job", ("client_code",))),
        _entitlement("CountryPermissions", ("dim_country", ("code",))),
    )
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, TABLES, EDGES, ())
    assert "CountryPermissions" in str(caught.value)


def test_inactive_relationship_does_not_count():
    edges = (_edge("fact_job", "dim_customer", active=False), EDGES[1])
    security = _security(_entitlement("CustomerPermissions", ("dim_customer", ("code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table"):
        check_security_coverage(security, TABLES, edges, ())


def test_bridge_must_be_reached():
    tables = TABLES + (BRIDGE,)
    security = _security(_entitlement("CustomerPermissions", ("fact_job", ("client_code",))))
    with pytest.raises(GoldContractError, match="security.uncovered-table") as caught:
        check_security_coverage(security, tables, EDGES, ())
    assert "bridge 'bridge_job_party'" in str(caught.value)
    reached = EDGES + (_edge("bridge_job_party", "fact_job"),)
    assert check_security_coverage(security, tables, reached, ()) == ()


def test_dimensions_are_public_unless_protected():
    security = _security(
        _entitlement("CustomerPermissions", ("fact_job", ("client_code",))),
        protected=("dim_customer",),
    )
    with pytest.raises(GoldContractError, match="protected dimension 'dim_customer'"):
        check_security_coverage(security, TABLES, EDGES, ())


def test_protected_dimension_filtering_an_or_target_conflicts():
    security = _security(
        _entitlement("CustomerPermissions", ("fact_job", ("client_code", "controlling_code"))),
        _entitlement("CustomerDim", ("dim_customer", ("code",))),
        protected=("dim_customer",),
    )
    with pytest.raises(GoldContractError, match="security.protected-dimension-conflict"):
        check_security_coverage(security, TABLES, EDGES, ())


def test_userelationship_against_a_secured_table_fails():
    edges = EDGES + (_edge("fact_job", "dim_customer", active=False, column="billed_sk"),)
    security = _security(_entitlement("CustomerPermissions", ("fact_job", ("client_code",))))
    measure = _measure(
        "CALCULATE ( COUNTROWS ( fact_job ), "
        "USERELATIONSHIP ( fact_job[billed_sk], dim_customer[dim_customer_sk] ) )"
    )
    with pytest.raises(GoldContractError, match="security.userelationship-conflict"):
        check_security_coverage(security, TABLES, edges, (measure,))


def test_userelationship_between_public_tables_is_allowed():
    tables = TABLES + (_table("dim_date", GoldTableRole.DIMENSION),)
    edges = EDGES + (
        _edge("dim_country", "dim_date", column="d1"),
        _edge("dim_country", "dim_date", active=False, column="d2"),
    )
    security = _security(_entitlement("CustomerPermissions", ("fact_job", ("client_code",))))
    measure = _measure(
        "CALCULATE ( 1, USERELATIONSHIP ( dim_country[d2], dim_date[dim_date_sk] ) )"
    )
    assert check_security_coverage(security, tables, edges, (measure,)) == ()


def test_mixed_rls_and_ols_roles_warn():
    security = _security(
        _entitlement("CustomerPermissions", ("fact_job", ("client_code",))),
        roles=("Reader", "Restricted"),
        bindings=(
            GoldSecurityBindingSpec(
                table_name="dim_customer",
                column_name="email",
                role_name="Restricted",
                kind=GoldSecurityKind.OLS,
            ),
        ),
    )
    (warning,) = check_security_coverage(security, TABLES, EDGES, ())
    assert warning.code == "security.mixed-rls-ols-roles"
    assert "Restricted" in warning.message


def test_placeholder_policy_is_not_checked():
    security = _security()
    assert check_security_coverage(security, (FACT,), (), ()) == ()


def test_protected_dimension_needs_only_one_entitlement_table():
    security = _security(
        _entitlement("CustomerPermissions", ("dim_customer", ("code",))),
        _entitlement("JobPermissions", ("fact_job", ("job_code",))),
        protected=("dim_customer",),
    )
    assert check_security_coverage(security, TABLES, EDGES, ()) == ()


def _with_public(security: GoldSecuritySpec, *names: str) -> GoldSecuritySpec:
    from dataclasses import replace

    return replace(security, public_tables=tuple((name, "no customer data") for name in names))


def test_a_public_fact_is_exempt_from_coverage():
    tables = TABLES + (_table("fact_exchange_rate", GoldTableRole.FACT),)
    security = _security(_entitlement("CustomerPermissions", ("fact_job", ("client_code",))))
    with pytest.raises(GoldContractError, match="'fact_exchange_rate'") as caught:
        check_security_coverage(security, tables, EDGES, ())
    assert "securityPublicTable" in str(caught.value)  # the message names the way out
    assert (
        check_security_coverage(_with_public(security, "fact_exchange_rate"), tables, EDGES, ())
        == ()
    )


def test_public_exemption_does_not_cover_other_facts():
    security = _with_public(
        _security(_entitlement("CustomerPermissions", ("fact_shipment", ("code",)))),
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
    entitlements = (_entitlement("CustomerPermissions", ("fact_job", ("client_code",))),)
    with pytest.raises(GoldContractError, match="is a dimension"):
        _shape_public(_public_source(("dim_customer", "x")), aliases, None, entitlements)
    with pytest.raises(GoldContractError, match="filtered or public, not both"):
        _shape_public(_public_source(("fact_job", "x")), aliases, None, entitlements)
    with pytest.raises(GoldContractError, match="names no Gold table"):
        _shape_public(_public_source(("fact_nowhere", "x")), aliases, None, entitlements)
    deferred: list = []
    assert (
        _shape_public(_public_source(("fact_nowhere", "x")), aliases, deferred, entitlements) == ()
    )
    assert deferred == [("securityPublicTable", "fact_nowhere")]
    assert _shape_public(
        _public_source(("fact_shipment", "rates")), aliases, None, entitlements
    ) == (("fact_shipment", "rates"),)
