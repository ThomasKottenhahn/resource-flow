"""Cut the broken part out of a document without moving any offset (ADR-0011 D5, D7)."""
import re
from dataclasses import dataclass
from typing import Literal

from resource_flow.analysis.lexer import Tok, tokenize

_DELIMITERS = frozenset({";", "{", "}"})


@dataclass(frozen=True)
class BraceIssue:
    kind: Literal["unclosed", "stray"]
    start: int
    end: int
    module: str | None


def statement_bounds(text: str, offset: int) -> tuple[int, int]:
    """Return ``(start, end)`` of the statement around ``offset``.

    A statement never extends past a brace, so cutting it keeps modules intact.
    An offset strictly inside a comment yields the comment itself.
    """
    start = 0
    for tok in tokenize(text):
        if tok.kind == "comment" and tok.start < offset < tok.end:
            return tok.start, tok.end
        if tok.text not in _DELIMITERS:
            continue
        if tok.end <= offset:
            start = tok.end
        elif tok.start >= offset:
            return start, tok.end if tok.text == ";" else tok.start
    return start, len(text)


def excise(text: str, start: int, end: int) -> str:
    """Blank ``text[start:end]``, keeping line breaks and the total length."""
    return text[:start] + re.sub(r"[^\r\n]", " ", text[start:end]) + text[end:]


def unmatched_braces(text: str) -> list[BraceIssue]:
    """Return the spans to excise so that the braces balance, in source order."""
    issues: list[BraceIssue] = []
    pending_unclosed: list[BraceIssue] = []  # one per brace that is still open
    statement: list[Tok] = []  # tokens since the last delimiter
    for tok in tokenize(text):
        if tok.kind == "comment":
            continue
        if tok.text not in _DELIMITERS:
            statement.append(tok)
            continue
        if tok.text == "{":
            pending_unclosed.append(_unclosed(statement, tok))
        elif tok.text == "}":
            if pending_unclosed:
                pending_unclosed.pop()
            else:
                issues.append(BraceIssue("stray", tok.start, tok.end, None))
        statement = []
    return sorted(issues + pending_unclosed, key=lambda issue: issue.start)


def _unclosed(header: list[Tok], brace: Tok) -> BraceIssue:
    """Describe ``brace`` as unclosed, widening the span to its ``mod`` header."""
    for i in reversed(range(len(header))):
        if header[i].text == "mod":
            after = header[i + 1] if i + 1 < len(header) else None
            name = after.text if after and after.kind == "ident" else None
            return BraceIssue("unclosed", header[i].start, brace.end, name)
    return BraceIssue("unclosed", brace.start, brace.end, None)
