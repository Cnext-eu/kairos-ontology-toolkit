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
- the user is identified as for an entitlement table (UPN, object ID, or either).
"""

from __future__ import annotations

from dataclasses import dataclass

Row = dict[str, object]


@dataclass(frozen=True)
class Dimension:
    column: str
    #: Columns of the target table the value is compared with; any one is enough.
    columns: tuple[str, ...]
    wildcard: object = "*"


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


def grant_matches(policy: GrantPolicy, grant: Row, row: Row) -> bool:
    """Does this one grant show this one row?"""
    for dimension in policy.dimensions:
        value = grant[dimension.column]
        if _equal(value, dimension.wildcard):
            continue
        if _blank(value) or not any(_equal(value, row[column]) for column in dimension.columns):
            return False
    return True


def visible(
    policy: GrantPolicy, grants: list[Row], rows: list[Row], upn: str, object_id: str
) -> list[Row]:
    """The rows of the target table the user's grants show."""
    mine = own_grants(policy, grants, upn, object_id)
    return [row for row in rows if any(grant_matches(policy, grant, row) for grant in mine)]
