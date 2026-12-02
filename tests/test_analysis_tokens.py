"""Ticket 16-15: semantic tokens. ``T-nnn`` are the test plan rows."""

from dataclasses import replace
from pathlib import Path

import pytest

from resource_flow import analysis
from resource_flow.analysis.prepare import prepare
from resource_flow.analysis.text import LineIndex
from resource_flow.analysis.tokens import LEGEND_TYPES, encode, semantic_tokens
from resource_flow.analysis.types import Position, Range, SemanticToken

EXAMPLES = sorted((Path(__file__).parent.parent / "examples").glob("*.rf"))

DECLARATION = ("declaration",)
READONLY = ("readonly",)
BASIC_DEF = ("declaration", "readonly")


def run(source: str, path: str = "entry.rf") -> list[SemanticToken]:
    return semantic_tokens(prepare(source, path))


def run_clean(source: str, path: str = "entry.rf") -> list[SemanticToken]:
    """``run`` for a source that must parse: an excised statement would hide its tokens."""
    prep = prepare(source, path)
    assert prep.excised == ()
    return semantic_tokens(prep)


def written(source: str, tokens: list[SemanticToken]) -> list[tuple[str, str, tuple[str, ...]]]:
    """Each token as the source text it covers, its type and its modifiers."""
    lines = LineIndex(source)
    return [
        (source[lines.offset(t.range.start):lines.offset(t.range.end)], t.type, t.modifiers)
        for t in tokens
    ]


def token(line: int, start: int, end: int, kind: str = "variable", modifiers=()) -> SemanticToken:
    return SemanticToken(Range(Position(line, start), Position(line, end)), kind, modifiers)


def label(name: str):
    return (name, "function", DECLARATION)


def resource(name: str, modifiers: tuple[str, ...] = ()):
    return (name, "variable", modifiers)


def number(text: str):
    return (text, "number", ())


def unit(text: str):
    return (text, "type", ())


def plain(text: str, kind: str):
    return (text, kind, ())


@pytest.mark.parametrize(
    "source, expected",
    [
        pytest.param(
            "bake_bread: 1 a -> 1 b;",
            [label("bake_bread"), number("1"), resource("a"), number("1"), resource("b")],
            id="T-001-process-label",
        ),
        pytest.param(
            "p: 1 carrots -> 1 whole wheat flour;",
            [label("p"), number("1"), resource("carrots"), number("1"), resource("whole wheat flour")],
            id="T-001-resource",
        ),
        pytest.param(
            "p: 1 flour * -> 1 b; def 1 kg salt;",
            [
                label("p"), number("1"), resource("flour", READONLY), number("1"), resource("b"),
                number("1"), unit("kg"), resource("salt", BASIC_DEF),
            ],
            id="T-001-basic-resource",
        ),
        pytest.param(
            "p: 1 ?veg [fresh] -> 1 b;",
            [
                label("p"), number("1"), plain("?veg", "typeParameter"), plain("fresh", "decorator"),
                number("1"), resource("b"),
            ],
            id="T-001-wildcard",
        ),
        pytest.param(
            "let veggies = 1 a; p: veggies -> 1 b;",
            [
                ("veggies", "macro", DECLARATION), number("1"), resource("a"),
                label("p"), plain("veggies", "macro"), number("1"), resource("b"),
            ],
            id="T-001-macro",
        ),
        pytest.param(
            "mod shop { def 1 a; } use shop;",
            [
                ("shop", "namespace", DECLARATION), number("1"), resource("a", BASIC_DEF),
                plain("shop", "namespace"),
            ],
            id="T-001-module",
        ),
        pytest.param(
            "def 1 a at Lidl;",
            [number("1"), resource("a", BASIC_DEF), plain("Lidl", "class")],
            id="T-001-supplier",
        ),
        pytest.param(
            "p [organic, !frozen]: 1 a -> 1 b;",
            [
                label("p"), plain("organic", "decorator"), plain("frozen", "decorator"),
                number("1"), resource("a"), number("1"), resource("b"),
            ],
            id="T-001-flag-tag",
        ),
        pytest.param(
            "p [cost: 20, co2: 1 kg]: 1 a -> 1 b;",
            [
                label("p"), plain("cost", "property"), number("20"),
                plain("co2", "property"), number("1"), unit("kg"),
                number("1"), resource("a"), number("1"), resource("b"),
            ],
            id="T-001-metric-tag-key",
        ),
        pytest.param(
            "make 1 b [min cost]; [cheapest] make 1 b; [any] make 1 b;",
            [
                number("1"), resource("b"), plain("min", "keyword"), plain("cost", "property"),
                plain("cheapest", "keyword"), number("1"), resource("b"),
                plain("any", "keyword"), number("1"), resource("b"),
            ],
            id="T-001-goal-keyword",
        ),
        pytest.param(
            "p [cost: 4 EUR]: 300 g a, 5 min b -> 1 c; def 1 d [cost: 2 €];",
            [
                label("p"), plain("cost", "property"), number("4"), unit("EUR"),
                number("300"), unit("g"), resource("a"), number("5"), unit("min"), resource("b"),
                number("1"), resource("c"),
                number("1"), resource("d", BASIC_DEF), plain("cost", "property"), number("2"), unit("€"),
            ],
            id="T-001-unit-and-currency",
        ),
        pytest.param(
            "p: 300 a -> 2.5 b;",
            [label("p"), number("300"), resource("a"), number("2.5"), resource("b")],
            id="T-001-number",
        ),
    ],
)
def test_t001_legend(source, expected):
    assert written(source, run_clean(source)) == expected


def test_t001_a_tool_is_a_variable():
    source = "p: 1 a -> 1 b with 1 big oven;"
    assert resource("big oven") in written(source, run_clean(source))


def test_t001_an_imported_label_is_not_a_declaration():
    source = "mod kitchen { chop: 1 a -> 1 b; } use kitchen::chop;"
    labels = [item for item in written(source, run_clean(source)) if item[0] == "chop"]
    assert labels == [label("chop"), plain("chop", "function")]


def test_t002_a_resource_is_declared_only_by_its_def():
    source = "def 1 a;\np: 1 a -> 1 b;"
    in_def, in_process = (item for item in written(source, run(source)) if item[0] == "a")
    assert in_def[1] == "variable" and "declaration" in in_def[2]
    assert in_process == ("a", "variable", ())


@pytest.mark.parametrize(
    "source, name, modifiers",
    [
        pytest.param("def 1 kg flour;", "flour", BASIC_DEF, id="T-003-def"),
        pytest.param("p: 200 g sugar * -> 1 caramel;", "sugar", READONLY, id="T-003-star"),
    ],
)
def test_t003_basic_resources_are_readonly(source, name, modifiers):
    assert (name, "variable", modifiers) in written(source, run(source))


def test_t004_min_is_a_unit_or_a_goal():
    source = "p [time: 5 min]: 1 a -> 1 b; make 1 b [min cost];"
    assert [kind for text, kind, _ in written(source, run(source)) if text == "min"] == ["type", "keyword"]


def test_t005_a_bare_identifier_is_a_macro_or_a_resource():
    source = "let v = 1 a; p: v, 1 b -> 1 c;"
    kinds = {text: kind for text, kind, _ in written(source, run(source))}
    assert (kinds["v"], kinds["b"]) == ("macro", "variable")


def test_t006_a_multi_word_name_is_one_token():
    source = "def 1 kg whole wheat flour;"
    names = [item for item in written(source, run(source)) if item[1] == "variable"]
    assert names == [("whole wheat flour", "variable", BASIC_DEF)]


@pytest.mark.parametrize(
    "source, expected",
    [
        pytest.param(
            "def 1 kg whole \n wheat;",
            [(0, 9, 14), (1, 1, 6)],
            id="T-007-lf",
        ),
        pytest.param(
            "def 1 kg whole \r\n\r\n\twheat flour;",
            [(0, 9, 14), (2, 1, 12)],
            id="T-007-crlf-and-blank-line",
        ),
        pytest.param(
            "def 1 kg whole -- c\n wheat;",
            [(0, 9, 14), (1, 1, 6)],
            id="T-007-comment-after-a-word",
        ),
        pytest.param(
            "def 1 kg whole \n -- c\n wheat;",
            [(0, 9, 14), (2, 1, 6)],
            id="T-007-comment-on-its-own-line",
        ),
    ],
)
def test_t007_a_name_over_several_lines_is_one_token_per_line(source, expected):
    names = [t for t in run(source) if t.type == "variable"]
    assert names == [token(line, start, end, modifiers=BASIC_DEF) for line, start, end in expected]


def test_t008_only_the_broken_statement_has_no_tokens():
    source = "def 1 a;\np: 1 a -> 1 b\nmake 1 b;"
    assert {t.range.start.line for t in run(source)} == {0, 2}


def test_t008_occurrences_inside_excised_spans_get_no_tokens():
    # The parser leaves no occurrences in what it excises, so the span is constructed here.
    prep = prepare("def 1 a;\ndef 1 b;", "entry.rf")
    assert {t.range.start.line for t in semantic_tokens(prep)} == {0, 1}
    first_cut = replace(prep, excised=((0, 8),))
    assert {t.range.start.line for t in semantic_tokens(first_cut)} == {1}


def test_t009_tokens_cover_the_entry_only(tmp_path):
    (tmp_path / "lib.rf").write_text("def 1 kg flour;\ndef 1 kg sugar;\n", encoding="utf-8")
    source = "use ./lib;"
    assert written(source, run(source, str(tmp_path / "entry.rf"))) == [("./lib", "namespace", ())]


RICH = """\
convert 1 EUR = 1.1 $;
intersect organic, cost;
mod kitchen [organic] at Lidl {
    chop [time<=5 min]: 1 ?veg [fresh], 2 whole 
        wheat flour * -> 1 ?veg [chopped] with 1 big knife;
}
use kitchen::{chop};
let veggies = (1 kg carrots, 1 onion);
dinner [max co2] make veggies using 2 pan;
"""


def test_t010_the_rich_fixture_reaches_the_hard_constructs():
    found = written(RICH, run_clean(RICH))
    for item in (
        resource("whole", READONLY),
        resource("wheat flour", READONLY),
        ("?veg", "typeParameter", ()),
        resource("big knife"),
        ("max", "keyword", ()),
    ):
        assert item in found


@pytest.mark.parametrize(
    "source, path",
    [pytest.param(RICH, "entry.rf", id="T-010-rich")]
    + [pytest.param(p.read_text(encoding="utf-8"), str(p), id=f"T-010-{p.stem}") for p in EXAMPLES],
)
def test_t010_tokens_are_sorted_single_line_and_do_not_overlap(source, path):
    ranges = [t.range for t in run_clean(source, path)]
    assert ranges
    for r in ranges:
        assert r.start.line == r.end.line and r.start.character < r.end.character
    for before, after in zip(ranges, ranges[1:]):
        assert (before.end.line, before.end.character) <= (after.start.line, after.start.character)


def test_t011_encode_sends_deltas():
    tokens = [
        token(0, 4, 5, "variable"),
        token(0, 10, 13, "function"),
        token(2, 3, 7, "number"),
    ]
    expected = [
        0, 4, 1, 1, 0,
        0, 6, 3, 0, 0,
        2, 3, 4, 10, 0,
    ]  # fmt: skip
    assert encode(tokens) == expected
    assert encode(tokens[::-1]) == expected
    assert encode([]) == []


@pytest.mark.parametrize(
    "source, expected",
    [
        # `€` is one UTF-16 unit (but three UTF-8 bytes), so `Lidl` after it starts at column 23.
        pytest.param(
            "def 1 a [cost: 2 €] at Lidl;",
            [(4, 1), (6, 1), (9, 4), (15, 1), (17, 1), (23, 4)],
            id="T-012-euro",
        ),
        # The emoji is one code point but two UTF-16 units: it makes the string 6 long
        # and moves `12` and `a` one column to the right.
        pytest.param('use "./🍞"; def 12 a;', [(4, 6), (16, 2), (19, 1)], id="T-012-emoji"),
    ],
)
def test_t012_encode_counts_utf16_units(source, expected):
    data = encode(run(source))
    column, found = 0, []
    for i in range(0, len(data), 5):  # one line, so the start deltas add up to the column
        column += data[i + 1]
        found.append((column, data[i + 2]))
    assert found == expected


def test_t013_encode_modifier_bits_follow_the_legend():
    data = encode([token(0, 0, 1, "variable", ("declaration", "readonly"))])
    assert data[4] == 0b11
    assert encode([token(0, 0, 1, "variable", ("readonly",))])[4] == 0b10
    assert LEGEND_TYPES[data[3]] == "variable"


def test_t014_public_api_returns_the_http_json_shape():
    tokens = analysis.semantic_tokens("def 1 flour;", "entry.rf")
    assert [t.to_json() for t in tokens] == [
        {
            "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 5}},
            "type": "number",
            "modifiers": [],
        },
        {
            "range": {"start": {"line": 0, "character": 6}, "end": {"line": 0, "character": 11}},
            "type": "variable",
            "modifiers": ["declaration", "readonly"],
        },
    ]
