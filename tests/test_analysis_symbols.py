"""Ticket 16-11: ``prepare()`` and the symbol index. ``T-nnn`` are the test plan rows."""

from dataclasses import replace
from pathlib import Path

import pytest

from resource_flow.analysis.prepare import prepare
from resource_flow.analysis.symbols import SymbolIndex
from resource_flow.parser import ParseOutcome, RecipeParser

FIXTURES = Path(__file__).parent / "fixtures" / "lsp" / "symbols"
CLOSURE = FIXTURES / "closure"
# A path that need not exist: its imports come from the overlay or from nowhere.
ENTRY = str(FIXTURES / "entry.rf")
LIB = str(FIXTURES / "lib.rf")


def run(source: str, **kwargs):
    return prepare(source, ENTRY, **kwargs)


def at_cursor(marked: str, **kwargs):
    """Prepare for completion at the ``|`` of ``marked``."""
    offset = marked.index("|")
    return run(marked.replace("|", "", 1), cursor_offset=offset, **kwargs)


def occurrences(prepared) -> list[tuple[str, str, str, bool]]:
    """(source text, kind, name, declaration) of every occurrence."""
    return [
        (prepared.text[o.span.start:o.span.end], o.kind, o.name, o.declaration)
        for o in prepared.index.occurrences
    ]


def test_t001_source_wins_over_the_files_entry():
    source = "def 1 own;\n"
    prepared = run(source, files={ENTRY: "def 1 other;\n"})
    assert prepared.text == source
    assert set(prepared.index.resources) == {"own"}


def test_t002_unsaved_imported_file_is_indexed():
    assert not Path(LIB).exists()
    prepared = run("use ./lib;\n", files={LIB: "def 300 g carrots at Lidl;\n"})
    sites = prepared.index.resources["carrots"]
    assert [Path(site.path) for site in sites] == [Path(LIB)]


def test_t003_half_typed_cursor_statement_does_not_break_symbols():
    source = "def 1 a;\nmake 1 b [chea"
    prepared = run(source, cursor_offset=len(source))
    assert "a" in prepared.index.resources
    start = source.index(";") + 1
    assert prepared.excised == ((start, len(source)),)
    assert prepared.outcome.errors == []


@pytest.mark.parametrize(
    "source, cursor_offset",
    [
        pytest.param("def 1 a;\nmake 1 b [chea", 23, id="T-004-cursor-cut"),
        pytest.param("def 1 a;\nnonsense here;\ndef 1 b;\n", None, id="T-004-parser-cut"),
        pytest.param("use ./lib::{x, y};\n", 15, id="T-004-use-cut"),
    ],
)
def test_t004_text_stays_original(source, cursor_offset):
    prepared = run(source, cursor_offset=cursor_offset)
    assert prepared.excised
    assert prepared.text == source


@pytest.mark.parametrize(
    "source, written",
    [
        pytest.param("%%% ]]] -> ?? \"", [], id="T-005-garbage"),
        # The index has no symbols, but the ``use`` source is still written there.
        pytest.param("use ./nowhere;\n", ["./nowhere"], id="T-005-missing-import"),
        pytest.param("def 0 g a [cost: 1];\n", [], id="T-005-input-that-crashes-the-parser"),
    ],
)
def test_t005_never_raises(source, written):
    prepared = run(source)
    assert prepared.text == source
    assert [o.name for o in prepared.index.occurrences] == written
    assert replace(prepared.index, occurrences=[]) == SymbolIndex()


def test_t005_raising_parser_gives_empty_result(monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(RecipeParser, "analyse_string", explode)
    prepared = run("def 1 a;\n")
    assert prepared.outcome == ParseOutcome(None, {}, [])
    assert prepared.index == SymbolIndex()
    assert prepared.excised == ()


def test_t006_all_defs_and_producers_are_definition_sites():
    source = (
        "def 300 g carrots at Lidl; def 1 kg carrots at Aldi; "
        "wash: 1 kg dirty carrots -> 1 kg carrots;"
    )
    sites = run(source).index.resources["carrots"]
    assert [(site.kind, site.detail) for site in sites] == [
        ("def", "basic · 300 g · at Lidl"),
        ("def", "basic · 1 kg · at Aldi"),
        ("producer", "produced by wash"),
    ]
    assert [source[s.name_span.start:s.name_span.end] for s in sites] == ["carrots"] * 3
    assert source[sites[2].span.start:sites[2].span.end].startswith("wash:")


def test_t007_sites_cover_the_whole_import_closure():
    entry = CLOSURE / "entry.rf"
    index = prepare(entry.read_text(encoding="utf-8"), str(entry)).index

    def files(sites) -> list[str]:
        return [Path(site.path).name for site in sites]

    assert files(index.resources["egg"]) == ["entry.rf"]
    assert files(index.resources["broth"]) == ["lib.rf"]
    assert files(index.resources["carrots"]) == ["shop.rf"]
    assert index.resources["carrots"][0].detail == "basic · 300 g · cost 20 · at Aldi"
    assert files(index.suppliers["Aldi"]) == ["shop.rf"]


@pytest.mark.parametrize(
    "table, name, kind, detail",
    [
        pytest.param("macros", "v", "let", "let v = 1 a, 2 b", id="T-008-macro"),
        pytest.param("modules", "k", "mod", "module · entry.rf", id="T-008-module"),
        pytest.param("labels", "a", "label", "process", id="T-008-label"),
    ],
)
def test_t008_single_site_symbols(table, name, kind, detail):
    source = "let v = 1 a, -- comment\n    2 b;\nmod k { a: 1 x -> 1 y; }\n"
    sites = getattr(run(source).index, table)[name]
    assert [(site.kind, site.detail) for site in sites] == [(kind, detail)]
    assert source[sites[0].name_span.start:sites[0].name_span.end] == name


def test_t009_supplier_sites_are_its_defs():
    source = "def 1 a at Lidl; def 1 b at Lidl; mod m at Lidl { def 1 c; } def 1 d at Aldi;"
    suppliers = run(source).index.suppliers
    assert [site.kind for site in suppliers["Lidl"]] == ["supplier-def"] * 3
    assert [site.kind for site in suppliers["Aldi"]] == ["supplier-def"]


def test_t010_tag_sets_include_the_built_ins():
    source = "def 1 a [organic, discrete]; def 1 b [co2: 1 kg]; intersect vegan;"
    index = run(source).index
    assert index.flag_tags >= {"organic", "vegan", "basic", "discrete"}
    assert index.metric_tags >= {"co2", "cost", "time"}
    assert "co2" not in index.flag_tags
    assert index.intersect_tags == {"vegan"}


def test_t011_currencies():
    index = run("convert 1 € = 7.48 DKK;").index
    assert index.currencies >= {"€", "$", "£", "DKK"}


def test_t012_slots_by_transition_start():
    source = "def 1 a;\np: 1 ?veg [v], 1 ?fat [f] -> 1 x;"
    assert run(source).index.slots == {source.index("p:"): {"veg", "fat"}}


@pytest.mark.parametrize(
    "line, text, kind, name",
    [
        pytest.param("bake_bread: 1 a -> 1 b;", "bake_bread", "label", "bake_bread", id="T-013-process-label"),
        pytest.param("p: 1 carrots -> 1 b;", "carrots", "resource", "carrots", id="T-013-resource"),
        pytest.param("p: 1 flour * -> 1 b;", "flour", "basic_resource", "flour", id="T-013-basic-marker"),
        pytest.param("def 1 kg flour;", "flour", "basic_resource", "flour", id="T-013-basic-def"),
        pytest.param("p: 1 ?veg [v] -> 1 b;", "?veg", "wildcard", "veg", id="T-013-wildcard"),
        pytest.param("p: veggies -> 1 b;", "veggies", "macro", "veggies", id="T-013-macro"),
        pytest.param("mod shop { }", "shop", "module", "shop", id="T-013-module-declaration"),
        pytest.param("use shops::lidl;", "shops", "module", "shops", id="T-013-use-source"),
        pytest.param("use shops::lidl;", "lidl", "module", "shops::lidl", id="T-013-use-item"),
        pytest.param("def 1 a at Lidl;", "Lidl", "supplier", "Lidl", id="T-013-supplier"),
        pytest.param("def 1 a [organic];", "organic", "flag_tag", "organic", id="T-013-flag-tag"),
        pytest.param("p: 1 a -> 1 b [!frozen];", "frozen", "flag_tag", "frozen", id="T-013-negated-tag"),
        pytest.param("def 1 a [cost: 20];", "cost", "metric_tag", "cost", id="T-013-metric-key"),
        pytest.param("def 1 a [co2: 1 kg];", "co2", "metric_tag", "co2", id="T-013-custom-metric-key"),
        pytest.param("[co2 <= 2] make 1 b;", "co2", "metric_tag", "co2", id="T-013-metric-relation"),
        pytest.param("[co2] make 1 b;", "co2", "metric_tag", "co2", id="T-013-metric-bare-goal"),
        pytest.param("make 1 b [max co2];", "max", "goal", "max", id="T-013-goal-max"),
        pytest.param("[cheapest] make 1 b;", "cheapest", "goal", "cheapest", id="T-013-goal-cheapest"),
        pytest.param("make 1 b [any];", "any", "goal", "any", id="T-013-goal-any"),
        pytest.param("def 300 g a;", "g", "unit", "g", id="T-013-unit"),
        pytest.param("def 1 a [cost: 4 EUR];", "EUR", "currency", "EUR", id="T-013-currency-name"),
        pytest.param("convert 1 € = 7 DKK;", "€", "currency", "€", id="T-013-currency-symbol"),
        pytest.param("def 300 g a;", "300", "number", "300", id="T-013-number"),
        pytest.param("p: 1 a -> 1 b with 1 big knife;", "big knife", "tool", "big knife", id="T-013-tool"),
    ],
)
def test_t013_occurrence_kinds(line, text, kind, name):
    found = [o for o in occurrences(run(line)) if o[0] == text]
    assert [(o[1], o[2]) for o in found] == [(kind, name)]


def test_t014_min_is_a_unit_or_a_goal():
    found = occurrences(run("p [time: 5 min]: 1 a -> 1 b; make 1 b [min cost];"))
    assert [kind for text, kind, _, _ in found if text == "min"] == ["unit", "goal"]


def test_t015_bare_names_are_macros_and_counted_names_are_resources():
    found = occurrences(run("let v = 1 a; p: v, 1 b -> 1 c;"))
    assert [kind for text, kind, _, _ in found if text == "v"] == ["macro", "macro"]
    assert [kind for text, kind, _, _ in found if text == "b"] == ["resource"]


@pytest.mark.parametrize(
    "source, name, declarations",
    [
        pytest.param("def 1 a; p: 1 a -> 1 b;", "a", [True, False], id="T-016-def"),
        pytest.param("let v = 1 a; p: v -> 1 b;", "v", [True, False], id="T-016-let"),
        pytest.param("mod k { } use k;", "k", [True, False], id="T-016-mod"),
        pytest.param("mod k { chop: 1 a -> 1 b; } use k::chop;", "chop", [True, False], id="T-016-label"),
    ],
)
def test_t016_declarations(source, name, declarations):
    found = occurrences(run(source))
    assert [declaration for text, _, _, declaration in found if text == name] == declarations


def test_t017_occurrences_cover_the_entry_only():
    prepared = run("use ./lib;\n", files={LIB: "def 1 kg carrots at Lidl;\n"})
    assert "carrots" in prepared.index.resources
    assert [o.span.path for o in prepared.index.occurrences] == [ENTRY]


@pytest.mark.parametrize(
    "offset, found",
    [
        pytest.param(8, True, id="T-018-start"),
        pytest.param(11, True, id="T-018-middle"),
        pytest.param(15, True, id="T-018-end-inclusive"),
        pytest.param(7, False, id="T-018-between-tokens"),
    ],
)
def test_t018_at(offset, found):
    source = "def 1   carrots ;"
    assert source.index("carrots") == 8
    occurrence = run(source).index.at(offset)
    assert (occurrence.name if occurrence else None) == ("carrots" if found else None)


def test_t019_multi_word_name_is_one_occurrence():
    found = occurrences(run("def 1 kg whole wheat flour;"))
    assert [o for o in found if o[1] in ("resource", "basic_resource")] == [
        ("whole wheat flour", "basic_resource", "whole wheat flour", True)
    ]


def test_t020_unclosed_module_contents_are_indexed():
    prepared = run("mod k {\n def 1 a;")
    assert "a" in prepared.index.resources
    assert prepared.excised == ((0, 7),)
    assert [o.code for o in prepared.outcome.errors] == ["syntax-error"]


# Decisions taken with the ticket, beyond the plan rows.


def test_module_keys_are_what_can_follow_use():
    lidl = FIXTURES / "modules" / "shops" / "lidl.rf"
    entry = FIXTURES / "modules" / "entry.rf"
    source = "use ./shops/lidl;\nmod kitchen { mod oven { } }\n"
    index = prepare(source, str(entry)).index
    assert set(index.modules) == {"kitchen", "kitchen::oven", "./shops/lidl", "./shops/lidl::fresh"}
    (imported,) = index.modules["./shops/lidl"]
    assert (imported.kind, imported.detail) == ("import", "module · shops/lidl.rf")
    assert Path(imported.path) == lidl
    assert (imported.name_span.start, imported.name_span.end) == (0, 0)


def test_explicit_file_module_does_not_nest_its_children():
    index = run("mod entry { mod oven { } }").index
    assert set(index.modules) == {"entry", "oven"}
    assert [o.name for o in index.occurrences] == ["entry", "oven"]


@pytest.mark.parametrize(
    "item, kind",
    [
        pytest.param("oven", "module", id="module"),
        pytest.param("veg", "macro", id="macro"),
        pytest.param("chop", "label", id="process"),
        pytest.param("oil", "resource", id="resource"),
    ],
)
def test_use_item_kind_follows_what_it_names(item, kind):
    source = (
        f"mod k {{ mod oven {{ }} let veg = 1 x; chop: 1 a -> 1 b; def 1 oil; }}\nuse k::{item};"
    )
    last = run(source).index.occurrences[-1]
    assert last.kind == kind


@pytest.mark.parametrize(
    "marked, slots",
    [
        pytest.param("p: 1 ?veg [v], 1 ?|", {"veg"}, id="bare-mark"),
        pytest.param("p: 1 ?veg [v], 1 ?fa|", {"veg"}, id="typed-word-left-out"),
        pytest.param("-- c\np: 1 ?veg [v], 1 ?| -> 1 x;", {"veg"}, id="comment-before"),
    ],
)
def test_cut_statement_keeps_its_slots(marked, slots):
    prepared = at_cursor(marked)
    assert prepared.index.slots == {prepared.text.index("p:"): slots}


@pytest.mark.parametrize(
    "marked, modules",
    [
        pytest.param("mod shop at | {\n def 1 z;\n}\n", set(), id="in-header"),
        pytest.param("mod shop [|] {\n def 1 z;\n}\n", set(), id="in-header-tags"),
        pytest.param("|\nmod k { def 1 z; }", {"k"}, id="before-header"),
        pytest.param("use |\nmod k { def 1 z; }", {"k"}, id="half-typed-before-header"),
    ],
)
def test_cursor_near_a_module_header_keeps_the_symbols(marked, modules):
    index = at_cursor(marked).index
    assert "z" in index.resources
    assert set(index.modules) == modules


@pytest.mark.parametrize(
    "use",
    [
        pytest.param("use kitchen::|", id="after-separator"),
        pytest.param("use kitchen::{ch|op};", id="in-closed-list"),
        pytest.param("use kitchen::{chop, |", id="in-open-list"),
        pytest.param("use kitchen::{chop, ba|", id="typing-in-open-list"),
        pytest.param("use kit|chen::{chop};", id="before-separator"),
        pytest.param("|\nuse kitchen::{chop};", id="before-the-use"),
    ],
)
def test_cursor_in_a_use_keeps_the_symbols(use):
    prepared = at_cursor(use + "\ndef 1 a;\nmod kitchen { mod oven { } }\n")
    assert "a" in prepared.index.resources
    assert set(prepared.index.modules) == {"kitchen", "kitchen::oven"}
    assert prepared.outcome.errors == []


@pytest.mark.parametrize(
    "use",
    [
        pytest.param("use ./lib::|", id="after-separator"),
        pytest.param("use ./lib::{x, |", id="open-list"),
        pytest.param("use ./lib::sub::|", id="nested-path"),
    ],
)
def test_cursor_after_a_file_use_still_imports_the_file(use):
    prepared = at_cursor(use, files={LIB: "mod sub { def 1 z; }\n"})
    assert set(prepared.index.modules) == {"./lib", "./lib::sub"}
    assert "z" in prepared.index.resources


# Review findings.


def test_prepared_carries_the_unsaved_files():
    files = {LIB: "def 1 z;\n"}
    assert run("", files=files).files == files
    assert run("").files == {}


@pytest.mark.parametrize(
    "marked, slots",
    [
        pytest.param("p: 1 ?veg [v], 1 ?|\nchop: 1 x -> 1 y;", {"veg"}, id="next-label"),
        pytest.param("p: 1 ?veg [v], 1 ?|\nchop: 1 ?x [t] -> 1 y;", {"veg"}, id="next-slots"),
        pytest.param("a: 1 ?x [t] -> 1 y\np: 1 ?veg [v], 1 ?|", {"veg"}, id="previous-slots"),
        pytest.param("p: 1 ?veg [v],\n    1 ?fat [f],\n    1 ?|", {"veg", "fat"}, id="several-lines"),
    ],
)
def test_slots_come_from_the_process_at_the_cursor(marked, slots):
    assert at_cursor(marked).index.slots == {0: slots}


@pytest.mark.parametrize(
    "marked",
    [
        pytest.param("use ./lib::{x |\ndef 1 a;", id="space-in-list"),
        pytest.param("use ./lib::{x, y |\ndef 1 a;", id="space-after-two"),
        pytest.param("use ./lib::x |\ndef 1 a;", id="space-after-single"),
        pytest.param("use ./lib::{x |\nchop: 1 q -> 1 r;\ndef 1 a;", id="label-follows"),
    ],
)
def test_space_after_a_use_item_keeps_the_index(marked):
    index = at_cursor(marked, files={LIB: "def 1 z;\n"}).index
    assert {"a", "z"} <= set(index.resources)


@pytest.mark.parametrize(
    "marked",
    [
        pytest.param("def 1 b at |\nuse ./lib;", id="before-use"),
        pytest.param("|\nuse ./lib::z;", id="empty-line-before-use-list"),
        pytest.param("def 1 b at |\r\nuse ./lib;", id="crlf"),
        pytest.param("def 1 b at |\ndef 1 z;", id="before-def"),
    ],
)
def test_cut_stops_before_a_statement_on_a_later_line(marked):
    assert "z" in at_cursor(marked, files={LIB: "def 1 z;\n"}).index.resources


@pytest.mark.parametrize(
    "source, kind",
    [
        pytest.param("use ./lib::{x}; let x = 1 q;", "label", id="entry-name-is-not-the-files"),
        pytest.param("use ./lib::{deep}; let deep = 1 q;", "resource", id="re-exported"),
        pytest.param("use ./lib::{q}; let q = 1 r;", "module", id="unknown-to-the-file"),
        pytest.param("let veg = 1 a; mod k { def 1 veg; } use k::veg;", "resource", id="local-module"),
    ],
)
def test_use_item_kind_comes_from_its_source(source, kind):
    files = {LIB: "use ./deeper;\nx: 1 a -> 1 b;\n", str(FIXTURES / "deeper.rf"): "def 1 deep;\n"}
    index = run(source, files=files).index
    item = next(o for o in index.occurrences if source[:o.span.start].endswith(("::", "::{")))
    assert item.kind == kind


def test_imported_file_module_has_no_key_of_its_own():
    index = run("use ./lib;", files={LIB: "mod lib { mod oven { } }"}).index
    assert set(index.modules) == {"./lib", "./lib::oven"}
