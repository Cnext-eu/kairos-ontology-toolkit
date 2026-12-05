# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Render a shaped security policy as TMDL roles."""

from __future__ import annotations

from ..gold_specs import DimensionalGoldSpec, GoldSecurityKind


def security_tmdl(spec: DimensionalGoldSpec) -> str:
    security = spec.security
    if security is None:
        return ""
    lines: list[str] = []
    for role in security.roles:
        lines.extend(
            [
                f"role '{role}'",
                "\tmodelPermission: read",
                f'\tannotation Kairos_EntitlementSource = "{security.entitlement_source}"',
                f'\tannotation Kairos_IdentityMapping = "{security.identity_mapping}"',
                f'\tannotation Kairos_FilterDirection = "{security.filter_direction}"',
                "",
            ]
        )
        for binding in security.bindings:
            if binding.role_name != role:
                continue
            if binding.kind is GoldSecurityKind.RLS:
                lines.extend(
                    [
                        f"\ttablePermission {binding.table_name}",
                        "\t\tfilterExpression: FALSE()",
                        "",
                    ]
                )
            else:
                lines.extend(
                    [
                        (f"\tcolumnPermission {binding.table_name}.{binding.column_name}"),
                        "\t\tmetadataPermission: none",
                        "",
                    ]
                )
    return "\n".join(lines)
