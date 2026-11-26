"""Ticket 16-02: the TextMate grammar and language configuration of the VS Code extension.

The grammar is written by hand (ADR-0011 D9), so these tests fail when `lang.lark` gains a
keyword, unit, currency or comment syntax that the grammar does not cover. Every regex of the
grammar must therefore also compile with Python's `re`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LARK = ROOT / "resource_flow" / "lang.lark"
EXTENSION = ROOT / "vscode-extension" / "resource-flow"
GRAMMAR = EXTENSION / "syntaxes" / "resource-flow.tmLanguage.json"
LANGUAGE_CONFIG = EXTENSION / "language-configuration.json"

# Keywords that the grammar only recognises in context.
KEYWORD_SAMPLES = {
    "min": "[min x]",
    "max": "[max x]",
    "on": "propagation on",
    "off": "propagation off",
}
# `on` and `off` are values of `propagation`, so they are scoped as constants.
CONSTANT_KEYWORDS = frozenset({"on", "off"})


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def rules(grammar: dict) -> Iterator[dict]:
    """The `match` and `begin` rules reachable from the top-level patterns."""
    included: set[str] = set()

    def walk(node: dict) -> Iterator[dict]:
        if "include" in node:
            name = node["include"].removeprefix("#")
            if name not in included:
                included.add(name)
                yield from walk(grammar["repository"][name])
            return
        if "match" in node or "begin" in node:
            yield node
        for child in node.get("patterns", []):
            yield from walk(child)

    yield from walk({"patterns": grammar["patterns"]})


def regexes(node: object) -> Iterator[str]:
    """Every regex in the grammar file, whether or not its rule is included."""
    if isinstance(node, dict):
        yield from (node[key] for key in ("match", "begin", "end") if key in node)
        for value in node.values():
            yield from regexes(value)
    elif isinstance(node, list):
        for value in node:
            yield from regexes(value)


def scoped_spans(grammar: dict, sample: str) -> Iterator[tuple[str, str]]:
    """`(scope, text)` for everything a single rule of the grammar scopes in `sample`."""
    for rule in rules(grammar):
        key = "match" if "match" in rule else "begin"
        captures = rule.get("captures" if key == "match" else "beginCaptures", {})
        for match in re.finditer(rule[key], sample):
            if "name" in rule:
                yield rule["name"], match.group(0)
            for group, capture in captures.items():
                text = match.group(int(group))
                if text is not None:
                    yield capture["name"], text


def scopes_of(grammar: dict, sample: str, literal: str) -> set[str]:
    """The scopes given to exactly `literal` in `sample`."""
    return {scope for scope, text in scoped_spans(grammar, sample) if text == literal}


def has_scope(scopes: set[str], prefix: str) -> bool:
    return any(scope.startswith(prefix) for scope in scopes)


def lark_literals(lark_path: Path) -> dict:
    """The literals of a Lark grammar that the TextMate grammar has to cover."""
    text = lark_path.read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)

    def definition(name: str) -> str:
        # A terminal's line, plus any continuation lines that start with `|`.
        return rf"^[ \t]*{name}[ \t]*:.*(?:\n[ \t]*\|.*)*"

    def terminal(name: str) -> list[str]:
        found = re.search(definition(name), text, re.MULTILINE)
        return re.findall(r'"([^"]+)"', found.group(0)) if found else []

    without_units = re.sub(definition("UNIT"), "", text, flags=re.MULTILINE)
    comments = re.findall(r"^\s*%ignore\s+/((?:\\.|[^/\\\n])+)/", text, re.MULTILINE)
    return {
        "keywords": sorted(set(re.findall(r'"([A-Za-z]+)"', without_units))),
        "units": terminal("UNIT"),
        "currencies": terminal("CURRENCY_SYM"),
        "comments": comments,
    }


def uncovered_keywords(lark_path: Path, grammar: dict) -> list[str]:
    missing = []
    for keyword in lark_literals(lark_path)["keywords"]:
        scopes = scopes_of(grammar, KEYWORD_SAMPLES.get(keyword, keyword), keyword)
        expected = "constant.language." if keyword in CONSTANT_KEYWORDS else "keyword."
        if not has_scope(scopes, expected):
            missing.append(keyword)
    return missing


@pytest.fixture(scope="module")
def grammar() -> dict:
    return load_json(GRAMMAR)


def test_t001_files_are_valid_json_and_scope_name_matches_package(grammar):
    load_json(LANGUAGE_CONFIG)
    contributed = load_json(EXTENSION / "package.json")["contributes"]["grammars"][0]
    assert grammar["scopeName"] == "source.resource-flow"
    assert contributed["scopeName"] == grammar["scopeName"]


def test_t002_every_regex_compiles_with_python_re(grammar):
    patterns = list(regexes(grammar))
    assert patterns
    for pattern in patterns:
        re.compile(pattern)


def test_t003_every_lark_keyword_is_scoped(grammar):
    keywords = lark_literals(LARK)["keywords"]
    assert {"def", "use", "intersect", "propagation", "min", "on", "off"} <= set(keywords)
    assert uncovered_keywords(LARK, grammar) == []


@pytest.mark.parametrize("keyword", lark_literals(LARK)["keywords"], ids=lambda k: f"T-003-whole-{k}")
def test_t003_keywords_are_scoped_only_as_whole_words(grammar, keyword):
    sample = KEYWORD_SAMPLES.get(keyword, keyword)
    for longer in (f"x{keyword}", f"{keyword}x"):
        scopes = scopes_of(grammar, sample.replace(keyword, longer), keyword)
        assert not has_scope(scopes, "keyword.")
        assert not has_scope(scopes, "constant.language.")


def test_t004_lark_units_are_extracted():
    # Without this, an extraction that finds nothing would skip T-004 instead of failing it.
    assert {"mg", "g", "kg", "ml", "l", "piece", "min", "s", "h", "kWh", "kJ"} <= set(lark_literals(LARK)["units"])


def test_t004_units_on_continuation_lines_are_extracted(tmp_path):
    lark = tmp_path / "lang.lark"
    lark.write_text('    UNIT: "g"\n        | "kg"\n    x: "def"\n', encoding="utf-8")
    literals = lark_literals(lark)
    assert literals["units"] == ["g", "kg"]
    assert literals["keywords"] == ["def"]


@pytest.mark.parametrize("unit", lark_literals(LARK)["units"], ids=lambda u: f"T-004-{u}")
def test_t004_every_unit_is_scoped_as_a_whole_word(grammar, unit):
    assert "support.type.unit.resource-flow" in scopes_of(grammar, f"1 {unit}", unit)
    assert "support.type.unit.resource-flow" not in scopes_of(grammar, f"1 {unit}x", unit)


def test_t005_lark_currencies_are_extracted():
    assert {"€", "$", "£"} <= set(lark_literals(LARK)["currencies"])


@pytest.mark.parametrize("symbol", lark_literals(LARK)["currencies"], ids=lambda s: f"T-005-{s}")
def test_t005_every_currency_symbol_is_scoped(grammar, symbol):
    assert "support.type.currency.resource-flow" in scopes_of(grammar, f"[cost: 2 {symbol}]", symbol)


def test_t006_lark_comment_syntax_is_a_comment(grammar):
    comments = lark_literals(LARK)["comments"]
    assert comments == [r"--[^\n]*"]
    sample = "-- note"
    assert re.fullmatch(comments[0], sample)
    assert has_scope(scopes_of(grammar, sample, sample), "comment.")


def test_t007_drift_check_reports_an_uncovered_keyword(grammar, tmp_path):
    lark = tmp_path / "lang.lark"
    lark.write_text(LARK.read_text(encoding="utf-8") + '\n    foo_stmt: "foobar" IDENTIFIER\n', encoding="utf-8")
    assert uncovered_keywords(lark, grammar) == ["foobar"]


def test_t007_drift_check_ignores_rules_that_are_not_included(grammar):
    disconnected = {**grammar, "patterns": []}
    assert uncovered_keywords(LARK, disconnected) == lark_literals(LARK)["keywords"]


@pytest.mark.parametrize("sample", ["// not a comment", "/* x */"], ids=["T-008-line", "T-008-block"])
def test_t008_c_style_comments_are_not_comments(grammar, sample):
    assert not [scope for scope, _ in scoped_spans(grammar, sample) if scope.startswith("comment.")]


@pytest.mark.parametrize(
    ("sample", "labels"),
    [
        ("bake_bread [time: 5 min]: 1 dough -> 1 bread", ["bake_bread"]),
        ("    knead: 1 flour -> 1 dough", ["knead"]),
        ("use a::b", []),
        ("    a::b", []),
    ],
    ids=["T-009-tagged", "T-009-indented", "T-009-import", "T-009-path"],
)
def test_t009_process_labels(grammar, sample, labels):
    found = [text for scope, text in scoped_spans(grammar, sample) if scope == "entity.name.function.resource-flow"]
    assert found == labels


@pytest.mark.parametrize(
    ("sample", "literal", "scope"),
    [
        ("1 ?veg [vegetable]", "?veg", "variable.parameter.wildcard.resource-flow"),
        ("200 g flour *", "*", "keyword.operator.resource-flow"),
    ],
    ids=["T-010-wildcard", "T-010-basic"],
)
def test_t010_wildcard_and_basic_marker(grammar, sample, literal, scope):
    assert scope in scopes_of(grammar, sample, literal)


@pytest.mark.parametrize(
    ("sample", "is_unit"),
    [
        ("5 min", True),
        ("5min", True),
        ("min x", False),
        ("minutes", False),
        ("mint", False),
        ("5 minutes", False),
        ("5 mint", False),
        ("x5 min", False),
    ],
    ids=lambda v: f"T-011-{v}" if isinstance(v, str) else "",
)
def test_t011_unit_only_after_a_number_and_as_a_whole_word(grammar, sample, is_unit):
    assert ("support.type.unit.resource-flow" in scopes_of(grammar, sample, "min")) is is_unit


def test_t012_language_configuration():
    config = load_json(LANGUAGE_CONFIG)
    assert config["comments"] == {"lineComment": "--"}
    assert config["brackets"] == [["[", "]"], ["{", "}"], ["(", ")"]]
    expected = [("[", "]"), ("{", "}"), ("(", ")"), ('"', '"')]
    for key in ("autoClosingPairs", "surroundingPairs"):
        assert [(pair["open"], pair["close"]) for pair in config[key]] == expected
