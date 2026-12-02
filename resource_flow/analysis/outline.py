"""Document symbols: the outline of the entry file, mirroring its ``mod`` nesting.

It comes from the parsed items, so a statement the parser had to cut out is
missing, and the contents of an unclosed module appear at the enclosing level.
"""

from ..errors import Span
from ..models import BasicResourceDef, ConvertStatement, Import, MacroDef, Module, Process, Query
from ..parser import IntersectDecl, RecipeParser, file_key
from .lexer import tokenize
from .prepare import Prepared
from .symbols import _source_text
from .types import DocumentSymbol, SymbolKindName

# The LSP ``SymbolKind`` number of each kind.
SYMBOL_KIND_LSP: dict[str, int] = {
    "import": 4,  # Package
    "module": 2,  # Module
    "process": 12,  # Function
    "def": 13,  # Variable
    "macro": 14,  # Constant
    "convert": 25,  # Operator
    "intersect": 7,  # Property
    "query": 24,  # Event
}

MAX_NAME = 60  # characters of statement text used as a name, before the ``…``


def document_symbols(prep: Prepared) -> list[DocumentSymbol]:
    """The symbols written in the entry file, in source order, nested by module."""
    entry = prep.outcome.per_file.get(file_key(prep.path))
    if entry is None:
        return []
    # A ``mod <stem>`` that configures the file itself gets no node: its items move up.
    items, _, _ = RecipeParser._merge_implicit_file_module(entry.items, entry.path)
    return list(_symbols(prep, items))


def _symbols(prep: Prepared, items: list) -> tuple[DocumentSymbol, ...]:
    symbols = (_symbol(prep, item) for item in items)
    return tuple(symbol for symbol in symbols if symbol is not None)


def _symbol(prep: Prepared, item: object) -> DocumentSymbol | None:
    """The symbol of one item; ``None`` for those the outline leaves out (``propagation``)."""

    def symbol_of(
        name: str, kind: SymbolKindName, detail: str, selection: Span, children: tuple[DocumentSymbol, ...] = ()
    ) -> DocumentSymbol:
        return DocumentSymbol(name, kind, detail, prep.lines.range(item.span), prep.lines.range(selection), children)

    if isinstance(item, Import):
        source = prep.text[item.name_span.start:item.name_span.end]
        return symbol_of(source, "import", "import", item.name_span)
    if isinstance(item, Module):
        return symbol_of(item.name, "module", "", item.name_span, _symbols(prep, item.items))
    if isinstance(item, Process):
        if item.original_label:  # ``name`` holds the qualified label
            return symbol_of(item.original_label, "process", "process", item.name_span)
        name = _truncated(_source_text(prep.text, item.span))
        return symbol_of(name, "process", "process", _first_token(prep, item.span))
    if isinstance(item, BasicResourceDef):
        detail = f"def · {item.quantity!r}"
        if item.supplier:
            detail += f" · at {item.supplier}"
        return symbol_of(item.name, "def", detail, item.resource.name_span)
    if isinstance(item, MacroDef):
        return symbol_of(item.name, "macro", "let", item.name_span)
    if isinstance(item, ConvertStatement):
        return symbol_of(_source_text(prep.text, item.span), "convert", "convert", _first_token(prep, item.span))
    if isinstance(item, IntersectDecl):
        return symbol_of(_source_text(prep.text, item.span), "intersect", "intersect", _first_token(prep, item.span))
    if isinstance(item, Query):
        keyword = _query_keyword(prep, item.span)
        text = _source_text(prep.text, Span(item.span.path, keyword.start, item.span.end))
        return symbol_of(_truncated(text), "query", "query", keyword)
    return None


def _truncated(text: str) -> str:
    return text if len(text) <= MAX_NAME else f"{text[:MAX_NAME]}…"


def _first_token(prep: Prepared, span: Span) -> Span:
    """The first token of a statement: its keyword, or the ``[`` of a header without a label."""
    first = tokenize(prep.text[span.start:span.end])[0]
    return Span(span.path, span.start + first.start, span.start + first.end)


def _query_keyword(prep: Prepared, span: Span) -> Span:
    """The ``make`` of the query at ``span``.

    A label or goal in front of it may read ``make`` too, so it is the last such
    word before what is asked for, which the Lark tree locates.
    """
    tree = prep.outcome.per_file[file_key(prep.path)].tree
    query = next(node for node in tree.children if node.data == "query" and node.meta.start_pos == span.start)
    body = next(child for child in query.children if child.data not in ("label", "tags"))
    head = tokenize(prep.text[span.start:body.meta.start_pos])
    keyword = next(tok for tok in reversed(head) if tok.text == "make")
    return Span(span.path, span.start + keyword.start, span.start + keyword.end)
