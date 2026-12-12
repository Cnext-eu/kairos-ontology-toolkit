# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The written layout of a Turtle document: statements, predicates and objects as source text.

rdflib reads a Turtle file into triples and forgets its comments and layout, so a tool that
rewrites an authored file through rdflib drops every comment in it. This module keeps the
text instead. It splits a document into statements, each statement into its predicates and
each predicate into its objects, and every piece carries the exact source text in front of it
(whitespace and comments). A caller then drops objects and re-renders: the comment above a
value travels with the value, and a statement nothing was dropped from renders to its original
bytes.

It is a layout reader, not a Turtle parser: it finds the boundaries of terms and trusts rdflib
for their meaning. Callers parse the rendered text again and compare graphs. A statement whose
subject is a blank node or a collection and a comment between a
trailing ``;`` and the ``.`` raise :class:`LayoutUnsupported`, as does anything it cannot
tokenize, so a caller falls back to rdflib rather than writing a wrong file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_DIRECTIVES = ("@prefix", "@base")
_SPARQL_DIRECTIVES = ("PREFIX", "BASE")
_PUNCT = ",;."
_OPEN = "(["
_CLOSE = ")]"
_WORD_STOP = set(" \t\r\n,;()[]\"'<#")
_PREFIX = re.compile(r"(?:@prefix|PREFIX)\s+([^\s:]*):\s*<([^>]*)>", re.IGNORECASE)


class LayoutUnsupported(Exception):
    """The document uses a construct this layout reader does not keep."""


@dataclass(frozen=True)
class _Token:
    kind: str  # "str", "iri", "word", "punct", "open", "close"
    start: int
    end: int
    text: str


@dataclass
class TurtleObject:
    """One object of a predicate: its source text, what precedes it, and the gap after it."""

    trivia: str
    text: str
    gap: str


@dataclass
class TurtlePredicate:
    """One predicate of a statement and its objects."""

    trivia: str
    text: str
    objects: list[TurtleObject] = field(default_factory=list)


@dataclass
class TurtleStatement:
    """One statement: a directive, or a subject with its predicate-object list.

    ``lead`` is the source text between the previous statement and this one (blank lines and
    the comments above the statement). ``body`` is the source text from the subject (or the
    directive keyword) through the closing ``.``.
    """

    lead: str
    body: str
    subject: str = ""
    predicates: list[TurtlePredicate] = field(default_factory=list)
    directive: bool = False

    def object_count(self) -> int:
        return sum(len(predicate.objects) for predicate in self.predicates)

    def render(
        self,
        keep: dict[int, list[int]] | None = None,
        *,
        subject: str | None = None,
        lead: bool = True,
    ) -> str:
        """The statement's text, keeping only the objects ``keep`` names.

        ``keep`` maps a predicate's index to the indices of the objects kept, in order; ``None``
        keeps everything. ``subject`` replaces the subject's text. Without ``lead`` the text
        starts at the subject. Returns ``""`` when no object is kept.
        """
        own_lead = self.lead if lead else ""
        if self.directive or (keep is None and subject is None):
            return own_lead + self.body
        if keep is None:
            keep = {index: list(range(len(p.objects))) for index, p in enumerate(self.predicates)}
        kept = [
            (self.predicates[index], [self.predicates[index].objects[j] for j in objects])
            for index, objects in sorted(keep.items())
            if objects
        ]
        if not kept:
            return ""
        parts = [own_lead, self.subject if subject is None else subject]
        for number, (predicate, objects) in enumerate(kept):
            parts += [predicate.trivia, predicate.text]
            for position, value in enumerate(objects):
                parts += [value.trivia, value.text, value.gap]
                if position < len(objects) - 1:
                    parts.append(",")
                else:
                    parts.append(";" if number < len(kept) - 1 else ".")
        return "".join(parts)


@dataclass
class TurtleLayout:
    """A whole document: its statements and the text after the last one."""

    statements: list[TurtleStatement]
    trailer: str

    def directives_text(self) -> str:
        return "\n".join(statement.body for statement in self.statements if statement.directive)

    def prefixes(self) -> dict[str, str]:
        """``prefix -> namespace`` of every prefix directive; a redefinition is unsupported."""
        found: dict[str, str] = {}
        for statement in self.statements:
            if not statement.directive:
                continue
            match = _PREFIX.match(statement.body)
            if match is None:
                continue
            name, namespace = match.group(1), match.group(2)
            if found.get(name, namespace) != namespace:
                raise LayoutUnsupported(f"prefix {name}: is declared twice")
            found[name] = namespace
        return found

    def has_base(self) -> bool:
        return any(
            statement.directive and statement.body.split(None, 1)[0].lower() in ("@base", "base")
            for statement in self.statements
        )

    def render(self) -> str:
        return "".join(statement.render() for statement in self.statements) + self.trailer


def _string_end(text: str, start: int) -> int:
    quote = text[start]
    long_form = text.startswith(quote * 3, start)
    index = start + (3 if long_form else 1)
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if long_form:
            if text.startswith(quote * 3, index):
                return index + 3
        elif char == quote:
            return index + 1
        elif char in "\r\n":
            break
        index += 1
    raise LayoutUnsupported(f"unterminated string at offset {start}")


def _tokens(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in " \t\r\n":
            index += 1
        elif char == "#":
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
        elif char in "\"'":
            end = _string_end(text, index)
            tokens.append(_Token("str", index, end, text[index:end]))
            index = end
        elif char == "<":
            end = text.find(">", index)
            if end < 0 or any(c in " \t\r\n" for c in text[index:end]):
                raise LayoutUnsupported(f"unterminated IRI at offset {index}")
            tokens.append(_Token("iri", index, end + 1, text[index : end + 1]))
            index = end + 1
        elif char in _PUNCT:
            tokens.append(_Token("punct", index, index + 1, char))
            index += 1
        elif char in _OPEN or char in _CLOSE:
            kind = "open" if char in _OPEN else "close"
            tokens.append(_Token(kind, index, index + 1, char))
            index += 1
        else:
            end = index
            while end < len(text) and text[end] not in _WORD_STOP:
                end += 2 if text[end] == "\\" else 1
            # A word ends before any '.' it ends with: ``ex:a.`` is ``ex:a`` then ``.``.
            stop = end
            while stop > index + 1 and text[stop - 1] == "." and text[stop - 2] != "\\":
                stop -= 1
            tokens.append(_Token("word", index, stop, text[index:stop]))
            for dot in range(stop, end):
                tokens.append(_Token("punct", dot, dot + 1, "."))
            index = end
    return tokens


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = _tokens(text)
        self.index = 0
        self.position = 0  # end of the last token consumed

    def peek(self) -> _Token | None:
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def take(self) -> _Token:
        token = self.peek()
        if token is None:
            raise LayoutUnsupported("the document ends inside a statement")
        self.index += 1
        self.position = token.end
        return token

    def trivia_to(self, token: _Token) -> str:
        return self.text[self.position : token.start]


def _is_directive(token: _Token) -> bool:
    return token.kind == "word" and (
        token.text.lower() in _DIRECTIVES or token.text.upper() in _SPARQL_DIRECTIVES
    )


def _read_directive(reader: _Reader, lead: str) -> TurtleStatement:
    keyword = reader.take()
    start = keyword.start
    if keyword.text.startswith("@"):
        while True:
            token = reader.take()
            if token.kind == "punct" and token.text == ".":
                break
    else:
        for _ in range(2 if keyword.text.upper() == "PREFIX" else 1):
            reader.take()
    return TurtleStatement(lead=lead, body=reader.text[start : reader.position], directive=True)


def _read_object(reader: _Reader) -> tuple[TurtleObject, _Token]:
    first = reader.peek()
    if first is None:
        raise LayoutUnsupported("the document ends inside a statement")
    trivia = reader.trivia_to(first)
    start = first.start
    depth = 0
    end = start
    while True:
        token = reader.peek()
        if token is None:
            raise LayoutUnsupported("the document ends inside a statement")
        if depth == 0 and token.kind == "punct":
            break
        reader.take()
        if token.kind == "open":
            depth += 1
        elif token.kind == "close":
            depth -= 1
            if depth < 0:
                raise LayoutUnsupported(f"unbalanced {token.text!r} at offset {token.start}")
        end = token.end
    if end == start:
        raise LayoutUnsupported(f"an empty object at offset {start}")
    punct = reader.peek()
    gap = reader.text[end : punct.start]
    reader.take()
    return TurtleObject(trivia=trivia, text=reader.text[start:end], gap=gap), punct


def _read_statement(reader: _Reader, lead: str) -> TurtleStatement:
    first = reader.take()
    if first.kind not in ("iri", "word"):
        raise LayoutUnsupported(
            f"a statement whose subject is {first.text!r} (offset {first.start})"
        )
    statement = TurtleStatement(lead=lead, body="", subject=first.text)
    while True:
        token = reader.peek()
        if token is None:
            raise LayoutUnsupported("the document ends inside a statement")
        if token.kind == "punct":
            if not statement.predicates or token.text == ",":
                raise LayoutUnsupported(f"an empty predicate at offset {token.start}")
            if token.text == ";":
                # Turtle allows repeated ';' ("p o ; ; ."); a re-rendered statement drops them.
                reader.take()
                continue
            if "#" in reader.trivia_to(token):
                raise LayoutUnsupported(f"a comment before the '.' at offset {token.start}")
            reader.take()
            break
        if token.kind not in ("iri", "word"):
            raise LayoutUnsupported(f"a predicate {token.text!r} at offset {token.start}")
        predicate = TurtlePredicate(trivia=reader.trivia_to(token), text=token.text)
        reader.take()
        statement.predicates.append(predicate)
        while True:
            value, punct = _read_object(reader)
            predicate.objects.append(value)
            if punct.text != ",":
                break
        if punct.text == ".":
            break
    statement.body = reader.text[first.start : reader.position]
    return statement


def read_layout(text: str) -> TurtleLayout:
    """Split *text* into statements; raise :class:`LayoutUnsupported` when it cannot."""
    reader = _Reader(text)
    statements: list[TurtleStatement] = []
    while reader.peek() is not None:
        token = reader.peek()
        lead = reader.trivia_to(token)
        if _is_directive(token):
            statements.append(_read_directive(reader, lead))
        else:
            statements.append(_read_statement(reader, lead))
    layout = TurtleLayout(statements=statements, trailer=text[reader.position :])
    if layout.render() != text:  # pragma: no cover - a reader defect, never the input's
        raise LayoutUnsupported("the layout does not reproduce the document")
    return layout


def comment_lines(text: str) -> list[str]:
    """Every comment in *text*, stripped, in order (a ``#`` inside a string or IRI is not)."""
    found: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in "\"'":
            index = _string_end(text, index)
        elif char == "<":
            end = text.find(">", index)
            index = len(text) if end < 0 else end + 1
        elif char == "#":
            newline = text.find("\n", index)
            end = len(text) if newline < 0 else newline
            found.append(text[index:end].strip())
            index = end
        else:
            index += 1
    return found
