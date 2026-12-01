"""The shared input of every analysis feature (ADR-0011 D5, D7)."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from ..parser import OverlaySource, ParseOutcome, RecipeParser, file_key
from .excise import excise, statement_bounds
from .lexer import Tok, tokenize
from .symbols import SymbolIndex
from .syntax_messages import _STATEMENT_KEYWORDS
from .text import LineIndex

_log = logging.getLogger("resource_flow.analysis")

Spans = tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class _Cut:
    """The text to parse for a cursor, and what was taken out of it."""

    text: str
    spans: Spans = ()
    statement: tuple[int, int] | None = None  # the statement that was blanked entirely


@dataclass(frozen=True)
class Prepared:
    """One document, parsed with its imports and indexed."""

    path: str
    text: str  # the original text, never the excised one
    lines: LineIndex
    outcome: ParseOutcome
    index: SymbolIndex
    excised: Spans  # cut by prepare (the cursor statement) and by the parser (failing statements)
    files: Mapping[str, str] = field(default_factory=dict)  # the caller's unsaved files, by path


def prepare(
    source: str,
    path: str,
    files: Mapping[str, str] | None = None,
    cursor_offset: int | None = None,
) -> Prepared:
    """Parse and index ``source``. Never raises.

    ``files`` maps paths to unsaved text of imported files; ``source`` wins for
    ``path``. With ``cursor_offset`` (completion), the statement under the cursor
    is cut out first, so that a half-typed statement can't break the parse.
    """
    try:
        return _prepare(source, path, files, cursor_offset)
    except Exception:
        _log.exception("prepare failed")
        return Prepared(path, source, LineIndex(source), ParseOutcome(None, {}, []), SymbolIndex(), ())


def _prepare(source: str, path: str, files: Mapping[str, str] | None, cursor_offset: int | None) -> Prepared:
    cut = _Cut(source) if cursor_offset is None else _cut_cursor(source, cursor_offset)
    text = cut.text

    overlay = OverlaySource({**(files or {}), path: source})
    outcome = RecipeParser(source=overlay).analyse_string(text, path)
    index = SymbolIndex.build(outcome, path)
    if cut.statement:
        _add_cut_slots(index, source, cut.statement, cursor_offset)

    entry = outcome.per_file.get(file_key(path))
    parser_cuts = entry.excised if entry is not None else ()
    excised = tuple(sorted({*cut.spans, *parser_cuts}))
    return Prepared(path, source, LineIndex(source), outcome, index, excised, dict(files or {}))


def _cut_cursor(source: str, offset: int) -> _Cut:
    """Cut the half-typed code at ``offset`` out of ``source``, keeping all offsets.

    That is the statement around the cursor, with these refinements:

    - It stops before a statement keyword that begins a line after the cursor's, so
      an unfinished statement doesn't take the next one with it.
    - After ``use x::``, the statement becomes ``use x;``, so that ``x`` and what
      it exports are still indexed. Elsewhere in such a ``use``, all of it goes.
    - A statement that runs into the ``{`` of a module or ``use`` list stops
      before that keyword if the cursor is in front of it. With the cursor inside
      a module header, the matching ``}`` goes too, so the module's contents are
      analysed at the enclosing level.
    """
    offset = max(0, min(offset, len(source)))
    tokens = [tok for tok in tokenize(source) if tok.kind != "comment"]

    use = _use_path_at(source, tokens, offset)
    if use is not None:
        keyword, separator, end = use
        if offset >= separator.end:
            text = source[:separator.start] + ";" + excise(source, separator.start, end)[separator.start + 1:]
            return _Cut(text, ((separator.start, end),))
        return _Cut(excise(source, keyword.start, end), ((keyword.start, end),), (keyword.start, end))

    start, end = statement_bounds(source, offset)
    end = next(
        (
            tok.start
            for tok in tokens
            if offset <= tok.start < end
            and tok.text in _STATEMENT_KEYWORDS
            and _begins_line(source, tok)
            and any(char in "\r\n" for char in source[offset:tok.start])
        ),
        end,
    )
    closer: Spans = ()
    if source[end:end + 1] == "{":
        headers = [tok for tok in tokens if start <= tok.start < end and tok.text in ("mod", "use")]
        if headers:
            if offset <= headers[-1].start:
                end = headers[-1].start
            elif headers[-1].text == "mod":
                closer = _matching_brace(tokens, end)
                end += 1
    if end <= start:
        return _Cut(source)
    spans = ((start, end), *closer)
    text = source
    for span in spans:
        text = excise(text, *span)
    return _Cut(text, spans, (start, end))


def _use_path_at(source: str, tokens: list[Tok], offset: int) -> tuple[Tok, Tok, int] | None:
    """The ``use x::...`` statement around ``offset``: its keyword, first ``::`` and end.

    An unfinished statement ends where its list of names breaks off.
    """

    def text_at(index: int) -> str | None:
        return tokens[index].text if index < len(tokens) else None

    def is_name(index: int) -> bool:
        if index >= len(tokens) or tokens[index].kind != "ident" or text_at(index) in _STATEMENT_KEYWORDS:
            return False
        if tokens[index].start < offset and not _begins_statement(source, tokens, index):
            return True  # typed in front of the cursor
        # A name followed by anything else starts the next, unterminated statement.
        return text_at(index + 1) in (None, ",", "}", ";", "::")

    for first, keyword in enumerate(tokens):
        if keyword.text != "use" or keyword.start >= offset:
            continue
        i = first + 1
        while text_at(i) not in (None, "::", ";", "{", "}", *_STATEMENT_KEYWORDS):
            i += 1
        if text_at(i) != "::":
            continue
        separator = tokens[i]
        i += 1
        while is_name(i):
            i += 1
            if text_at(i) != "::":
                break
            i += 1
        if text_at(i) == "{":
            i += 1
            while is_name(i):
                i += 1
                if text_at(i) != ",":
                    break
                i += 1
            if text_at(i) == "}":
                i += 1
        if text_at(i) == ";":
            end, limit = tokens[i].end, tokens[i].start
        else:
            end, limit = tokens[i - 1].end, tokens[i].start if i < len(tokens) else len(source)
        if offset <= limit:
            return keyword, separator, end
    return None


def _begins_line(source: str, tok: Tok) -> bool:
    """Tell whether only whitespace precedes ``tok`` on its line."""
    line_start = max(source.rfind("\n", 0, tok.start), source.rfind("\r", 0, tok.start)) + 1
    return not source[line_start:tok.start].strip()


def _begins_statement(source: str, tokens: list[Tok], index: int) -> bool:
    """Tell whether ``tokens[index]`` looks like the start of a statement on its own line.

    That is a statement keyword, or a process label (followed by ``:`` or ``[``).
    """
    tok = tokens[index]
    if not _begins_line(source, tok):
        return False
    if tok.text in _STATEMENT_KEYWORDS:
        return True
    following = tokens[index + 1].text if index + 1 < len(tokens) else None
    return tok.kind == "ident" and following in (":", "[")


def _matching_brace(tokens: list[Tok], opening: int) -> Spans:
    """The span of the ``}`` that closes the ``{`` at ``opening``, if there is one."""
    depth = 0
    for tok in tokens:
        if tok.start < opening:
            continue
        if tok.text == "{":
            depth += 1
        elif tok.text == "}":
            depth -= 1
            if depth == 0:
                return ((tok.start, tok.end),)
    return ()


def _add_cut_slots(index: SymbolIndex, source: str, statement: tuple[int, int], offset: int) -> None:
    """Record the ``?slot`` names of the cut statement, which the parse did not see.

    They are keyed by the statement's first token, like a parsed transition. Only
    the process around the cursor counts: a cut without ``;`` can span several.
    The word being typed at the cursor is not a slot name.
    """
    start, end = statement
    tokens = [tok for tok in tokenize(source) if start <= tok.start < end and tok.kind != "comment"]
    headers = [tok.start for i, tok in enumerate(tokens) if i and _begins_statement(source, tokens, i)]
    first = max((at for at in headers if at < offset), default=start)
    stop = min((at for at in headers if at >= offset), default=end)
    process = [tok for tok in tokens if first <= tok.start < stop]
    slots = {
        name.text
        for mark, name in zip(process, process[1:])
        if mark.text == "?" and name.kind == "ident" and not name.start < offset <= name.end
    }
    if slots:
        index.slots[tokens[0].start] = slots
