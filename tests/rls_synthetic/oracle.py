# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The DD-263 semantics, from the decision record, over the *authored* policy.

Independent of the renderer: it never sees DAX. It models the two engine facts the
semantics rest on: string comparison is case-insensitive, and every role carries every
entitlement filter (so one role's visibility is the answer for a user in it).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Lookup:
    table: str
    key_column: str
    return_column: str
    condition_column: str = ""
    condition_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Target:
    table: str
    columns: tuple[str, ...]
    lookup: Lookup | None = None


@dataclass(frozen=True)
class Entitlement:
    name: str
    user_column: str
    key_column: str
    targets: tuple[Target, ...]


@dataclass(frozen=True)
class Policy:
    identity: str  # upn | objectId | upnOrObjectId
    entitlements: tuple[Entitlement, ...]
    wildcard: str = "*"
    lookup_rows: dict[str, list[dict[str, str]]] = field(default_factory=dict)


def _fold(value: str) -> str:
    return value.casefold()


def granted(policy: Policy, rows: list[tuple[str, str]], upn: str, object_id: str) -> set[str]:
    """The keys an entitlement table grants the current user, case-folded."""
    identities = {
        "upn": {upn},
        "objectId": {object_id},
        "upnOrObjectId": {upn, object_id},
    }[policy.identity]
    folded = {_fold(item) for item in identities}
    return {_fold(key) for user, key in rows if _fold(user) in folded}


def visible(
    policy: Policy,
    table: str,
    table_rows: list[dict[str, str]],
    entitlement_rows: dict[str, list[tuple[str, str]]],
    upn: str,
    object_id: str,
) -> list[dict[str, str]]:
    """The rows of *table* the user sees: AND across entitlement tables, OR across columns."""
    wildcard = _fold(policy.wildcard)
    checks = []
    for entitlement in policy.entitlements:
        for target in entitlement.targets:
            if target.table != table:
                continue
            keys = granted(policy, entitlement_rows.get(entitlement.name, []), upn, object_id)
            if target.lookup is None:
                allowed = keys
            else:
                lookup = target.lookup
                condition = {_fold(value) for value in lookup.condition_values}
                allowed = {
                    _fold(row[lookup.return_column])
                    for row in policy.lookup_rows[lookup.table]
                    if _fold(row[lookup.key_column]) in keys
                    and (not condition or _fold(row[lookup.condition_column]) in condition)
                }
            checks.append((wildcard in keys, allowed, target.columns))
    return [
        row
        for row in table_rows
        if all(
            everything or any(_fold(row[column]) in allowed for column in columns)
            for everything, allowed, columns in checks
        )
    ]
