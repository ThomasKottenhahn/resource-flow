"""Transport-free language analysis: the six functions the LSP server and an HTTP adapter call.

None of them raises. ``validate`` turns an unexpected exception into one
``internal-error`` diagnostic, the others into their empty value. Results are
sorted, so equal input gives equal output. Positions are 0-based and count
UTF-16 code units. The feature modules are imported when first needed, so that
a broken or missing one costs only its own function.
"""

import importlib
import logging
from typing import get_args

from ..errors import RecipeError
from ..parser import file_key
from .checks import import_has_errors, import_unused, macro_unused
from .prepare import Prepared, prepare
from .text import LineIndex
from .types import (
    CompletionItem,
    CompletionKind,
    Diagnostic,
    DiagnosticTag,
    DocumentSymbol,
    Hover,
    Location,
    Position,
    Range,
    RelatedInfo,
    SemanticToken,
)

__all__ = [
    "validate",
    "complete",
    "hover",
    "definition",
    "semantic_tokens",
    "document_symbols",
    "CompletionItem",
    "Diagnostic",
    "DocumentSymbol",
    "Hover",
    "Location",
    "Position",
    "Range",
    "RelatedInfo",
    "SemanticToken",
]

_log = logging.getLogger("resource_flow.analysis")

_KIND_ORDER = {kind: order for order, kind in enumerate(get_args(CompletionKind))}
_UNTITLED_PREFIX = "untitled:"
_UNTITLED_HINT = " (save the file to resolve relative imports)"
_IMPORT_NOT_FOUND = "import-not-found"
_TAGS_BY_CODE: dict[str, tuple[DiagnosticTag, ...]] = {"import-unused": ("unnecessary",)}  # rendered faded


def _preload_features() -> None:
    """Import the feature modules now, before the functions below are defined.

    Importing a submodule binds it in this namespace, over a function of the same
    name (``hover``, ``definition``). Doing it first lets the functions win. A
    module that is missing or broken is skipped; its function then returns its
    empty value, via the lazy import in its body.
    """
    for name in ("completion", "hover", "definition", "tokens", "outline"):
        try:
            importlib.import_module(f"{__name__}.{name}")
        except Exception as exc:
            _log.debug("feature module %s not loaded: %s", name, exc)


_preload_features()


def validate(source: str, path: str, files: dict[str, str] | None = None) -> list[Diagnostic]:
    """The diagnostics of ``source``, which is the entry file ``path``."""
    try:
        return _validate(source, path, files)
    except Exception as exc:
        _log.exception("validate failed")
        origin = Position(0, 0)
        return [
            Diagnostic(
                Range(origin, origin),
                "error",
                "internal-error",
                f"Internal error in resource-flow analysis: {type(exc).__name__}: {exc}",
            )
        ]


def complete(
    source: str, path: str, position: Position, files: dict[str, str] | None = None
) -> list[CompletionItem]:
    try:
        prep = prepare(source, path, files, cursor_offset=LineIndex(source).offset(position))
        from .completion import complete_at

        items = complete_at(prep, prep.lines.offset(position))
        return sorted(items, key=lambda item: (_KIND_ORDER[item.kind], item.label))
    except Exception:
        _log.exception("complete failed")
        return []


def hover(source: str, path: str, position: Position, files: dict[str, str] | None = None) -> Hover | None:
    try:
        prep = prepare(source, path, files)
        from .hover import hover_at

        return hover_at(prep, prep.lines.offset(position))
    except Exception:
        _log.exception("hover failed")
        return None


def definition(
    source: str, path: str, position: Position, files: dict[str, str] | None = None
) -> list[Location]:
    try:
        prep = prepare(source, path, files)
        from .definition import definition_at

        locations = definition_at(prep, prep.lines.offset(position))
        return sorted(locations, key=lambda loc: (loc.path, loc.range.start.line, loc.range.start.character))
    except Exception:
        _log.exception("definition failed")
        return []


def semantic_tokens(source: str, path: str, files: dict[str, str] | None = None) -> list[SemanticToken]:
    try:
        prep = prepare(source, path, files)
        from .tokens import semantic_tokens as tokens_of

        tokens = tokens_of(prep)
        return sorted(tokens, key=lambda tok: (tok.range.start.line, tok.range.start.character))
    except Exception:
        _log.exception("semantic_tokens failed")
        return []


def document_symbols(source: str, path: str, files: dict[str, str] | None = None) -> list[DocumentSymbol]:
    try:
        prep = prepare(source, path, files)
        from .outline import document_symbols as symbols_of

        return symbols_of(prep)
    except Exception:
        _log.exception("document_symbols failed")
        return []


def _validate(source: str, path: str, files: dict[str, str] | None) -> list[Diagnostic]:
    prep = prepare(source, path, files)
    entry_key = file_key(path)
    errors = [
        error
        for error in prep.outcome.errors
        if error.span is not None and file_key(error.span.path) == entry_key
    ]
    errors += import_has_errors(prep) + macro_unused(prep) + import_unused(prep)
    converter = _Converter(prep)
    diagnostics = [converter.diagnostic(error) for error in errors]
    return sorted(diagnostics, key=lambda d: (d.range.start.line, d.range.start.character, d.code, d.message))


class _Converter:
    """Turns the entry's ``RecipeError``s into diagnostics, with ranges from the right file's text."""

    def __init__(self, prep: Prepared) -> None:
        self._prep = prep
        self._untitled = prep.path.startswith(_UNTITLED_PREFIX)
        self._lines = {file_key(prep.path): prep.lines}

    def diagnostic(self, error: RecipeError) -> Diagnostic:
        assert error.span is not None
        message = error.message
        if self._untitled and error.code == _IMPORT_NOT_FOUND:
            message += _UNTITLED_HINT
        related = []
        for text, span in error.related:
            lines = self._lines_of(span.path)
            if lines is not None:
                related.append(RelatedInfo(span.path, lines.range(span), text))
        return Diagnostic(
            self._prep.lines.range(error.span),
            error.severity,
            error.code,
            message,
            related=tuple(related),
            tags=_TAGS_BY_CODE.get(error.code, ()),
        )

    def _lines_of(self, path: str) -> LineIndex | None:
        """The line index of a file of the import closure, or None if the parse never read it."""
        key = file_key(path)
        if key not in self._lines:
            parsed = self._prep.outcome.per_file.get(key)
            if parsed is None:
                return None
            self._lines[key] = LineIndex(parsed.text)
        return self._lines[key]
