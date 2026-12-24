# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Render a shaped security policy as one TMDL role and hidden security tables.

The role carries, for each filtered Gold table, one filter that ANDs a test per grant
table (DD-263, DD-265), plus a filter on each grant table that keeps only the user's own
rows, and one on each lookup copy that keeps only the rows the user's lookups read (#1200)
-- hidden is not secured, and a user with Build access could otherwise read everyone's
grants and the whole lookup table.

A grant table with a condition column is read only where that column holds one of the
policy's values (DD-274), wherever the user's rows are read: in both filter forms, in a
lookup copy's filter and in the grant table's own. The rows then name the data product
they are for, and one warehouse table serves several products.

A grant table has one row per grant and one column per dimension; a row of the target is
visible when any of the user's grants matches it on every dimension. Two filter forms:

- **a list** (one dimension): the user's values are read once and the target's columns
  are tested with ``IN``, optionally through a lookup. Cheap however long the list is.
- **several dimensions**: each of the user's grants is tested against the row.

The author never chooses the form; the number of dimensions does.
"""

from __future__ import annotations

from ..gold_connection import GoldDatabricksConnectionSpec
from ..gold_specs import (
    DimensionalGoldSpec,
    GoldGrantDimensionSpec,
    GoldGrantLookupSpec,
    GoldGrantTableSpec,
    GoldGrantTargetSpec,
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


def _identity_filter(security: GoldSecuritySpec, grant: GoldGrantTableSpec) -> str:
    column = _dax_column(grant.model_name, grant.user_column)
    return " || ".join(
        f"{column} = {function}" for function in _IDENTITY_FUNCTIONS[security.identity_expression]
    )


def _condition(security: GoldSecuritySpec, grant: GoldGrantTableSpec) -> str:
    """``<condition column> IN { <the policy's values> }``, or empty without a column.

    A blank or any other value is not in the set, so such a row grants nothing (DD-274).
    """
    if not grant.condition_column:
        return ""
    values = ", ".join(_dax_string(value) for value in security.condition_values)
    return f"{_dax_column(grant.model_name, grant.condition_column)} IN {{ {values} }}"


def _own_rows(security: GoldSecuritySpec, grant: GoldGrantTableSpec) -> list[str]:
    """The ``CALCULATETABLE`` filters that keep the user's rows for this product."""
    condition = _condition(security, grant)
    return [_identity_filter(security, grant), *([condition] if condition else [])]


def _wildcard_literal(dimension: GoldGrantDimensionSpec) -> str:
    """The dimension's wildcard as a DAX literal: a string, or an integer."""
    if dimension.tmdl_type == "string":
        return _dax_string(dimension.wildcard)
    return dimension.wildcard


def _usable(grant: GoldGrantTableSpec, dimension: GoldGrantDimensionSpec) -> str:
    """True for a grant value that is a real value: a blank grants nothing (DD-265)."""
    value = _dax_column(grant.model_name, dimension.column)
    if dimension.tmdl_type == "string":
        return f'TRIM ( {value} ) <> ""'
    return f"NOT ISBLANK ( {value} )"


def _allowed_lines(
    security: GoldSecuritySpec, grant: GoldGrantTableSpec, number: int
) -> tuple[list[str], str]:
    """The ``VAR`` holding the user's usable values of a one-dimension grant table."""
    (dimension,) = grant.dimensions
    allowed = f"__allowed_{number}"
    return [
        f"VAR {allowed} =",
        "    CALCULATETABLE (",
        f"        VALUES ( {_dax_column(grant.model_name, dimension.column)} ),",
        *(f"        {line}," for line in _own_rows(security, grant)),
        f"        {_usable(grant, dimension)}",
        "    )",
    ], allowed


def _list_lines(
    security: GoldSecuritySpec,
    grant: GoldGrantTableSpec,
    target: GoldGrantTargetSpec | None,
    number: int,
) -> tuple[list[str], str]:
    """Return the ``VAR`` lines for a one-dimension grant table and its boolean test.

    The user's values are read once, without the blank ones; the wildcard among them
    grants every row; otherwise the target's columns are tested with ``IN``, directly or
    through the values a lookup returns for them. Without a *target*, on a table the
    list does not apply to (#1273), the test is only that the user holds a usable value.
    """
    (dimension,) = grant.dimensions
    variables, allowed = _allowed_lines(security, grant, number)
    if target is None:
        return variables, f"NOT ISEMPTY ( {allowed} )"
    tests = [f"{_wildcard_literal(dimension)} IN {allowed}"] if dimension.wildcard else []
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
            arguments.append(f"        {_lookup_condition(copy, lookup)}")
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


def _lookup_condition(copy: str, lookup: GoldGrantLookupSpec) -> str:
    values = ", ".join(_dax_string(value) for value in lookup.condition_values)
    return f"{_dax_column(copy, lookup.condition_column)} IN {{ {values} }}"


def _lookups(
    security: GoldSecuritySpec, only: GoldGrantTableSpec | None = None
) -> list[GoldGrantLookupSpec]:
    """Every lookup a filter reads, or those of the grant table *only*."""
    return [
        target.lookup
        for grant in ((only,) if only is not None else security.grant_tables)
        for item in grant.dimensions
        for target in item.targets
        if target.lookup is not None
    ]


def _dimension_test(
    grant: GoldGrantTableSpec, dimension: GoldGrantDimensionSpec, table_name: str
) -> str:
    """One dimension of one grant against the current row of target table *table_name*.

    The wildcard matches any row. Anything else must be a real value: a blank is not
    "any", and unguarded it would match every row whose column is blank. Comparisons
    are strict (``==``): with ``=`` a blank equals zero and the empty string, so a grant
    for branch 0 would show rows with no branch, and a blank grant would be a wildcard
    of 0.

    On a table the dimension does not apply to (``grantNotApplicable``, #1197) only the
    blank guard is kept: the value is not compared, but a grant that is blank there is
    still a broken grant and matches nothing, on this table as on every other.
    """
    usable = _usable(grant, dimension)
    if not dimension.applies_on(table_name):
        return usable
    value = _dax_column(grant.model_name, dimension.column)
    matches = " || ".join(
        f"{value} == {_dax_column(table_name, column)}"
        for column in dimension.on(table_name).columns
    )
    return f"( {value} == {_wildcard_literal(dimension)} || ( {usable} && ( {matches} ) ) )"


def _grant_lines(
    security: GoldSecuritySpec, grant: GoldGrantTableSpec, table_name: str, number: int
) -> tuple[list[str], str]:
    """Return the ``VAR`` lines for a grant table with several dimensions and its test.

    The user's grants are read once; the test is true for a row of the target table
    when at least one grant matches it on every dimension. On a table no dimension
    applies to (#1273) only the blank guards are left: any usable grant shows the row.
    """
    grants = f"__grants_{number}"
    variables = [
        f"VAR {grants} =",
        "    CALCULATETABLE (",
        f"        {_quoted_table(grant.model_name)},",
        ",\n".join(f"        {line}" for line in _own_rows(security, grant)),
        "    )",
    ]
    tests = [_dimension_test(grant, dimension, table_name) for dimension in grant.dimensions]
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
    """The DAX filter per filtered Gold table: an AND of one test per grant table that
    filters it. Lists first, then the grant tables with several dimensions."""
    lists: dict[str, list[GoldGrantTableSpec]] = {}
    grants: dict[str, list[GoldGrantTableSpec]] = {}
    for grant in security.grant_tables:
        for table_name in grant.target_tables:
            group = lists if len(grant.dimensions) == 1 else grants
            group.setdefault(table_name, []).append(grant)
    filters: dict[str, str] = {}
    for name in sorted(set(lists) | set(grants)):
        variables: list[str] = []
        tests: list[str] = []
        for number, grant in enumerate(lists.get(name, []), start=1):
            (dimension,) = grant.dimensions
            target = dimension.on(name) if dimension.applies_on(name) else None
            lines, test = _list_lines(security, grant, target, number)
            variables.extend(lines)
            tests.append(test)
        for number, grant in enumerate(grants.get(name, []), start=1):
            lines, test = _grant_lines(security, grant, name, number)
            variables.extend(lines)
            tests.append(test)
        filters[name] = "\n".join([*variables, "RETURN", "    " + "\n        && ".join(tests)])
    return filters


def lookup_filters(security: GoldSecuritySpec) -> dict[str, str]:
    """The DAX filter per lookup copy: only the rows the user's own lookups read (#1200).

    A row shows when, for some lookup on the copy, its key is one of the user's values
    and it meets the lookup's condition. Those are exactly the rows :func:`_list_lines`
    reads, so no target filter changes. The wildcard adds no rows on purpose: it passes
    the target's own test without the lookup, so a user who holds it needs none.
    """
    readers: dict[str, list[tuple[GoldGrantTableSpec, list[GoldGrantLookupSpec]]]] = {}
    for grant in security.grant_tables:
        own: dict[str, list[GoldGrantLookupSpec]] = {}
        for lookup in _lookups(security, grant):
            own.setdefault(lookup_model_name(lookup.table_name), []).append(lookup)
        for copy, lookups in own.items():
            readers.setdefault(copy, []).append((grant, lookups))
    filters: dict[str, str] = {}
    for copy, grants in sorted(readers.items()):
        variables: list[str] = []
        terms: list[str] = []
        for number, (grant, lookups) in enumerate(grants, start=1):
            lines, allowed = _allowed_lines(security, grant, number)
            variables.extend(lines)
            for lookup in lookups:
                term = f"{_dax_column(copy, lookup.key_column)} IN {allowed}"
                if lookup.condition_column:
                    term = f"( {term} && {_lookup_condition(copy, lookup)} )"
                if term not in terms:  # two targets may read the same rows
                    terms.append(term)
        filters[copy] = "\n".join([*variables, "RETURN", "    " + "\n        || ".join(terms)])
    return filters


def _fenced(header: str, expression: str) -> list[str]:
    """``<header> = <DAX>``, fenced like a multi-line measure (DD-238)."""
    body = [f"\t\t\t{line}" if line.strip() else "" for line in expression.split("\n")]
    return [f"{header} = ```", *body, "\t\t\t```", ""]


def _role_permissions(security: GoldSecuritySpec, filters: dict[str, str]) -> list[str]:
    """One ``tablePermission`` per filtered table, per lookup copy and per grant table."""
    row_filters = {**filters, **lookup_filters(security)}
    for grant in security.grant_tables:
        identity, condition = _identity_filter(security, grant), _condition(security, grant)
        # Only the user's rows for this product: the others are not this model's to show.
        row_filters[grant.model_name] = (
            f"( {identity} ) && {condition}" if condition else identity
        )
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
    """Return ``{model table name: TMDL}`` for every hidden security table.

    A grant table carries only the user, the condition and the dimension columns: the
    grant id and any audit column stay in the warehouse. Lookup copies carry only the
    columns a lookup reads.
    """
    security = spec.security
    if security is None or not security.grant_tables:
        return {}
    tables: dict[str, str] = {}
    for grant in security.grant_tables:
        tables[grant.model_name] = _hidden_table(
            grant.model_name,
            "grant",
            [
                (grant.user_column, "string"),
                *([(grant.condition_column, "string")] if grant.condition_column else []),
                *((item.column, item.tmdl_type) for item in grant.dimensions),
            ],
            grant.table_name,
            grant.schema,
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
    names = {grant.model_name for grant in security.grant_tables}
    names.update(lookup_model_name(lookup.table_name) for lookup in _lookups(security))
    return tuple(sorted(names))


def _target_report(target: GoldGrantTargetSpec) -> dict:
    return {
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


def _partial_tables(security: GoldSecuritySpec) -> dict[str, dict[str, list[dict]]]:
    """Per grant table model: each table some dimensions do not apply to, with them and
    their reasons (#1197), so the exceptions of one table read together."""
    result: dict[str, dict[str, list[dict]]] = {}
    for grant in security.grant_tables:
        for item in grant.dimensions:
            for name, reason in item.not_applicable:
                tables = result.setdefault(grant.model_name, {})
                tables.setdefault(name, []).append({"dimension": item.column, "reason": reason})
    return {model: dict(sorted(tables.items())) for model, tables in result.items()}


def security_report(security: GoldSecuritySpec) -> dict:
    """The security part of the product report: what each filter reads and where it lands."""
    filters = table_filters(security)
    partial = _partial_tables(security)
    return {
        "role": security.role,
        "source": security.source_path,
        "identity_expression": security.identity_expression,
        **(
            {"grant_condition_values": list(security.condition_values)}
            if security.condition_values
            else {}
        ),
        "grant_tables": [
            {
                "model_table": grant.model_name,
                "schema": grant.schema,
                "table": grant.table_name,
                "user_column": grant.user_column,
                "grant_id_column": grant.grant_id_column or None,
                # Present only when the policy reads rows by data product (DD-274); null
                # marks a grant table read whole (security.grant-table-unscoped).
                **(
                    {"condition_column": grant.condition_column or None}
                    if security.condition_values
                    else {}
                ),
                "target_tables": list(grant.target_tables),
                # "list": read once, tested with IN. "grants": each grant against each row.
                "filter": "list" if len(grant.dimensions) == 1 else "grants",
                "dimensions": [
                    {
                        "column": item.column,
                        "type": item.tmdl_type,
                        "wildcard": item.wildcard,
                        "targets": [_target_report(target) for target in item.targets],
                        **(
                            {
                                "not_applicable": [
                                    {"table": name, "reason": reason}
                                    for name, reason in item.not_applicable
                                ]
                            }
                            if item.not_applicable
                            else {}
                        ),
                    }
                    for item in grant.dimensions
                ],
                **(
                    {"partial_tables": partial[grant.model_name]}
                    if grant.model_name in partial
                    else {}
                ),
            }
            for grant in security.grant_tables
        ],
        "filtered_tables": sorted(filters),
        # Hidden copies the lookups read, each filtered to the user's own rows (#1200).
        "filtered_lookups": sorted(lookup_filters(security)),
        "public_tables": [
            {"table": name, "reason": reason} for name, reason in security.public_tables
        ],
        "coverage": [
            {
                "table": table,
                "grant_table": grant,
                "path": list(path),
                # The filter starts on a table some dimensions do not apply to (#1197).
                **({"partial": True} if path[0] in partial.get(grant, {}) else {}),
            }
            for table, grant, path in security.coverage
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
