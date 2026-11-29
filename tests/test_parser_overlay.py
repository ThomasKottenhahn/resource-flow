"""Ticket 16-09: the ``FileSource`` seam and ``OverlaySource`` (unsaved editor buffers win)."""

import sys
from pathlib import Path

import pytest

from resource_flow.parser import OverlaySource, RecipeParser, file_key

ENTRY_TEXT = "use ./lib;\n"


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def resource_names(parser: RecipeParser, entry: Path, text: str = ENTRY_TEXT) -> set[str]:
    return {r.name for r in parser.parse_string(text, str(entry)).resources}


def test_t008_overlay_wins_over_disk(tmp_path):
    entry = write(tmp_path / "entry.rf", ENTRY_TEXT)
    lib = write(tmp_path / "lib.rf", "def 1 y;\n")
    parser = RecipeParser(OverlaySource({str(lib): "def 1 x;\n"}))
    assert resource_names(parser, entry) == {"x"}


def test_t009_missing_overlay_entries_fall_back_to_disk(tmp_path):
    entry = write(tmp_path / "entry.rf", "")  # the overlay's text must be the one parsed
    write(tmp_path / "lib.rf", "def 1 y;\n")
    parser = RecipeParser(OverlaySource({str(entry): ENTRY_TEXT}))
    assert {r.name for r in parser.parse_file(str(entry)).resources} == {"y"}


def test_t010_file_only_in_the_overlay_resolves(tmp_path):
    entry = tmp_path / "entry.rf"
    ghost = tmp_path / "ghost.rf"
    assert not ghost.exists()
    parser = RecipeParser(OverlaySource({str(ghost): "def 1 boo;\n"}))
    outcome = parser.analyse_string("use ./ghost;\n", str(entry))
    assert outcome.errors == []
    assert {r.name for r in outcome.program.resources} == {"boo"}


@pytest.mark.skipif(sys.platform != "win32", reason="paths are case-insensitive only on Windows")
def test_t011_relative_key_in_another_case_matches(tmp_path, monkeypatch):
    entry = write(tmp_path / "entry.rf", ENTRY_TEXT)
    write(tmp_path / "lib.rf", "def 1 y;\n")
    monkeypatch.chdir(tmp_path)
    parser = RecipeParser(OverlaySource({".\\Lib.rf": "def 1 x;\n"}))
    assert resource_names(parser, entry) == {"x"}


@pytest.mark.skipif(sys.platform != "win32", reason="paths are case-insensitive only on Windows")
def test_one_file_imported_in_two_cases_is_one_per_file_entry(tmp_path):
    # Review finding P1: per_file and the import cache use the same key as the overlay.
    entry = tmp_path / "entry.rf"
    parser = RecipeParser(OverlaySource({str(tmp_path / "ghost.rf"): "def 1 boo;\n"}))
    outcome = parser.analyse_string("use ./GHOST;\nuse ./ghost;\n", str(entry))
    assert outcome.errors == []
    assert set(outcome.per_file) == {file_key(entry), file_key(tmp_path / "ghost.rf")}
