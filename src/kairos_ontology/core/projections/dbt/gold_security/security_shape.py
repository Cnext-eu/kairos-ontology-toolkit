# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Check an authored security policy against the shaped Gold tables.

``aliases`` is the caller's table-alias index (``gold_shape._table_aliases``): passed in,
not imported, so this module never imports the shaper that calls it.
"""

from __future__ import annotations

import re

from ..gold_specs import (
    GoldContractError,
    GoldSecurityBindingSpec,
    GoldSecurityKind,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import MedallionPolicySpec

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


def shape_security(
    policy: MedallionPolicySpec,
    tables: tuple[GoldTableSpec, ...],
    aliases: dict[str, GoldTableSpec],
) -> GoldSecuritySpec | None:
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
    )
