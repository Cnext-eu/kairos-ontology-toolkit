# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Prove that every grant table's filter reaches every table it must secure (DD-263).

Run on a whole product only: on a single-domain compile half the model is missing, so a
table can look unreached for that reason alone. Facts and bridges must each be reached
by **every** grant table, because the user's rows are the AND of them; a dimension
is public unless the policy lists it in ``securityProtectedTable``. A protected dimension
must be reached by at least one grant table: a filter on a fact never flows up to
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
from ..gold_shape_checks import activations
from ..gold_specs import (
    GoldCalculationGroupSpec,
    GoldContractError,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import GoldTableRole

_RULE = "DD-263-security"
#: A relationship between a secured table and a dimension the policy filters does not carry
#: the filter, because another one between the same two tables is the active one (#1200).
INACTIVE_ROLE_UNFILTERED = "security.inactive-role-unfiltered"
#: The policy reads its grant tables by data product, and this one has no condition
#: column, so every row of the user is read, whatever product it was written for (DD-274).
GRANT_TABLE_UNSCOPED = "security.grant-table-unscoped"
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
            "No relationship, in either direction, connects it to a table this grant table "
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


def _filters(security: GoldSecuritySpec) -> list[tuple[str, str, set[str]]]:
    """Every grant table: ``(model name, warehouse name, the Gold tables it filters)``.
    They are ANDed, so each must reach every fact."""
    return [
        (
            item.model_name,
            f"{item.schema}.{item.table_name}",
            {name.casefold() for name in item.target_tables},
        )
        for item in security.grant_tables
    ]


def coverage_paths(
    security: GoldSecuritySpec,
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """How each fact and bridge is reached: ``(table, grant table model, path)``.

    The path runs from a targeted table to the table along active relationships; a
    ``securityPublicTable`` is recorded with the path ``("public",)``.
    """
    names = {table.name.casefold(): table.name for table in tables}
    edges = _downstream(relationships)
    public = {name.casefold() for name, _reason in security.public_tables}
    secured = sorted(table.name for table in tables if table.role in _SECURED_ROLES)
    rows: list[tuple[str, str, tuple[str, ...]]] = []
    for model_name, _label, seeds in _filters(security):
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
    *,
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> tuple[GoldAdvisory, ...]:
    """Raise every coverage hole together; return the warnings."""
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
    for _model_name, label, seeds in _filters(security):
        filtered |= seeds
        reached = _reached(seeds, edges)
        reached_by_any |= reached
        for name in facts:
            if name.casefold() not in reached:
                table = by_name[name.casefold()]
                why = _why_unreached(seeds, reached, name.casefold(), relationships, names)
                findings.append(
                    _error(
                        "security.uncovered-table",
                        (
                            f"{table.role.value} {name!r} is not reached by grant table "
                            f"{label}. {why}. A user's rows are the AND of every grant "
                            "table, so this one must reach it too. Fix or add the "
                            "relationship, give its dimensions a grantTarget on this table, "
                            "or, when no user's access depends on its rows, "
                            'securityPublicTable "<table>: <reason>"'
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
                        f"protected dimension {name!r} is reached by no grant table; "
                        "target it (or a dimension above it) in one, or stop protecting it"
                    ),
                    by_name[name.casefold()].resource_uri,
                )
            )
    findings.extend(_check_skipped_but_reached(security, by_name, edges, names))
    findings.extend(_check_protected_conflicts(security, by_name, relationships, protected))
    findings.extend(
        _check_userelationship(
            by_name, relationships, measures, filtered | protected, calculation_groups
        )
    )
    if findings:
        raise GoldContractError.collected(findings)
    return _unscoped(security) + _inactive_roles(security, by_name, relationships, public)


def _unscoped(security: GoldSecuritySpec) -> tuple[GoldAdvisory, ...]:
    """Warn for each grant table read whole by a policy that reads others by product.

    A table every product shares on purpose, such as a list of countries, has no
    condition column, so this warns. A column forgotten on one table would otherwise
    widen that table to every product's grants without a word (DD-274).
    """
    if not security.condition_values:
        return ()
    return tuple(
        GoldAdvisory(
            GRANT_TABLE_UNSCOPED,
            f"grant table {grant.schema}.{grant.table_name} has no grantConditionColumn, "
            f"while the policy reads its other grant tables by data product "
            f"({', '.join(security.condition_values)}). Every row of the user is read "
            "from it, whichever product the row was written for. If its rows name their "
            "product, declare the column; if the table is the same for every product, no "
            "change is needed",
            security.resource_uri,
        )
        for grant in sorted(security.grant_tables, key=lambda item: item.table_name)
        if not grant.condition_column
    )


def _inactive_roles(
    security: GoldSecuritySpec,
    by_name: dict[str, GoldTableSpec],
    relationships: tuple[GoldRelationshipSpec, ...],
    public: set[str],
) -> tuple[GoldAdvisory, ...]:
    """Warn when a filter follows one of a table's roles for a dimension and not the other.

    A shipment with a shipper and a consignee has two relationships to the customer
    dimension, and only one can be active. A grant for a customer then shows the shipments
    it is the shipper of and hides those it is the consignee of. That can be the intent,
    so it warns (#1200). A grant table matched on the table itself names its columns
    there, so it is left alone.
    """
    edges = _downstream(relationships)
    active: dict[tuple[str, str], GoldRelationshipSpec] = {}
    for item in relationships:
        if item.is_active:
            active[item.source_table.casefold(), item.target_table.casefold()] = item
    advisories: list[GoldAdvisory] = []
    for grant in security.grant_tables:
        matched = {name.casefold() for name in grant.target_tables if grant.matched_on(name)}
        filtered = _reached(matched, edges)
        for item in relationships:
            many, one = item.source_table.casefold(), item.target_table.casefold()
            carrier = active.get((many, one))
            table = by_name.get(many)
            if (
                item.is_active
                or carrier is None
                or table is None
                or table.role not in _SECURED_ROLES
                or many in public
                or many in matched
                or one not in filtered
            ):
                continue
            advisories.append(
                GoldAdvisory(
                    INACTIVE_ROLE_UNFILTERED,
                    f"grant table {grant.schema}.{grant.table_name} filters "
                    f"{item.source_table!r} through {item.source_table}.{carrier.source_column} "
                    f"-> {item.target_table} only. {item.source_table}.{item.source_column} -> "
                    f"{item.target_table} is inactive, so a user does not see the rows "
                    "granted through that role alone. If that role gives access too, put "
                    f"its business key on {item.source_table!r} and name both role columns "
                    "there in one grantTarget; if it does not, no change is needed",
                    table.resource_uri,
                )
            )
    return tuple(
        sorted(set(advisories), key=lambda entry: (entry.resource_uri, entry.message))
    )


def _check_skipped_but_reached(
    security: GoldSecuritySpec,
    by_name: dict[str, GoldTableSpec],
    edges: dict[str, set[str]],
    names: dict[str, str],
) -> list[GoldContractError]:
    """Refuse a table every dimension skips that the grant table reaches anyway (#1273).

    Skipping every dimension on a table keeps the grant table's filter there down to
    "holds a usable grant". When a relationship from a table it is matched on already
    carries the filter there, the declaration changes nothing while reading as if the
    grant table did not restrict that table.
    """
    findings: list[GoldContractError] = []
    for grant in security.grant_tables:
        skipped = [name for name in grant.target_tables if not grant.matched_on(name)]
        if not skipped:
            continue
        matched = {name.casefold() for name in grant.target_tables if grant.matched_on(name)}
        parents = _parents(matched, edges)
        for name in skipped:
            key = name.casefold()
            if key not in parents:
                continue
            path = " -> ".join(names.get(item, item) for item in _path(parents, key))
            table = by_name.get(key)
            findings.append(
                _error(
                    "security.invalid-grant-not-applicable",
                    (
                        f"every dimension of grant table {grant.schema}.{grant.table_name} "
                        f"declares grantNotApplicable on {name!r}, but its filter reaches "
                        f"that table anyway ({path}), so the declaration changes nothing. "
                        "Remove it; the table stays filtered through the relationship"
                    ),
                    table.resource_uri if table is not None else "",
                )
            )
    return findings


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
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> list[GoldContractError]:
    """A measure or calculation item activating a relationship to a secured table fails
    at query time. A calculation item counts: it rewrites every measure it applies to."""
    activated = activations(measures, calculation_groups)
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
                        f"{activated[ends][0]} activates "
                        f"{item.source_table}.{item.source_column} -> "
                        f"{item.target_table}.{item.target_column} with USERELATIONSHIP, "
                        f"and {hit[0]!r} carries a row filter; Power BI refuses that "
                        "combination when the query runs. Make the relationship active, or "
                        "apply it with TREATAS instead: CALCULATE(<measure>, "
                        f"REMOVEFILTERS('{item.target_table}'), "
                        f"TREATAS(VALUES('{item.target_table}'[{item.target_column}]), "
                        f"'{item.source_table}'[{item.source_column}]))"
                    ),
                    by_name[hit[0].casefold()].resource_uri,
                )
            )
    return findings
