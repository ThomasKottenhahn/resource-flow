"""Tests for ticket 16-01: the UTF-16 line index."""

import pytest

from resource_flow.analysis.text import LineIndex
from resource_flow.analysis.types import Position, Range
from resource_flow.errors import Span


@pytest.mark.parametrize(
    "offset, expected",
    [(0, (0, 0)), (2, (0, 2)), (3, (1, 0)), (5, (1, 2))],
    ids=[f"T-007-offset-{n}" for n in (0, 2, 3, 5)],
)
def test_position_ascii(offset, expected):
    assert LineIndex("ab\ncd").position(offset) == Position(*expected)


@pytest.mark.parametrize(
    "text",
    ["ab\ncd\nef", "ab\r\ncd\r\nef", "ab\rcd\ref", "ab\r\ncd\ref", "ab\rcd\nef"],
    ids=[f"T-008-{name}" for name in ("lf", "crlf", "cr", "mixed-crlf-cr", "mixed-cr-lf")],
)
def test_position_line_endings(text):
    index = LineIndex(text)

    positions = [index.position(text.index(char)) for char in "abcdef"]

    assert positions == [Position(line, char) for line in range(3) for char in range(2)]


@pytest.mark.parametrize(
    "text, character",
    [("€ x", 2), ("-- 😀 x", 6)],
    ids=["T-009-bmp", "T-010-astral"],
)
def test_position_counts_utf16_units(text, character):
    assert LineIndex(text).position(text.index("x")) == Position(0, character)


def test_offset_inverts_position():
    """T-011: every offset except the one between `\\r` and `\\n`, which is no valid position."""
    text = "def 1 € x;\r\n\t-- 😀 note\n\r\nmake\t😀 1 £;\r"
    index = LineIndex(text)
    mid_crlf = {i for i in range(1, len(text)) if text[i - 1 : i + 1] == "\r\n"}

    for offset in set(range(len(text) + 1)) - mid_crlf:
        assert index.offset(index.position(offset)) == offset, offset
    # Between `\r` and `\n` clamps to the end of the line.
    for offset in mid_crlf:
        assert index.position(offset) == index.position(offset - 1), offset
        assert index.offset(index.position(offset)) == offset - 1, offset


@pytest.mark.parametrize(
    "text, position, expected",
    [
        ("ab\ncd", (0, 99), 2),
        ("ab\r\ncd", (0, 99), 2),
        ("ab\ncd", (99, 0), 5),
        ("ab\ncd", (-1, 1), 1),
        ("ab\ncd", (1, -5), 3),
        ("ab\ncd", (-1, -1), 0),
        ("😀x", (0, 1), 0),
    ],
    ids=[
        "T-012-past-line-end",
        "T-012-past-line-end-crlf",
        "T-013-past-last-line",
        "T-013-negative-line",
        "T-013-negative-character",
        "T-013-both-negative",
        "T-014-surrogate-midpoint",
    ],
)
def test_offset_clamps(text, position, expected):
    assert LineIndex(text).offset(Position(*position)) == expected


@pytest.mark.parametrize(
    "offset, expected",
    [(-3, (0, 0)), (99, (1, 2))],
    ids=["negative", "past-end"],
)
def test_position_clamps(offset, expected):
    assert LineIndex("ab\ncd").position(offset) == Position(*expected)


def test_empty_text():
    """T-015"""
    index = LineIndex("")

    assert index.position(0) == Position(0, 0)
    assert index.offset(Position(3, 3)) == 0


def test_range_spans_lines():
    """T-016"""
    assert LineIndex("a\nbcd").range(Span("a.rf", 1, 4)) == Range(Position(0, 1), Position(1, 2))
