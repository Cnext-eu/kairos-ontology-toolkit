# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Prove that every entitlement filter reaches every table it must secure (DD-263).

Run on a whole product only: on a single-domain compile half the model is missing, so a
table can look unreached for that reason alone. Facts and bridges must each be reached
by **every** entitlement table, because the user's rows are the AND of them; a dimension
is public unless the policy lists it in ``securityProtectedTable``. A protected dimension
must be reached by at least one entitlement table: a filter on a fact never flows up to
its dimensions, so "every" would be unsatisfiable.

A filter reaches a table through active relationships in filter direction only: from the
one side to the many side. A bidirectional edge counts one way, because the emitter
never writes ``securityFilteringBehavior: bothDirections``; Power BI then propagates a
security filter one way across it. An inactive edge does not count, and a measure that
activates one with ``USERELATIONSHIP`` against a secured table is refused, as Power BI
itself refuses that combination at query time.
"""

from __future__ import annotations

from collections import deque

from ..gold_bpa_checks import GoldAdvisory
from ..gold_shape_checks import activated_edges
from ..gold_specs import (
    GoldContractError,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldSecurityKind,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import GoldTableRole

_RULE = "DD-263-security"
_SECURED_ROLES = (GoldTableRole.FACT, GoldTableRole.BRIDGE)


def _fail(code: str, message: str, resource_uri: str) -> None:
    raise GoldContractError(code, message, rule_id=_RULE, resource_uri=resource_uri)


def _downstream(relationships: tuple[GoldRelationshipSpec, ...]) -> dict[str, set[str]]:
    """One side -> many side, over active edges, keyed and valued case-folded."""
    edges: dict[str, set[str]] = {}
    for item in relationships:
        if item.is_active:
            edges.setdefault(item.target_table.casefold(), set()).add(item.source_table.casefold())
    return edges


def _reached(seeds: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen = set(seeds)
    queue = deque(sorted(seeds))
    while queue:
        for other in sorted(edges.get(queue.popleft(), ())):
            if other not in seen:
                seen.add(other)
                queue.append(other)
    return seen


def check_security_coverage(
    security: GoldSecuritySpec,
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
) -> tuple[GoldAdvisory, ...]:
    """Raise on a coverage hole; return the warnings. No-op for a placeholder policy."""
    if not security.entitlement_tables:
        return ()
    by_name = {table.name.casefold(): table for table in tables}
    edges = _downstream(relationships)
    protected = {name.casefold() for name in security.protected_tables}
    public = {name.casefold() for name, _reason in security.public_tables}
    facts = sorted(
        table.name
        for table in tables
        if table.role in _SECURED_ROLES and table.name.casefold() not in public
    )
    filtered: set[str] = set()
    reached_by_any: set[str] = set()
    for entitlement in security.entitlement_tables:
        seeds = {target.table_name.casefold() for target in entitlement.targets}
        filtered |= seeds
        reached = _reached(seeds, edges)
        reached_by_any |= reached
        for name in facts:
            if name.casefold() not in reached:
                table = by_name[name.casefold()]
                _fail(
                    "security.uncovered-table",
                    (
                        f"{table.role.value} {name!r} is not reached by entitlement table "
                        f"{entitlement.schema}.{entitlement.table_name}: no target is on it, "
                        "and no active one-to-many relationship carries the filter there "
                        "from a target. A user's rows are the AND of every entitlement "
                        "table, so this one must reach it too. Add an entitlementTarget on "
                        "it, a relationship from a targeted table, or, when no user's "
                        'access depends on its rows, securityPublicTable "<table>: <reason>"'
                    ),
                    table.resource_uri,
                )
    for name in sorted(security.protected_tables):
        if name.casefold() not in reached_by_any:
            _fail(
                "security.uncovered-table",
                (
                    f"protected dimension {name!r} is reached by no entitlement table; "
                    "target it (or a dimension above it) in one, or stop protecting it"
                ),
                by_name[name.casefold()].resource_uri,
            )
    _check_protected_conflicts(security, by_name, relationships, protected)
    _check_userelationship(by_name, relationships, measures, filtered | protected)
    return _mixed_roles(security)


def _check_protected_conflicts(
    security: GoldSecuritySpec,
    by_name: dict[str, GoldTableSpec],
    relationships: tuple[GoldRelationshipSpec, ...],
    protected: set[str],
) -> None:
    """A protected dimension filtering a table whose own filter ORs several columns.

    The dimension's filter reaches the table through its relationship and is ANDed with
    the table's OR: the user loses exactly the rows the OR was written to grant.
    """
    or_tables = {
        target.table_name.casefold()
        for entitlement in security.entitlement_tables
        for target in entitlement.targets
        if len(target.columns) > 1
    }
    for item in relationships:
        one, many = item.target_table.casefold(), item.source_table.casefold()
        if item.is_active and one in protected and many in or_tables:
            _fail(
                "security.protected-dimension-conflict",
                (
                    f"protected dimension {item.target_table!r} filters "
                    f"{item.source_table!r} through {item.source_column!r}, but "
                    f"{item.source_table!r} carries an OR filter over several columns; "
                    "the two are ANDed and hide rows the OR grants. Do not protect the "
                    "dimension, or target one column"
                ),
                by_name[one].resource_uri,
            )


def _check_userelationship(
    by_name: dict[str, GoldTableSpec],
    relationships: tuple[GoldRelationshipSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    secured: set[str],
) -> None:
    """A measure activating a relationship to a secured table fails at query time."""
    activated = activated_edges(measures)
    if not activated:
        return
    for item in relationships:
        ends = frozenset(
            {
                (item.source_table.casefold(), item.source_column.casefold()),
                (item.target_table.casefold(), item.target_column.casefold()),
            }
        )
        if ends not in activated:
            continue
        hit = sorted(
            name for name in (item.source_table, item.target_table) if name.casefold() in secured
        )
        if hit:
            _fail(
                "security.userelationship-conflict",
                (
                    f"a measure activates {item.source_table}.{item.source_column} -> "
                    f"{item.target_table}.{item.target_column} with USERELATIONSHIP, and "
                    f"{hit[0]!r} carries a row filter; Power BI refuses that combination "
                    "when the query runs. Make the relationship active, or rewrite the "
                    "measure with TREATAS"
                ),
                by_name[hit[0].casefold()].resource_uri,
            )


def _mixed_roles(security: GoldSecuritySpec) -> tuple[GoldAdvisory, ...]:
    """Power BI refuses a user whose roles combine RLS from one and OLS from another."""
    with_ols = sorted(
        {binding.role_name for binding in security.bindings if binding.kind is GoldSecurityKind.OLS}
    )
    if not with_ols or len(security.roles) < 2:
        return ()
    return (
        GoldAdvisory(
            "security.mixed-rls-ols-roles",
            (
                f"role(s) {', '.join(with_ols)} carry object-level security and every role "
                "carries the entitlement row filters; a user who is a member of two roles "
                "gets an error from Power BI when RLS and OLS come from different roles. "
                "Assign each user to one role"
            ),
            security.resource_uri,
        ),
    )
