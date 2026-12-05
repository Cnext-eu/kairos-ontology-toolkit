# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Check an authored security policy against the shaped Gold tables.

``aliases`` is the caller's table-alias index (``gold_shape._table_aliases``): passed in,
not imported, so this module never imports the shaper that calls it.
"""

from __future__ import annotations

import re

from ..gold_specs import (
    GoldColumnSpec,
    GoldContractError,
    GoldEntitlementLookupSpec,
    GoldEntitlementTableSpec,
    GoldEntitlementTargetSpec,
    GoldSecurityBindingSpec,
    GoldSecurityKind,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import (
    CanonicalTypeKind,
    EntitlementKeyType,
    EntitlementTableSpec,
    EntitlementTargetSpec,
    GoldTableRole,
    MedallionPolicySpec,
    SecurityPolicySpec,
)

_SECURITY_BINDING = re.compile(
    r"^(?P<table>[A-Za-z_][A-Za-z0-9_]*)\."
    r"(?P<column>[A-Za-z_][A-Za-z0-9_]*)="
    r"(?P<role>[A-Za-z_][A-Za-z0-9_]*):(?P<kind>RLS|OLS)$"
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
    table: EntitlementTableSpec,
    target_column: GoldColumnSpec,
    aliases: dict[str, GoldTableSpec],
    deferred: list[tuple[str, str]] | None,
) -> GoldEntitlementLookupSpec | None:
    lookup = target.lookup
    assert lookup is not None
    source = aliases.get(lookup.table.casefold())
    if source is None:
        if deferred is not None:
            deferred.append(("lookupTable", lookup.table))
            return None
        _fail(
            "security.lookup-column-unknown",
            f"lookupTable {lookup.table!r} is not a Gold table of this product",
            rule_id=_DYNAMIC_RULE,
            resource_uri=table.resource_uri,
        )
    code = "security.lookup-column-unknown"
    key = _column(source, lookup.key_column, lookup.key_column, table.resource_uri, code)
    _business_key(key, table.key_type, f"{source.name}.{key.name}", table.resource_uri)
    returned = _column(source, lookup.return_column, lookup.return_column, table.resource_uri, code)
    if returned.canonical_type.kind is not target_column.canonical_type.kind:
        _fail(
            "security.key-type-mismatch",
            (
                f"lookupReturnColumn {source.name}.{returned.name} is "
                f"{returned.canonical_type.kind.value} but target column "
                f"{target_column.name} is {target_column.canonical_type.kind.value}"
            ),
            rule_id=_DYNAMIC_RULE,
            resource_uri=table.resource_uri,
        )
    if lookup.condition_column:
        _column(source, lookup.condition_column, lookup.condition_column, table.resource_uri, code)
    return GoldEntitlementLookupSpec(
        table_name=source.name,
        key_column=key.name,
        return_column=returned.name,
        condition_column=lookup.condition_column,
        condition_values=lookup.condition_values,
    )


def _shape_entitlement_table(
    table: EntitlementTableSpec,
    aliases: dict[str, GoldTableSpec],
    deferred: list[tuple[str, str]] | None,
) -> GoldEntitlementTableSpec:
    targets: list[GoldEntitlementTargetSpec] = []
    for target in table.targets:
        table_part = target.columns[0].split(".", 1)[0]
        gold_table = aliases.get(table_part.casefold())
        if gold_table is None:
            if deferred is not None:
                # Another domain's table: unknowable on a single-domain compile, checked
                # when the whole product is shaped (#1003).
                deferred.extend(("entitlementTarget", value) for value in target.columns)
                continue
            _fail(
                "security.unknown-target-column",
                f"target {target.columns[0]!r} names no Gold table of this product",
                rule_id=_DYNAMIC_RULE,
                resource_uri=table.resource_uri,
            )
        columns: list[str] = []
        for value in target.columns:
            column = _column(
                gold_table,
                value.split(".", 1)[1],
                value,
                table.resource_uri,
                "security.unknown-target-column",
            )
            if target.lookup is None:
                _business_key(column, table.key_type, value, table.resource_uri)
            columns.append(column.name)
        lookup = None
        if target.lookup is not None:
            target_column = _column(
                gold_table,
                columns[0],
                target.columns[0],
                table.resource_uri,
                "security.unknown-target-column",
            )
            lookup = _shape_lookup(target, table, target_column, aliases, deferred)
            if lookup is None:
                continue
        targets.append(
            GoldEntitlementTargetSpec(
                table_name=gold_table.name, columns=tuple(columns), lookup=lookup
            )
        )
    return GoldEntitlementTableSpec(
        model_name=f"entitlement_{table.table_name}",
        schema=table.schema,
        table_name=table.table_name,
        user_column=table.user_column,
        key_column=table.key_column,
        key_tmdl_type=_KEY_TMDL[table.key_type],
        targets=tuple(sorted(targets, key=lambda item: item.table_name)),
    )


def _shape_entitlements(
    source: SecurityPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    aliases: dict[str, GoldTableSpec],
    bindings: list[GoldSecurityBindingSpec],
    deferred: list[tuple[str, str]] | None,
) -> tuple[GoldEntitlementTableSpec, ...]:
    shaped = tuple(
        _shape_entitlement_table(item, aliases, deferred) for item in source.entitlement_tables
    )
    taken = {table.name.casefold() for table in tables}
    for item in shaped:
        if item.model_name.casefold() in taken:
            _fail(
                "security.entitlement-name-collision",
                (
                    f"entitlement table {item.schema}.{item.table_name} would be carried as "
                    f"{item.model_name!r}, which another model table already uses"
                ),
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
        taken.add(item.model_name.casefold())
    filtered = {target.table_name for item in shaped for target in item.targets}
    for binding in bindings:
        if binding.kind is GoldSecurityKind.RLS and binding.table_name in filtered:
            _fail(
                "security.double-rls",
                (
                    f"{binding.table_name} has both a placeholder RLS binding and an "
                    "entitlement filter; one role carries one table permission per table, "
                    "so remove the securityBinding"
                ),
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
    return shaped


def _shape_protected(
    source: SecurityPolicySpec,
    aliases: dict[str, GoldTableSpec],
    deferred: list[tuple[str, str]] | None,
) -> tuple[str, ...]:
    """Resolve ``securityProtectedTable`` to dimension model names."""
    names: set[str] = set()
    for value in source.protected_tables:
        table = aliases.get(value.casefold())
        if table is None:
            if deferred is not None:
                deferred.append(("securityProtectedTable", value))
                continue
            _fail(
                "security.unknown-protected-table",
                f"securityProtectedTable {value!r} names no Gold table of this product",
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
        if table.role is not GoldTableRole.DIMENSION:
            _fail(
                "security.unknown-protected-table",
                (
                    f"securityProtectedTable {value!r} is a {table.role.value}; facts and "
                    "bridges are always secured, only a dimension is listed here"
                ),
                rule_id=_DYNAMIC_RULE,
                resource_uri=source.resource_uri,
            )
        names.add(table.name)
    return tuple(sorted(names))


def _shape_public(
    source: SecurityPolicySpec,
    aliases: dict[str, GoldTableSpec],
    deferred: list[tuple[str, str]] | None,
    entitlements: tuple[GoldEntitlementTableSpec, ...],
) -> tuple[tuple[str, str], ...]:
    """Resolve ``securityPublicTable`` to fact and bridge model names."""
    targeted = {
        target.table_name.casefold() for item in entitlements for target in item.targets
    }
    resolved: dict[str, str] = {}
    for value, reason in source.public_tables:
        table = aliases.get(value.casefold())
        if table is None:
            if deferred is not None:
                deferred.append(("securityPublicTable", value))
                continue
            problem = "names no Gold table of this product"
        elif table.role is GoldTableRole.DIMENSION:
            problem = "is a dimension, and dimensions are public unless protected already"
        elif table.name.casefold() in targeted:
            problem = "is also an entitlement target; a table is filtered or public, not both"
        else:
            resolved[table.name] = reason
            continue
        _fail(
            "security.invalid-public-table",
            f"securityPublicTable {value!r} {problem}",
            rule_id=_DYNAMIC_RULE,
            resource_uri=source.resource_uri,
        )
    return tuple(sorted(resolved.items()))


def shape_security(
    policy: MedallionPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    aliases: dict[str, GoldTableSpec],
    deferred: list[tuple[str, str]] | None = None,
) -> GoldSecuritySpec | None:
    """Resolve the policy against the shaped tables.

    *deferred* is a list on a single-domain compile: an entitlement target on another
    domain's table is recorded there instead of failing, and the whole-product shaping
    checks it (#1003). Placeholder bindings keep their pre-DD-263 behaviour.
    """
    source = policy.gold.security
    if source is None:
        return None
    roles = frozenset(source.role_policies.value)
    bindings: list[GoldSecurityBindingSpec] = []
    for value in source.bindings.value:
        match = _SECURITY_BINDING.fullmatch(value)
        if match is None:
            _fail(
                "security.invalid-binding",
                (f"securityBinding {value!r} must use Table.column=Role:RLS|OLS"),
                rule_id="DD-113-security",
                resource_uri=source.resource_uri,
            )
        role = match.group("role")
        if role not in roles:
            _fail(
                "security.unknown-role",
                f"security binding references undeclared role {role!r}",
                rule_id="DD-113-security",
                resource_uri=source.resource_uri,
            )
        table = aliases.get(match.group("table").casefold())
        column_name = match.group("column")
        if table is None or not any(column.name == column_name for column in table.columns):
            _fail(
                "security.missing-column-binding",
                f"security binding {value!r} does not bind an emitted Gold column",
                rule_id="DD-113-security",
                resource_uri=source.resource_uri,
            )
        bindings.append(
            GoldSecurityBindingSpec(
                table_name=table.name,
                column_name=column_name,
                role_name=role,
                kind=GoldSecurityKind(match.group("kind")),
            )
        )
    entitlements = _shape_entitlements(source, tables, aliases, bindings, deferred)
    protected = _shape_protected(source, aliases, deferred) if entitlements else ()
    public = _shape_public(source, aliases, deferred, entitlements) if entitlements else ()
    return GoldSecuritySpec(
        resource_uri=source.resource_uri,
        entitlement_source=source.entitlement_source.value,
        identity_mapping=source.identity_mapping.value,
        roles=tuple(sorted(roles)),
        filter_direction=source.filter_direction.value,
        bindings=tuple(
            sorted(
                bindings,
                key=lambda item: (
                    item.role_name,
                    item.kind.value,
                    item.table_name,
                    item.column_name,
                ),
            )
        ),
        positive_tests=source.positive_tests.value,
        negative_tests=source.negative_tests.value,
        test_evidence=source.test_evidence.value,
        fail_closed=source.fail_closed.value,
        identity_expression=(
            source.identity_expression.value if source.identity_expression is not None else ""
        ),
        wildcard=source.wildcard,
        entitlement_tables=entitlements,
        protected_tables=protected,
        public_tables=public,
    )
