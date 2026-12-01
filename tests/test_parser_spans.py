"""Ticket 16-06: spans on the model and RecipeError (code + span) at every raise site.

Span assertions compare ``text[span.start:span.end]`` with the expected source text.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.errors import RecipeError, Span
from resource_flow.models import Module, ProgramContext, Query, Resource, check_currencies
from resource_flow.parser import VARIANTS_ARG_USAGE, RecipeParser, RecipeTransformer
from resource_flow.solvers import common


@pytest.fixture
def parser():
    return RecipeParser()


def write_files(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def text_at(span: Span) -> str:
    return Path(span.path).read_text(encoding="utf-8")[span.start:span.end]


def nth_index(text: str, snippet: str, nth: int) -> int:
    start = -1
    for _ in range(nth + 1):
        start = text.index(snippet, start + 1)
    return start


def raise_error(root: Path, files: dict[str, str], prepare: bool = False) -> RecipeError:
    """Parse ``entry.rf`` (and prepare it for solving if asked) and return the RecipeError raised."""
    write_files(root, files)
    with pytest.raises(RecipeError) as info:
        ctx = RecipeParser().parse_file(str(root / "entry.rf"))
        if prepare:
            common.prepare(ctx)
    return info.value


def assert_span(root: Path, span: Span | None, file: str, snippet: str, nth: int = 0) -> None:
    assert span is not None
    assert Path(span.path) == root / file
    text = (root / file).read_text(encoding="utf-8")
    assert text[span.start:span.end] == snippet
    assert span.start == nth_index(text, snippet, nth)


# --- T-001 / T-002: no behaviour change -------------------------------------

def test_t001_recipe_errors_are_still_value_errors(parser):
    # The full existing suite is the regression net for T-001; this pins the contract it relies on.
    with pytest.raises(ValueError, match=r"^Macro 'y' is used before declaration or not defined\.$"):
        parser.parse_string("a: y -> 1 b;", "entry.rf")


CLI_CASES = [
    pytest.param(
        {"macro.rf": "a: y -> 1 b;\nmake 1 b;\n"},
        "macro.rf",
        "Error: Macro 'y' is used before declaration or not defined.\n  --> macro.rf:1:4\n",
        id="T-002-macro-undefined",
    ),
    pytest.param(
        {"prop/entry.rf": "use ./lib;\nmake 1 b;\n", "prop/lib.rf": "propagation off;\np: 1 a* -> 1 b;\n"},
        "prop/entry.rf",
        "Error: propagation may only be set in the entry file (found in lib.rf)\n"
        f"  --> {Path('prop', 'lib.rf')}:1:1\n",
        id="T-002-propagation-in-import",
    ),
    pytest.param(
        {"missing.rf": "use ./nope;\nmake 1 b;\n"},
        "missing.rf",
        "Error: [Errno 2] No such file or directory: 'nope.rf'\n  --> missing.rf:1:5\n",
        id="T-002-missing-import",
    ),
]


@pytest.mark.parametrize("files, entry, expected_stderr", CLI_CASES)
def test_t002_cli_output_matches_main(tmp_path, monkeypatch, capsys, files, entry, expected_stderr):
    # Expected output was captured from `rflow` before this change.
    write_files(tmp_path, files)
    monkeypatch.chdir(tmp_path)
    with patch("sys.argv", ["rflow", entry]), pytest.raises(SystemExit) as exit_info:
        main()
    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert captured.out == ""
    assert captured.err == expected_stderr


# --- T-003: spans never affect equality ---------------------------------------

def test_t003_spans_do_not_affect_equality_hash_or_repr(parser):
    a = parser.parse_string("def 1 kg flour;", "entry.rf").defs[0]
    b = parser.parse_string("-- shifted\n\n   def 1 kg flour;", "entry.rf").defs[0]
    assert a.span != b.span and a.resource.name_span != b.resource.name_span
    assert a == b and hash(a) == hash(b) and repr(a) == repr(b)
    assert a.resource == b.resource
    assert hash(a.resource) == hash(b.resource)
    assert repr(a.resource) == repr(b.resource)


# --- T-004 to T-008: spans on model objects -----------------------------------

def test_t004_process_spans(parser):
    src = "bake [time: 5 min]: 1 dough -> 1 bread;"
    (process,) = parser.parse_string(src, "entry.rf").processes
    assert src[process.span.start:process.span.end] == "bake [time: 5 min]: 1 dough -> 1 bread"
    assert src[process.name_span.start:process.name_span.end] == "bake"
    time = process.tag_spans["time"]
    assert src[time.start:time.end] == "time: 5 min"


def test_t005_multi_word_name_is_one_span(parser):
    src = "def 1 kg whole wheat flour;"
    resource = parser.parse_string(src, "entry.rf").defs[0].resource
    assert src[resource.name_span.start:resource.name_span.end] == "whole wheat flour"


def test_t006_macro_expansion_keeps_the_reference_span(parser):
    src = "let v = 1 kg carrots; a: v -> 1 soup;"
    (process,) = parser.parse_string(src, "entry.rf").processes
    ((_, carrots),) = process.inp
    reference = src.rindex("v")
    let_name = src.index("v")
    assert carrots.name == "carrots"
    assert (carrots.span.start, carrots.span.end) == (reference, reference + 1)
    assert (carrots.macro_origin.start, carrots.macro_origin.end) == (let_name, let_name + 1)


def _all_spans(ctx: ProgramContext):
    for process in ctx.processes:
        yield process.span
        yield process.name_span
        yield from process.tag_spans.values()
        for _, res in (*process.inp, *process.out):
            yield res.span
            yield res.name_span
            yield from res.tag_spans.values()
    for d in ctx.defs:
        yield d.span
        yield d.resource.span
        yield d.resource.name_span
        yield from d.resource.tag_spans.values()
    for convert in ctx.converts:
        yield convert.span


def _transform(parser, src: str, path: str) -> list:
    """The transformer's own objects: modules, imports, macros and declarations included."""
    return RecipeTransformer(path).transform(parser.lark.parse(src))


def _with_module_contents(items):
    for item in items:
        yield item
        if isinstance(item, Module):
            yield from _with_module_contents(item.items)


def test_t007_every_kind_of_object_keeps_the_path_as_given(parser):
    src = (
        "use ./lib;\n"
        "mod m [hot] { def 1 a; }\n"
        "let v = 1 kg b;\n"
        "intersect hot;\n"
        "propagation on;\n"
        "convert 1 € = 7 DKK;\n"
        "p: v -> 1 c with 1 pan;\n"
        "make 1 c using 1 oven;\n"
    )
    items = list(_with_module_contents(_transform(parser, src, "dir/x.rf")))
    by_type = {type(item).__name__: item for item in items}
    assert set(by_type) == {
        "Import", "Module", "BasicResourceDef", "MacroDef", "IntersectDecl",
        "PropagationDecl", "ConvertStatement", "Process", "Query",
    }
    tools = [*by_type["Process"].tools, *by_type["Query"].tools]
    spans = [item.span for item in items]
    spans += [by_type[name].name_span for name in ("Import", "Module", "MacroDef")]
    spans += list(by_type["Module"].tag_spans.values())
    spans += [tool.span for tool in tools]
    assert all(span is not None and span.path == "dir/x.rf" for span in spans)
    assert sorted(src[t.span.start:t.span.end] for t in tools) == ["1 oven", "1 pan"]
    assert src[by_type["Import"].name_span.start:by_type["Import"].name_span.end] == "./lib"
    assert src[by_type["Module"].name_span.start:by_type["Module"].name_span.end] == "m"


def test_t007_macro_origin_keeps_the_path_as_given(parser):
    (process,) = parser.parse_string("let v = 1 b; p: v -> 1 c;", "dir/x.rf").processes
    ((_, resource),) = process.inp
    assert resource.macro_origin.path == "dir/x.rf"


def test_t007_span_path_is_the_path_as_given(parser):
    src = "convert 1 € = 7 DKK;\ndef 1 kg a [organic, cost: 2 €];\np [time: 1 min]: 1 kg a -> 1 b;\nmake 1 b;"
    spans = list(_all_spans(parser.parse_string(src, "dir/x.rf")))
    assert len(spans) > 10
    assert all(span is not None and span.path == "dir/x.rf" for span in spans)


def test_t008_imported_file_spans_point_into_that_file(tmp_path, parser):
    write_files(tmp_path, {"entry.rf": "use ./lib;\n", "lib.rf": "-- library\n\ndef 1 a;\n"})
    ctx = parser.parse_file(str(tmp_path / "entry.rf"))
    (d,) = ctx.defs
    assert Path(d.span.path) == tmp_path / "lib.rf"
    assert text_at(d.span) == "def 1 a"
    assert text_at(d.resource.name_span) == "a"


# --- T-009 to T-022: codes and spans -------------------------------------------

# (files, code, (file, snippet, occurrence), prepare for solving)
ERROR_CASES = {
    "T-009-macro-redefined": (
        {"entry.rf": "let x = 1 a;\nlet x = 2 b;\n"}, "macro-redefined", ("entry.rf", "x", 1), False,
    ),
    "T-010-macro-undefined": (
        {"entry.rf": "a: y -> 1 b;\n"}, "macro-undefined", ("entry.rf", "y", 0), False,
    ),
    "T-011-macro-cycle": (
        {"entry.rf": "let a = b;\nlet b = a;\np: a -> 1 c;\n"}, "macro-cycle", ("entry.rf", "a", 0), False,
    ),
    "T-012-wildcard-in-let": (
        {"entry.rf": "let v = 1 ?x [t];\n"}, "wildcard-outside-inputs", ("entry.rf", "?x", 0), False,
    ),
    "T-012-wildcard-in-output": (
        {"entry.rf": "p: 1 a -> 1 ?x [t];\n"}, "wildcard-outside-inputs", ("entry.rf", "?x", 0), False,
    ),
    "T-012-wildcard-in-make": (
        {"entry.rf": "make 1 ?x [t];\n"}, "wildcard-outside-inputs", ("entry.rf", "?x", 0), False,
    ),
    "T-012-wildcard-in-def": (
        {"entry.rf": "def 1 ?x [t];\n"}, "wildcard-outside-inputs", ("entry.rf", "?x", 0), False,
    ),
    "T-013-wildcard-basic": (
        {"entry.rf": "p: 1 ?x * [t] -> 1 b;\n"}, "wildcard-basic", ("entry.rf", "?x *", 0), False,
    ),
    "T-013-wildcard-no-tags": (
        {"entry.rf": "p: 1 ?x -> 1 b;\n"}, "wildcard-no-tags", ("entry.rf", "?x", 0), False,
    ),
    "T-014-wildcard-no-match": (
        {"entry.rf": "def 1 a [t];\np: 1 ?x [nope] -> 1 b;\nmake 1 b;\n"},
        "wildcard-no-match", ("entry.rf", "?x [nope]", 0), True,
    ),
    "T-015-output-tag-contradiction": (
        {"entry.rf": "p: 1 a -> 1 b [a, !a];\n"}, "output-tag-contradiction", ("entry.rf", "!a", 0), False,
    ),
    "T-016-cost-on-produced": (
        {"entry.rf": "p: 1 a* -> 1 b [cost: 2];\n"}, "cost-on-produced", ("entry.rf", "cost: 2", 0), False,
    ),
    "T-017-time-on-resource": (
        {"entry.rf": "def 1 a [time: 2 min];\n"}, "time-on-resource", ("entry.rf", "time: 2 min", 0), False,
    ),
    "T-018-intersect-metric": (
        {"entry.rf": "intersect a, cost;\n"}, "intersect-metric", ("entry.rf", "cost", 0), False,
    ),
    "T-018-intersect-property": (
        {"entry.rf": "intersect a, basic;\n"}, "intersect-property", ("entry.rf", "basic", 0), False,
    ),
    "T-019-propagation-not-entry": (
        {"entry.rf": "use ./lib;\nmake 1 b;\n", "lib.rf": "p: 1 a* -> 1 b;\npropagation off;\n"},
        "propagation-not-entry", ("lib.rf", "propagation off", 0), False,
    ),
    "T-019-propagation-duplicate": (
        {"entry.rf": "propagation on;\npropagation off;\n"},
        "propagation-duplicate", ("entry.rf", "propagation off", 0), False,
    ),
    "T-020-import-not-found": (
        {"entry.rf": "use ./nope;\n"}, "import-not-found", ("entry.rf", "./nope", 0), False,
    ),
    "T-021-currency-no-convert": (
        {"entry.rf": "def 1 a [cost: 2 €];\ndef 1 b [cost: 3 USD];\n"},
        "currency-no-convert", ("entry.rf", "cost: 3 USD", 0), False,
    ),
    "T-022-currency-missing-rate": (
        {"entry.rf": "convert 1 € = 7 DKK;\ndef 1 a [cost: 2 €];\ndef 1 b [cost: 3 USD];\n"},
        "currency-missing-rate", ("entry.rf", "cost: 3 USD", 0), False,
    ),
}


@pytest.mark.parametrize("case_id", list(ERROR_CASES))
def test_t009_to_t022_error_code_and_span(tmp_path, case_id):
    files, code, (file, snippet, nth), prepare = ERROR_CASES[case_id]
    error = raise_error(tmp_path, files, prepare=prepare)
    assert error.code == code
    assert_span(tmp_path, error.span, file, snippet, nth)


def test_t011_macro_cycle_relates_the_other_let(tmp_path):
    files = ERROR_CASES["T-011-macro-cycle"][0]
    error = raise_error(tmp_path, files)
    assert str(error) == "Cyclic macro definition detected: a -> b -> a"
    assert len(error.related) == 1
    _, other = error.related[0]
    assert_span(tmp_path, other, "entry.rf", "b", 1)


def test_t019_messages_keep_file_and_line(tmp_path):
    not_entry = raise_error(tmp_path / "a", ERROR_CASES["T-019-propagation-not-entry"][0])
    assert str(not_entry) == "propagation may only be set in the entry file (found in lib.rf)"
    duplicate = raise_error(tmp_path / "b", ERROR_CASES["T-019-propagation-duplicate"][0])
    assert str(duplicate) == "propagation is already set (line 1)"


def test_t020_import_not_found_message_is_unchanged(tmp_path):
    error = raise_error(tmp_path, ERROR_CASES["T-020-import-not-found"][0])
    with pytest.raises(FileNotFoundError) as original:
        (tmp_path / "nope.rf").read_text(encoding="utf-8")
    assert not isinstance(error, FileNotFoundError)
    assert str(error) == str(original.value)


def test_t021_currency_check_runs_in_the_parser_not_the_context():
    ctx = ProgramContext(
        resources={Resource("a", cost=2, cost_currency="€"), Resource("b", cost=3, cost_currency="USD")},
        processes=set(),
        query=Query(set()),
        defs=[],
    )  # constructing the context no longer raises
    errors = check_currencies(ctx)
    assert [e.code for e in errors] == ["currency-no-convert"]
    assert str(errors[0]) == "Multiple currencies used but no convert statements provided."


def test_t021_parse_string_raises_currency_no_convert(parser):
    src = "def 1 a [cost: 2 €];\ndef 1 b [cost: 3 USD];\n"
    with pytest.raises(RecipeError) as info:
        parser.parse_string(src, "entry.rf")
    assert info.value.code == "currency-no-convert"
    assert src[info.value.span.start:info.value.span.end] == "cost: 3 USD"


def test_t022_missing_rate_message(tmp_path):
    error = raise_error(tmp_path, ERROR_CASES["T-022-currency-missing-rate"][0])
    assert str(error) == "Missing conversion for currency 'USD' to base currency '€'."


def test_t023_costs_are_still_normalised_to_the_base_currency(parser):
    src = (
        "convert 1 € = 7 DKK;\n"
        "def 1 kg a [cost: 14 DKK];\n"
        "let m = 1 kg c* [cost: 7 DKK];\n"
        "p [cost: 70 DKK]: 1 kg a, m -> 1 b;\n"
        "q: m -> 1 d;\n"
        "make 1 b, 1 d;\n"
    )
    ctx = parser.parse_string(src, "entry.rf")
    (d,) = ctx.defs
    assert d.resource.cost == pytest.approx(2 / 1000)  # 14 DKK per kg = 2 € per 1000 g
    assert d.resource.cost_currency == "€"
    process = next(p for p in ctx.processes if p.name == "p")
    assert process.cost == pytest.approx(10.0)
    assert process.cost_currency == "€"
    # Each use of the macro is its own copy, and every copy is normalised.
    copies = [r for p in ctx.processes for _, r in p.inp if r.name == "c"]
    assert len(copies) == 2 and copies[0] is not copies[1]
    assert all(r.cost == pytest.approx(1 / 1000) and r.cost_currency == "€" for r in copies)


def test_t024_variants_arg_error_has_no_span(parser):
    with pytest.raises(RecipeError) as info:
        parser.parse_variants_arg("[x")
    assert info.value.code == "variants-arg"
    assert info.value.span is None
    assert str(info.value) == VARIANTS_ARG_USAGE


@pytest.mark.parametrize("case_id", list(ERROR_CASES))
def test_t025_every_error_span_lies_inside_its_file(tmp_path, case_id):
    files, _, _, prepare = ERROR_CASES[case_id]
    error = raise_error(tmp_path, files, prepare=prepare)
    assert error.span is not None
    text = Path(error.span.path).read_text(encoding="utf-8")
    assert 0 <= error.span.start <= error.span.end <= len(text)


def test_t026_grammar_is_compiled_once_per_process():
    first, second = RecipeParser(), RecipeParser()
    assert first.lark is second.lark
    assert first.variants_lark is second.variants_lark


# --- Review fixes -------------------------------------------------------------

def test_goal_tags_have_spans_on_queries_and_modules(parser):
    src = "mod m [cost < 3] { def 1 a; }\n[min cost, max yield, time <= 5 min, cheapest] make 1 a;"
    module, query = _transform(parser, src, "entry.rf")
    assert {k: src[s.start:s.end] for k, s in module.tag_spans.items()} == {"cost": "cost < 3"}
    assert {k: src[s.start:s.end] for k, s in query.tag_spans.items()} == {
        "cost": "min cost",
        "yield": "max yield",
        "time": "time <= 5 min",
        "cheapest": "cheapest",
    }


@pytest.mark.parametrize("referenced", ["a", "b", "a, b"])
def test_macro_cycle_span_is_the_first_let_whatever_is_referenced(tmp_path, referenced):
    error = raise_error(tmp_path, {"entry.rf": f"let a = b;\nlet b = a;\np: {referenced} -> 1 c;\n"})
    assert error.code == "macro-cycle"
    assert_span(tmp_path, error.span, "entry.rf", "a", 0)
    ((_, other),) = error.related
    assert_span(tmp_path, other, "entry.rf", "b", 1)


def test_repeated_cost_tag_puts_the_error_on_the_one_that_counts(tmp_path):
    source = "def 1 a [cost: 2 €];\ndef 1 b [cost: 1 €, cost: 3 USD];\n"
    error = raise_error(tmp_path, {"entry.rf": source})
    assert error.code == "currency-no-convert"
    assert_span(tmp_path, error.span, "entry.rf", "cost: 3 USD")


CONVERTS = pytest.mark.parametrize("convert", ["", "convert 1 € = 7 DKK;\n"], ids=["no-convert", "with-convert"])


@CONVERTS
def test_currency_of_an_unused_module_def_is_not_checked(parser, convert):
    src = convert + "mod unused { def 1 b [cost: 3 USD]; }\ndef 1 a [cost: 2 €];\nmake 1 a;\n"
    ctx = parser.parse_string(src, "entry.rf")
    assert [d.resource.cost_currency for d in ctx.defs if d.name == "a"] == ["€"]


@CONVERTS
def test_currency_of_a_used_module_def_is_checked(parser, convert):
    src = convert + "mod shop { def 1 b [cost: 3 USD]; }\nuse shop;\ndef 1 a [cost: 2 €];\n"
    with pytest.raises(RecipeError) as info:
        parser.parse_string(src, "entry.rf")
    assert info.value.code == ("currency-missing-rate" if convert else "currency-no-convert")


def test_cost_on_a_non_basic_macro_in_make_is_rejected(tmp_path):
    error = raise_error(tmp_path, {"entry.rf": "let v = 1 q [cost: 2];\nmake v;\n"})
    assert error.code == "cost-on-produced"
    assert str(error) == "Cost can only be specified on basic resources, but 'q' is not basic"
    assert_span(tmp_path, error.span, "entry.rf", "cost: 2")


def test_basic_macro_in_make_is_allowed(parser):
    ctx = parser.parse_string("let v = 1 q* [cost: 2];\nmake v;\n", "entry.rf")
    assert [r.name for _, r in ctx.query.query] == ["q"]


def test_model_names_are_plain_strings(parser):
    ctx = parser.parse_string("def 1 kg whole wheat flour;\np: 1 a -> 1 b;", "entry.rf")
    names = [d.name for d in ctx.defs] + [r.name for p in ctx.processes for _, r in (*p.inp, *p.out)]
    assert names and all(type(name) is str for name in names)
