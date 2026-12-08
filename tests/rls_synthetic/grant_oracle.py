# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The DD-265 grant-table semantics, from the decision record, in plain Python.

Independent of the renderer: it never sees DAX. A grant table has one row per grant and
one column per dimension. For one user, on the one Gold table the dimensions are on:

- a row is visible when **any** of the user's grants matches it on **every** dimension;
- a dimension matches when the grant holds the dimension's wildcard, or a real value that
  equals one of the dimension's columns on that row;
- a grant with a null or blank value in a dimension grants nothing: a blank is not the
  wildcard, and it does not match a row whose column is blank either;
- text is compared case-insensitively, as the engine compares it; a number is compared as
  a number, and a blank column never equals a value;
- a grant table with **one** dimension is a list, and only there the value may be looked
  up in another table first: it then matches what the lookup returns for it. A grant with
  several conditions reads every one of them from the row itself;
- the user is identified as for an entitlement table (UPN, object ID, or either).
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.rls_synthetic.oracle import Lookup

Row = dict[str, object]


@dataclass(frozen=True)
class Dimension:
    column: str
    #: Columns of the target table the value is compared with; any one is enough.
    columns: tuple[str, ...]
    wildcard: object = "*"
    #: Only on the one dimension of a list: the value is looked up in another table first.
    lookup: Lookup | None = None


@dataclass(frozen=True)
class GrantPolicy:
    identity: str  # upn | objectId | upnOrObjectId
    user_column: str
    dimensions: tuple[Dimension, ...]


def _fold(value: object) -> object:
    return value.casefold() if isinstance(value, str) else value


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _equal(left: object, right: object) -> bool:
    if _blank(left) or _blank(right) or isinstance(left, str) != isinstance(right, str):
        return False
    return _fold(left) == _fold(right)


def own_grants(policy: GrantPolicy, grants: list[Row], upn: str, object_id: str) -> list[Row]:
    """The grants stored under the current user's identity."""
    identities = {
        "upn": {upn},
        "objectId": {object_id},
        "upnOrObjectId": {upn, object_id},
    }[policy.identity]
    folded = {item.casefold() for item in identities}
    return [
        grant
        for grant in grants
        if isinstance(grant[policy.user_column], str)
        and grant[policy.user_column].casefold() in folded
    ]


def _looked_up(lookup: Lookup, value: object, lookups: dict[str, list[Row]]) -> list[object]:
    """What the lookup returns for a granted value: the return column of every lookup row
    whose key column holds the value and whose condition column, if any, holds one of the
    condition values."""
    allowed = {item.casefold() for item in lookup.condition_values}
    return [
        item[lookup.return_column]
        for item in lookups.get(lookup.table, [])
        if _equal(value, item[lookup.key_column])
        and (not allowed or str(item[lookup.condition_column]).casefold() in allowed)
    ]


def grant_matches(
    policy: GrantPolicy, grant: Row, row: Row, lookups: dict[str, list[Row]] | None = None
) -> bool:
    """Does this one grant show this one row?"""
    for dimension in policy.dimensions:
        value = grant[dimension.column]
        if _equal(value, dimension.wildcard):
            continue
        if _blank(value):
            return False
        candidates = [value]
        if dimension.lookup is not None:
            candidates = _looked_up(dimension.lookup, value, lookups or {})
        if not any(
            _equal(candidate, row[column])
            for candidate in candidates
            for column in dimension.columns
        ):
            return False
    return True


def visible(
    policy: GrantPolicy,
    grants: list[Row],
    rows: list[Row],
    upn: str,
    object_id: str,
    lookups: dict[str, list[Row]] | None = None,
) -> list[Row]:
    """The rows of the target table the user's grants show."""
    mine = own_grants(policy, grants, upn, object_id)
    return [
        row for row in rows if any(grant_matches(policy, grant, row, lookups) for grant in mine)
    ]
