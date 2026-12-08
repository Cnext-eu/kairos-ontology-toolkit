# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Render a shaped security policy as one TMDL role and hidden security tables.

The role carries, for each filtered Gold table, one filter that ANDs a lookup per
entitlement table (DD-263), plus a filter on each entitlement table that keeps only the
user's own rows -- hidden is not secured, and a user with Build access could otherwise
read everyone's grants.
"""

from __future__ import annotations

from ..gold_connection import GoldDatabricksConnectionSpec
from ..gold_specs import (
    DimensionalGoldSpec,
    GoldEntitlementLookupSpec,
    GoldEntitlementTableSpec,
    GoldEntitlementTargetSpec,
    GoldGrantDimensionSpec,
    GoldGrantTableSpec,
    GoldPhysicalPlan,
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


def _quoted_table(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _identity_filter(
    security: GoldSecuritySpec, table: GoldEntitlementTableSpec | GoldGrantTableSpec
) -> str:
    column = _dax_column(table.model_name, table.user_column)
    return " || ".join(
        f"{column} = {function}" for function in _IDENTITY_FUNCTIONS[security.identity_expression]
    )


def _wildcard_literal(table: GoldEntitlementTableSpec) -> str:
    """The table's wildcard as a DAX literal: a string, or an integer for an integer key."""
    if table.key_tmdl_type == "string":
        return _dax_string(table.wildcard)
    return table.wildcard


def _wildcard_test(table: GoldEntitlementTableSpec, variable: str) -> list[str]:
    if not table.wildcard:
        return []
    return [f"{_wildcard_literal(table)} IN {variable}"]


def _target_lines(
    security: GoldSecuritySpec,
    table: GoldEntitlementTableSpec,
    target: GoldEntitlementTargetSpec,
    number: int,
    usable: str = "",
) -> tuple[list[str], str]:
    """Return the ``VAR`` lines for one entitlement and its boolean test.

    *usable*, when given, is one more filter on the user's values: a one-dimension grant
    table drops blank values there, because a blank grants nothing (DD-265).
    """
    allowed = f"__allowed_{number}"
    identity = _identity_filter(security, table)
    variables = [
        f"VAR {allowed} =",
        "    CALCULATETABLE (",
        f"        VALUES ( {_dax_column(table.model_name, table.key_column)} ),",
        *([f"        {identity},", f"        {usable}"] if usable else [f"        {identity}"]),
        "    )",
    ]
    tests = _wildcard_test(table, allowed)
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
        # Several target columns are an OR, as for a direct target (#1189).
        tests.extend(
            f"{_dax_column(target.table_name, column)} IN {reached}" for column in target.columns
        )
    return variables, "( " + "\n        || ".join(tests) + " )"


def _grant_literal(dimension: GoldGrantDimensionSpec) -> str:
    if dimension.tmdl_type == "string":
        return _dax_string(dimension.wildcard)
    return dimension.wildcard


def _usable(grant: GoldGrantTableSpec, dimension: GoldGrantDimensionSpec) -> str:
    """True for a grant value that is a real value: a blank grants nothing (DD-265)."""
    value = _dax_column(grant.model_name, dimension.column)
    if dimension.tmdl_type == "string":
        return f'TRIM ( {value} ) <> ""'
    return f"NOT ISBLANK ( {value} )"


def _as_list(
    grant: GoldGrantTableSpec,
) -> tuple[GoldEntitlementTableSpec, GoldEntitlementTargetSpec, str]:
    """A grant table with one dimension is a list of values per user.

    It gets the set-based filter of DD-263: the user's values are read once and the
    target's columns are tested with ``IN``, which stays cheap for a long list. Testing
    each grant against each row is only needed when a grant has several conditions.
    """
    (dimension,) = grant.dimensions
    table = GoldEntitlementTableSpec(
        model_name=grant.model_name,
        schema=grant.schema,
        table_name=grant.table_name,
        user_column=grant.user_column,
        key_column=dimension.column,
        key_tmdl_type=dimension.tmdl_type,
        targets=(),
        wildcard=dimension.wildcard,
    )
    target = GoldEntitlementTargetSpec(
        table_name=grant.target_table, columns=dimension.columns, lookup=dimension.lookup
    )
    return table, target, _usable(grant, dimension)


def _lookups(security: GoldSecuritySpec) -> list[GoldEntitlementLookupSpec]:
    """Every lookup a filter reads: of an entitlement target, or of a list's dimension."""
    found = [
        target.lookup
        for table in security.entitlement_tables
        for target in table.targets
        if target.lookup is not None
    ]
    found.extend(
        item.lookup
        for grant in security.grant_tables
        for item in grant.dimensions
        if item.lookup is not None
    )
    return found


def _dimension_test(grant: GoldGrantTableSpec, dimension: GoldGrantDimensionSpec) -> str:
    """One dimension of one grant against the current row of the target table.

    The wildcard matches any row. Anything else must be a real value: a blank is not
    "any", and unguarded it would match every row whose column is blank. Comparisons
    are strict (``==``): with ``=`` a blank equals zero and the empty string, so a grant
    for branch 0 would show rows with no branch, and a blank grant would be a wildcard
    of 0.
    """
    value = _dax_column(grant.model_name, dimension.column)
    usable = _usable(grant, dimension)
    matches = " || ".join(
        f"{value} == {_dax_column(grant.target_table, column)}" for column in dimension.columns
    )
    return f"( {value} == {_grant_literal(dimension)} || ( {usable} && ( {matches} ) ) )"


def _grant_lines(
    security: GoldSecuritySpec, grant: GoldGrantTableSpec, number: int
) -> tuple[list[str], str]:
    """Return the ``VAR`` lines for one grant table and its boolean test (DD-265).

    The user's grants are read once; the test is true for a row of the target table
    when at least one grant matches it on every dimension.
    """
    grants = f"__grants_{number}"
    variables = [
        f"VAR {grants} =",
        "    CALCULATETABLE (",
        f"        {_quoted_table(grant.model_name)},",
        f"        {_identity_filter(security, grant)}",
        "    )",
    ]
    tests = [_dimension_test(grant, dimension) for dimension in grant.dimensions]
    test = "\n".join(
        [
            "NOT ISEMPTY (",
            "            FILTER (",
            f"                {grants},",
            "                " + "\n                    && ".join(tests),
            "            )",
            "        )",
        ]
    )
    return variables, test


def table_filters(security: GoldSecuritySpec) -> dict[str, str]:
    """The DAX filter per filtered Gold table: an AND of one test per entitlement table
    and per grant table that targets it."""
    by_table: dict[
        str, list[tuple[GoldEntitlementTableSpec, GoldEntitlementTargetSpec, str]]
    ] = {}
    for table in security.entitlement_tables:
        for target in table.targets:
            by_table.setdefault(target.table_name, []).append((table, target, ""))
    grants: dict[str, list[GoldGrantTableSpec]] = {}
    for grant in security.grant_tables:
        if len(grant.dimensions) == 1:
            by_table.setdefault(grant.target_table, []).append(_as_list(grant))
        else:
            grants.setdefault(grant.target_table, []).append(grant)
    filters: dict[str, str] = {}
    for name in sorted(set(by_table) | set(grants)):
        variables: list[str] = []
        tests: list[str] = []
        for number, (table, target, usable) in enumerate(by_table.get(name, []), start=1):
            lines, test = _target_lines(security, table, target, number, usable)
            variables.extend(lines)
            tests.append(test)
        for number, grant in enumerate(grants.get(name, []), start=1):
            lines, test = _grant_lines(security, grant, number)
            variables.extend(lines)
            tests.append(test)
        filters[name] = "\n".join([*variables, "RETURN", "    " + "\n        && ".join(tests)])
    return filters


def _fenced(header: str, expression: str) -> list[str]:
    """``<header> = <DAX>``, fenced like a multi-line measure (DD-238)."""
    body = [f"\t\t\t{line}" if line.strip() else "" for line in expression.split("\n")]
    return [f"{header} = ```", *body, "\t\t\t```", ""]


def _role_permissions(security: GoldSecuritySpec, filters: dict[str, str]) -> list[str]:
    """One ``tablePermission`` per filtered table and per entitlement table."""
    row_filters = dict(filters)
    for entitlement in (*security.entitlement_tables, *security.grant_tables):
        row_filters[entitlement.model_name] = _identity_filter(security, entitlement)
    lines: list[str] = []
    for name, expression in row_filters.items():
        if "\n" in expression:
            lines.extend(_fenced(f"\ttablePermission {name}", expression)[:-1])
        else:
            lines.append(f"\ttablePermission {name} = {expression}")
        lines.append("")
    return lines


def security_tmdl(spec: DimensionalGoldSpec) -> str:
    security = spec.security
    if security is None:
        return ""
    filters = table_filters(security)
    lines = [
        f"role '{security.role}'",
        "\tmodelPermission: read",
        f'\tannotation Kairos_IdentityExpression = "{security.identity_expression}"',
        "",
        *_role_permissions(security, filters),
    ]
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
    if security is None or not (security.entitlement_tables or security.grant_tables):
        return {}
    tables: dict[str, str] = {}
    for grant in security.grant_tables:
        # The user and the dimension columns only: the grant id stays in the warehouse.
        tables[grant.model_name] = _hidden_table(
            grant.model_name,
            "grant",
            [
                (grant.user_column, "string"),
                *((item.column, item.tmdl_type) for item in grant.dimensions),
            ],
            grant.table_name,
            grant.schema,
            physical,
            connection,
        )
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
    for lookup in _lookups(security):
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
    names.update(grant.model_name for grant in security.grant_tables)
    names.update(lookup_model_name(lookup.table_name) for lookup in _lookups(security))
    return tuple(sorted(names))


def security_report(security: GoldSecuritySpec) -> dict:
    """The DD-263 part of the product report: what each filter reads and where it lands."""
    filters = table_filters(security)
    return {
        "role": security.role,
        "source": security.source_path,
        "identity_expression": security.identity_expression,
        "entitlement_tables": [
            {
                "model_table": table.model_name,
                "schema": table.schema,
                "table": table.table_name,
                "user_column": table.user_column,
                "key_column": table.key_column,
                "key_type": table.key_tmdl_type,
                "wildcard": table.wildcard or None,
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
        **(
            {
                "grant_tables": [
                    {
                        "model_table": grant.model_name,
                        "schema": grant.schema,
                        "table": grant.table_name,
                        "user_column": grant.user_column,
                        "grant_id_column": grant.grant_id_column or None,
                        "target_table": grant.target_table,
                        "dimensions": [
                            {
                                "column": item.column,
                                "type": item.tmdl_type,
                                "wildcard": item.wildcard,
                                "columns": list(item.columns),
                                **(
                                    {
                                        "lookup": {
                                            "table": item.lookup.table_name,
                                            "key_column": item.lookup.key_column,
                                            "return_column": item.lookup.return_column,
                                            "condition_column": item.lookup.condition_column,
                                            "condition_values": list(
                                                item.lookup.condition_values
                                            ),
                                        }
                                    }
                                    if item.lookup is not None
                                    else {}
                                ),
                            }
                            for item in grant.dimensions
                        ],
                    }
                    for grant in security.grant_tables
                ]
            }
            if security.grant_tables
            else {}
        ),
        "filtered_tables": sorted(filters),
        "public_tables": [
            {"table": name, "reason": reason} for name, reason in security.public_tables
        ],
        "coverage": [
            {"table": table, "entitlement_table": entitlement, "path": list(path)}
            for table, entitlement, path in security.coverage
        ],
        **{
            key: list(values)
            for key, values in (
                ("positive_tests", security.positive_tests),
                ("negative_tests", security.negative_tests),
                ("test_evidence", security.test_evidence),
            )
            if values
        },
    }
