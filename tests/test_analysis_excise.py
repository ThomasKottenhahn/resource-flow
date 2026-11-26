"""Mini lexer and statement excision (ticket 16-03).

Test IDs refer to 03-lexer-excise-test-plan.md.
"""
import pytest
from hypothesis import given, strategies as st

from resource_flow.analysis.excise import (
    BraceIssue,
    excise,
    statement_bounds,
    unmatched_braces,
)
from resource_flow.analysis.lexer import tokenize


def _kinds_and_texts(text: str) -> list[tuple[str, str]]:
    return [(tok.kind, tok.text) for tok in tokenize(text)]


def _after(text: str, needle: str) -> int:
    return text.index(needle) + len(needle)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "def 300 g carrots * [cost: 2.5 €] at Lidl; -- hi",
            [
                ("ident", "def"),
                ("number", "300"),
                ("ident", "g"),
                ("ident", "carrots"),
                ("punct", "*"),
                ("punct", "["),
                ("ident", "cost"),
                ("punct", ":"),
                ("number", "2.5"),
                ("currency", "€"),
                ("punct", "]"),
                ("ident", "at"),
                ("ident", "Lidl"),
                ("punct", ";"),
                ("comment", "-- hi"),
            ],
            id="T-001",
        ),
        pytest.param(
            "a::b -> c <= 3 != 4",
            [
                ("ident", "a"),
                ("punct", "::"),
                ("ident", "b"),
                ("punct", "->"),
                ("ident", "c"),
                ("punct", "<="),
                ("number", "3"),
                ("punct", "!="),
                ("number", "4"),
            ],
            id="T-002",
        ),
        pytest.param(
            'use "x;y{"\n"abc\ndef',
            [
                ("ident", "use"),
                ("string", '"x;y{"'),
                ("string", '"abc'),
                ("ident", "def"),
            ],
            id="T-003",
        ),
        pytest.param(
            "a ~ b",
            [("ident", "a"), ("error", "~"), ("ident", "b")],
            id="T-004",
        ),
    ],
)
def test_tokenize(source, expected):
    tokens = tokenize(source)

    assert [(tok.kind, tok.text) for tok in tokens] == expected
    assert all(tok.text == source[tok.start:tok.end] for tok in tokens)


@pytest.mark.parametrize("number", ["12", "12.5", "1.", ".5", "1e5", "1.5E-3", ".5e+2"])
def test_tokenize_numbers_follow_lark_common_number(number):
    assert _kinds_and_texts(number) == [("number", number)]


def test_tokenize_relative_path_is_punctuation():
    assert [text for _, text in _kinds_and_texts("use ../a/b")] == [
        "use", ".", ".", "/", "a", "/", "b",
    ]


@pytest.mark.parametrize("path", ["./a--b", "../--x", "./dir/a--b.rf"])
def test_tokenize_double_hyphen_in_relative_path_is_not_a_comment(path):
    tokens = tokenize(f"use {path}; -- note ./c--d")

    assert [tok.text for tok in tokens if tok.kind == "comment"] == ["-- note ./c--d"]
    assert tokens[-2].text == ";"
    assert "".join(tok.text for tok in tokens[1:-2]) == path


_THREE = "a: x -> y; b: p -> q; c: r -> s;"
_TYPING = "a: x -> y;\nmake 1 br"
_OPEN_MODULE = "mod k { a: x -> y; b: p"
_CLOSED_MODULE = "mod k { a: x -> y }"
_SEMI_IN_COMMENT = "a: x -> y; -- z; w\nb: p"
_SEMI_IN_STRING = 'a: x -> y; use ";{}" b: p'


@pytest.mark.parametrize(
    ("source", "offset", "expected"),
    [
        pytest.param(
            _THREE,
            _THREE.index("p"),
            (_after(_THREE, "y;"), _after(_THREE, "q;")),
            id="T-005",
        ),
        pytest.param(
            _TYPING,
            len(_TYPING),
            (_after(_TYPING, "y;"), len(_TYPING)),
            id="T-006",
        ),
        pytest.param(
            _OPEN_MODULE,
            _OPEN_MODULE.index("p"),
            (_after(_OPEN_MODULE, "y;"), len(_OPEN_MODULE)),
            id="T-007-after-semicolon",
        ),
        pytest.param(
            _CLOSED_MODULE,
            _CLOSED_MODULE.index("y"),
            (_after(_CLOSED_MODULE, "{"), _CLOSED_MODULE.index("}")),
            id="T-007-before-closing-brace",
        ),
        pytest.param(
            _SEMI_IN_COMMENT,
            _SEMI_IN_COMMENT.index("p"),
            (_after(_SEMI_IN_COMMENT, "y;"), len(_SEMI_IN_COMMENT)),
            id="T-008-comment",
        ),
        pytest.param(
            _SEMI_IN_STRING,
            _SEMI_IN_STRING.index("p"),
            (_after(_SEMI_IN_STRING, "y;"), len(_SEMI_IN_STRING)),
            id="T-008-string",
        ),
        pytest.param("def 1 a;", 0, (0, 8), id="T-009"),
    ],
)
def test_statement_bounds(source, offset, expected):
    assert statement_bounds(source, offset) == expected


_COMMENTED = "a: x -> y; -- note\nb: p;"


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        pytest.param(_COMMENTED.index("note"), (11, 18), id="inside"),
        pytest.param(11, (10, 24), id="at-start"),
        pytest.param(18, (10, 24), id="at-end"),
    ],
)
def test_statement_bounds_around_comment_edges(offset, expected):
    assert statement_bounds(_COMMENTED, offset) == expected


_FRAGMENTS = ["a: x -> y;", "-- 🥕 note", "cost: 2 €", "🍞", "mod k {", "}", " ", "\t", "\r\n"]
# Every text starts with €, an emoji and CRLF; random fragments follow.
_PREFIX = "def 1 a [cost: 2 €]; -- 🥕\r\n"
_TEXTS = st.lists(st.sampled_from(_FRAGMENTS)).map(
    lambda parts: _PREFIX + "\r\n".join(parts)
)


@given(data=st.data(), text=_TEXTS)
def test_t010_excise_never_shifts_offsets(data, text):
    start = data.draw(st.integers(0, len(text)), label="start")
    end = data.draw(st.integers(start, len(text)), label="end")

    result = excise(text, start, end)

    assert len(result) == len(text)
    assert result[:start] == text[:start]
    assert result[end:] == text[end:]
    assert result[start:end] == "".join(c if c in "\r\n" else " " for c in text[start:end])


_UNCLOSED_MOD = "mod kitchen {\n a: x -> y;\n"
_STRAY = "a: x -> y;\n}\nb: p -> q;"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            _UNCLOSED_MOD,
            [BraceIssue("unclosed", 0, _after(_UNCLOSED_MOD, "{"), "kitchen")],
            id="T-011",
        ),
        pytest.param(
            _STRAY,
            [BraceIssue("stray", _STRAY.index("}"), _after(_STRAY, "}"), None)],
            id="T-012",
        ),
        pytest.param("mod a { mod b { } }", [], id="T-013-nested"),
        pytest.param('mod a { -- {\n use "{" ; }', [], id="T-013-comment-and-string"),
        pytest.param("x {", [BraceIssue("unclosed", 2, 3, None)], id="T-014"),
        pytest.param("mod {", [BraceIssue("unclosed", 0, 5, None)], id="nameless-mod"),
        pytest.param("mod [x] {", [BraceIssue("unclosed", 0, 9, None)], id="nameless-mod-with-tags"),
    ],
)
def test_unmatched_braces(source, expected):
    assert unmatched_braces(source) == expected
