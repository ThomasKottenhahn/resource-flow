"""Conversion between code-point offsets and line / UTF-16 character positions."""

import re
from bisect import bisect_right

from ..errors import Span
from .types import Position, Range

_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def _utf16_width(char: str) -> int:
    return 2 if ord(char) > 0xFFFF else 1


class LineIndex:
    """Line table of one text. Out-of-range input is clamped, never rejected."""

    def __init__(self, text: str) -> None:
        self._text = text
        breaks = list(_LINE_BREAK.finditer(text))
        self._starts = [0] + [match.end() for match in breaks]
        # End of each line's content, excluding its line break.
        self._ends = [match.start() for match in breaks] + [len(text)]

    def position(self, offset: int) -> Position:
        """Position of a code-point offset. Between `\\r` and `\\n` means end of line."""
        offset = max(0, min(offset, len(self._text)))
        line = bisect_right(self._starts, offset) - 1
        before = self._text[self._starts[line] : min(offset, self._ends[line])]
        return Position(line, sum(map(_utf16_width, before)))

    def offset(self, position: Position) -> int:
        """Inverse of `position`. A position inside a surrogate pair rounds down."""
        line = max(0, position.line)
        if line >= len(self._starts):
            return len(self._text)
        offset = self._starts[line]
        remaining = position.character
        while offset < self._ends[line]:
            remaining -= _utf16_width(self._text[offset])
            if remaining < 0:
                break
            offset += 1
        return offset

    def range(self, span: Span) -> Range:
        return Range(self.position(span.start), self.position(span.end))
