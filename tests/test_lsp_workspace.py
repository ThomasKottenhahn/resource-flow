"""Unit tests for the language server's state (ticket 17, T-001 to T-007)."""

import pytest

from resource_flow.lsp.workspace import Workspace


@pytest.fixture
def paths(tmp_path):
    return {name: str(tmp_path / f"{name}.rf") for name in ("a", "b", "soup", "lidl", "aldi", "base")}


def test_t001_overlay_holds_latest_text_of_open_documents(paths):
    workspace = Workspace()
    workspace.open(paths["a"], "def 1 x;", 1)
    workspace.open(paths["b"], "def 1 y;", 1)
    workspace.change(paths["b"], "def 2 y;", 2)

    assert workspace.overlay() == {paths["a"]: "def 1 x;", paths["b"]: "def 2 y;"}


def test_t002_dependents_are_transitive(paths):
    workspace = Workspace()
    workspace.open(paths["soup"], "use ./lidl;", 1)
    workspace.open(paths["lidl"], "use ./base;", 1)
    workspace.record_closure(paths["soup"], [paths["lidl"], paths["base"]])
    workspace.record_closure(paths["lidl"], [paths["base"]])

    assert workspace.dependents(paths["base"]) == {paths["soup"], paths["lidl"]}


def test_t002_dependents_follow_open_importers_without_a_full_closure(paths):
    """soup's recorded closure predates lidl's new `use ./base`; soup still depends on base through lidl."""
    workspace = Workspace()
    workspace.open(paths["soup"], "use ./lidl;", 1)
    workspace.open(paths["lidl"], "use ./base;", 2)
    workspace.record_closure(paths["soup"], [paths["lidl"]])
    workspace.record_closure(paths["lidl"], [paths["base"]])

    assert workspace.dependents(paths["base"]) == {paths["soup"], paths["lidl"]}


def test_t003_cycle_terminates_and_excludes_the_file_itself(paths):
    workspace = Workspace()
    workspace.open(paths["a"], "use ./b;", 1)
    workspace.open(paths["b"], "use ./a;", 1)
    workspace.record_closure(paths["a"], [paths["a"], paths["b"]])
    workspace.record_closure(paths["b"], [paths["b"], paths["a"]])

    assert workspace.dependents(paths["a"]) == {paths["b"]}


def test_t004_close_clears_files_no_longer_imported(paths):
    workspace = Workspace()
    workspace.open(paths["soup"], "use ./lidl;", 1)
    workspace.record_closure(paths["soup"], [paths["lidl"]])
    workspace.mark_published(paths["soup"])
    workspace.mark_published(paths["lidl"])
    assert workspace.to_clear() == set()

    workspace.close(paths["soup"])

    assert paths["lidl"] in workspace.to_clear()


def test_t005_closed_file_still_imported_is_kept_and_read_from_disk(paths):
    workspace = Workspace()
    workspace.open(paths["soup"], "use ./lidl;", 1)
    workspace.open(paths["lidl"], "def 1 carrots;", 1)
    workspace.record_closure(paths["soup"], [paths["lidl"]])
    workspace.mark_published(paths["soup"])
    workspace.mark_published(paths["lidl"])

    workspace.close(paths["lidl"])

    assert paths["lidl"] not in workspace.to_clear()
    assert workspace.is_imported(paths["lidl"])  # so the server validates it again, now from disk
    assert paths["lidl"] not in workspace.overlay()


def test_t006_run_started_before_a_change_is_stale(paths):
    workspace = Workspace()
    workspace.open(paths["a"], "def 1 x;", 1)
    run = workspace.start_run(paths["a"])
    assert workspace.is_current(run)

    workspace.change(paths["a"], "def 2 x;", 2)

    assert not workspace.is_current(run)
    assert workspace.is_current(workspace.start_run(paths["a"]))


def test_t007_recorded_closure_is_replaced(paths):
    workspace = Workspace()
    workspace.open(paths["soup"], "use ./lidl;", 1)
    workspace.record_closure(paths["soup"], [paths["lidl"]])
    assert workspace.dependents(paths["lidl"]) == {paths["soup"]}

    workspace.record_closure(paths["soup"], [paths["aldi"]])

    assert paths["soup"] not in workspace.dependents(paths["lidl"])
    assert workspace.dependents(paths["aldi"]) == {paths["soup"]}
