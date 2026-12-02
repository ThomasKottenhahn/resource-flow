"""Ticket 16-16: document symbols (outline). ``T-nnn`` are the test plan rows."""

import pytest

from resource_flow import analysis
from resource_flow.analysis.outline import SYMBOL_KIND_LSP, document_symbols
from resource_flow.analysis.prepare import prepare
from resource_flow.analysis.types import DocumentSymbol, Position, Range

# The soup.rf of docs/prototypes/lsp/outline.md, laid out to match the ranges of its JSON example.
SOUP = """use ./shops/lidl;

mod kitchen {
    chop: 1 kg carrots -> 1 kg chopped carrots;
    roast: 1 kg chopped carrots -> 1 kg roasted carrots;
    mod oven {
        bake: 1 kg dough -> 1 bread;
    }

}
def 300 g carrots at Lidl;
def 1 kg carrots at Aldi;
let veggies = 300 g carrots;
cook_soup: veggies -> 2 l soup;
convert 1 € = 7.48 DKK;
intersect organic, vegan;
make 2 l soup [cheapest];
"""


def outline(source: str, path, files: dict[str, str] | None = None) -> list[DocumentSymbol]:
    return document_symbols(prepare(source, str(path), files))


def shape(symbols) -> list:
    """The tree as ``(name, kind, detail, children)``."""
    return [(s.name, s.kind, s.detail, shape(s.children)) for s in symbols]


def names(symbols) -> list:
    """The tree as names, a module as ``(name, children)``."""
    return [(s.name, names(s.children)) if s.kind == "module" else s.name for s in symbols]


def covered(source: str, span: Range) -> str:
    """The source text of ``span``."""
    lines = source.split("\n")
    if span.start.line == span.end.line:
        return lines[span.start.line][span.start.character:span.end.character]
    middle = lines[span.start.line + 1:span.end.line]
    return "\n".join([lines[span.start.line][span.start.character:], *middle, lines[span.end.line][:span.end.character]])


@pytest.fixture
def soup_path(tmp_path):
    (tmp_path / "shops").mkdir()
    (tmp_path / "shops" / "lidl.rf").write_text("def 1 kg salt at Lidl;\n", encoding="utf-8")
    return tmp_path / "soup.rf"


def test_t001_golden_tree(soup_path):
    assert shape(outline(SOUP, soup_path)) == [
        ("./shops/lidl", "import", "import", []),
        ("kitchen", "module", "", [
            ("chop", "process", "process", []),
            ("roast", "process", "process", []),
            ("oven", "module", "", [("bake", "process", "process", [])]),
        ]),
        ("carrots", "def", "def · 300 g · at Lidl", []),
        ("carrots", "def", "def · 1 kg · at Aldi", []),
        ("veggies", "macro", "let", []),
        ("cook_soup", "process", "process", []),
        ("convert 1 € = 7.48 DKK", "convert", "convert", []),
        ("intersect organic, vegan", "intersect", "intersect", []),
        ("make 2 l soup [cheapest]", "query", "query", []),
    ]


def test_t002_nested_modules(tmp_path):
    symbols = outline("mod a { mod b { p: 1 x -> 1 y; } }", tmp_path / "main.rf")
    assert names(symbols) == [("a", [("b", ["p"])])]


def test_t003_items_keep_source_order(tmp_path):
    source = """mod m {
        def 1 a;
        first: 1 a -> 1 b;
        let both = 1 a, 1 b;
        second: 1 b -> 1 c;
        def 1 d;
    }"""
    assert names(outline(source, tmp_path / "main.rf")) == [("m", ["a", "first", "both", "second", "d"])]


def test_t004_ranges_cover_the_construct_and_selections_cover_the_name(soup_path):
    symbols = outline(SOUP, soup_path)
    kitchen, cook_soup = symbols[1], symbols[5]
    assert covered(SOUP, kitchen.range).startswith("mod kitchen {")
    assert covered(SOUP, kitchen.range).endswith("}")
    assert kitchen.range == Range(Position(2, 0), Position(9, 1))
    assert covered(SOUP, kitchen.selection_range) == "kitchen"
    assert covered(SOUP, cook_soup.range) == "cook_soup: veggies -> 2 l soup"
    assert covered(SOUP, cook_soup.selection_range) == "cook_soup"

    def check(nodes):
        for node in nodes:
            start, end = node.range.start, node.range.end
            inner_start, inner_end = node.selection_range.start, node.selection_range.end
            assert (start.line, start.character) <= (inner_start.line, inner_start.character)
            assert (inner_end.line, inner_end.character) <= (end.line, end.character)
            check(node.children)

    check(symbols)


@pytest.mark.parametrize(
    ("statement", "name", "keyword"),
    [
        pytest.param("convert 1 € = 7.48 DKK", "convert 1 € = 7.48 DKK", "convert", id="T-005-convert"),
        pytest.param("intersect organic,\n    vegan", "intersect organic, vegan", "intersect", id="T-005-intersect"),
        pytest.param("make 2 l soup [cheapest]", "make 2 l soup [cheapest]", "make", id="T-005-make"),
    ],
)
def test_t005_nameless_statements(tmp_path, statement, name, keyword):
    source = f"{statement};"
    [symbol] = outline(source, tmp_path / "main.rf")
    assert symbol.name == name
    assert covered(source, symbol.range) == statement
    assert covered(source, symbol.selection_range) == keyword


def test_t006_a_long_query_name_is_truncated(tmp_path):
    source = "make 2 l soup, 3 kg roasted carrots, 4 piece bread rolls, 5 l apple juice;"
    [symbol] = outline(source, tmp_path / "main.rf")
    assert symbol.name == source[:60] + "…"
    assert len(symbol.name) <= 61


def test_t007_propagation_is_omitted(tmp_path):
    symbols = outline("propagation off;\np: 1 a -> 1 b;", tmp_path / "main.rf")
    assert names(symbols) == ["p"]


def test_t008_imports_are_not_expanded(tmp_path):
    lib = {str(tmp_path / "lib.rf"): "mod tools { saw: 1 log -> 2 plank; }\nnail: 1 iron -> 9 nail;\n"}
    symbols = outline("use ./lib;\nbuild: 2 plank, 9 nail -> 1 shed;", tmp_path / "main.rf", lib)
    assert names(symbols) == ["./lib", "build"]
    assert symbols[0].children == ()


def test_t009_the_implicit_file_module_gets_no_node(tmp_path):
    symbols = outline("mod recipes [organic] { p: 1 a -> 1 b; }", tmp_path / "recipes.rf")
    assert names(symbols) == ["p"]


def test_t010_an_excised_statement_is_omitted(tmp_path):
    source = "first: 1 a -> 1 b;\nbroken: 1 b -> -> 1 c;\nlast: 1 c -> 1 d;"
    assert names(outline(source, tmp_path / "main.rf")) == ["first", "last"]


def test_t011_the_contents_of_an_unclosed_module_move_up(tmp_path):
    assert names(outline("mod k {\n p: 1 a -> 1 b;", tmp_path / "main.rf")) == ["p"]


def test_t012_lsp_kinds_and_json(soup_path):
    assert SYMBOL_KIND_LSP == {
        "import": 4,
        "module": 2,
        "process": 12,
        "def": 13,
        "macro": 14,
        "convert": 25,
        "intersect": 7,
        "query": 24,
    }
    kitchen = analysis.document_symbols(SOUP, str(soup_path))[1].to_json()
    chop = kitchen.pop("children")[0]
    assert kitchen == {
        "name": "kitchen",
        "kind": "module",
        "detail": "",
        "range": {"start": {"line": 2, "character": 0}, "end": {"line": 9, "character": 1}},
        "selectionRange": {"start": {"line": 2, "character": 4}, "end": {"line": 2, "character": 11}},
    }
    assert chop == {
        "name": "chop",
        "kind": "process",
        "detail": "process",
        "range": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 46}},
        "selectionRange": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 8}},
        "children": [],
    }


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        pytest.param("[time: 5 min]: 1 a -> 1 b", "[time: 5 min]: 1 a -> 1 b", id="short"),
        pytest.param(
            "[time: 5 min]:  -- slow\n  1 a, 1 b, 1 c, 1 d, 1 e, 1 f, 1 g -> 1 something long",
            "[time: 5 min]: 1 a, 1 b, 1 c, 1 d, 1 e, 1 f, 1 g -> 1 someth…",
            id="collapsed-and-truncated",
        ),
    ],
)
def test_an_unlabelled_process_is_named_by_its_text(tmp_path, statement, name):
    source = f"{statement};"
    [symbol] = outline(source, tmp_path / "main.rf")
    assert (symbol.name, symbol.kind, symbol.detail) == (name, "process", "process")
    assert covered(source, symbol.selection_range) == "["


def test_a_query_with_a_header_is_named_from_make(tmp_path):
    source = "lunch [fastest] make 2 l soup;"
    [symbol] = outline(source, tmp_path / "main.rf")
    assert symbol.name == "make 2 l soup"
    assert covered(source, symbol.range) == "lunch [fastest] make 2 l soup"
    assert covered(source, symbol.selection_range) == "make"


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        pytest.param("[make] make 1 x", "make 1 x", id="goal"),
        pytest.param("lunch [make] make 1 x", "make 1 x", id="label-and-goal"),
        pytest.param("make [x] make 1 y", "make 1 y", id="label-before-goals"),
        pytest.param("make make 1 y", "make 1 y", id="label"),
        pytest.param("make make", "make make", id="macro"),
        pytest.param("lunch make (1 x)", "make (1 x)", id="parenthesised"),
    ],
)
def test_the_query_keyword_is_told_apart_from_other_uses_of_make(tmp_path, statement, name):
    source = f"{statement};"
    [symbol] = outline(source, tmp_path / "main.rf")
    assert symbol.name == name
    keyword = statement.index(name)
    assert symbol.selection_range == Range(Position(0, keyword), Position(0, keyword + len("make")))


def test_a_use_is_named_by_its_source_only(tmp_path):
    symbols = outline("use kitchen::chop;\nuse kitchen::{roast, oven};", tmp_path / "main.rf")
    assert names(symbols) == ["kitchen", "kitchen"]


def test_ranges_with_crlf_tabs_and_characters_outside_the_bmp(tmp_path):
    source = 'mod m {\r\n\tuse "\U0001F4B6.rf"; p: 1 a -> 1 b;\r\n}\r\n'
    [module] = outline(source, tmp_path / "main.rf")
    assert module.range == Range(Position(0, 0), Position(2, 1))
    use, process = module.children
    # The euro note is one character but two UTF-16 units.
    assert use.name == '"\U0001F4B6.rf"'
    assert use.selection_range == Range(Position(1, 5), Position(1, 12))
    assert process.selection_range == Range(Position(1, 14), Position(1, 15))
