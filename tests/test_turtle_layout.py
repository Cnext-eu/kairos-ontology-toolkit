# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The Turtle layout reader keeps a document's text, comments included."""

from __future__ import annotations

from pathlib import Path

import pytest
from rdflib import Graph
from rdflib.compare import isomorphic

from kairos_ontology.core.turtle_layout import LayoutUnsupported, comment_lines, read_layout

FIXTURES = Path(__file__).parent / "fixtures" / "dd266_premigration"

DOC = '''@prefix ex: <https://example.test/ns#> .
PREFIX x: <https://example.test/x#>

# About the thing.
ex:Thing a ex:Class ; ex:label "a # not a comment ; or a ." ;
    # Above the first value.
    ex:value "one" ,
        # Above the second value.
        "two"@en , 3 , ex:a.b ;
    ex:long """line one
line two""" ;
    ex:node [ ex:p "q" ; ex:r ( "s" "t" ) ] ; ; .

<https://example.test/other> ex:value "x"^^<https://example.test/dt>.
# trailing
'''


def test_a_document_reads_back_to_its_bytes():
    layout = read_layout(DOC)
    assert layout.render() == DOC
    for path in FIXTURES.glob("*.ttl"):
        text = path.read_text(encoding="utf-8")
        assert read_layout(text).render() == text, path.name


def test_the_pieces_are_the_terms():
    thing = read_layout(DOC).statements[2]
    assert thing.subject == "ex:Thing"
    assert [p.text for p in thing.predicates] == ["a", "ex:label", "ex:value", "ex:long", "ex:node"]
    values = thing.predicates[2].objects
    assert [v.text for v in values] == ['"one"', '"two"@en', "3", "ex:a.b"]
    assert "# Above the second value." in values[1].trivia
    assert thing.predicates[4].objects[0].text == '[ ex:p "q" ; ex:r ( "s" "t" ) ]'


def test_dropping_a_value_drops_its_comment_and_keeps_the_rest():
    layout = read_layout(DOC)
    thing = layout.statements[2]
    text = thing.render({0: [0], 2: [0, 2, 3]}, lead=True)
    assert "# Above the first value." in text
    assert "# Above the second value." not in text
    assert "# About the thing." in text
    graph = Graph().parse(data=layout.directives_text() + "\n" + text, format="turtle")
    full = Graph().parse(data=DOC, format="turtle")
    expected = {
        t for t in full if str(t[1]).endswith(("#value", "type")) and str(t[0]).endswith("Thing")
    }
    expected = {t for t in expected if str(t[2]) != "two"}
    assert set(graph) == expected


def test_a_new_subject_and_no_lead():
    thing = read_layout(DOC).statements[2]
    text = thing.render({1: [0]}, subject="<urn:product>", lead=False)
    assert text.startswith("<urn:product> ex:label")
    assert text.endswith(".")


def test_rendering_everything_gives_the_same_graph():
    layout = read_layout(DOC)
    for statement in layout.statements:
        statement.subject = statement.subject  # unchanged
    rebuilt = "".join(
        s.render(
            None
            if s.directive
            else {i: list(range(len(p.objects))) for i, p in enumerate(s.predicates)}
        )
        for s in layout.statements
    )
    assert isomorphic(
        Graph().parse(data=rebuilt, format="turtle"), Graph().parse(data=DOC, format="turtle")
    )


@pytest.mark.parametrize(
    "text",
    [
        '[] <urn:p> "o" .',
        '( "a" ) <urn:p> "o" .',
        '<urn:s> <urn:p> "o" ;\n  # orphan\n  .',
        '<urn:s> <urn:p> "unterminated .',
        "<urn:s> <urn:p> <urn:o",
    ],
)
def test_what_it_does_not_keep_is_refused(text):
    with pytest.raises(LayoutUnsupported):
        read_layout(text)


def test_comment_lines_ignore_hashes_in_strings_and_iris():
    assert comment_lines(DOC) == [
        "# About the thing.",
        "# Above the first value.",
        "# Above the second value.",
        "# trailing",
    ]
