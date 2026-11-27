"""Cursor-context scanner (ticket 16-07).

Test IDs refer to 07-cursor-context-test-plan.md. ``|`` marks the offset.
"""
import pytest
from hypothesis import given, strategies as st

from resource_flow.analysis.context import CompletionContext, ContextKind as K, cursor_context


def _case(test_id: str, name: str, marked: str, kind: K, **payload):
    return pytest.param(marked, kind, payload, id=f"{test_id}-{name}")


def _split_cursor(marked: str) -> tuple[str, int]:
    assert marked.count("|") == 1
    return marked.replace("|", ""), marked.index("|")


CASES = [
    # T-001: top-level statement start
    _case("T-001", "empty", "|", K.STATEMENT_START, inside_module=False),
    _case("T-001", "after-statement", "def 1 a;\n|", K.STATEMENT_START),
    _case("T-001", "partial-word", "de|", K.STATEMENT_START, prefix_start=0),
    _case("T-001", "after-module", "mod m { }\n|", K.STATEMENT_START, inside_module=False),
    _case("T-001", "after-comment", "def 1 a; -- note\n|", K.STATEMENT_START),
    _case("T-001", "crlf", "def 1 a;\r\n-- c\r\nde|", K.STATEMENT_START, prefix_start=16),
    # T-002: module statement start
    _case("T-002", "partial-word-crlf", "mod m {\r\n  de|\r\n}", K.MODULE_STATEMENT_START, prefix_start=11),
    _case("T-002", "empty-body", "mod shop { |", K.MODULE_STATEMENT_START, inside_module=True),
    _case("T-002", "before-brace", "mod shop { def 1 a; | }", K.MODULE_STATEMENT_START, inside_module=True),
    _case("T-002", "header-with-tags", "mod m [organic] at L { |", K.MODULE_STATEMENT_START, inside_module=True),
    _case("T-002", "after-nested", "mod a { mod b { } |", K.MODULE_STATEMENT_START, inside_module=True),
    _case("T-002", "after-use-braces", "mod a { use b::{c}; |", K.MODULE_STATEMENT_START, inside_module=True),
    # T-003: use source
    _case("T-003", "bare", "use |", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "module-partial", "use kit|", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "relative-partial", "use ./sh|", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "dot", "use .|", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "parent-dir", "use ../|", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "nested-hyphens", "use ./my--shops/li|", K.USE_SOURCE, prefix_start=4),
    _case("T-003", "in-module", "mod m { use ./|", K.USE_SOURCE, prefix_start=12, inside_module=True),
    _case("T-003", "comment-before-path", "use -- c\n ./|", K.USE_SOURCE, prefix_start=10),
    _case("T-003", "comment-before-partial", "use -- c\r\n ./sh|", K.USE_SOURCE, prefix_start=11),
    # T-004: use path
    _case("T-004", "partial-word", "use k::ov|", K.USE_PATH, module_path=("k",), prefix_start=7),
    _case("T-004", "after-colons", "use kitchen::|", K.USE_PATH, module_path=("kitchen",)),
    _case(
        "T-004", "in-braces", "use kitchen::{oven, |", K.USE_PATH,
        module_path=("kitchen",), already_listed=frozenset({"oven"}),
    ),
    _case("T-004", "open-brace", "use kitchen::{|", K.USE_PATH, module_path=("kitchen",), already_listed=frozenset()),
    _case(
        "T-004", "listed-after-cursor", "use k::{a, |, b};", K.USE_PATH,
        module_path=("k",), already_listed=frozenset({"a", "b"}),
    ),
    _case(
        "T-004", "partial-not-listed", "use k::{a, ov|}", K.USE_PATH,
        module_path=("k",), already_listed=frozenset({"a"}),
    ),
    _case(
        "T-004", "next-statement-not-listed", "use k::{a, |\ndef 1 x;", K.USE_PATH,
        module_path=("k",), already_listed=frozenset({"a"}),
    ),
    _case("T-004", "relative-source", "use ./shops/lidl::|", K.USE_PATH, module_path=("./shops/lidl",)),
    _case("T-004", "string-source", 'use "my lib"::|', K.USE_PATH, module_path=("my lib",)),
    _case("T-004", "in-module", "mod m { use k::{a, |", K.USE_PATH, module_path=("k",), inside_module=True),
    # T-005: supplier
    _case("T-005", "def", "def 1 kg flour at |", K.SUPPLIER),
    _case("T-005", "module-header", "mod m at L|", K.SUPPLIER, prefix_start=9),
    # T-006: after a number
    _case("T-006", "process", "chop: 300 |", K.AFTER_NUMBER),
    _case("T-006", "make", "make 2 |", K.AFTER_NUMBER),
    _case("T-006", "touching-number", "make 2|", K.AFTER_NUMBER, prefix_start=6),
    _case("T-006", "partial-unit", "make 2k|", K.AFTER_NUMBER, prefix_start=6),
    # T-007: after a unit
    _case("T-007", "bare", "chop: 300 g |", K.AFTER_UNIT),
    _case("T-007", "partial-word", "chop: 300 g carr|", K.AFTER_UNIT, prefix_start=12),
    _case("T-007", "mid-word", "chop: 300 g ca|rr", K.AFTER_UNIT, prefix_start=12),
    # T-008: bare multiset item
    _case("T-008", "make", "make |", K.MULTISET_ITEM),
    _case("T-008", "after-comma", "a: x, |", K.MULTISET_ITEM),
    _case("T-008", "after-arrow", "a: 1 x -> |", K.MULTISET_ITEM),
    _case("T-008", "after-label", "a: |", K.MULTISET_ITEM),
    _case("T-008", "parenthesis", "a: 1 x -> (|", K.MULTISET_ITEM),
    _case("T-008", "let", "let v = |", K.MULTISET_ITEM),
    _case("T-008", "partial-word", "make ca|", K.MULTISET_ITEM, prefix_start=5),
    _case("T-008", "after-unclosed-use-braces", "use a::{b\nmake 1 x, |", K.MULTISET_ITEM),
    _case("T-008", "after-trailing-comma-in-braces", "use a::{b,\nmake |", K.MULTISET_ITEM),
    # T-009: wildcard slot
    _case("T-009", "bare", "a: 1 ?|", K.WILDCARD, process_start=0),
    _case("T-009", "partial-word", "a: 1 ?v|", K.WILDCARD, process_start=0, prefix_start=6),
    _case("T-009", "second-statement", "def 1 x;\n-- c\na: 1 ?|", K.WILDCARD, process_start=14),
    # T-010: resource tags
    _case("T-010", "def", "def 1 kg flour [|", K.RESOURCE_TAGS),
    _case("T-010", "listed", "def 1 a [organic, |", K.RESOURCE_TAGS, already_listed=frozenset({"organic"})),
    _case("T-010", "process-header", "p [|]: x -> y", K.RESOURCE_TAGS),
    _case("T-010", "tags-only-header", "[|]: x -> y", K.RESOURCE_TAGS),
    _case("T-010", "resource-after-make", "make 1 bread [|", K.RESOURCE_TAGS),
    _case("T-010", "module-header", "mod m [|", K.RESOURCE_TAGS),
    _case("T-010", "header-in-module", "mod m { [|", K.RESOURCE_TAGS, inside_module=True),
    _case("T-010", "listed-after-cursor", "def 1 a [|, organic]", K.RESOURCE_TAGS, already_listed=frozenset({"organic"})),
    _case(
        "T-010", "listed-names", "def 1 a [!frozen, cost: 4, |, vegan]", K.RESOURCE_TAGS,
        already_listed=frozenset({"frozen", "cost", "vegan"}),
    ),
    _case("T-010", "partial-not-listed", "def 1 a [organic, veg|]", K.RESOURCE_TAGS, already_listed=frozenset({"organic"})),
    _case("T-010", "negation", "def 1 a [!|", K.RESOURCE_TAGS, already_listed=frozenset()),
    _case("T-010", "next-statement-not-listed", "def 1 a [|\ndef 1 b;", K.RESOURCE_TAGS, already_listed=frozenset()),
    # T-011: goal tags in a query header
    _case("T-011", "before-make", "[|] make 1 bread", K.MAKE_TAGS),
    _case("T-011", "second-goal", "[min cost, |] make 1 bread", K.MAKE_TAGS, already_listed=frozenset()),
    _case("T-011", "labelled", "q [|] make 1 bread", K.MAKE_TAGS),
    _case("T-011", "nothing-follows", "[|", K.MAKE_TAGS),
    _case("T-011", "auto-closed", "def 1 a;\n[|]\np: 1 a -> 1 b;", K.MAKE_TAGS),
    _case("T-011", "partial-word", "[chea|", K.MAKE_TAGS, prefix_start=1),
    # T-012: metric after min/max
    _case("T-012", "min", "[min |] make 1 b", K.GOAL_METRIC),
    _case("T-012", "max-partial", "[max c|", K.GOAL_METRIC, prefix_start=5),
    _case("T-012", "second-goal", "[cheapest, min |", K.GOAL_METRIC),
    _case("T-012", "resource-bracket", "make 1 b [min |", K.GOAL_METRIC),
    _case("T-012", "min-as-unit", "[time <= 5 min |", K.MAKE_TAGS),
    # T-013: unit or currency after a tag value
    _case("T-013", "cost", "def 1 a [cost: 4 |", K.TAG_VALUE_UNIT, tag_key="cost"),
    _case("T-013", "time", "p [time: 5 |]: x -> y", K.TAG_VALUE_UNIT, tag_key="time"),
    _case("T-013", "partial-unit", "def 1 a [x, cost: 4 E|", K.TAG_VALUE_UNIT, tag_key="cost"),
    _case("T-013", "relational-goal", "[time <= 45 |] make 1 b", K.TAG_VALUE_UNIT, tag_key="time"),
    _case("T-013", "relational-ne", "[co2 != 1.5 |", K.TAG_VALUE_UNIT, tag_key="co2"),
    # T-014: tools
    _case("T-014", "with", "bake: d -> b with |", K.TOOL),
    _case("T-014", "using", "make 1 b using |", K.TOOL),
    _case("T-014", "second-tool", "make 1 b using knife, |", K.TOOL),
    _case("T-014", "partial-word", "bake: d -> b with kn|", K.TOOL, prefix_start=18),
    _case("T-014", "after-quantity", "make 1 b using 2 |", K.TOOL),
    _case("T-014", "partial-after-quantity", "make 1 b using 2 kn|", K.TOOL, prefix_start=17),
    _case("T-014", "partial-after-unit", "make 1 b using 1 piece kn|", K.TOOL, prefix_start=23),
    _case("T-014", "after-tool-name", "make 1 b using knife |", K.TOOL),
    # T-015: propagation mode
    _case("T-015", "partial-word", "propagation o|", K.PROPAGATION_MODE, prefix_start=12),
    _case("T-015", "bare", "propagation |", K.PROPAGATION_MODE),
    # T-016: intersect tags
    _case("T-016", "after-comma", "intersect organic, |", K.INTERSECT_TAG, already_listed=frozenset({"organic"})),
    _case("T-016", "first", "intersect |", K.INTERSECT_TAG, already_listed=frozenset()),
    _case("T-016", "listed-after-cursor", "intersect |, a, b;", K.INTERSECT_TAG, already_listed=frozenset({"a", "b"})),
    _case(
        "T-016", "next-statement-not-listed", "intersect a, |\np: 1 x -> 1 y;", K.INTERSECT_TAG,
        already_listed=frozenset({"a"}),
    ),
    _case(
        "T-016", "partial-word", "intersect a, org|", K.INTERSECT_TAG,
        prefix_start=13, already_listed=frozenset({"a"}),
    ),
    _case(
        "T-016", "after-unclosed-use-braces", "use a::{b\nintersect z, |", K.INTERSECT_TAG,
        already_listed=frozenset({"z"}),
    ),
    # T-017: convert units
    _case("T-017", "partial-word", "convert 1 DK|", K.CONVERT_UNIT, prefix_start=10),
    _case("T-017", "left", "convert 1 |", K.CONVERT_UNIT),
    _case("T-017", "right", "convert 1 € = 7.48 |", K.CONVERT_UNIT),
    # T-018: comments and strings
    _case("T-018", "comment-end", "-- todo |", K.NONE_COMMENT_OR_STRING),
    _case("T-018", "string", 'use "a|b"', K.NONE_COMMENT_OR_STRING),
    _case("T-018", "comment-between-dashes", "-|- todo", K.NONE_COMMENT_OR_STRING),
    _case("T-018", "comment-before-newline", "a: -- x|\n", K.NONE_COMMENT_OR_STRING),
    _case("T-018", "unterminated-string", 'use "ab|', K.NONE_COMMENT_OR_STRING),
    _case("T-018", "escaped-quote", 'use "ab\\"|', K.NONE_COMMENT_OR_STRING),
    _case("T-018", "before-comment", "|-- todo", K.STATEMENT_START),
    _case("T-018", "after-string", 'use "ab"|', K.STATEMENT_START),
    # T-019: process label
    _case("T-019", "end-of-label", "bak|: 1 a -> 1 b;", K.NONE_LABEL, prefix_start=0),
    _case("T-019", "empty-label", "|: a -> b", K.NONE_LABEL),
    _case("T-019", "mid-label", "ba|k: 1 a -> 1 b;", K.NONE_LABEL),
    _case("T-019", "after-header-tags", "p [x]|: a -> b", K.NONE_LABEL),
    _case("T-019", "space-before-colon", "bake| : 1 a -> 1 b;", K.NONE_LABEL, prefix_start=0),
    _case("T-019", "colon-on-next-line", "bake|\r\n: 1 a -> 1 b;", K.NONE_LABEL),
    _case("T-019", "before-header-tags", "bake| [x]: 1 a -> 1 b;", K.NONE_LABEL),
    _case("T-019", "empty-before-spaced-colon", "| : a -> b", K.NONE_LABEL),
    _case("T-019", "tags-without-colon", "bake| [cheapest] make 1 b", K.STATEMENT_START),
    _case("T-019", "next-statement-label", "de|\np: 1 a -> 1 b;", K.STATEMENT_START),
    # T-020: "::" is not a label colon
    _case("T-020", "first-colon", "use kitchen:|", K.NONE_LABEL),
    _case("T-020", "after-colons", "use a::|", K.USE_PATH, module_path=("a",)),
    _case("T-020", "before-colons", "use a|::b", K.USE_SOURCE),
    # T-021: statements are isolated
    _case("T-021", "after-query", "make 1 b [cheapest];\ndef 1 a [|", K.RESOURCE_TAGS),
    _case("T-021", "header-after-statement", "def 1 a;\n[|", K.MAKE_TAGS),
    # T-022: only the unclosed bracket counts
    _case("T-022", "closed-before", "p: 1 a [x] -> 1 b [|", K.RESOURCE_TAGS, already_listed=frozenset()),
    # T-023: unknown token sequences
    _case("T-023", "error-token", "a: 1 x ~ |", K.MULTISET_ITEM),
    _case("T-023", "after-item", "a: 1 x |", K.MULTISET_ITEM),
    _case("T-023", "before-arrow", "[x]: a b |", K.MULTISET_ITEM),
    _case("T-023", "query", "make 1 b |", K.MULTISET_ITEM),
    _case("T-023", "let", "let v = 1 x |", K.MULTISET_ITEM),
    _case("T-023", "top-level", "def 1 a |", K.STATEMENT_START),
    _case("T-023", "tag-colon-only", "def 1 a [cost: 4] |", K.STATEMENT_START),
    _case("T-023", "in-module", "mod m { ~ |", K.MODULE_STATEMENT_START, inside_module=True),
]


@pytest.mark.parametrize(("marked", "kind", "payload"), CASES)
def test_cursor_context(marked: str, kind: K, payload: dict):
    text, offset = _split_cursor(marked)

    result = cursor_context(text, offset)

    assert result.kind == kind
    assert {name: getattr(result, name) for name in payload} == payload


def test_prefix_start_is_offset_without_partial_word():
    """T-001: there is no partial word behind whitespace."""
    assert cursor_context("def 1 a;\n", 9) == CompletionContext(K.STATEMENT_START, prefix_start=9)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="T-024-empty"),
        pytest.param("make 1 b [min ", id="T-024-open-bracket"),
        pytest.param("de", id="T-024-partial-word"),
    ],
)
def test_offset_is_clamped(text: str):
    assert cursor_context(text, -5) == cursor_context(text, 0)
    assert cursor_context(text, len(text) + 10) == cursor_context(text, len(text))


_FRAGMENTS = [
    "use", "def", "mod", "make", "intersect", "convert", "with", "min", "g", "a", "1", "./", "..",
    "::", "->", "?", ":", ",", ";", "{", "}", "[", "]", "(", "!", "<=", "=", '"', "--", "€", "~",
    " ", "\n",
]


@given(st.lists(st.sampled_from(_FRAGMENTS)).map("".join) | st.text(), st.integers(-5, 100))
def test_never_raises_T_023(text: str, offset: int):
    result = cursor_context(text, offset)

    assert 0 <= result.prefix_start <= len(text)
