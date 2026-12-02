"""Semantic tokens: what each name in the entry file is (docs/prototypes/lsp/semantic-tokens.md).

Only what TextMate cannot tell apart is covered; keywords, comments and operators
are left to the grammar.
"""

import re

from ..errors import Span
from .excise import excise
from .lexer import tokenize
from .prepare import Prepared
from .symbols import Occurrence, OccurrenceKind
from .types import SemanticToken, TokenModifier, TokenType

# The order is the wire format: ``encode`` sends indexes into these, and the server advertises them.
LEGEND_TYPES: tuple[str, ...] = (
    "function",
    "variable",
    "typeParameter",
    "macro",
    "namespace",
    "class",
    "decorator",
    "property",
    "keyword",
    "type",
    "number",
)
LEGEND_MODIFIERS: tuple[str, ...] = ("declaration", "readonly")

_TOKEN_TYPES: dict[OccurrenceKind, TokenType] = {
    "label": "function",
    "resource": "variable",
    "basic_resource": "variable",
    "wildcard": "typeParameter",
    "macro": "macro",
    "module": "namespace",
    "supplier": "class",
    "flag_tag": "decorator",
    "metric_tag": "property",
    "goal": "keyword",
    "unit": "type",
    "currency": "type",
    "number": "number",
    "tool": "variable",
}

# One line's part of a span, without the whitespace around it.
_LINE_SEGMENT = re.compile(r"\S(?:[^\r\n]*\S)?")


def semantic_tokens(prep: Prepared) -> list[SemanticToken]:
    """The tokens of the entry file, in source order. Excised statements get none."""
    tokens = []
    for occurrence in prep.index.occurrences:
        if _is_excised(occurrence.span, prep):
            continue
        token_type = _TOKEN_TYPES[occurrence.kind]
        modifiers = _modifiers(occurrence)
        for span in _segments(occurrence.span, prep.text):
            tokens.append(SemanticToken(prep.lines.range(span), token_type, modifiers))
    return tokens


def encode(tokens: list[SemanticToken]) -> list[int]:
    """The LSP integer encoding: five numbers per token, positions relative to the one before."""
    data: list[int] = []
    line = character = 0
    for token in sorted(tokens, key=lambda t: (t.range.start.line, t.range.start.character)):
        start, end = token.range.start, token.range.end
        if start.line != line:
            character = 0
        data += (
            start.line - line,
            start.character - character,
            end.character - start.character,
            LEGEND_TYPES.index(token.type),
            sum(1 << LEGEND_MODIFIERS.index(modifier) for modifier in token.modifiers),
        )
        line, character = start.line, start.character
    return data


def _modifiers(occurrence: Occurrence) -> tuple[TokenModifier, ...]:
    modifiers: list[TokenModifier] = []
    if occurrence.declaration:
        modifiers.append("declaration")
    if occurrence.kind == "basic_resource":
        modifiers.append("readonly")
    return tuple(modifiers)


def _is_excised(span: Span, prep: Prepared) -> bool:
    return any(span.start < end and start < span.end for start, end in prep.excised)


def _segments(span: Span, text: str) -> list[Span]:
    """``span`` split into single-line pieces. A name over several lines may hold comments."""
    chunk = text[span.start:span.end]
    for tok in tokenize(chunk):
        if tok.kind == "comment":
            chunk = excise(chunk, tok.start, tok.end)
    return [
        Span(span.path, span.start + part.start(), span.start + part.end())
        for part in _LINE_SEGMENT.finditer(chunk)
    ]
