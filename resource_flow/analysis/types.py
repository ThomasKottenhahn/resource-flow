"""Result types of the analysis API; `to_json()` gives the HTTP/LSP JSON shape.

Positions are 0-based, characters count UTF-16 code units, range ends are exclusive.
"""

from dataclasses import dataclass
from typing import Any, Literal

from ..errors import Severity

CompletionKind = Literal[
    "keyword",
    "unit",
    "currency",
    "tag",
    "resource",
    "macro",
    "process",
    "module",
    "supplier",
]
SymbolKindName = Literal[
    "import",
    "module",
    "process",
    "def",
    "macro",
    "convert",
    "intersect",
    "query",
]
TokenType = Literal[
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
]
TokenModifier = Literal["declaration", "readonly"]
DiagnosticTag = Literal["unnecessary"]


@dataclass(frozen=True)
class Position:
    line: int
    character: int

    def to_json(self) -> dict[str, Any]:
        return {"line": self.line, "character": self.character}


@dataclass(frozen=True)
class Range:
    start: Position
    end: Position

    def to_json(self) -> dict[str, Any]:
        return {"start": self.start.to_json(), "end": self.end.to_json()}


@dataclass(frozen=True)
class RelatedInfo:
    path: str
    range: Range
    message: str

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "range": self.range.to_json(), "message": self.message}


@dataclass(frozen=True)
class Diagnostic:
    range: Range
    severity: Severity
    code: str
    message: str
    source: str = "resource-flow"
    related: tuple[RelatedInfo, ...] = ()
    tags: tuple[DiagnosticTag, ...] = ()

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "range": self.range.to_json(),
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "source": self.source,
        }
        if self.related:
            data["relatedInformation"] = [info.to_json() for info in self.related]
        if self.tags:
            data["tags"] = list(self.tags)
        return data


@dataclass(frozen=True)
class CompletionItem:
    label: str
    kind: CompletionKind
    detail: str
    insert_text: str
    replace_range: Range

    def to_json(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "kind": self.kind,
            "detail": self.detail,
            "insertText": self.insert_text,
            "replaceRange": self.replace_range.to_json(),
        }


@dataclass(frozen=True)
class Hover:
    range: Range
    markdown: str

    def to_json(self) -> dict[str, Any]:
        return {"range": self.range.to_json(), "markdown": self.markdown}


@dataclass(frozen=True)
class Location:
    path: str
    range: Range

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "range": self.range.to_json()}


@dataclass(frozen=True)
class SemanticToken:
    range: Range  # single-line
    type: TokenType
    modifiers: tuple[TokenModifier, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "range": self.range.to_json(),
            "type": self.type,
            "modifiers": list(self.modifiers),
        }


@dataclass(frozen=True)
class DocumentSymbol:
    name: str
    kind: SymbolKindName
    detail: str
    range: Range
    selection_range: Range
    children: tuple["DocumentSymbol", ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "detail": self.detail,
            "range": self.range.to_json(),
            "selectionRange": self.selection_range.to_json(),
            "children": [child.to_json() for child in self.children],
        }
