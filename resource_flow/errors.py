"""Errors that point at a location in a recipe source file."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Severity = Literal["error", "warning", "information", "hint"]


@dataclass(frozen=True, slots=True)
class Span:
    """Source location, in 0-based code-point offsets into the file's text."""

    path: str  # as given, not resolved
    start: int  # inclusive
    end: int  # exclusive; start == end is a zero-width span

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise ValueError(f"Invalid span: start={self.start}, end={self.end}")


class RecipeError(ValueError):
    """A single problem in a recipe. `str(err)` is exactly the message."""

    def __init__(
        self,
        code: str,
        message: str,
        span: Span | None = None,
        *,
        severity: Severity = "error",
        related: tuple[tuple[str, Span], ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.span = span
        self.severity = severity
        self.related = related


def _sort_key(error: RecipeError) -> tuple[bool, str, int, str]:
    if error.span is None:
        return (True, "", 0, error.code)
    return (False, error.span.path, error.span.start, error.code)


class RecipeErrors(ValueError):
    """Several errors, ordered by location. `str()` is the first error's message."""

    def __init__(self, errors: Iterable[RecipeError]) -> None:
        ordered = tuple(sorted(errors, key=_sort_key))
        if not ordered:
            raise ValueError("RecipeErrors needs at least one error")
        super().__init__(ordered[0].message)
        self.errors = ordered
