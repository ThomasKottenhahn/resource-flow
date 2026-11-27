"""Classify the cursor position for completion (ADR-0011 D5).

A backward scan over the tokens of the statement under the cursor. It looks
forward only to decide what a header bracket belongs to and which names a list
already contains. It knows no symbols, works on documents that do not parse and
never raises.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from resource_flow.analysis.lexer import Tok, tokenize
from resource_flow.parser import UNIT_NAMES

_KEYWORDS = frozenset(
    {"def", "let", "mod", "use", "make", "convert", "intersect", "propagation", "at", "with", "using"}
)
_TAG_VALUE_OPERATORS = frozenset({":", "<", "<=", ">", ">=", "==", "!="})
_TERMINATED_STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"')
# Also matches the unfinished "." and "..", unlike RELATIVE_PATH in lang.lark.
_PARTIAL_PATH_RE = re.compile(r"\.\.?(?:/[a-zA-Z0-9_./-]*)?")


class ContextKind(Enum):
    """The 19 rows of docs/prototypes/lsp/completion-contexts.md, in order."""

    STATEMENT_START = 1
    MODULE_STATEMENT_START = 2
    USE_SOURCE = 3
    USE_PATH = 4
    SUPPLIER = 5
    AFTER_NUMBER = 6
    AFTER_UNIT = 7
    MULTISET_ITEM = 8
    WILDCARD = 9
    RESOURCE_TAGS = 10
    MAKE_TAGS = 11
    GOAL_METRIC = 12
    TAG_VALUE_UNIT = 13
    TOOL = 14
    PROPAGATION_MODE = 15
    INTERSECT_TAG = 16
    CONVERT_UNIT = 17
    NONE_COMMENT_OR_STRING = 18
    NONE_LABEL = 19


@dataclass(frozen=True)
class CompletionContext:
    kind: ContextKind
    prefix_start: int  # offset where the partial word under the cursor starts (== offset if none)
    module_path: tuple[str, ...] = ()  # USE_PATH: e.g. ("kitchen",)
    already_listed: frozenset[str] = frozenset()  # names in the same [ ], intersect or use { }
    tag_key: str | None = None  # TAG_VALUE_UNIT: "cost", "time" etc.
    process_start: int | None = None  # WILDCARD: start of the enclosing process
    inside_module: bool = False


def cursor_context(text: str, offset: int) -> CompletionContext:
    """Return what can be completed at ``offset``, which is clamped to the text."""
    offset = max(0, min(offset, len(text)))
    tokens = tokenize(text)
    code_tokens = [tok for tok in tokens if tok.kind != "comment"]
    partial = next((t for t in code_tokens if t.kind == "ident" and t.start < offset <= t.end), None)
    prefix_start = partial.start if partial else offset
    statement, inside_module = _current_statement([t for t in code_tokens if t.end <= prefix_start])

    def context(kind: ContextKind, **payload) -> CompletionContext:
        payload.setdefault("prefix_start", prefix_start)
        return CompletionContext(kind, inside_module=inside_module, **payload)

    if any(_is_inside_comment_or_string(tok, offset) for tok in tokens):
        return context(ContextKind.NONE_COMMENT_OR_STRING, prefix_start=offset)

    bracket = _unclosed_bracket(statement)
    if bracket is not None:
        return _bracket_context(context, code_tokens, statement, bracket, partial, inside_module)

    word_end = partial.end if partial else offset
    following = [t for t in code_tokens if t.start >= word_end]
    if _is_label(following, word_end, at_statement_start=not statement):
        return context(ContextKind.NONE_LABEL)

    statement_start = ContextKind.MODULE_STATEMENT_START if inside_module else ContextKind.STATEMENT_START
    if not statement:
        return context(statement_start)

    words = [tok.text for tok in statement]
    previous = statement[-1]
    after = [t for t in code_tokens if t.start >= offset]

    if previous.text == "?":
        return context(ContextKind.WILDCARD, process_start=statement[0].start)
    if previous.text == "use":
        return context(ContextKind.USE_SOURCE)
    if "use" in words:
        use = _last_index(words, "use")
        # From the token after "use", so that a comment between them is left out.
        path = text[statement[use + 1].start:offset]
        if _PARTIAL_PATH_RE.fullmatch(path):
            return context(ContextKind.USE_SOURCE, prefix_start=offset - len(path))
        if previous.text == ":":  # half of a "::"
            return context(ContextKind.NONE_LABEL)
        in_braces = "{" in words[use:] and "}" not in words[use:]
        if previous.text == "::" or (in_braces and previous.text in ("{", ",")):
            listed: frozenset[str] = frozenset()
            if in_braces:
                listed = _names_in_list(statement[_last_index(words, "{") + 1:], after)
            return context(
                ContextKind.USE_PATH,
                module_path=_module_path(text, statement[use + 1:]),
                already_listed=listed,
            )
    if previous.text == "at":
        return context(ContextKind.SUPPLIER)
    if previous.text == "propagation":
        return context(ContextKind.PROPAGATION_MODE)
    if "intersect" in words and previous.text in ("intersect", ","):
        listed = _names_in_list(statement[_last_index(words, "intersect") + 1:], after)
        return context(ContextKind.INTERSECT_TAG, already_listed=listed)
    if "convert" in words and previous.kind == "number":
        return context(ContextKind.CONVERT_UNIT)
    if {"with", "using"} & set(words):  # the clause runs to the end of the statement
        return context(ContextKind.TOOL)
    if previous.kind == "number":
        return context(ContextKind.AFTER_NUMBER)
    if previous.text in UNIT_NAMES and len(statement) > 1 and statement[-2].kind == "number":
        return context(ContextKind.AFTER_UNIT)
    if previous.text in (",", "->", "make", "(", ":") or (previous.text == "=" and "let" in words):
        return context(ContextKind.MULTISET_ITEM)

    # Unknown sequence. A ":" outside brackets marks a process header.
    if {"->", "make"} & set(words) or _has_header_colon(statement) or words[0] == "let":
        return context(ContextKind.MULTISET_ITEM)
    return context(statement_start)


def _is_inside_comment_or_string(tok: Tok, offset: int) -> bool:
    if tok.kind == "comment":
        return tok.start < offset <= tok.end
    if tok.kind != "string":
        return False
    if _TERMINATED_STRING_RE.fullmatch(tok.text):
        return tok.start < offset < tok.end
    return tok.start < offset <= tok.end


def _is_label(following: list[Tok], word_end: int, at_statement_start: bool) -> bool:
    """Tell whether the word ending at ``word_end`` names a process.

    It does if a ":" touches it. A word starting a statement may also be separated
    from its ":" by whitespace, comments and the header tags.
    """
    if not following:
        return False
    if following[0].text == ":" and following[0].start == word_end:
        return True
    if not at_statement_start:
        return False
    if following[0].text == "[":
        closer = next((i for i, tok in enumerate(following) if tok.text == "]"), len(following))
        following = following[closer + 1:]
    return bool(following) and following[0].text == ":"


def _current_statement(tokens: list[Tok]) -> tuple[list[Tok], bool]:
    """Return the unfinished statement at the end of ``tokens`` and whether a module is open.

    The braces of ``use a::{b, c}`` belong to their statement and do not delimit it.
    If they are not closed, the statement ends where the list of names breaks off.
    """
    statement: list[Tok] = []
    open_blocks: list[bool] = []  # per open brace: was it opened by a ``mod``?
    in_use_braces = False
    for tok in tokens:
        if in_use_braces and tok.text not in (";", "{", "}"):
            if not _continues_name_list(statement[-1], tok):
                statement = []
                in_use_braces = False
        if in_use_braces and tok.text == "}":
            in_use_braces = False
        elif tok.text == "{" and statement and statement[-1].text == "::":
            in_use_braces = True
        elif tok.text in (";", "{", "}"):
            if tok.text == "{":
                open_blocks.append(any(t.text == "mod" for t in statement))
            elif tok.text == "}" and open_blocks:
                open_blocks.pop()
            statement = []
            in_use_braces = False
            continue
        statement.append(tok)
    return statement, any(open_blocks)


def _continues_name_list(previous: Tok, tok: Tok) -> bool:
    """Tell whether ``tok`` can follow ``previous`` inside ``{name, name}``."""
    if previous.text in ("{", ","):
        return tok.kind == "ident" and tok.text not in _KEYWORDS
    return tok.text == ","


def _unclosed_bracket(statement: list[Tok]) -> int | None:
    """Return the index of the innermost ``[`` that is still open."""
    opened: list[int] = []
    for index, tok in enumerate(statement):
        if tok.text == "[":
            opened.append(index)
        elif tok.text == "]" and opened:
            opened.pop()
    return opened[-1] if opened else None


def _bracket_context(
    context: Callable[..., CompletionContext],
    code_tokens: list[Tok],
    statement: list[Tok],
    bracket: int,
    partial: Tok | None,
    inside_module: bool,
) -> CompletionContext:
    """Classify a cursor inside the open ``[`` at ``statement[bracket]``."""
    opener_index = code_tokens.index(statement[bracket])
    closer_index = next(
        (
            i
            for i in range(opener_index + 1, len(code_tokens))
            if code_tokens[i].text in ("[", "]", ";", "{", "}")
        ),
        None,
    )
    closed = closer_index is not None and code_tokens[closer_index].text == "]"
    # Without a closing bracket, what follows may be the next statement.
    content = code_tokens[opener_index + 1:closer_index] if closed else statement[bracket + 1:]
    entries = _split(content, ",", skip=partial)
    listed = frozenset(filter(None, map(_tag_name, entries)))

    entry = _split(statement[bracket + 1:], ",")[-1]
    if [t.text for t in entry] in (["min"], ["max"]):
        return context(ContextKind.GOAL_METRIC, already_listed=listed)
    if (
        len(entry) == 3
        and entry[0].kind == "ident"
        and entry[1].text in _TAG_VALUE_OPERATORS
        and entry[2].kind == "number"
    ):
        return context(ContextKind.TAG_VALUE_UNIT, already_listed=listed, tag_key=entry[0].text)

    # Goals stand in the header of a query: "[...] make" or "label [...] make".
    # A header followed by ":" belongs to a process, and modules have no queries.
    is_header = bracket == 0 or (bracket == 1 and statement[0].text not in _KEYWORDS)
    after_closer = code_tokens[closer_index + 1:] if closed else []
    before_colon = bool(after_closer) and after_closer[0].text == ":"
    if is_header and not before_colon and not inside_module:
        return context(ContextKind.MAKE_TAGS, already_listed=listed)
    return context(ContextKind.RESOURCE_TAGS, already_listed=listed)


def _split(tokens: list[Tok], separator: str, skip: Tok | None = None) -> list[list[Tok]]:
    parts: list[list[Tok]] = [[]]
    for tok in tokens:
        if tok.text == separator:
            parts.append([])
        elif tok != skip:
            parts[-1].append(tok)
    return parts


def _tag_name(entry: list[Tok]) -> str | None:
    """Return the tag an entry sets: ``a``, ``!a``, ``a: 1`` and ``a <= 1`` name ``a``."""
    if entry and entry[0].text == "!":
        entry = entry[1:]
    if not entry or entry[0].kind != "ident" or entry[0].text in ("min", "max"):
        return None
    return entry[0].text


def _names_in_list(before: list[Tok], after: list[Tok]) -> frozenset[str]:
    """Return the names of a comma list, given its tokens around the cursor."""
    names = {tok.text for tok in before if tok.kind == "ident"}
    for tok, following in zip(after, [*after[1:], None]):
        if tok.text == ",":
            continue
        # A name followed by anything else starts the next, unterminated statement.
        if tok.kind != "ident" or (following and following.text not in (",", ";", "}")):
            break
        names.add(tok.text)
    return frozenset(names)


def _module_path(text: str, tokens: list[Tok]) -> tuple[str, ...]:
    """Return the sources before each ``::``, e.g. ``("./shops/lidl",)``."""
    segments = _split(tokens, "::")[:-1]
    return tuple(text[s[0].start:s[-1].end].strip('"') for s in segments if s)


def _has_header_colon(statement: list[Tok]) -> bool:
    depth = 0
    for tok in statement:
        if tok.text == "[":
            depth += 1
        elif tok.text == "]":
            depth -= 1
        elif tok.text == ":" and depth <= 0:
            return True
    return False


def _last_index(words: list[str], word: str) -> int:
    return len(words) - 1 - words[::-1].index(word)
