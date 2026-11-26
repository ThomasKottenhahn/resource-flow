"""Tests for ticket 16-01: Span, RecipeError and RecipeErrors."""

import pytest

from resource_flow.errors import RecipeError, RecipeErrors, Span


def test_recipe_error_is_a_value_error():
    """T-001"""
    message = "Macro 'x' is used before declaration or not defined."
    span = Span("a.rf", 4, 5)

    error = RecipeError("macro-undefined", message, span)

    assert isinstance(error, ValueError)
    assert str(error) == message
    assert (error.code, error.message, error.span) == ("macro-undefined", message, span)


def test_recipe_error_defaults():
    """T-002"""
    error = RecipeError("c", "m")

    assert error.span is None
    assert error.severity == "error"
    assert error.related == ()


@pytest.mark.parametrize(
    "start, end",
    [(-1, 2), (5, 4)],
    ids=["T-003-negative-start", "T-003-inverted"],
)
def test_span_rejects_invalid_offsets(start, end):
    with pytest.raises(ValueError):
        Span("a.rf", start, end)


def test_span_allows_zero_width():
    """T-004"""
    span = Span("a.rf", 3, 3)

    assert (span.start, span.end) == (3, 3)


def test_recipe_errors_sorts_by_path_start_code_with_spanless_last():
    """T-005"""
    spanless = RecipeError("a", "no span")
    b0 = RecipeError("a", "b:0", Span("b.rf", 0, 1))
    a9 = RecipeError("a", "a:9", Span("a.rf", 9, 10))
    a2z = RecipeError("z", "a:2 z", Span("a.rf", 2, 3))
    a2a = RecipeError("a", "a:2 a", Span("a.rf", 2, 3))

    errors = RecipeErrors([spanless, b0, a9, a2z, a2a])

    assert errors.errors == (a2a, a2z, a9, b0, spanless)
    assert str(errors) == "a:2 a"
    assert isinstance(errors, ValueError)


def test_recipe_errors_rejects_empty():
    """T-006"""
    with pytest.raises(ValueError, match="RecipeErrors needs at least one error"):
        RecipeErrors([])
