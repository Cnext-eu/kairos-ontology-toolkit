# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Render a shaped security policy as TMDL roles and hidden security tables.

A policy without entitlement tables renders exactly as before DD-263: one deny-all
``FALSE()`` table permission per RLS binding. With entitlement tables (DD-263) every role
carries, for each filtered Gold table, one filter that ANDs a lookup per entitlement
table, plus a filter on each entitlement table that keeps only the user's own rows --
hidden is not secured, and a user with Build access could otherwise read everyone's
grants.
"""

from __future__ import annotations

from ..gold_connection import GoldDatabricksConnectionSpec
from ..gold_specs import (
    DimensionalGoldSpec,
    GoldContractError,
    GoldEntitlementTableSpec,
    GoldEntitlementTargetSpec,
    GoldPhysicalPlan,
    GoldSecurityKind,
    GoldSecuritySpec,
)
from ..gold_tmdl import _dax_column, _dax_string, _entity_partition, _guid

#: The DAX identity functions per ``identityExpression`` (DD-263).
_IDENTITY_FUNCTIONS = {
    "upn": ("USERPRINCIPALNAME ()",),
    "objectId": ("USEROBJECTID ()",),
    "upnOrObjectId": ("USERPRINCIPALNAME ()", "USEROBJECTID ()"),
}
_LOOKUP_PREFIX = "security_lookup_"


def lookup_model_name(table_name: str) -> str:
    """The hidden, relationship-free copy of a Gold table a lookup reads (DD-263).

    The filter reads a copy, never the related table itself, so the lookup is never
    filtered by the very security it computes.
    """
    return f"{_LOOKUP_PREFIX}{table_name}"


def _identity_filter(security: GoldSecuritySpec, table: GoldEntitlementTableSpec) -> str:
    column = _dax_column(table.model_name, table.user_column)
    return " || ".join(
        f"{column} = {function}" for function in _IDENTITY_FUNCTIONS[security.identity_expression]
    )


def _wildcard_test(
    security: GoldSecuritySpec, table: GoldEntitlementTableSpec, variable: str
) -> list[str]:
    if table.key_tmdl_type != "string":
        return []
    return [f"{_dax_string(security.wildcard)} IN {variable}"]


def _target_lines(
    security: GoldSecuritySpec,
    table: GoldEntitlementTableSpec,
    target: GoldEntitlementTargetSpec,
    number: int,
) -> tuple[list[str], str]:
    """Return the ``VAR`` lines for one entitlement and its boolean test."""
    allowed = f"__allowed_{number}"
    variables = [
        f"VAR {allowed} =",
        "    CALCULATETABLE (",
        f"        VALUES ( {_dax_column(table.model_name, table.key_column)} ),",
        f"        {_identity_filter(security, table)}",
        "    )",
    ]
    tests = _wildcard_test(security, table, allowed)
    if target.lookup is None:
        tests.extend(
            f"{_dax_column(target.table_name, column)} IN {allowed}" for column in target.columns
        )
    else:
        lookup = target.lookup
        copy = lookup_model_name(lookup.table_name)
        reached = f"__reached_{number}"
        arguments = [f"        VALUES ( {_dax_column(copy, lookup.return_column)} )"]
        if lookup.condition_column:
            values = ", ".join(_dax_string(value) for value in lookup.condition_values)
            arguments.append(
                f"        {_dax_column(copy, lookup.condition_column)} IN {{ {values} }}"
            )
        arguments.append(f"        TREATAS ( {allowed}, {_dax_column(copy, lookup.key_column)} )")
        variables.extend(
            [
                f"VAR {reached} =",
                "    CALCULATETABLE (",
                *(f"{line}," for line in arguments[:-1]),
                arguments[-1],
                "    )",
            ]
        )
        tests.append(f"{_dax_column(target.table_name, target.columns[0])} IN {reached}")
    return variables, "( " + "\n        || ".join(tests) + " )"


def table_filters(security: GoldSecuritySpec) -> dict[str, str]:
    """The DAX filter per filtered Gold table: an AND of one test per entitlement table."""
    by_table: dict[str, list[tuple[GoldEntitlementTableSpec, GoldEntitlementTargetSpec]]] = {}
    for table in security.entitlement_tables:
        for target in table.targets:
            by_table.setdefault(target.table_name, []).append((table, target))
    filters: dict[str, str] = {}
    for name, items in sorted(by_table.items()):
        variables: list[str] = []
        tests: list[str] = []
        for number, (table, target) in enumerate(items, start=1):
            lines, test = _target_lines(security, table, target, number)
            variables.extend(lines)
            tests.append(test)
        filters[name] = "\n".join([*variables, "RETURN", "    " + "\n        && ".join(tests)])
    return filters


def _fenced(header: str, expression: str) -> list[str]:
    """``<header> = <DAX>``, fenced like a multi-line measure (DD-238)."""
    body = [f"\t\t\t{line}" if line.strip() else "" for line in expression.split("\n")]
    return [f"{header} = ```", *body, "\t\t\t```", ""]


_DEFERRED_TERMS = frozenset({"entitlementTarget", "lookupTable"})


def _refuse_deferred(spec: DimensionalGoldSpec) -> None:
    """Never render a role while an entitlement target is still unresolved.

    A single-domain shaping defers a target on another domain's table (#1003). Rendering
    roles from it would silently drop that filter and leave the table unfiltered, so the
    roles are only ever rendered from a shaping that resolved every target.
    """
    pending = sorted(value for term, value in spec.deferred_references if term in _DEFERRED_TERMS)
    if pending:
        raise GoldContractError(
            "security.unknown-target-column",
            (
                f"entitlement targets {pending!r} name no Gold table of this domain; if they "
                "belong to another domain of the product, emit the whole product "
                "(emit-gold), otherwise fix the table name"
            ),
            rule_id="DD-263-security",
            resource_uri=spec.security.resource_uri if spec.security else "",
        )


def _role_permissions(security: GoldSecuritySpec, role: str, filters: dict[str, str]) -> list[str]:
    """One ``tablePermission`` per table, with its OLS ``columnPermission``s nested inside.

    TOM refuses a ``columnPermission`` at role level ("not a supported property in the
    current context"); it belongs to the table permission of its table, which also
    carries that table's row filter, if any.
    """
    row_filters: dict[str, str] = {}
    columns: dict[str, list[str]] = {}
    order: list[str] = []

    def table(name: str) -> None:
        if name not in order:
            order.append(name)

    for binding in security.bindings:
        if binding.role_name != role:
            continue
        table(binding.table_name)
        if binding.kind is GoldSecurityKind.RLS:
            row_filters[binding.table_name] = "FALSE()"
        else:
            columns.setdefault(binding.table_name, []).append(binding.column_name)
    # DD-263: every role carries every entitlement filter. Roles are unioned, so a role
    # without a fact filter would grant all rows to whoever holds it.
    for name, expression in filters.items():
        table(name)
        row_filters[name] = expression
    for entitlement in security.entitlement_tables:
        table(entitlement.model_name)
        row_filters[entitlement.model_name] = _identity_filter(security, entitlement)
    lines: list[str] = []
    for name in order:
        expression = row_filters.get(name)
        if expression is None:
            lines.append(f"\ttablePermission {name}")
        elif expression == "FALSE()":
            lines.extend([f"\ttablePermission {name}", "\t\tfilterExpression: FALSE()"])
        elif "\n" in expression:
            lines.extend(_fenced(f"\ttablePermission {name}", expression)[:-1])
        else:
            lines.append(f"\ttablePermission {name} = {expression}")
        for column in columns.get(name, ()):
            lines.extend([f"\t\tcolumnPermission {column}", "\t\t\tmetadataPermission: none"])
        lines.append("")
    return lines


def security_tmdl(spec: DimensionalGoldSpec) -> str:
    security = spec.security
    if security is None:
        return ""
    _refuse_deferred(spec)
    filters = table_filters(security)
    lines: list[str] = []
    for role in security.roles:
        lines.extend(
            [
                f"role '{role}'",
                "\tmodelPermission: read",
                *(
                    f'\tannotation {name} = "{value}"'
                    for name, value in (
                        ("Kairos_EntitlementSource", security.entitlement_source),
                        ("Kairos_IdentityMapping", security.identity_mapping),
                        ("Kairos_FilterDirection", security.filter_direction),
                        ("Kairos_IdentityExpression", security.identity_expression),
                    )
                    if value
                ),
                "",
            ]
        )
        lines.extend(_role_permissions(security, role, filters))
    return "\n".join(lines)


def _hidden_column(table: str, name: str, tmdl_type: str) -> list[str]:
    return [
        f"\tcolumn {name}",
        f"\t\tdataType: {tmdl_type}",
        "\t\tisHidden",
        f"\t\tlineageTag: {_guid(f'{table}.{name}')}",
        f"\t\tsourceColumn: {name}",
        "\t\tsummarizeBy: none",
        "",
    ]


def _hidden_table(
    name: str,
    role: str,
    columns: list[tuple[str, str]],
    entity: str,
    schema: str,
    physical: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
) -> str:
    lines = [
        f"table {name}",
        "\tisHidden",
        f"\tlineageTag: {_guid(name)}",
        f'\tannotation Kairos_TableRole = "{role}"',
        "",
    ]
    for column, tmdl_type in columns:
        lines.extend(_hidden_column(name, column, tmdl_type))
    lines.extend(_entity_partition(name, entity, schema, physical, connection))
    return "\n".join(lines)


def security_tables(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
) -> dict[str, str]:
    """Return ``{model table name: TMDL}`` for every hidden security table (DD-263).

    Entitlement tables carry only the user and key columns: audit columns stay in the
    warehouse. Lookup copies carry only the columns a lookup reads.
    """
    security = spec.security
    if security is None or not security.entitlement_tables:
        return {}
    tables: dict[str, str] = {}
    for table in security.entitlement_tables:
        tables[table.model_name] = _hidden_table(
            table.model_name,
            "entitlement",
            [(table.user_column, "string"), (table.key_column, table.key_tmdl_type)],
            table.table_name,
            table.schema,
            physical,
            connection,
        )
    physical_by_name = {item.name: item for item in physical.tables}
    gold_by_name = {item.name: item for item in spec.tables}
    lookups: dict[str, list[str]] = {}
    for table in security.entitlement_tables:
        for target in table.targets:
            if target.lookup is None:
                continue
            lookup = target.lookup
            used = lookups.setdefault(lookup.table_name, [])
            for column in (lookup.key_column, lookup.return_column, lookup.condition_column):
                if column and column not in used:
                    used.append(column)
    for source, used in sorted(lookups.items()):
        plan = physical_by_name[source]
        types = {column.name: column.tmdl_type for column in plan.columns}
        name = lookup_model_name(source)
        tables[name] = _hidden_table(
            name,
            "security-lookup",
            [(column, types[column]) for column in sorted(used)],
            source,
            gold_by_name[source].schema_name,
            physical,
            connection,
        )
    return dict(sorted(tables.items()))


def security_table_names(spec: DimensionalGoldSpec) -> tuple[str, ...]:
    """The model names :func:`security_tables` renders, for ``model.tmdl``'s refs."""
    security = spec.security
    if security is None:
        return ()
    names = {table.model_name for table in security.entitlement_tables}
    names.update(
        lookup_model_name(target.lookup.table_name)
        for table in security.entitlement_tables
        for target in table.targets
        if target.lookup is not None
    )
    return tuple(sorted(names))


def security_report(security: GoldSecuritySpec) -> dict:
    """The DD-263 part of the product report: what each filter reads and where it lands."""
    filters = table_filters(security)
    return {
        "identity_expression": security.identity_expression,
        "wildcard": security.wildcard,
        "entitlement_tables": [
            {
                "model_table": table.model_name,
                "schema": table.schema,
                "table": table.table_name,
                "user_column": table.user_column,
                "key_column": table.key_column,
                "key_type": table.key_tmdl_type,
                "targets": [
                    {
                        "table": target.table_name,
                        "columns": list(target.columns),
                        **(
                            {
                                "lookup": {
                                    "table": target.lookup.table_name,
                                    "key_column": target.lookup.key_column,
                                    "return_column": target.lookup.return_column,
                                    "condition_column": target.lookup.condition_column,
                                    "condition_values": list(target.lookup.condition_values),
                                }
                            }
                            if target.lookup is not None
                            else {}
                        ),
                    }
                    for target in table.targets
                ],
            }
            for table in security.entitlement_tables
        ],
        "filtered_tables": sorted(filters),
        "public_tables": [
            {"table": name, "reason": reason} for name, reason in security.public_tables
        ],
    }
