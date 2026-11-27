"""Turn a Lark syntax error into a readable `RecipeError` (ADR-0011 D4, D11).

Wording and span rules: docs/prototypes/lsp/diagnostics.md, "Syntax error wording".
"""

from lark.exceptions import UnexpectedEOF, UnexpectedInput

from ..errors import RecipeError, Span
from .excise import BraceIssue, unmatched_braces
from .lexer import Tok, tokenize

# Lark terminal name -> how a message shows it, or None to leave it out. Source
# text is quoted in backticks, descriptions are not. The order of the entries is
# the order of the expected list.
TERMINAL_TEXT: dict[str, str | None] = {
    "SEMICOLON": "`;`",
    "COMMA": "`,`",
    "COLON": "`:`",
    "LSQB": "`[`",
    "RSQB": "`]`",
    "LBRACE": "`{`",
    "RBRACE": "`}`",
    "LPAR": "`(`",
    "RPAR": "`)`",
    "REL_OP": "`<=`",  # one example stands for all relational operators
    "BASIC": "`*`",
    "EQUAL": "`=`",
    "BANG": "`!`",
    "QMARK": "`?`",
    "__ANON_0": "`::`",
    "__ANON_1": "`->`",
    "DEF": "`def`",
    "LET": "`let`",
    "MOD": "`mod`",
    "USE": "`use`",
    "MAKE": "`make`",
    "WITH": "`with`",
    "USING": "`using`",
    "AT": "`at`",
    "MIN": "`min`",
    "MAX": "`max`",
    "CONVERT": "`convert`",
    "INTERSECT": "`intersect`",
    "PROPAGATION": "`propagation`",
    "PROPAGATION_MODE": "`on` or `off`",
    "NUMBER": "a number",
    "IDENTIFIER": "a name",
    "UNIT": "a unit",
    "CURRENCY_SYM": "a currency symbol",
    "ESCAPED_STRING": "a string",
    "RELATIVE_PATH": "a relative path",
    # Whitespace and comments
    "SPACE": None,
    "WS": None,
    "__IGNORE_1": None,
}

_STATEMENT_KEYWORDS = frozenset(
    {"def", "let", "mod", "use", "make", "convert", "intersect", "propagation"}
)

_MAX_EXPECTED = 6


def from_lark(exc: UnexpectedInput, text: str, path: str) -> RecipeError:
    """Describe `exc`, raised while parsing `text`, as a `syntax-error`."""

    def error(message: str, start: int, end: int) -> RecipeError:
        return RecipeError("syntax-error", message, Span(path, start, end))

    if braces := unmatched_braces(text):
        return error(*_describe_brace(braces[0]))

    expected = _expected_terminals(exc)
    if isinstance(exc, UnexpectedEOF):
        message = _unexpected_message(expected, "end of file")
        return error(message, len(text), len(text))

    offset = _offset(exc, text)
    tokens = [tok for tok in tokenize(text) if tok.kind != "comment"]
    # Lark may also fail in the middle of a token, which cannot start a statement.
    at_token_start = any(tok.start == offset for tok in tokens)
    if "SEMICOLON" in expected and at_token_start:
        end = _unterminated_statement_end(text, tokens, offset)
        if end is not None:
            return error("Missing `;` after this statement", end, end)

    # The rest of the token at the error position, or one character if none covers it.
    end = next(
        (tok.end for tok in tokens if tok.start <= offset < tok.end), offset + 1
    )
    message = _unexpected_message(expected, f"`{text[offset:end]}`")
    return error(message, offset, end)


def _describe_brace(issue: BraceIssue) -> tuple[str, int, int]:
    if issue.kind == "stray":
        return "Unexpected `}`", issue.start, issue.end
    message = "Unclosed `{`"
    if issue.module is not None:
        message += f" for module `{issue.module}`"
    # The issue spans the whole `mod` header; the brace is its last character.
    return message, issue.end - 1, issue.end


def _expected_terminals(exc: UnexpectedInput) -> set[str]:
    # The attribute name differs between Lark's exception classes.
    names = getattr(exc, "allowed", None) or getattr(exc, "expected", None)
    return set(names or ())


def _offset(exc: UnexpectedInput, text: str) -> int:
    """Code-point offset of the error."""
    position = getattr(exc, "pos_in_stream", None)
    if position is not None and position >= 0:
        return min(position, len(text))
    if exc.line == -1:
        return len(text)
    lines = text.split("\n")
    line_start = sum(len(line) + 1 for line in lines[: exc.line - 1])
    return min(line_start + exc.column - 1, len(text))


def _unterminated_statement_end(
    text: str, tokens: list[Tok], offset: int
) -> int | None:
    """Where the `;` is missing before the token at `offset`, if that is the problem."""
    before = [tok for tok in tokens if tok.end <= offset]
    if not before:
        return None

    def starts_line(index: int) -> bool:
        gap_end = before[index + 1].start if index + 1 < len(before) else offset
        gap = text[before[index].end : gap_end]
        return "\n" in gap or "\r" in gap

    last = len(before) - 1
    if starts_line(last):
        return before[last].end

    # A name may continue after a space, even across a line break. The grammar then
    # absorbs the first word of the next statement and fails later on that line.
    for i in reversed(range(last)):
        if starts_line(i):
            name, word = before[i], before[i + 1]
            absorbed = (
                name.kind == "ident"
                and word.kind == "ident"
                and text.startswith(" ", name.end)
                and _begins_statement(word, tokens[i + 2])
            )
            return name.end if absorbed else None
    return None


def _begins_statement(word: Tok, following: Tok) -> bool:
    """Whether `word` is a keyword or looks like a process label."""
    return word.text in _STATEMENT_KEYWORDS or following.text in (":", "[")


def _unexpected_message(expected: set[str], found: str) -> str:
    names = [
        name
        for name, shown in TERMINAL_TEXT.items()
        if shown is not None and name in expected
    ]
    if not names:
        return f"Unexpected {found}"
    shown = names[:_MAX_EXPECTED]
    items = [TERMINAL_TEXT[name] for name in shown]
    # "…" marks a cut list, or the other relational operators when they end it.
    if len(names) > _MAX_EXPECTED or shown[-1] == "REL_OP":
        items.append("…")
    return f"Expected one of {' '.join(items)}; found {found}"
