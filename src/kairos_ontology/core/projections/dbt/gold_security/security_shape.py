# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Check an authored security policy against the shaped Gold tables.

``aliases`` is the caller's table-alias index (``gold_shape._table_aliases``): passed in,
not imported, so this module never imports the shaper that calls it.
"""

from __future__ import annotations

from ..gold_specs import (
    GoldColumnSpec,
    GoldContractError,
    GoldEntitlementLookupSpec,
    GoldEntitlementTableSpec,
    GoldEntitlementTargetSpec,
    GoldGrantDimensionSpec,
    GoldGrantTableSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import (
    CanonicalTypeKind,
    EntitlementKeyType,
    EntitlementTableSpec,
    EntitlementTargetSpec,
    GoldTableRole,
    GrantTableSpec,
    SecurityPolicySpec,
)


def _fail(
    code: str,
    message: str,
    *,
    rule_id: str,
    resource_uri: str = "",
) -> None:
    raise GoldContractError(
        code,
        message,
        rule_id=rule_id,
        resource_uri=resource_uri,
    )


_DYNAMIC_RULE = "DD-263-security"
_INTEGER_KINDS = frozenset(
    {CanonicalTypeKind.INT16, CanonicalTypeKind.INT32, CanonicalTypeKind.INT64}
)
#: The TMDL type an entitlement key column is declared with.
_KEY_TMDL = {EntitlementKeyType.STRING: "string", EntitlementKeyType.INTEGER: "int64"}


def _key_type_matches(key_type: EntitlementKeyType, column: GoldColumnSpec) -> bool:
    if key_type is EntitlementKeyType.STRING:
        return column.canonical_type.kind is CanonicalTypeKind.STRING
    return column.canonical_type.kind in _INTEGER_KINDS


def _is_generated_key(column: GoldColumnSpec) -> bool:
    """A surrogate or generated join key: never what an access-management app grants on.

    Permission tables hold business references; a fact's foreign keys are generated
    ``{target}_sk`` surrogates (DD-133). Matching one against the other compiles, then
    silently shows every user nothing. A *mapped* foreign key carries a ``property:``
    provenance tag (the same signal ``gold_shape._is_hidden_by_role`` uses).
    """
    if column.role == "surrogate-join-key":
        return True
    return column.role == "foreign-key" and not any(
        item.startswith("property:") for item in column.provenance
    )


def _column(
    table: GoldTableSpec, name: str, value: str, resource_uri: str, code: str
) -> GoldColumnSpec:
    for column in table.columns:
        if column.name == name:
            return column
    _fail(
        code,
        f"{value!r} does not name an emitted column of Gold table {table.name!r}",
        rule_id=_DYNAMIC_RULE,
        resource_uri=resource_uri,
    )
    raise AssertionError("unreachable")


def _business_key(
    column: GoldColumnSpec,
    key_type: EntitlementKeyType,
    value: str,
    resource_uri: str,
) -> None:
    if _is_generated_key(column):
        _fail(
            "security.surrogate-target",
            (
                f"{value!r} is a generated surrogate or join key; entitlement tables hold "
                "business references, so target the business-key column (or reach it "
                "through a lookup)"
            ),
            rule_id=_DYNAMIC_RULE,
            resource_uri=resource_uri,
        )
    if not _key_type_matches(key_type, column):
        _fail(
            "security.key-type-mismatch",
            (
                f"{value!r} is {column.canonical_type.kind.value} but the entitlement key "
                f"is {key_type.value}; the comparison would never match"
            ),
            rule_id=_DYNAMIC_RULE,
            resource_uri=resource_uri,
        )


def _shape_lookup(
    target: EntitlementTargetSpec,
    key_type: EntitlementKeyType,
    resource_uri: str,
    target_columns: tuple[GoldColumnSpec, ...],
    aliases: dict[str, GoldTableSpec],
) -> GoldEntitlementLookupSpec:
    lookup = target.lookup
    assert lookup is not None
    source = aliases.get(lookup.table.casefold())
    if source is None:
        _fail(
            "security.lookup-column-unknown",
            f"lookupTable {lookup.table!r} is not a Gold table of this product",
            rule_id=_DYNAMIC_RULE,
            resource_uri=resource_uri,
        )
        raise AssertionError("unreachable")
    code = "security.lookup-column-unknown"
    key = _column(source, lookup.key_column, lookup.key_column, resource_uri, code)
    _business_key(key, key_type, f"{source.name}.{key.name}", resource_uri)
    returned = _column(source, lookup.return_column, lookup.return_column, resource_uri, code)
    for target_column in target_columns:  # several columns are an OR (#1189)
        if returned.canonical_type.kind is not target_column.canonical_type.kind:
            _fail(
                "security.key-type-mismatch",
                (
                    f"lookupReturnColumn {source.name}.{returned.name} is "
                    f"{returned.canonical_type.kind.value} but target column "
                    f"{target_column.name} is {target_column.canonical_type.kind.value}"
                ),
                rule_id=_DYNAMIC_RULE,
                resource_uri=resource_uri,
            )
    if lookup.condition_column:
        _column(source, lookup.condition_column, lookup.condition_column, resource_uri, code)
    return GoldEntitlementLookupSpec(
        table_name=source.name,
        key_column=key.name,
        return_column=returned.name,
        condition_column=lookup.condition_column,
        condition_values=lookup.condition_values,
    )


def _shape_target(
    target: EntitlementTargetSpec,
    key_type: EntitlementKeyType,
    resource_uri: str,
    aliases: dict[str, GoldTableSpec],
) -> GoldEntitlementTargetSpec:
    """Resolve one target: of an entitlement table, or of a grant dimension (DD-265)."""
    table_part = target.columns[0].split(".", 1)[0]
    gold_table = aliases.get(table_part.casefold())
    if gold_table is None:
        _fail(
            "security.unknown-target-column",
            f"target {target.columns[0]!r} names no Gold table of this product",
            rule_id=_DYNAMIC_RULE,
            resource_uri=resource_uri,
        )
        raise AssertionError("unreachable")
    columns: list[GoldColumnSpec] = []
    for value in target.columns:
        column = _column(
            gold_table,
            value.split(".", 1)[1],
            value,
            resource_uri,
            "security.unknown-target-column",
        )
        if target.lookup is None:
            _business_key(column, key_type, value, resource_uri)
        columns.append(column)
    lookup = None
    if target.lookup is not None:
        lookup = _shape_lookup(target, key_type, resource_uri, tuple(columns), aliases)
    return GoldEntitlementTargetSpec(
        table_name=gold_table.name,
        columns=tuple(column.name for column in columns),
        lookup=lookup,
    )


def _shape_grant_table(
    grant: GrantTableSpec,
    aliases: dict[str, GoldTableSpec],
    findings: list[GoldContractError],
) -> GoldGrantTableSpec | None:
    """Resolve a grant table against the product's tables (DD-265).

    A grant is matched on one row, so every dimension must be on the Gold table whose
    row filter tests the user's grants. A grant table may filter several tables; every
    dimension then names its columns on each of them. Each target obeys the rules of an
    entitlement target (a business key of the dimension's type).
    """
    before = len(findings)
    label = f"{grant.schema}.{grant.table_name}"
    dimensions: list[GoldGrantDimensionSpec] = []
    for item in grant.dimensions:
        shaped: list[GoldEntitlementTargetSpec] = []
        for target in item.targets:
            try:
                shaped.append(_shape_target(target, item.key_type, grant.resource_uri, aliases))
            except GoldContractError as exc:
                findings.append(exc)
        names = [target.table_name for target in shaped]
        if len(set(names)) != len(names):  # two names of one table: a class and its alias
            findings.append(
                GoldContractError(
                    "security.invalid-target",
                    f"dimension {item.column!r} of grant table {label} targets one table "
                    "twice; list every column of a table in one grantTarget",
                    rule_id=_DYNAMIC_RULE,
                    resource_uri=grant.resource_uri,
                )
            )
        dimensions.append(
            GoldGrantDimensionSpec(
                column=item.column,
                tmdl_type=_KEY_TMDL[item.key_type],
                wildcard=item.wildcard,
                targets=tuple(sorted(shaped, key=lambda target: target.table_name)),
            )
        )
    if len(findings) > before:
        return None
    covered = {
        item.column: tuple(target.table_name for target in item.targets) for item in dimensions
    }
    if len(set(covered.values())) > 1:
        listed = "; ".join(f"{column}: {', '.join(tables)}" for column, tables in covered.items())
        findings.append(
            GoldContractError(
                "security.grant-dimension-table-mismatch",
                (
                    f"the dimensions of grant table {label} are not on the same Gold tables "
                    f"({listed}); a grant is matched on one row, so every dimension must be "
                    "a column of each table the grant table filters. Bring the value onto "
                    "that table in Gold, or give that dimension a grant table of its own"
                ),
                rule_id=_DYNAMIC_RULE,
                resource_uri=grant.resource_uri,
            )
        )
        return None
    return GoldGrantTableSpec(
        model_name=f"grant_{grant.table_name}",
        schema=grant.schema,
        table_name=grant.table_name,
        user_column=grant.user_column,
        grant_id_column=grant.grant_id_column,
        target_tables=next(iter(covered.values())),
        dimensions=tuple(dimensions),
    )


def _shape_entitlement_table(
    table: EntitlementTableSpec,
    aliases: dict[str, GoldTableSpec],
    findings: list[GoldContractError],
) -> GoldEntitlementTableSpec:
    targets: list[GoldEntitlementTargetSpec] = []
    for target in table.targets:
        try:
            targets.append(_shape_target(target, table.key_type, table.resource_uri, aliases))
        except GoldContractError as exc:
            findings.append(exc)
    return GoldEntitlementTableSpec(
        model_name=f"entitlement_{table.table_name}",
        schema=table.schema,
        table_name=table.table_name,
        user_column=table.user_column,
        key_column=table.key_column,
        key_tmdl_type=_KEY_TMDL[table.key_type],
        targets=tuple(sorted(targets, key=lambda item: item.table_name)),
        wildcard=table.wildcard,
    )


def _shape_entitlements(
    source: SecurityPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    aliases: dict[str, GoldTableSpec],
    findings: list[GoldContractError],
) -> tuple[tuple[GoldEntitlementTableSpec, ...], tuple[GoldGrantTableSpec, ...]]:
    """The entitlement tables and the grant tables, each under a model name of its own."""
    shaped = tuple(
        _shape_entitlement_table(item, aliases, findings) for item in source.entitlement_tables
    )
    grants = tuple(
        grant
        for grant in (
            _shape_grant_table(item, aliases, findings) for item in source.grant_tables
        )
        if grant is not None
    )
    taken = {table.name.casefold() for table in tables}
    for item in (*shaped, *grants):
        if item.model_name.casefold() in taken:
            findings.append(
                GoldContractError(
                    "security.entitlement-name-collision",
                    (
                        f"entitlement table {item.schema}.{item.table_name} would be carried "
                        f"as {item.model_name!r}, which another model table already uses"
                    ),
                    rule_id=_DYNAMIC_RULE,
                    resource_uri=source.resource_uri,
                )
            )
        taken.add(item.model_name.casefold())
    return shaped, grants


def _shape_protected(
    source: SecurityPolicySpec,
    aliases: dict[str, GoldTableSpec],
    findings: list[GoldContractError],
) -> tuple[str, ...]:
    """Resolve ``securityProtectedTable`` to dimension model names."""
    names: set[str] = set()
    for value in source.protected_tables:
        table = aliases.get(value.casefold())
        if table is None:
            problem = "names no Gold table of this product"
        elif table.role is not GoldTableRole.DIMENSION:
            problem = (
                f"is a {table.role.value}; facts and bridges are always secured, only a "
                "dimension is listed here"
            )
        else:
            names.add(table.name)
            continue
        findings.append(
            GoldContractError(
                "security.unknown-protected-table",
                f"securityProtectedTable {value!r} {problem}",
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
        )
    return tuple(sorted(names))


def _shape_public(
    source: SecurityPolicySpec,
    aliases: dict[str, GoldTableSpec],
    entitlements: tuple[GoldEntitlementTableSpec, ...],
    findings: list[GoldContractError],
    grants: tuple[GoldGrantTableSpec, ...] = (),
) -> tuple[tuple[str, str], ...]:
    """Resolve ``securityPublicTable`` to fact and bridge model names."""
    targeted = {
        target.table_name.casefold() for item in entitlements for target in item.targets
    }
    targeted |= {name.casefold() for item in grants for name in item.target_tables}
    resolved: dict[str, str] = {}
    for value, reason in source.public_tables:
        table = aliases.get(value.casefold())
        if table is None:
            problem = "names no Gold table of this product"
        elif table.role is GoldTableRole.DIMENSION:
            problem = "is a dimension, and dimensions are public unless protected already"
        elif table.name.casefold() in targeted:
            problem = "is also an entitlement target; a table is filtered or public, not both"
        else:
            resolved[table.name] = reason
            continue
        findings.append(
            GoldContractError(
                "security.invalid-public-table",
                f"securityPublicTable {value!r} {problem}",
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
        )
    return tuple(sorted(resolved.items()))


def shape_security(
    source: SecurityPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    aliases: dict[str, GoldTableSpec],
) -> GoldSecuritySpec:
    """Resolve a product's policy against that product's shaped tables (DD-263).

    Always called on the whole product, so every table a policy names is known. Every
    target, protected and public table is checked; all failures are raised together.
    """
    findings: list[GoldContractError] = []
    entitlements, grants = _shape_entitlements(source, tables, aliases, findings)
    protected = _shape_protected(source, aliases, findings)
    public = _shape_public(source, aliases, entitlements, findings, grants)
    if findings:
        raise GoldContractError.collected(findings)
    return GoldSecuritySpec(
        resource_uri=source.resource_uri,
        identity_expression=source.identity_expression.value,
        entitlement_tables=entitlements,
        grant_tables=grants,
        role=source.role,
        source_path=source.source_path,
        positive_tests=source.positive_tests,
        negative_tests=source.negative_tests,
        test_evidence=source.test_evidence,
        wildcard=source.wildcard,
        protected_tables=protected,
        public_tables=public,
    )
