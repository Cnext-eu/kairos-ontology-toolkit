# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A narrow interpreter of the row filters ``security_render`` emits (DD-263, DD-265).

It knows exactly the shapes the renderer writes and raises :class:`UnknownShape` on
anything else, so a change to the generated DAX fails these tests instead of passing
them unread. String comparison is case-insensitive, as in the engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


class UnknownShape(ValueError):
    """The generated DAX holds a construct this interpreter does not model."""


LOOKUP_PREFIX = "security_lookup_"
_FUNCTIONS = {"USERPRINCIPALNAME ()": "upn", "USEROBJECTID ()": "objectId"}
_COLUMN = r"'(?P<{0}t>[^']+)'\[(?P<{0}c>[^\]]+)\]"
#: DD-274: only the rows whose condition column holds one of the policy's values.
_CONDITION = r"(?:,\s*" + _COLUMN.format("p") + r" IN \{ (?P<product>[^}]*) \})?"
_ALLOWED = re.compile(
    r"VAR (?P<var>__allowed_\d+) =\s*CALCULATETABLE \(\s*VALUES \( "
    + _COLUMN.format("k")
    + r" \),\s*(?P<who>.+?)"
    + _CONDITION
    # DD-265: a one-dimension grant table also drops the user's blank values.
    + r"(?:,\s*(?P<usable>TRIM \( '[^']+'\[[^\]]+\] \) <> \"\"|NOT ISBLANK \( '[^']+'\[[^\]]+\] \)))?"
    + r"\n\s*\)",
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
_TERM_NUMBER_WILDCARD = re.compile(r"^(?P<w>-?\d+) IN (?P<var>__allowed_\d+)$")
#: A list on a table it does not apply to (#1273): the user holds a usable value.
_TERM_ANY_VALUE = re.compile(r"^NOT ISEMPTY \( (?P<var>__allowed_\d+) \)$")
_TERM_COLUMN = re.compile(r"^" + _COLUMN.format("x") + r" IN (?P<var>__(?:allowed|reached)_\d+)$")

#: A lookup copy's own filter repeats the lookup's condition (#1200).
_TERM_LITERALS = re.compile(r"^" + _COLUMN.format("x") + r" IN \{ (?P<values>[^}]*) \}$")

# DD-265: the user's grants, and one row of the target table tested against each of them.
_GRANTS = re.compile(
    r"VAR (?P<var>__grants_\d+) =\s*CALCULATETABLE \(\s*'(?P<gt>[^']+)',\s*(?P<who>.+?)"
    + _CONDITION
    + r"\n\s*\)",
    re.DOTALL,
)
_TERM_GRANTS = re.compile(r"^NOT ISEMPTY \( FILTER \( (?P<var>__grants_\d+), (?P<body>.*) \) \)$")
_OP = r" (?P<op>==|=) "
_GRANT_TEXT = re.compile(r"^" + _COLUMN.format("g") + _OP + r'"(?P<lit>(?:[^"]|"")*)"$')
_GRANT_NUMBER = re.compile(r"^" + _COLUMN.format("g") + _OP + r"(?P<lit>-?\d+)$")
_GRANT_NOT_BLANK_TEXT = re.compile(r"^TRIM \( " + _COLUMN.format("g") + r' \) <> ""$')
_GRANT_NOT_BLANK = re.compile(r"^NOT ISBLANK \( " + _COLUMN.format("g") + r" \)$")
_GRANT_COLUMN = re.compile(r"^" + _COLUMN.format("g") + _OP + _COLUMN.format("x") + r"$")


@dataclass(frozen=True)
class Context:
    upn: str
    object_id: str
    #: model table name -> rows (grant tables as dicts, others as dicts)
    tables: dict[str, list[dict[str, str]]]
    #: ``{table: row filter}`` of the role. A lookup copy is read through its own filter,
    #: as if the engine applied it there too: the stricter reading of the two (#1200).
    filters: dict[str, str] = field(default_factory=dict)


def table_rows(table: str, ctx: Context) -> list[dict[str, str]]:
    """A model table's rows before any filter; a lookup copy has those of its source."""
    if table not in ctx.tables and table.startswith(LOOKUP_PREFIX):
        return ctx.tables[table.removeprefix(LOOKUP_PREFIX)]
    return ctx.tables[table]


def _literals(text: str) -> set[str]:
    return {_fold(item.strip().strip('"').replace('""', '"')) for item in text.split(",")}


def _fold(value):
    """Text is compared case-insensitively; a number or a blank is compared as it is."""
    return value.casefold() if isinstance(value, str) else value


def _identity_rows(who: str, ctx: Context, grant_table: str) -> list[dict[str, str]]:
    terms = [item.strip() for item in who.split("||")]
    users = set()
    column = None
    for term in terms:
        match = _IDENTITY.fullmatch(term)
        if match is None or match.group("ut") != grant_table:
            raise UnknownShape(f"identity filter term {term!r}")
        column = match.group("uc")
        users.add(_fold(ctx.upn if _FUNCTIONS[match.group("fn")] == "upn" else ctx.object_id))
    return [
        row
        for row in ctx.tables[grant_table]
        if row[column] is not None and _fold(row[column]) in users
    ]


def _own_rows(match: re.Match, ctx: Context, grant_table: str) -> list[dict[str, str]]:
    """The user's rows of *grant_table*, and of those the ones for this product (DD-274)."""
    rows = _identity_rows(match.group("who"), ctx, grant_table)
    if match.group("product") is None:
        return rows
    if match.group("pt") != grant_table:
        raise UnknownShape(f"condition on {match.group('pt')!r}, not on {grant_table!r}")
    column, accepted = match.group("pc"), _literals(match.group("product"))
    return [row for row in rows if _fold(row[column]) in accepted]


def _variables(body: str, ctx: Context) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for match in _ALLOWED.finditer(body):
        grant_table = match.group("kt")
        rows = _own_rows(match, ctx, grant_table)
        keys = [row[match.group("kc")] for row in rows]
        usable = match.group("usable")
        if usable is not None:
            expected = match.group("kt"), match.group("kc")
            if f"'{expected[0]}'[{expected[1]}]" not in usable:
                raise UnknownShape(f"blank filter {usable!r} is not on the key column")
            keys = [
                key
                for key in keys
                if key is not None and not (isinstance(key, str) and not key.strip())
            ]
        values[match.group("var")] = {_fold(key) for key in keys}
    for match in _REACHED.finditer(body):
        table = match.group("rt")
        if not table.startswith(LOOKUP_PREFIX):
            raise UnknownShape(f"lookup reads {table!r}, not a hidden security_lookup_ copy")
        if table not in ctx.filters:
            raise UnknownShape(f"lookup reads {table!r}, which the role does not filter")
        keys = values[match.group("source")]
        condition = None
        if match.group("values") is not None:
            condition = _literals(match.group("values"))
        values[match.group("var")] = {
            _fold(row[match.group("rc")])
            for row in visible(ctx.filters[table], table, ctx)
            if _fold(row[match.group("lc")]) in keys
            and (condition is None or _fold(row[match.group("cc")]) in condition)
        }
    for match in _GRANTS.finditer(body):
        table = match.group("gt")
        values[match.group("var")] = (table, _own_rows(match, ctx, table))
    return values


def _same(left, right, operator: str) -> bool:
    """DAX ``=`` and ``==``. Text is compared case-insensitively by both.

    With ``=`` a BLANK also equals ``""`` and zero; with the strict ``==`` it equals only
    another BLANK. The generated filter uses ``==`` and guards every comparison with a
    not-blank test; this models both operators so that a filter written with ``=``, or
    without the guard, is seen to leak instead of passing unread.
    """
    if left is None or right is None:
        other = right if left is None else left
        if other is None:
            return True
        loose = other == "" or (other == 0 and not isinstance(other, str))
        return operator == "=" and loose
    if isinstance(left, str) and isinstance(right, str):
        return _fold(left) == _fold(right)
    if isinstance(left, str) or isinstance(right, str):
        return False
    return left == right


def _compile_grant(text: str, table: str, grant_table: str):
    """A predicate over ``(grant row, target row)`` for the body of the grant ``FILTER``."""
    text = _strip_parens(text)
    alternatives = _split_top(text, "||")
    if len(alternatives) > 1:
        parts = [_compile_grant(item, table, grant_table) for item in alternatives]
        return lambda grant, row: any(part(grant, row) for part in parts)
    conjuncts = _split_top(text, "&&")
    if len(conjuncts) > 1:
        parts = [_compile_grant(item, table, grant_table) for item in conjuncts]
        return lambda grant, row: all(part(grant, row) for part in parts)
    for pattern in (_GRANT_TEXT, _GRANT_NUMBER, _GRANT_NOT_BLANK_TEXT, _GRANT_NOT_BLANK):
        if (match := pattern.fullmatch(text)) is None:
            continue
        if match.group("gt") != grant_table:
            raise UnknownShape(f"grant filter over {grant_table!r} reads {match.group('gt')!r}")
        column = match.group("gc")
        if pattern is _GRANT_TEXT:
            literal, operator = match.group("lit").replace('""', '"'), match.group("op")
            return lambda grant, row: _same(grant[column], literal, operator)
        if pattern is _GRANT_NUMBER:
            number, operator = int(match.group("lit")), match.group("op")
            return lambda grant, row: _same(grant[column], number, operator)
        if pattern is _GRANT_NOT_BLANK_TEXT:
            return lambda grant, row: isinstance(grant[column], str) and bool(
                grant[column].strip()
            )
        return lambda grant, row: grant[column] is not None
    if (match := _GRANT_COLUMN.fullmatch(text)) is not None:
        if match.group("gt") != grant_table or match.group("xt") != table:
            raise UnknownShape(f"grant filter term {text!r} on {table!r}")
        column, target, operator = match.group("gc"), match.group("xc"), match.group("op")
        return lambda grant, row: _same(grant[column], row[target], operator)
    raise UnknownShape(f"grant filter term {text!r}")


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
        # The grant table self-filter: the user's own rows, for this product (DD-274).
        identity, *condition = _split_top(filter_body.strip(), "&&")
        rows = _identity_rows(_strip_parens(identity), ctx, table)
        for term in condition:
            match = _TERM_LITERALS.fullmatch(term)
            if match is None or match.group("xt") != table:
                raise UnknownShape(f"grant table filter term {term!r}")
            column, accepted = match.group("xc"), _literals(match.group("values"))
            rows = [row for row in rows if _fold(row[column]) in accepted]
        return rows
    head, expression = filter_body.split("RETURN", 1)
    variables = _variables(head, ctx)
    predicate = _compile(" ".join(expression.split()), table, variables)
    return [row for row in table_rows(table, ctx) if predicate(row)]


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
    if (match := _TERM_GRANTS.fullmatch(text)) is not None:
        grant_table, grants = variables[match.group("var")]
        test = _compile_grant(match.group("body"), table, grant_table)
        return lambda row: any(test(grant, row) for grant in grants)
    if (match := _TERM_ANY_VALUE.fullmatch(text)) is not None:
        held = bool(variables[match.group("var")])
        return lambda row: held
    if (match := _TERM_NUMBER_WILDCARD.fullmatch(text)) is not None:
        hit = int(match.group("w")) in variables[match.group("var")]
        return lambda row: hit
    if (match := _TERM_WILDCARD.fullmatch(text)) is not None:
        hit = _fold(match.group("w")) in variables[match.group("var")]
        return lambda row: hit
    if (match := _TERM_COLUMN.fullmatch(text)) is not None:
        if match.group("xt") != table:
            raise UnknownShape(f"filter on {table!r} reads {match.group('xt')!r}")
        column, allowed = match.group("xc"), variables[match.group("var")]
        return lambda row: _fold(row[column]) in allowed
    if (match := _TERM_LITERALS.fullmatch(text)) is not None:
        if match.group("xt") != table:
            raise UnknownShape(f"filter on {table!r} reads {match.group('xt')!r}")
        column, literals = match.group("xc"), _literals(match.group("values"))
        return lambda row: _fold(row[column]) in literals
    raise UnknownShape(f"filter term {text!r}")
