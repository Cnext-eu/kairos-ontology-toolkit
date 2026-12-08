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

Every hole is reported, each with the nearest table the filter does reach and the
relationship that breaks the path (#1178 review 5); :func:`coverage_paths` records how
each fact and bridge is reached, for the product report.
"""

from __future__ import annotations

from collections import deque

from ..gold_bpa_checks import GoldAdvisory
from ..gold_shape_checks import activated_edges
from ..gold_specs import (
    GoldContractError,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import GoldTableRole

_RULE = "DD-263-security"
_SECURED_ROLES = (GoldTableRole.FACT, GoldTableRole.BRIDGE)


def _error(code: str, message: str, resource_uri: str) -> GoldContractError:
    return GoldContractError(code, message, rule_id=_RULE, resource_uri=resource_uri)


def _downstream(relationships: tuple[GoldRelationshipSpec, ...]) -> dict[str, set[str]]:
    """One side -> many side, over active edges, keyed and valued case-folded."""
    edges: dict[str, set[str]] = {}
    for item in relationships:
        if item.is_active:
            edges.setdefault(item.target_table.casefold(), set()).add(item.source_table.casefold())
    return edges


def _parents(seeds: set[str], edges: dict[str, set[str]]) -> dict[str, str]:
    """Breadth-first from *seeds* along *edges*: each reached table -> the one before it."""
    parents = {seed: "" for seed in seeds}
    queue = deque(sorted(seeds))
    while queue:
        current = queue.popleft()
        for other in sorted(edges.get(current, ())):
            if other not in parents:
                parents[other] = current
                queue.append(other)
    return parents


def _reached(seeds: set[str], edges: dict[str, set[str]]) -> set[str]:
    return set(_parents(seeds, edges))


def _path(parents: dict[str, str], table: str) -> list[str]:
    path = [table]
    while parents[path[-1]]:
        path.append(parents[path[-1]])
    return path[::-1]


def _why_unreached(
    seeds: set[str],
    reached: set[str],
    table: str,
    relationships: tuple[GoldRelationshipSpec, ...],
    names: dict[str, str],
) -> str:
    """The nearest reached table on the shortest path to *table*, and the edge that breaks.

    The path is found over every relationship, either way and active or not; the first
    hop that does not carry a filter from its one side to its many side is the break.
    A table on the path need not be in *names*: the generated calendar is related to the
    product's tables but is not one of them (#1188), so it is shown as the edge names it.
    """

    def label(name: str) -> str:
        return names.get(name, name)

    undirected: dict[str, set[str]] = {}
    for item in relationships:
        many, one = item.source_table.casefold(), item.target_table.casefold()
        undirected.setdefault(many, set()).add(one)
        undirected.setdefault(one, set()).add(many)
    parents = _parents(seeds, undirected)
    if table not in parents:
        return (
            "No relationship, in either direction, connects it to a table this entitlement "
            "filters"
        )
    path = _path(parents, table)
    for here, there in zip(path, path[1:]):
        if there in reached:
            continue
        between = [
            item
            for item in relationships
            if {item.source_table.casefold(), item.target_table.casefold()} == {here, there}
        ]
        forward = [item for item in between if item.target_table.casefold() == here]
        if forward:
            edge = forward[0]
            problem = "is inactive, so the filter does not cross it"
        else:
            edge = between[0]
            problem = (
                f"points the wrong way: {label(here)!r} is its many side, and a filter only "
                "flows from the one side to the many side"
            )
        route = " -> ".join(label(name) for name in path)
        return (
            f"The filter reaches {label(here)!r} (path {route}); relationship "
            f"{edge.source_table}.{edge.source_column} -> "
            f"{edge.target_table}.{edge.target_column} {problem}"
        )
    return ""


def _filters(security: GoldSecuritySpec) -> list[tuple[str, str, str, set[str]]]:
    """Every table whose grants a user must pass: ``(kind, model name, warehouse name,
    the Gold tables it filters)``. Entitlement tables, then grant tables (DD-265): all of
    them are ANDed, so each must reach every fact."""
    items = [
        (
            "entitlement table",
            item.model_name,
            f"{item.schema}.{item.table_name}",
            {target.table_name.casefold() for target in item.targets},
        )
        for item in security.entitlement_tables
    ]
    items.extend(
        (
            "grant table",
            item.model_name,
            f"{item.schema}.{item.table_name}",
            {name.casefold() for name in item.target_tables},
        )
        for item in security.grant_tables
    )
    return items


def coverage_paths(
    security: GoldSecuritySpec,
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """How each fact and bridge is reached: ``(table, entitlement model, path)``.

    The path runs from a targeted table to the table along active relationships; a
    ``securityPublicTable`` is recorded with the path ``("public",)``.
    """
    names = {table.name.casefold(): table.name for table in tables}
    edges = _downstream(relationships)
    public = {name.casefold() for name, _reason in security.public_tables}
    secured = sorted(table.name for table in tables if table.role in _SECURED_ROLES)
    rows: list[tuple[str, str, tuple[str, ...]]] = []
    for _kind, model_name, _label, seeds in _filters(security):
        parents = _parents(seeds, edges)
        for name in secured:
            key = name.casefold()
            if key in public:
                rows.append((name, model_name, ("public",)))
            elif key in parents:
                path = tuple(names.get(item, item) for item in _path(parents, key))
                rows.append((name, model_name, path))
    return tuple(sorted(rows))


def check_security_coverage(
    security: GoldSecuritySpec,
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
) -> tuple[GoldAdvisory, ...]:
    """Raise every coverage hole together; return the warnings (none today)."""
    by_name = {table.name.casefold(): table for table in tables}
    names = {key: table.name for key, table in by_name.items()}
    for item in relationships:  # the calendar is related but not a product table (#1188)
        names.setdefault(item.source_table.casefold(), item.source_table)
        names.setdefault(item.target_table.casefold(), item.target_table)
    findings: list[GoldContractError] = []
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
    for kind, _model_name, label, seeds in _filters(security):
        filtered |= seeds
        reached = _reached(seeds, edges)
        reached_by_any |= reached
        for name in facts:
            if name.casefold() not in reached:
                table = by_name[name.casefold()]
                why = _why_unreached(seeds, reached, name.casefold(), relationships, names)
                if kind == "entitlement table":
                    fix = "Add an entitlementTarget on it, fix or add the relationship"
                else:
                    fix = (
                        "Fix or add the relationship from the table its dimensions are on "
                        "(a grant table filters that one table)"
                    )
                findings.append(
                    _error(
                        "security.uncovered-table",
                        (
                            f"{table.role.value} {name!r} is not reached by {kind} "
                            f"{label}. {why}. A user's "
                            "rows are the AND of every entitlement table, so this one must "
                            f"reach it too. {fix}, or, when no user's access depends on "
                            'its rows, securityPublicTable "<table>: <reason>"'
                        ),
                        table.resource_uri,
                    )
                )
    for name in sorted(security.protected_tables):
        if name.casefold() not in reached_by_any:
            findings.append(
                _error(
                    "security.uncovered-table",
                    (
                        f"protected dimension {name!r} is reached by no entitlement table; "
                        "target it (or a dimension above it) in one, or stop protecting it"
                    ),
                    by_name[name.casefold()].resource_uri,
                )
            )
    findings.extend(_check_protected_conflicts(security, by_name, relationships, protected))
    findings.extend(
        _check_userelationship(by_name, relationships, measures, filtered | protected)
    )
    if findings:
        raise GoldContractError.collected(findings)
    return ()


def _check_protected_conflicts(
    security: GoldSecuritySpec,
    by_name: dict[str, GoldTableSpec],
    relationships: tuple[GoldRelationshipSpec, ...],
    protected: set[str],
) -> list[GoldContractError]:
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
    or_tables |= {
        target.table_name.casefold()
        for grant in security.grant_tables
        for item in grant.dimensions
        for target in item.targets
        if len(target.columns) > 1
    }
    return [
        _error(
            "security.protected-dimension-conflict",
            (
                f"protected dimension {item.target_table!r} filters "
                f"{item.source_table!r} through {item.source_column!r}, but "
                f"{item.source_table!r} carries an OR filter over several columns; "
                "the two are ANDed and hide rows the OR grants. Do not protect the "
                "dimension, or target one column"
            ),
            by_name[item.target_table.casefold()].resource_uri,
        )
        for item in relationships
        if item.is_active
        and item.target_table.casefold() in protected
        and item.source_table.casefold() in or_tables
    ]


def _check_userelationship(
    by_name: dict[str, GoldTableSpec],
    relationships: tuple[GoldRelationshipSpec, ...],
    measures: tuple[GoldMeasureSpec, ...],
    secured: set[str],
) -> list[GoldContractError]:
    """A measure activating a relationship to a secured table fails at query time."""
    activated = activated_edges(measures)
    findings: list[GoldContractError] = []
    if not activated:
        return findings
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
            findings.append(
                _error(
                    "security.userelationship-conflict",
                    (
                        f"a measure activates {item.source_table}.{item.source_column} -> "
                        f"{item.target_table}.{item.target_column} with USERELATIONSHIP, "
                        f"and {hit[0]!r} carries a row filter; Power BI refuses that "
                        "combination when the query runs. Make the relationship active, or "
                        "rewrite the measure with TREATAS"
                    ),
                    by_name[hit[0].casefold()].resource_uri,
                )
            )
    return findings
