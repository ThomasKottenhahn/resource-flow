"""Test plan 16-08: friendly syntax-error messages."""

from pathlib import Path

import pytest
from lark import Lark
from lark.exceptions import UnexpectedInput

import resource_flow
from resource_flow.analysis.syntax_messages import TERMINAL_TEXT, from_lark
from resource_flow.errors import RecipeError

GRAMMAR = Path(resource_flow.__file__).parent / "lang.lark"
LARK = Lark(
    GRAMMAR.read_text(encoding="utf-8"), start="program", propagate_positions=True
)
PATH = "recipes/soup.rf"
MISSING = "Missing `;` after this statement"


def describe(text: str) -> RecipeError:
    with pytest.raises(UnexpectedInput) as caught:
        LARK.parse(text)
    return from_lark(caught.value, text, PATH)


def end_of(text: str, fragment: str) -> tuple[int, int]:
    """Zero-width span just after the first occurrence of `fragment`."""
    end = text.index(fragment) + len(fragment)
    return end, end


def at(text: str, fragment: str) -> tuple[int, int]:
    """Span of the first occurrence of `fragment`."""
    start = text.index(fragment)
    return start, start + len(fragment)


def assert_error(text: str, message: str, span: tuple[int, int]) -> None:
    error = describe(text)
    assert error.message == message
    assert (error.span.start, error.span.end) == span


MISSING_SEMICOLON = "chop: 300 g carrots -> 280 g chopped\nmake 1 chopped;"
WITH_COMMENT = "chop: 300 g carrots -> 280 g chopped -- note\nmake 1 chopped;"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(MISSING_SEMICOLON, id="T-001"),
        pytest.param(WITH_COMMENT, id="T-002"),
        pytest.param(
            "chop: 300 g carrots -> 280 g chopped \r\nmake 1 chopped;",
            id="T-002-trailing-space-crlf",
        ),
        pytest.param(
            "chop: 300 g carrots -> 280 g chopped \n  boil [x]: 1 chopped -> 1 soup;",
            id="T-002-absorbed-label",
        ),
    ],
)
def test_missing_semicolon(text):
    assert_error(text, MISSING, end_of(text, "280 g chopped"))


@pytest.mark.parametrize(
    "text",
    [
        # Lark fails at the `x`, in the middle of a token.
        pytest.param("propagation\nonx;", id="T-001-mid-token"),
        # A legitimate multi-line name with a later error.
        pytest.param("make 1 olive \noil ~;", id="T-002-multiline-name"),
        pytest.param(
            "make 1 olive \noil, 2 b c d 5;", id="T-002-multiline-name-list"
        ),
    ],
)
def test_no_false_missing_semicolon(text):
    assert describe(text).message != MISSING


@pytest.mark.parametrize(
    "text, message, found",
    [
        pytest.param(
            "def 300 g carrots [cost 20;",
            "Expected one of `,` `:` `]` `<=` …; found `20`",
            "20",
            id="T-003",
        ),
        pytest.param(
            "mod kitchen {\n a: 1 x -> 1 y;\n",
            "Unclosed `{` for module `kitchen`",
            "{",
            id="T-004",
        ),
        pytest.param("a: 1 x -> 1 y;\n}", "Unexpected `}`", "}", id="T-005"),
        pytest.param(
            "def 1 kg flour ~;",
            "Expected one of `;` `[` `*` `at` a name; found `~`",
            "~",
            id="T-008",
        ),
    ],
)
def test_message_and_span(text, message, found):
    assert_error(text, message, at(text, found))


@pytest.mark.parametrize(
    "text, listed",
    [
        pytest.param("def 1 kg", "a name", id="T-006-space"),
        pytest.param("a: 1 x 1 y;", "`->`", id="T-006-anon-arrow"),
        pytest.param("use a b;", "`::`", id="T-006-anon-path"),
    ],
)
def test_no_internal_terminal_names(text, listed):
    message = describe(text).message
    assert listed in message
    for terminal in LARK.terminals:
        assert terminal.name not in message


@pytest.mark.parametrize("text", [pytest.param("def 1 kg", id="T-007")])
def test_end_of_file(text):
    error = describe(text)
    assert error.message.startswith("Expected one of ")
    assert error.message.endswith("; found end of file")
    assert (error.span.start, error.span.end) == (len(text), len(text))


@pytest.mark.parametrize("text", [pytest.param("use ./a--b c;", id="T-003-none")])
def test_nothing_expected(text):
    assert describe(text).message == "Unexpected `;`"


@pytest.mark.parametrize("text", [pytest.param("def 1 a [min", id="T-003-rel")])
def test_no_ellipsis_inside_the_list(text):
    assert describe(text).message == (
        "Expected one of `,` `:` `]` `<=` a name; found end of file"
    )


@pytest.mark.parametrize("text", [pytest.param(";", id="T-009")])
def test_expected_list_is_capped(text):
    assert describe(text).message == (
        "Expected one of `[` `def` `let` `mod` `use` `make` …; found `;`"
    )


@pytest.mark.parametrize(
    "name", [pytest.param(t.name, id=f"T-010-{t.name}") for t in LARK.terminals]
)
def test_every_terminal_is_mapped(name):
    assert name in TERMINAL_TEXT


@pytest.mark.parametrize(
    "text", [pytest.param("def 1 a [cost: 1 €]\r\nmake 1 a", id="T-011")]
)
def test_offsets_with_crlf_and_non_ascii(text):
    assert_error(text, MISSING, end_of(text, "]"))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(MISSING_SEMICOLON, id="T-012-missing-semicolon"),
        pytest.param("a: 1 x -> 1 y;\n}", id="T-012-brace"),
        pytest.param("def 1 kg", id="T-012-eof"),
        pytest.param("def 1 kg flour ~;", id="T-012-character"),
    ],
)
def test_result_type(text):
    error = describe(text)
    assert isinstance(error, RecipeError)
    assert error.code == "syntax-error"
    assert error.severity == "error"
    assert error.span.path == PATH
