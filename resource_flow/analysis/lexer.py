"""Mini lexer for editor features (ADR-0011 D5, D7).

It works on raw text, never calls Lark and never raises, so it also covers
documents that do not parse.
"""
import re
from dataclasses import dataclass
from typing import Literal

TokKind = Literal["ident", "number", "string", "comment", "punct", "currency", "error"]


@dataclass(frozen=True, slots=True)
class Tok:
    kind: TokKind
    start: int
    end: int
    text: str


# Order matters: the first alternative that matches wins. ``number`` precedes
# ``punct`` so that ``.5`` is one number, and longer punctuation precedes its
# prefixes.
_TOKEN_RE = re.compile(
    r"""
    (?P<space>[ \t\f\r\n]+)
    | (?P<comment>--[^\r\n]*)
    | (?P<string>"(?:\\[^\r\n]|[^"\\\r\n])*(?:"|\\)?)
    | (?P<number>(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)(?:[eE][+-]?[0-9]+)?)
    | (?P<ident>[a-zA-Z][a-zA-Z0-9_]*)
    | (?P<currency>[€$£])
    | (?P<punct>->|::|<=|>=|==|!=|[;{}\[\](),:*?!=<>./])
    | (?P<error>.)
    """,
    re.VERBOSE,
)

# Mirrors RELATIVE_PATH in lang.lark, where ``--`` is part of the path.
_RELATIVE_PATH_RE = re.compile(r"\.\.?/[a-zA-Z0-9_./-]+")


def tokenize(text: str) -> list[Tok]:
    """Split ``text`` into tokens, skipping whitespace."""
    # Hide hyphens in relative paths so that they cannot start a comment. The
    # mask has the same length, and token texts are taken from the original.
    masked = _RELATIVE_PATH_RE.sub(lambda path: path.group().replace("-", "~"), text)
    return [
        Tok(match.lastgroup, match.start(), match.end(), text[match.start():match.end()])
        for match in _TOKEN_RE.finditer(masked)
        if match.lastgroup != "space"
    ]
