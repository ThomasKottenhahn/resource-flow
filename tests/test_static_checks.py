"""Ticket 16-10: the static checks label-duplicate, resource-no-source and unit-incompatible.

The CLI rows of the test plan (T-003, T-015, T-016, T-018) are in test_cli_locations.py.
"""

from pathlib import Path

import pytest

from resource_flow.checks import label_duplicate, resource_no_source, unit_incompatible
from resource_flow.errors import RecipeError, RecipeErrors, Span
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver

ROOT = Path(__file__).parent.parent
ENTRY = "entry.rf"

DUPLICATE = "a: 1 x * -> 1 y; a: 1 x * -> 1 z;"


@pytest.fixture
def parser():
    return RecipeParser()


def write_files(root: Path, files: dict[str, str]) -> Path:
    """Write the files and return the path of ``entry.rf``."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root / ENTRY


def errors_of(parser: RecipeParser, text: str, path: str = ENTRY) -> list[RecipeError]:
    """Every error the editor would get."""
    return parser.analyse_string(text, path).errors


def found(errors: list[RecipeError], text: str) -> list[tuple[str, str]]:
    """``(code, spanned source text)`` per error."""
    return [(e.code, text[e.span.start:e.span.end]) for e in errors]


# --- label-duplicate -------------------------------------------------------------

def test_t001_duplicate_label_is_reported_on_the_second_and_relates_the_first(parser):
    (error,) = errors_of(parser, DUPLICATE)
    first, second = (i for i in range(len(DUPLICATE)) if DUPLICATE.startswith("a:", i))
    assert error.code == "label-duplicate"
    assert str(error) == "Process label 'a' is already defined in module 'entry'"
    assert error.span == Span(ENTRY, second, second + 1)
    ((_, related),) = error.related
    assert related == Span(ENTRY, first, first + 1)


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {"entry.rf": "mod m1 { a: 1 x * -> 1 y; }\nmod m2 { a: 1 x * -> 1 z; }\n"},
            id="T-002-two-modules",
        ),
        pytest.param(
            {"entry.rf": "use ./lib;\na: 1 x * -> 1 y;\n", "lib.rf": "a: 1 x * -> 1 z;\n"},
            id="T-002-two-files",
        ),
    ],
)
def test_t002_labels_are_unique_per_module_only(tmp_path, parser, files):
    parser.parse_file(str(write_files(tmp_path, files)))


@pytest.mark.parametrize(
    "text, module",
    [
        pytest.param("mod k {\n a: 1 x * -> 1 y;\n a: 1 x * -> 1 z;\n}", "k", id="nested-module"),
        pytest.param(
            "mod k { mod j { a: 1 x * -> 1 y; a: 1 x * -> 1 z; } }", "k::j", id="twice-nested-module"
        ),
        pytest.param(
            "mod k { a: 1 x * -> 1 y; }\nmod k { a: 1 x * -> 1 z; }", "k", id="module-opened-twice"
        ),
        pytest.param(
            "a: 1 x * -> 1 y;\nmod entry { a: 1 x * -> 1 z; }", "entry", id="explicit-file-module"
        ),
    ],
)
def test_label_duplicate_names_the_module(parser, text, module):
    (error,) = errors_of(parser, text)
    assert str(error) == f"Process label 'a' is already defined in module '{module}'"


def test_unlabelled_processes_are_not_duplicates(parser):
    outcome = parser.analyse_string("[time: 1]: 1 x * -> 1 y; [time: 2]: 1 x * -> 1 z;", ENTRY)
    assert label_duplicate(outcome.per_file) == []


def test_label_duplicate_in_an_imported_file(tmp_path, parser):
    entry = write_files(tmp_path, {"entry.rf": "use ./lib;\n", "lib.rf": DUPLICATE})
    with pytest.raises(RecipeError) as raised:
        parser.parse_file(str(entry))
    assert str(raised.value) == "Process label 'a' is already defined in module 'lib'"
    assert Path(raised.value.span.path) == tmp_path / "lib.rf"


def test_outputs_of_a_duplicate_are_not_also_reported_as_unsourced(parser):
    errors = errors_of(parser, "a: 1 x * -> 1 y; a: 1 x * -> 1 z; make 1 z;")
    assert [e.code for e in errors] == ["label-duplicate"]


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {
                "entry.rf": "use ./a/lib;\nuse ./b/lib;\nmake 1 y, 1 z;",
                "a/lib.rf": "p: 1 x * -> 1 y;",
                "b/lib.rf": "p: 1 x * -> 1 z;",
            },
            id="same-file-name",
        ),
        pytest.param(
            {"entry.rf": "[time: 1]: 1 x * -> 1 y;\n[time: 2]: 1 x * -> 1 z;\nmake 1 y, 1 z;"},
            id="tags-only-headers",
        ),
    ],
)
def test_outputs_of_processes_with_colliding_names_are_not_reported_as_unsourced(tmp_path, parser, files):
    parser.parse_file(str(write_files(tmp_path, files)))


def test_a_shared_label_does_not_source_a_module_that_is_not_in_scope(parser):
    text = "mod m { a: 1 x * -> 1 y; }\na: 1 x * -> 1 w;\nmake 1 y;"
    assert found(errors_of(parser, text), text) == [("resource-no-source", "1 y")]


# --- resource-no-source ----------------------------------------------------------

def test_t004_a_make_target_nothing_provides(parser):
    text = "make 1 bread;"
    errors = errors_of(parser, text)
    assert found(errors, text) == [("resource-no-source", "1 bread")]
    assert str(errors[0]) == "No process or definition provides 'bread'"
    with pytest.raises(RecipeError, match="^No process or definition provides 'bread'$"):
        parser.parse_string(text, ENTRY)


def test_t005_reported_at_the_requiring_input_not_at_the_make(parser):
    text = "make 1 bread; bake: 1 dough -> 1 bread;"
    errors = errors_of(parser, text)
    assert found(errors, text) == [("resource-no-source", "1 dough")]
    assert errors[0].span.start == text.index("1 dough")


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"entry.rf": "def 1 x;\np: 1 x -> 1 y;\nmake 1 y;"}, id="T-006-def"),
        pytest.param({"entry.rf": "p: 1 x * -> 1 y;\nmake 1 y;"}, id="T-006-basic"),
        pytest.param({"entry.rf": "q: 1 w * -> 1 x;\np: 1 x -> 1 y;\nmake 1 y;"}, id="T-006-producer"),
        pytest.param(
            {"entry.rf": "use ./lib;\np: 1 x -> 1 y;\nmake 1 y;", "lib.rf": "q: 1 w * -> 1 x;"},
            id="T-006-imported-producer",
        ),
    ],
)
def test_t006_every_kind_of_source_counts(tmp_path, parser, files):
    entry = write_files(tmp_path, files)
    parser.parse_file(str(entry))
    assert errors_of(parser, files[ENTRY], str(entry)) == []


def test_t007_unreachable_processes_are_not_checked(parser):
    assert errors_of(parser, "def 1 a;\np: 1 nothing -> 1 other;\nmake 1 a;") == []


def test_t008_a_library_file_never_reports_it(parser):
    assert errors_of(parser, "p: 1 nothing -> 1 other;") == []


def test_t009_wildcard_matching_a_resource_is_satisfied(parser):
    text = "make 1 dish; cook: 1 ?v [veg] -> 1 dish; def 1 carrots [veg];"
    assert errors_of(parser, text) == []
    RecipeSolver(parser.parse_string(text, ENTRY)).solve()


def test_t009_wildcard_matching_nothing_is_left_to_wildcard_no_match(parser):
    text = "make 1 dish; cook: 1 ?v [veg] -> 1 dish;"
    assert errors_of(parser, text) == []
    ctx = parser.parse_string(text, ENTRY)
    with pytest.raises(RecipeError) as raised:
        RecipeSolver(ctx)
    assert raised.value.code == "wildcard-no-match"


def test_t010_a_cycle_terminates_and_counts_as_its_own_source(parser):
    assert errors_of(parser, "a: 1 x -> 1 y; b: 1 y -> 1 x; make 1 y;") == []


def test_a_wildcard_reaches_the_producers_of_what_it_binds(parser):
    text = "make 1 dish;\ncook: 1 ?v [veg] -> 1 dish;\nchop: 1 raw -> 1 veggies [veg];"
    assert found(errors_of(parser, text), text) == [("resource-no-source", "1 raw")]


def test_an_alternative_source_does_not_excuse_an_unsourced_producer(parser):
    text = "def 1 dough;\nbake: 1 flour -> 1 dough;\nmake 1 dough;"
    assert found(errors_of(parser, text), text) == [("resource-no-source", "1 flour")]


def test_every_requiring_occurrence_is_reported_in_source_order(parser):
    text = "let m = 1 q, 1 b;\np: m -> 1 y;\nr: 1 q -> 1 y;\nmake 1 y;"
    errors = errors_of(parser, text)
    # Both resources of the macro share the span of its reference; they are ordered by message.
    assert [(text[e.span.start:e.span.end], str(e)) for e in errors] == [
        ("m", "No process or definition provides 'b'"),
        ("m", "No process or definition provides 'q'"),
        ("1 q", "No process or definition provides 'q'"),
    ]


@pytest.mark.parametrize(
    "entry_text",
    [
        pytest.param("use ./lib;", id="entry-without-make"),
        pytest.param("use ./lib;\ndef 1 a;\nmake 1 a;", id="entry-with-its-own-make"),
    ],
)
def test_only_the_entry_files_make_is_walked(tmp_path, parser, entry_text):
    entry = write_files(tmp_path, {"entry.rf": entry_text, "lib.rf": "make 1 nothing;"})
    parser.parse_file(str(entry))


@pytest.mark.parametrize(
    "text, code",
    [
        pytest.param("def 1 a;\np: 1 a -> 1 b\nmake 1 b;", "syntax-error", id="syntax-error"),
        pytest.param("use ./nope;\nmake 1 b;", "import-not-found", id="import-not-found"),
        pytest.param("p: 1 a * -> v;\nmake 1 b;", "macro-undefined", id="macro-undefined"),
        pytest.param("let v = w;\nlet w = v;\np: 1 a * -> v;\nmake 1 b;", "macro-cycle", id="macro-cycle"),
    ],
)
def test_no_follow_on_error_when_a_producer_may_be_lost(parser, text, code):
    assert [e.code for e in errors_of(parser, text)] == [code]


def test_other_errors_do_not_hide_a_missing_source(parser):
    errors = errors_of(parser, "def 1 r [time: 1 min];\nmake 1 b;")
    assert [e.code for e in errors] == ["time-on-resource", "resource-no-source"]


# --- unit-incompatible -----------------------------------------------------------

def test_t011_incompatible_unit_is_reported_on_the_quantity(parser):
    text = "def 1 kg flour; p: 200 ml flour -> 1 dough; make 1 dough;"
    errors = errors_of(parser, text)
    assert found(errors, text) == [("unit-incompatible", "200 ml flour")]
    assert str(errors[0]) == "Cannot convert unit 'ml' to 'kg'"


@pytest.mark.parametrize(
    "defined, used",
    [
        pytest.param("1 kg", "200 g", id="T-012-mass"),
        pytest.param("1 h", "5 min", id="T-012-time"),
        pytest.param("1", "2 piece", id="T-012-implicit-count"),
    ],
)
def test_t012_units_of_one_dimension_are_fine(parser, defined, used):
    assert errors_of(parser, f"def {defined} a; p: {used} a -> 1 b; make 1 b;") == []


@pytest.mark.parametrize(
    "text, blamed",
    [
        pytest.param(
            "p: 200 ml flour -> 1 d;\ndef 1 kg flour;\nmake 1 d;", "200 ml flour", id="def-after-the-use"
        ),
        pytest.param("def 1 kg flour;\ndef 1 l flour;\nmake 1 kg flour;", "1 l flour", id="second-def"),
        pytest.param("q: 1 w * -> 1 kg d;\nmake 1 l d;", "1 l d", id="make-against-output"),
        pytest.param(
            "def 1 kg a [veg];\nq: 1 l a -> 1 b;\np: 1 kg ?v [veg] -> 1 c;\nmake 1 b, 1 c;",
            "1 l a",
            id="reached-through-a-wildcard",
        ),
    ],
)
def test_definitions_set_the_dimension_then_source_order(parser, text, blamed):
    assert found(errors_of(parser, text), text) == [("unit-incompatible", blamed)]


def test_a_definition_in_an_imported_file_sets_the_dimension(tmp_path, parser):
    entry_text = "use ./zlib;\np: 200 ml flour -> 1 d;\nmake 1 d;"
    entry = write_files(tmp_path, {"entry.rf": entry_text, "zlib.rf": "def 1 kg flour;"})
    errors = errors_of(parser, entry_text, str(entry))
    assert found(errors, entry_text) == [("unit-incompatible", "200 ml flour")]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("def 1 kg a;\np: 1 l a -> 1 b;", id="no-make"),
        pytest.param("def 1 kg a;\ndef 1 c;\np: 1 l a -> 1 b;\nmake 1 c;", id="unreachable"),
    ],
)
def test_unreachable_quantities_are_not_checked(parser, text):
    assert errors_of(parser, text) == []


# --- The hook --------------------------------------------------------------------

THREE_CHECKS = "def 1 kg flour;\na: 200 ml flour -> 1 y;\na: 1 y -> 1 z;\nmake 1 y, 1 bread;"


def test_t013_collect_mode_reports_all_three_checks(parser):
    with pytest.raises(RecipeErrors) as raised:
        parser.parse_string(THREE_CHECKS, ENTRY, collect=True)
    assert [e.code for e in raised.value.errors] == [
        "unit-incompatible", "label-duplicate", "resource-no-source",
    ]


def test_t014_analyse_string_reports_the_new_checks(parser):
    assert "label-duplicate" in [e.code for e in errors_of(parser, DUPLICATE)]


def test_each_check_can_be_called_on_its_own(parser):
    outcome = parser.analyse_string(THREE_CHECKS, ENTRY)
    assert [e.code for e in label_duplicate(outcome.per_file)] == ["label-duplicate"]
    assert [e.code for e in resource_no_source(outcome.program, ENTRY)] == ["resource-no-source"]
    assert [e.code for e in unit_incompatible(outcome.program, ENTRY)] == ["unit-incompatible"]


# --- T-017: the corpus still parses ----------------------------------------------
# tests/fixtures/lsp/ holds files that are broken on purpose.

LSP_FIXTURES = ROOT / "tests" / "fixtures" / "lsp"
CORPUS = sorted(
    path
    for folder in (ROOT / "examples", ROOT / "tests" / "fixtures")
    for path in folder.rglob("*.rf")
    if LSP_FIXTURES not in path.parents
)


@pytest.mark.parametrize("path", CORPUS, ids=lambda p: f"T-017-{p.relative_to(ROOT).as_posix()}")
def test_t017_examples_and_fixtures_still_parse(parser, path):
    parser.parse_file(str(path))
