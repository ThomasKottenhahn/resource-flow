"""Ticket 16-12: the public analysis API, ``validate`` and the editor-only checks.

``T-nnn`` are the rows of ``12-public-api-validate-test-plan.md``; T-018 is in ``test_analysis_perf.py``.
"""

import json
import logging
import sys
import types
from pathlib import Path

import pytest

from resource_flow import analysis
from resource_flow.analysis import Position, validate
from resource_flow.parser import RecipeParser

FIXTURES = Path(__file__).parent / "fixtures" / "lsp" / "validate"
EDITOR_ONLY_CODES = {"macro-unused", "import-unused", "internal-error"}


def check(relative: str, files: dict[str, str] | None = None):
    path = FIXTURES / relative
    return validate(path.read_text(encoding="utf-8"), str(path), files)


def codes(diagnostics) -> list[str]:
    return [d.code for d in diagnostics]


def span_of(item) -> tuple[int, int, int, int]:
    """(line, character) of the start and end of a diagnostic's or related info's range."""
    r = item.range
    return r.start.line, r.start.character, r.end.line, r.end.character


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("", id="T-001-empty"),
        pytest.param(" \t\n\n  ", id="T-001-whitespace"),
        pytest.param("-- only a comment\n-- and another", id="T-001-comments"),
    ],
)
def test_t001_empty_file_is_valid(source):
    assert validate(source, "a.rf") == []


def test_t002_range_is_utf16_on_the_right_line_of_a_crlf_file():
    line = "def 5 x [cost: 3 €]; p: 1 x -> 1 y [time: 2 min];"
    source = f"-- first line\r\n{line}\r\nmake 1 y;\r\n"
    (diagnostic,) = validate(source, "a.rf")
    prefix = line[: line.index("time: 2 min")]
    start = len(prefix.encode("utf-16-le")) // 2
    assert diagnostic.code == "time-on-resource"
    assert span_of(diagnostic) == (1, start, 1, start + len("time: 2 min"))


def test_t003_syntax_and_semantic_errors_come_sorted_by_position():
    source = "p: veggies -> 1 y;\ndef 1 x;\nq: 1 x -> 1 z\nmake 1 z;\n"
    diagnostics = validate(source, "a.rf")
    assert codes(diagnostics) == ["macro-undefined", "syntax-error"]
    undefined, syntax = diagnostics
    assert span_of(undefined) == (0, 3, 0, 10)  # veggies
    assert syntax.message == "Missing `;` after this statement"
    assert span_of(syntax) == (2, 13, 2, 13)  # zero-width, at the end of `1 z`


def test_t004_only_the_entry_gets_its_own_diagnostics():
    diagnostics = check("broken_lib/entry.rf")
    assert codes(diagnostics) == ["import-has-errors"]
    assert span_of(diagnostics[0]) == (0, 4, 0, 9)  # ./lib
    # The library itself is validated on its own.
    assert codes(check("broken_lib/lib.rf")) == ["macro-undefined", "macro-undefined"]


def test_t005_import_has_errors_summarises_and_links_the_errors():
    (diagnostic,) = check("broken_lib/entry.rf")
    assert diagnostic.severity == "error"
    assert diagnostic.message == "./lib.rf has 2 errors"
    lib = FIXTURES / "broken_lib" / "lib.rf"
    assert [Path(info.path).resolve() for info in diagnostic.related] == [lib.resolve()] * 2
    assert [span_of(info) for info in diagnostic.related] == [(0, 3, 0, 10), (1, 3, 1, 10)]
    assert all("veggies" in info.message for info in diagnostic.related)


def test_t005_one_error_is_singular():
    (diagnostic,) = check("chain/a.rf")
    assert diagnostic.message == "./b.rf has 1 error"


def test_t006_errors_surface_through_the_chain():
    (diagnostic,) = check("chain/entry.rf")
    assert diagnostic.code == "import-has-errors"
    assert diagnostic.message == "./a.rf has 1 error"
    assert span_of(diagnostic) == (0, 4, 0, 7)  # ./a
    assert Path(diagnostic.related[0].path).name == "b.rf"


def test_t007_macro_unused_only_where_there_is_a_make():
    (diagnostic,) = check("macros/entry.rf")
    assert (diagnostic.code, diagnostic.severity) == ("macro-unused", "warning")
    assert span_of(diagnostic) == (0, 4, 0, 11)  # veggies
    assert check("macros/library.rf") == []


def test_t007_a_used_macro_is_not_reported():
    source = "let veggies = 1 a;\ndef 1 a;\nmake veggies;\n"
    assert validate(source, "a.rf") == []


def test_macro_mentioned_only_in_a_broken_statement_is_not_reported():
    source = "let veggies = 1 a;\ndef 1 a;\nmake 1 a;\np: veggies ->\n"
    assert "macro-unused" not in codes(validate(source, "a.rf"))


def test_t008_import_unused_is_a_faded_hint():
    (diagnostic,) = check("unused_import/entry.rf")
    assert (diagnostic.code, diagnostic.severity) == ("import-unused", "hint")
    assert diagnostic.tags == ("unnecessary",)
    assert span_of(diagnostic) == (0, 0, 0, 10)  # use ./aldi
    assert diagnostic.to_json()["tags"] == ["unnecessary"]


def test_t008_an_import_that_supplies_a_name_is_used():
    assert check("unused_import/used.rf") == []


def test_t008_listed_names_must_be_mentioned():
    path = FIXTURES / "unused_import" / "entry.rf"
    unmentioned = "use ./aldi::{apples};\ndef 1 x;\nmake 1 x;\n"
    assert codes(validate(unmentioned, str(path))) == ["import-unused"]
    mentioned = "use ./aldi::{apples};\np: 1 apples -> 1 x;\nmake 1 x;\n"
    assert validate(mentioned, str(path)) == []


def test_t008_a_use_whose_file_acts_unnamed_is_kept():
    path = FIXTURES / "unused_import" / "entry.rf"
    files = {str(FIXTURES / "unused_import" / "aldi.rf"): "convert 1 € = 1.1 $;\n"}
    assert validate("use ./aldi;\ndef 1 x;\nmake 1 x;\n", str(path), files) == []


def test_t009_a_missing_import_is_reported_once():
    path = FIXTURES / "unused_import" / "entry.rf"
    diagnostics = validate("use ./nope;\ndef 1 x;\nmake 1 x;\n", str(path))
    assert codes(diagnostics) == ["import-not-found"]
    assert span_of(diagnostics[0]) == (0, 4, 0, 10)  # ./nope


def test_t009_an_import_with_errors_is_not_also_unused():
    entry = FIXTURES / "broken_lib" / "entry.rf"
    diagnostics = validate("use ./lib;\ndef 1 x;\nmake 1 x;\n", str(entry))
    assert codes(diagnostics) == ["import-has-errors"]


def test_t010_untitled_documents_explain_relative_imports():
    (diagnostic,) = validate("use ./x;", "untitled:Untitled-1")
    assert diagnostic.code == "import-not-found"
    assert diagnostic.message.endswith("(save the file to resolve relative imports)")
    assert span_of(diagnostic) == (0, 4, 0, 7)


def test_t010_saved_documents_get_no_suffix():
    (diagnostic,) = validate("use ./x;", str(FIXTURES / "a.rf"))
    assert "save the file" not in diagnostic.message


def boom(*args, **kwargs):
    raise RuntimeError("boom")


def test_t011_validate_never_raises(monkeypatch, caplog):
    monkeypatch.setattr(analysis, "prepare", boom)
    with caplog.at_level(logging.ERROR, logger="resource_flow.analysis"):
        (diagnostic,) = validate("def 1 x;", "a.rf")
    assert (diagnostic.code, diagnostic.severity) == ("internal-error", "error")
    assert span_of(diagnostic) == (0, 0, 0, 0)
    assert "RuntimeError: boom" in diagnostic.message
    assert any("validate failed" in record.getMessage() for record in caplog.records)


def test_t012_the_other_functions_return_their_empty_value(monkeypatch, caplog):
    monkeypatch.setattr(analysis, "prepare", boom)
    here = Position(0, 0)
    with caplog.at_level(logging.ERROR, logger="resource_flow.analysis"):
        assert analysis.complete("def 1 x;", "a.rf", here) == []
        assert analysis.hover("def 1 x;", "a.rf", here) is None
        assert analysis.definition("def 1 x;", "a.rf", here) == []
        assert analysis.semantic_tokens("def 1 x;", "a.rf") == []
        assert analysis.document_symbols("def 1 x;", "a.rf") == []
    failed = {record.getMessage() for record in caplog.records if record.exc_info}
    assert failed == {
        "complete failed",
        "hover failed",
        "definition failed",
        "semantic_tokens failed",
        "document_symbols failed",
    }


def test_t013_a_missing_feature_module_costs_only_its_function(monkeypatch):
    monkeypatch.setitem(sys.modules, "resource_flow.analysis.completion", None)  # import raises ImportError
    assert analysis.complete("", "a.rf", Position(0, 0)) == []
    assert validate("", "a.rf") == []


def test_the_public_functions_survive_importing_their_modules():
    # Importing analysis.hover must not bind the module over the function of the same name.
    import resource_flow.analysis.definition  # noqa: F401
    import resource_flow.analysis.hover  # noqa: F401

    def modules_among(names):
        return [name for name in names if isinstance(getattr(analysis, name), types.ModuleType)]

    assert modules_among(["hover", "definition"]) == []
    analysis.hover("def 1 x;", "a.rf", Position(0, 0))
    analysis.definition("def 1 x;", "a.rf", Position(0, 0))
    assert modules_among(["hover", "definition"]) == []


def test_t014_same_input_gives_the_same_output():
    entry = FIXTURES / "broken_lib" / "entry.rf"
    lib = FIXTURES / "broken_lib" / "lib.rf"
    other = FIXTURES / "chain" / "b.rf"
    text = entry.read_text(encoding="utf-8")
    files = {str(lib): "p: veggies -> 1 y;\n", str(other): "def 1 q;\n"}
    reordered = dict(reversed(list(files.items())))
    first = validate(text, str(entry), files)
    assert first == validate(text, str(entry), files)
    assert first == validate(text, str(entry), reordered)


@pytest.mark.parametrize("name", sorted(p.name for p in (FIXTURES / "cli").glob("*.rf")))
def test_t015_cli_and_editor_agree(name):
    path = FIXTURES / "cli" / name
    text = path.read_text(encoding="utf-8")
    cli_errors = [d for d in validate(text, str(path)) if d.severity == "error" and d.code not in EDITOR_ONLY_CODES]
    try:
        RecipeParser().parse_file(str(path))
    except ValueError as exc:
        assert cli_errors, f"the CLI rejects {name} but the editor shows no error"
        assert str(exc) == cli_errors[0].message
    else:
        assert not cli_errors, f"the editor shows {cli_errors[0].code} but the CLI accepts {name}"


def test_t016_json_has_the_documented_shape():
    source = "def 1 x;\n\nmake veggies;\n"
    (diagnostic,) = validate(source, "recipes/soup.rf")
    payload = json.loads(json.dumps({"diagnostics": [diagnostic.to_json()]}))
    assert payload == {
        "diagnostics": [
            {
                "range": {"start": {"line": 2, "character": 5}, "end": {"line": 2, "character": 12}},
                "severity": "error",
                "code": "macro-undefined",
                "message": "Macro 'veggies' is used before declaration or not defined.",
                "source": "resource-flow",
            }
        ]
    }


def test_t016_related_information_is_serialised():
    (diagnostic,) = check("broken_lib/entry.rf")
    related = diagnostic.to_json()["relatedInformation"]
    assert len(related) == 2
    assert set(related[0]) == {"path", "range", "message"}


def test_t017_unsaved_imported_text_drives_the_diagnostics():
    entry = FIXTURES / "overlay" / "entry.rf"
    lib = FIXTURES / "overlay" / "lib.rf"
    assert check("overlay/entry.rf") == []
    broken = validate(entry.read_text(encoding="utf-8"), str(entry), {str(lib): "p: veggies -> 1 y;\n"})
    assert codes(broken) == ["import-has-errors"]
    assert broken[0].message == "./lib.rf has 1 error"


def test_source_overrides_files_for_the_entry_path():
    path = FIXTURES / "cli" / "ok.rf"
    broken = "p: veggies -> 1 y;"
    assert validate("", str(path), {str(path): broken}) == []
    assert codes(validate(broken, str(path), {str(path): ""})) == ["macro-undefined"]
