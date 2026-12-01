"""Ticket 16-10: the ``  --> path:line:column`` line the CLI prints under an error."""

from unittest.mock import patch

import pytest

from resource_flow.cli import main


def cli_error(capsys, *argv: str) -> list[str]:
    """The stderr lines of a failing ``rflow`` run."""
    with patch("sys.argv", ["rflow", *argv]), pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err.splitlines()


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    """Write ``f.rf`` (and any other files) into the working directory."""
    monkeypatch.chdir(tmp_path)

    def write(text: str, **others: str) -> str:
        for name, content in {"f": text, **others}.items():
            (tmp_path / f"{name}.rf").write_bytes(content.encode("utf-8"))
        return "f.rf"

    return write


def test_t003_cli_fails_on_a_duplicate_label(capsys, recipe):
    lines = cli_error(capsys, recipe("a: 1 x * -> 1 y; a: 1 x * -> 1 z;"))
    assert lines == [
        "Error: Process label 'a' is already defined in module 'f'",
        "  --> f.rf:1:18",
    ]


@pytest.mark.parametrize(
    "source, location",
    [
        pytest.param("def 1 a;\ndef 1 b;\nuse ./nope;\n", "f.rf:3:5", id="T-015-line-3-column-5"),
        pytest.param("def 1 a;\r\ndef 1 b;\r\nuse ./nope;\r\n", "f.rf:3:5", id="T-015-crlf"),
        pytest.param("use ./nope;", "f.rf:1:5", id="T-015-first-line"),
        # Columns count code points: the emoji is one column, not two.
        pytest.param('def 1 a; -- x\ndef 1 b [cost: 1 €]; use "😀"; use ./nope;', "f.rf:2:26", id="T-015-code-points"),
    ],
)
def test_t015_second_line_names_the_location(capsys, recipe, source, location):
    lines = cli_error(capsys, recipe(source))
    assert len(lines) == 2
    assert lines[0].startswith("Error: ")
    assert lines[1] == f"  --> {location}"


def test_t015_location_in_an_imported_file(capsys, recipe, tmp_path):
    lines = cli_error(capsys, recipe("use ./lib;", lib="\n  make 1 q [cost: 2];"))
    assert lines[1] == "  --> lib.rf:2:13"


@pytest.mark.parametrize("arg", ["[x", "10 g"], ids=["T-016-unparsable", "T-016-no-product"])
def test_t016_an_error_without_a_span_has_no_location_line(capsys, recipe, arg):
    lines = cli_error(capsys, recipe("def 1 a;"), "--variants", arg)
    assert len(lines) == 1
    assert lines[0].startswith("Error: --variants expects")


def test_t016_a_non_recipe_error_has_no_location_line(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lines = cli_error(capsys, "missing.rf")
    assert len(lines) == 1


def test_t018_prefix_assertions_still_hold(capsys, recipe):
    with patch("sys.argv", ["rflow", recipe("make 1 bread;")]), pytest.raises(SystemExit):
        main()
    err = capsys.readouterr().err
    assert err.startswith("Error: No process or definition provides 'bread'\n")
