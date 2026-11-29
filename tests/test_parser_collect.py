"""Ticket 16-09: collect mode, friendly syntax errors and ``analyse_string``.

Overlay tests (T-008 to T-011) are in test_parser_overlay.py.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.errors import RecipeError, RecipeErrors
from resource_flow.models import BasicResourceDef, Process, Query
from resource_flow.parser import MAX_EXCISIONS, ParseOutcome, RecipeParser, file_key

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "lsp" / "parser"
ENTRY = "entry.rf"


@pytest.fixture
def parser():
    return RecipeParser()


def codes(errors) -> list[str]:
    return [e.code for e in errors]


def entry_parse(outcome: ParseOutcome, path: str = ENTRY):
    return outcome.per_file[file_key(path)]


def process(outcome: ParseOutcome, name: str) -> Process:
    return next(p for p in outcome.program.processes if p.name == name)


def input_names(p: Process) -> set[str]:
    return {r.name for _, r in p.inp}


def sort_key(error: RecipeError) -> tuple[str, int, str]:
    return error.span.path, error.span.start, error.code


# --- T-001: the default mode is unchanged ---------------------------------------
# The full existing suite is the regression net. This adds the agreement it relies on:
# every example and fixture that parses also analyses without errors.

GOOD_FILES = sorted([*ROOT.glob("examples/*.rf"), *(ROOT / "tests" / "fixtures").glob("*.rf")])


@pytest.mark.parametrize("path", GOOD_FILES, ids=lambda p: f"T-001-{p.parent.name}-{p.stem}")
def test_t001_good_files_parse_and_analyse_cleanly(parser, path):
    parser.parse_file(str(path))
    outcome = parser.analyse_string(path.read_text(encoding="utf-8"), str(path))
    assert outcome.errors == []
    assert outcome.program is not None


# --- T-002: the CLI prints the friendly syntax error ---------------------------------

def test_t002_cli_prints_the_friendly_syntax_error(tmp_path, monkeypatch, capsys):
    (tmp_path / "soup.rf").write_text("chop: 300 g carrots -> 280 g chopped\nmake 1 chopped;\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with patch("sys.argv", ["rflow", "soup.rf"]), pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 1
    assert capsys.readouterr().err.splitlines()[0] == "Error: Missing `;` after this statement"


# --- T-003 / T-004: all semantic errors at once, and the first of them without collect ---

THREE_ERRORS = (
    "p: v -> 1 c;\n"                   # macro-undefined (found last while parsing)
    "q: 1 a* -> 1 b [cost: 2 €];\n"    # cost-on-produced
    "def 1 r [time: 1 min];\n"         # time-on-resource
)


def test_t003_collect_reports_all_errors_sorted_by_offset(parser):
    with pytest.raises(RecipeErrors) as info:
        parser.parse_string(THREE_ERRORS, ENTRY, collect=True)
    errors = info.value.errors
    assert codes(errors) == ["macro-undefined", "cost-on-produced", "time-on-resource"]
    assert [e.span.start for e in errors] == sorted(e.span.start for e in errors)
    assert [THREE_ERRORS[e.span.start:e.span.end] for e in errors] == ["v", "cost: 2 €", "time: 1 min"]


def test_t004_without_collect_the_first_collected_error_is_raised(parser):
    with pytest.raises(RecipeErrors) as collected:
        parser.parse_string(THREE_ERRORS, ENTRY, collect=True)
    with pytest.raises(RecipeError) as raised:
        parser.parse_string(THREE_ERRORS, ENTRY)
    first = collected.value.errors[0]
    assert (raised.value.code, str(raised.value), raised.value.span) == (first.code, str(first), first.span)


# --- T-005 / T-006: recovery causes no follow-on errors -------------------------------

def test_t005_redefined_macro_keeps_the_first_definition(parser):
    text = "let v = 1 a; let v = 1 b; p: v -> 1 c;"
    with pytest.raises(RecipeErrors) as info:
        parser.parse_string(text, ENTRY, collect=True)
    assert codes(info.value.errors) == ["macro-redefined"]
    assert input_names(process(parser.analyse_string(text, ENTRY), "p")) == {"a"}


def test_t006_undefined_macro_expands_to_nothing(parser):
    text = "p: v, 1 x -> 1 c;"
    with pytest.raises(RecipeErrors) as info:
        parser.parse_string(text, ENTRY, collect=True)
    assert codes(info.value.errors) == ["macro-undefined"]
    assert input_names(process(parser.analyse_string(text, ENTRY), "p")) == {"x"}


# --- T-007: a missing import doesn't stop the others -------------------------------------

def test_t007_missing_import_is_reported_and_the_others_resolve(parser):
    path = FIXTURES / "missing_import" / "entry.rf"
    outcome = parser.analyse_string(path.read_text(encoding="utf-8"), str(path))
    assert codes(outcome.errors) == ["import-not-found"]
    error = outcome.errors[0]
    assert path.read_text(encoding="utf-8")[error.span.start:error.span.end] == "./nope"
    assert {p.name for p in outcome.program.processes} == {"lib::p"}


# --- T-012: analyse_string never raises ------------------------------------------------

NEVER_RAISES = {
    "T-012-empty": ("", ENTRY),
    "T-012-garbage": ("~~~", ENTRY),
    "T-012-missing-import": ("use ./nowhere;\nmake 1 x;\n", ENTRY),
    "T-012-macro-cycle": ("let a = b;\nlet b = a;\np: a -> 1 c;\n", ENTRY),
    "T-012-import-cycle": (
        (FIXTURES / "cycle" / "a.rf").read_text(encoding="utf-8"), str(FIXTURES / "cycle" / "a.rf")
    ),
}


@pytest.mark.parametrize(("text", "path"), NEVER_RAISES.values(), ids=NEVER_RAISES.keys())
def test_t012_analyse_never_raises(parser, text, path):
    assert isinstance(parser.analyse_string(text, path), ParseOutcome)


# --- T-013 to T-015: the import closure in per_file -------------------------------------

def analyse_fixture(parser, *parts: str) -> tuple[ParseOutcome, Path]:
    path = FIXTURES.joinpath(*parts)
    return parser.analyse_string(path.read_text(encoding="utf-8"), str(path)), path


def test_t013_per_file_holds_the_transitive_closure(parser):
    outcome, entry = analyse_fixture(parser, "transitive", "entry.rf")
    folder = entry.parent
    expected = {file_key(folder / name): name for name in ("entry.rf", "a.rf", "b.rf")}
    assert set(outcome.per_file) == set(expected)
    for resolved, name in expected.items():
        assert outcome.per_file[resolved].text == (folder / name).read_text(encoding="utf-8")
    assert outcome.errors == []


def test_t014_same_file_through_two_paths_is_one_entry(parser):
    outcome, entry = analyse_fixture(parser, "twice", "entry.rf")
    assert set(outcome.per_file) == {file_key(entry), file_key(entry.parent / "lib.rf")}


def test_t015_import_cycle_terminates_with_both_files(parser):
    outcome, a = analyse_fixture(parser, "cycle", "a.rf")
    assert set(outcome.per_file) == {file_key(a), file_key(a.parent / "b.rf")}
    assert outcome.errors == []
    assert {d.resource.name for d in outcome.program.defs} == {"from_a", "from_b"}


# --- T-016 to T-023: excise and re-parse -----------------------------------------------------

def test_t016_only_the_broken_statement_is_lost(parser):
    outcome = parser.analyse_string("def 1 a;\np: 1 a -> 1 b\nmake 1 b;", ENTRY)
    assert codes(outcome.errors) == ["syntax-error"]
    assert str(outcome.errors[0]) == "Missing `;` after this statement"
    assert [type(i) for i in entry_parse(outcome).items] == [BasicResourceDef, Query]


def test_t017_semantic_errors_of_the_rest_are_still_reported(parser):
    text = "def 1 r [time: 1 min];\np: 1 a -> 1 b;\nq: 1 b -> -> 1 c;\n"
    outcome = parser.analyse_string(text, ENTRY)
    assert codes(outcome.errors) == ["time-on-resource", "syntax-error"]
    assert outcome.errors[1].span.start == text.index("-> 1 c")


def test_t018_repeated_cuts_report_only_the_first_syntax_error(parser):
    text = (
        "def 1 a;\n"
        "x: 1 a -> -> 1 b;\n"
        "def 1 b;\n"
        "y: -> -> 1 c;\n"
        "p: 1 a -> 1 c;\n"
        "z: 1 c -> -> 1 d;\n"
        "make 1 c;\n"
    )
    outcome = parser.analyse_string(text, ENTRY)
    assert codes(outcome.errors) == ["syntax-error"]
    assert outcome.errors[0].span.start == text.index("-> 1 b")
    file = entry_parse(outcome)
    assert file.syntax_error is outcome.errors[0]
    assert len(file.excised) == 3
    assert [type(i) for i in file.items] == [BasicResourceDef, BasicResourceDef, Process, Query]


def test_t019_cuts_stop_at_the_cap(parser):
    text = "".join(f"p{i}: 1 a -> -> 1 b;\n" for i in range(10))
    outcome = parser.analyse_string(text, ENTRY)
    assert codes(outcome.errors) == ["syntax-error"]
    file = entry_parse(outcome)
    assert len(file.excised) == MAX_EXCISIONS == 8
    assert file.items == []


def test_t020_unclosed_module_contents_parse_at_the_enclosing_level(parser):
    text = "mod k {\n def 1 a;\n p: 1 a -> 1 b;\n"
    outcome = parser.analyse_string(text, ENTRY)
    assert codes(outcome.errors) == ["syntax-error"]
    error = outcome.errors[0]
    assert str(error) == "Unclosed `{` for module `k`"
    assert text[error.span.start:error.span.end] == "{"
    assert [type(i) for i in entry_parse(outcome).items] == [BasicResourceDef, Process]
    assert {p.name for p in outcome.program.processes} == {"p"}


def test_t021_importer_uses_the_parsed_part_of_a_broken_import(parser):
    outcome, entry = analyse_fixture(parser, "broken_import", "entry.rf")
    lib = outcome.per_file[file_key(entry.parent / "lib.rf")]
    assert lib.syntax_error is not None
    assert codes(outcome.errors) == ["syntax-error"]  # in lib.rf; the entry's macro use resolved
    assert input_names(process(outcome, "p")) == {"x"}
    assert "x" in {d.resource.name for d in outcome.program.defs}


def test_t022_excision_never_shifts_error_offsets(parser):
    text = "~~ broken;\n-- comment\ndef 1 r [time: 1 min];\n"
    outcome = parser.analyse_string(text, ENTRY)
    (semantic,) = [e for e in outcome.errors if e.code == "time-on-resource"]
    assert semantic.span.start == text.index("time: 1 min")
    assert text[semantic.span.start:semantic.span.end] == "time: 1 min"


def test_t023_program_is_none_when_nothing_of_the_entry_parses(parser):
    outcome = parser.analyse_string("~~~", ENTRY)
    assert outcome.program is None
    assert codes(outcome.errors) == ["syntax-error"]


# --- T-024: deterministic error order ---------------------------------------------------

def test_t024_errors_are_sorted_by_path_start_and_code(parser, tmp_path):
    (tmp_path / "lib.rf").write_text("def 1 s [time: 1 min];\nlet m = 1 a;\nlet m = 1 b;\n", encoding="utf-8")
    entry = tmp_path / "entry.rf"
    text = "use ./lib;\nlet n = 1 a;\nlet n = 1 b;\ndef 1 r [time: 1 min];\n"
    outcome = parser.analyse_string(text, str(entry))
    assert {Path(e.span.path).name for e in outcome.errors} == {"entry.rf", "lib.rf"}
    assert len(outcome.errors) == 4
    assert outcome.errors == sorted(outcome.errors, key=sort_key)
