"""Tests for ticket 16-01: the JSON shapes of the analysis result types."""

import pytest

from resource_flow.analysis.types import (
    CompletionItem,
    Diagnostic,
    DocumentSymbol,
    Hover,
    Location,
    Position,
    Range,
    RelatedInfo,
    SemanticToken,
)


def rng(start_line, start_char, end_line, end_char):
    return Range(Position(start_line, start_char), Position(end_line, end_char))


def rng_json(start_line, start_char, end_line, end_char):
    return {
        "start": {"line": start_line, "character": start_char},
        "end": {"line": end_line, "character": end_char},
    }


DIAGNOSTIC = Diagnostic(
    rng(3, 10, 3, 17),
    "error",
    "macro-undefined",
    "Macro 'veggies' is used before declaration or not defined.",
)
DIAGNOSTIC_JSON = {
    "range": rng_json(3, 10, 3, 17),
    "severity": "error",
    "code": "macro-undefined",
    "message": "Macro 'veggies' is used before declaration or not defined.",
    "source": "resource-flow",
}


@pytest.mark.parametrize(
    "value, expected",
    [
        (DIAGNOSTIC, DIAGNOSTIC_JSON),
        (
            CompletionItem(
                "carrots",
                "resource",
                "basic · 300 g · cost 20 · at Lidl",
                "carrots",
                rng(5, 9, 5, 12),
            ),
            {
                "label": "carrots",
                "kind": "resource",
                "detail": "basic · 300 g · cost 20 · at Lidl",
                "insertText": "carrots",
                "replaceRange": rng_json(5, 9, 5, 12),
            },
        ),
        (
            Hover(rng(5, 9, 5, 16), "**carrots** · basic"),
            {"range": rng_json(5, 9, 5, 16), "markdown": "**carrots** · basic"},
        ),
        (
            Location("recipes/shops/lidl.rf", rng(2, 10, 2, 17)),
            {"path": "recipes/shops/lidl.rf", "range": rng_json(2, 10, 2, 17)},
        ),
        (
            SemanticToken(rng(0, 4, 0, 11), "variable", ("declaration", "readonly")),
            {
                "range": rng_json(0, 4, 0, 11),
                "type": "variable",
                "modifiers": ["declaration", "readonly"],
            },
        ),
        (
            SemanticToken(rng(0, 0, 0, 3), "number"),
            {"range": rng_json(0, 0, 0, 3), "type": "number", "modifiers": []},
        ),
        (
            DocumentSymbol(
                "kitchen",
                "module",
                "",
                rng(2, 0, 9, 1),
                rng(2, 4, 2, 11),
                (DocumentSymbol("chop", "process", "process", rng(3, 4, 3, 40), rng(3, 4, 3, 8)),),
            ),
            {
                "name": "kitchen",
                "kind": "module",
                "detail": "",
                "range": rng_json(2, 0, 9, 1),
                "selectionRange": rng_json(2, 4, 2, 11),
                "children": [
                    {
                        "name": "chop",
                        "kind": "process",
                        "detail": "process",
                        "range": rng_json(3, 4, 3, 40),
                        "selectionRange": rng_json(3, 4, 3, 8),
                        "children": [],
                    }
                ],
            },
        ),
    ],
    ids=[
        f"T-017-{name}"
        for name in (
            "diagnostic",
            "completion-item",
            "hover",
            "location",
            "semantic-token",
            "semantic-token-no-modifiers",
            "document-symbol",
        )
    ],
)
def test_to_json(value, expected):
    assert value.to_json() == expected


@pytest.mark.parametrize(
    "related, extra",
    [
        ((), {}),
        (
            (RelatedInfo("shops/lidl.rf", rng(1, 0, 1, 3), "defined here"),),
            {
                "relatedInformation": [
                    {
                        "path": "shops/lidl.rf",
                        "range": rng_json(1, 0, 1, 3),
                        "message": "defined here",
                    }
                ]
            },
        ),
    ],
    ids=["T-018-without-related", "T-018-with-related"],
)
def test_diagnostic_related_information(related, extra):
    diagnostic = Diagnostic(
        DIAGNOSTIC.range,
        DIAGNOSTIC.severity,
        DIAGNOSTIC.code,
        DIAGNOSTIC.message,
        related=related,
    )

    assert diagnostic.to_json() == DIAGNOSTIC_JSON | extra
