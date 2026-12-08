# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The DD-263 semantics, from the decision record, over the *authored* policy.

Independent of the renderer: it never sees DAX. It models the engine facts the semantics
rest on: string comparison is case-insensitive; a policy has one role, so its visibility
is the answer for a user in it; a filter flows from the one side of an active relationship
to the many side, through as many tables as the chain has; and a many-side row whose key
matches no one-side row hangs off the one side's blank row, which survives only a filter that
keeps every real row of that table. So an orphan is visible to a user who sees every row of
the dimension (the full wildcard) and to nobody else. The dev Fabric run established that on
2026-12-06 (#1178): ``global`` saw the orphan invoices, every restricted persona did not.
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
class GrantList:
    name: str
    user_column: str
    key_column: str
    targets: tuple[Target, ...]


@dataclass(frozen=True)
class Policy:
    identity: str  # upn | objectId | upnOrObjectId
    lists: tuple[GrantList, ...]
    wildcard: str = "*"
    lookup_rows: dict[str, list[dict[str, str]]] = field(default_factory=dict)


def _fold(value: str) -> str:
    return value.casefold()


def granted(policy: Policy, rows: list[tuple[str, str]], upn: str, object_id: str) -> set[str]:
    """The values a list (a one-dimension grant table) grants the current user, case-folded."""
    identities = {
        "upn": {upn},
        "objectId": {object_id},
        "upnOrObjectId": {upn, object_id},
    }[policy.identity]
    folded = {_fold(item) for item in identities}
    # A blank value in the list grants nothing (DD-265): it is not the wildcard, and it
    # does not match a row whose column is blank.
    return {_fold(key) for user, key in rows if _fold(user) in folded and key.strip()}


@dataclass(frozen=True)
class Relationship:
    """An active many-to-one relationship: a filter flows from *one* to *many* only."""

    many_table: str
    many_column: str
    one_table: str
    one_column: str


def visible_product(
    policy: Policy,
    tables: dict[str, list[dict[str, str]]],
    relationships: tuple[Relationship, ...],
    grant_rows: dict[str, list[tuple[str, str]]],
    upn: str,
    object_id: str,
) -> dict[str, list[dict[str, str]]]:
    """Every table's visible rows: its own filter, then the filters of the tables above it.

    A table with no target and no relationship (a public fact) is left whole.
    """
    shown = {
        name: visible(policy, name, rows, grant_rows, upn, object_id)
        for name, rows in tables.items()
    }
    return propagate(shown, relationships, tables)


def propagate(
    shown: dict[str, list[dict[str, str]]],
    relationships: tuple[Relationship, ...],
    tables: dict[str, list[dict[str, str]]],
) -> dict[str, list[dict[str, str]]]:
    """Carry each table's visible rows down every relationship chain, top first.

    A row on the many side survives only if the one-side row it points at is visible. An
    orphan points at the blank row, visible only when the one side kept every real row.
    Keys are surrogate-like here, so the join is exact, not case-folded. *tables* holds
    every table's rows before any filter.
    """
    whole = {name: len(rows) for name, rows in tables.items()}
    shown = dict(shown)
    pending = list(relationships)
    while pending:
        ready = [
            item
            for item in pending
            if not any(other.many_table == item.one_table for other in pending)
        ]
        if not ready:
            raise ValueError("relationships form a cycle")
        for item in ready:
            keys = {row[item.one_column] for row in shown[item.one_table]}
            every = {row[item.one_column] for row in tables[item.one_table]}
            blank_row = len(shown[item.one_table]) == whole[item.one_table]
            shown[item.many_table] = [
                row
                for row in shown[item.many_table]
                if row[item.many_column] in keys
                or (blank_row and row[item.many_column] not in every)
            ]
            pending.remove(item)
    return shown


def visible(
    policy: Policy,
    table: str,
    table_rows: list[dict[str, str]],
    grant_rows: dict[str, list[tuple[str, str]]],
    upn: str,
    object_id: str,
) -> list[dict[str, str]]:
    """The rows of *table* the user sees: AND across grant tables, OR across columns."""
    wildcard = _fold(policy.wildcard)
    checks = []
    for grant in policy.lists:
        for target in grant.targets:
            if target.table != table:
                continue
            keys = granted(policy, grant_rows.get(grant.name, []), upn, object_id)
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
