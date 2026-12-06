# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A narrow interpreter of the row filters ``security_render`` emits (DD-263).

It knows exactly the shapes the renderer writes and raises :class:`UnknownShape` on
anything else, so a change to the generated DAX fails these tests instead of passing
them unread. String comparison is case-insensitive, as in the engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class UnknownShape(ValueError):
    """The generated DAX holds a construct this interpreter does not model."""


_FUNCTIONS = {"USERPRINCIPALNAME ()": "upn", "USEROBJECTID ()": "objectId"}
_COLUMN = r"'(?P<{0}t>[^']+)'\[(?P<{0}c>[^\]]+)\]"
_ALLOWED = re.compile(
    r"VAR (?P<var>__allowed_\d+) =\s*CALCULATETABLE \(\s*VALUES \( "
    + _COLUMN.format("k")
    + r" \),\s*(?P<who>.+?)\n\s*\)",
    re.DOTALL,
)
_REACHED = re.compile(
    r"VAR (?P<var>__reached_\d+) =\s*CALCULATETABLE \(\s*VALUES \( "
    + _COLUMN.format("r")
    + r" \),\s*(?:"
    + _COLUMN.format("c")
    + r" IN \{ (?P<values>[^}]*) \},\s*)?TREATAS \( (?P<source>__allowed_\d+), "
    + _COLUMN.format("l")
    + r" \)\s*\)",
    re.DOTALL,
)
_IDENTITY = re.compile(_COLUMN.format("u") + r" = (?P<fn>USERPRINCIPALNAME \(\)|USEROBJECTID \(\))")
_TERM_WILDCARD = re.compile(r'^"(?P<w>(?:[^"]|"")*)" IN (?P<var>__allowed_\d+)$')
_TERM_COLUMN = re.compile(r"^" + _COLUMN.format("x") + r" IN (?P<var>__(?:allowed|reached)_\d+)$")


@dataclass(frozen=True)
class Context:
    upn: str
    object_id: str
    #: model table name -> rows (entitlement tables as (user, key) dicts, others as dicts)
    tables: dict[str, list[dict[str, str]]]


def _fold(value: str) -> str:
    return value.casefold()


def _identity_rows(who: str, ctx: Context, entitlement: str) -> list[dict[str, str]]:
    terms = [item.strip() for item in who.split("||")]
    users = set()
    column = None
    for term in terms:
        match = _IDENTITY.fullmatch(term)
        if match is None or match.group("ut") != entitlement:
            raise UnknownShape(f"identity filter term {term!r}")
        column = match.group("uc")
        users.add(_fold(ctx.upn if _FUNCTIONS[match.group("fn")] == "upn" else ctx.object_id))
    return [row for row in ctx.tables[entitlement] if _fold(row[column]) in users]


def _variables(body: str, ctx: Context) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for match in _ALLOWED.finditer(body):
        entitlement = match.group("kt")
        rows = _identity_rows(match.group("who"), ctx, entitlement)
        values[match.group("var")] = {_fold(row[match.group("kc")]) for row in rows}
    for match in _REACHED.finditer(body):
        table = match.group("rt")
        if not table.startswith("security_lookup_"):
            raise UnknownShape(f"lookup reads {table!r}, not a hidden security_lookup_ copy")
        source = table.removeprefix("security_lookup_")
        keys = values[match.group("source")]
        condition = None
        if match.group("values") is not None:
            condition = {
                _fold(item.strip().strip('"').replace('""', '"'))
                for item in match.group("values").split(",")
            }
        values[match.group("var")] = {
            _fold(row[match.group("rc")])
            for row in ctx.tables[source]
            if _fold(row[match.group("lc")]) in keys
            and (condition is None or _fold(row[match.group("cc")]) in condition)
        }
    return values


def _split_top(text: str, operator: str) -> list[str]:
    parts, depth, start, index = [], 0, 0, 0
    while index < len(text):
        char = text[index]
        if char == '"':
            index = text.index('"', index + 1)
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and text.startswith(operator, index):
            parts.append(text[start:index])
            start = index + len(operator)
            index = start
            continue
        index += 1
    parts.append(text[start:])
    return [part.strip() for part in parts]


def _encloses(text: str) -> bool:
    """True when the first ``(`` of *text* closes at its last character."""
    if not (text.startswith("(") and text.endswith(")")):
        return False
    depth, index = 0, 0
    while index < len(text):
        char = text[index]
        if char == '"':
            index = text.index('"', index + 1)
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index == len(text) - 1
        index += 1
    return False


def _strip_parens(text: str) -> str:
    text = text.strip()
    while _encloses(text):
        text = text[1:-1].strip()
    return text


def table_filters(roles_tmdl: str, role: str) -> dict[str, str]:
    """``{table: filter body}`` for one role."""
    block = re.search(
        rf"^role '{re.escape(role)}'\n(?P<body>.*?)(?=^role |\Z)", roles_tmdl, re.M | re.S
    )
    if block is None:
        raise UnknownShape(f"no role {role!r}")
    body = block.group("body")
    filters: dict[str, str] = {}
    for match in re.finditer(r"^\ttablePermission (\S+) = ```\n(.*?)\n\t*```", body, re.M | re.S):
        filters[match.group(1)] = match.group(2)
    for match in re.finditer(r"^\ttablePermission (\S+) = (?!```)(.+)$", body, re.M):
        filters[match.group(1)] = match.group(2)
    return filters


def visible(filter_body: str, table: str, ctx: Context) -> list[dict[str, str]]:
    """Evaluate one fenced or single-line row filter over *table*'s rows."""
    if "RETURN" not in filter_body:
        # The entitlement self-filter: the user's own rows.
        return _identity_rows(filter_body.strip(), ctx, table)
    head, expression = filter_body.split("RETURN", 1)
    variables = _variables(head, ctx)
    predicate = _compile(" ".join(expression.split()), table, variables)
    return [row for row in ctx.tables[table] if predicate(row)]


def _compile(text: str, table: str, variables: dict[str, set[str]]):
    """A predicate over a row: ``||`` binds looser than ``&&``, parentheses group."""
    text = _strip_parens(text)
    alternatives = _split_top(text, "||")
    if len(alternatives) > 1:
        parts = [_compile(item, table, variables) for item in alternatives]
        return lambda row: any(part(row) for part in parts)
    conjuncts = _split_top(text, "&&")
    if len(conjuncts) > 1:
        parts = [_compile(item, table, variables) for item in conjuncts]
        return lambda row: all(part(row) for part in parts)
    if (match := _TERM_WILDCARD.fullmatch(text)) is not None:
        hit = _fold(match.group("w")) in variables[match.group("var")]
        return lambda row: hit
    if (match := _TERM_COLUMN.fullmatch(text)) is not None:
        if match.group("xt") != table:
            raise UnknownShape(f"filter on {table!r} reads {match.group('xt')!r}")
        column, allowed = match.group("xc"), variables[match.group("var")]
        return lambda row: _fold(row[column]) in allowed
    raise UnknownShape(f"filter term {text!r}")
