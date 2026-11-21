"""Ticket 15-14: the `--solver` CLI flag and its documentation."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.solvers import LocalSearchSolver, RecipeSolver

ROOT = Path(__file__).resolve().parent.parent
PROTOTYPES = ROOT / "docs" / "prototypes" / "variations"
BAKERY = PROTOTYPES / "bakery.rf"
CLI_REFERENCE = (ROOT / "docs" / "cli-reference.md").read_text(encoding="utf-8")

PLAN = """
def 1 kg flour [organic, cost: 2.40 €] at Biomarkt;
def 1 kg flour [cost: 0.90 €] at Lidl;
knead_slow [cost: 3, time: 5 min]: 1 kg flour -> 1 kg dough;
knead_fast [cost: 1, time: 20 min]: 1 kg flour -> 1 kg dough;
[cheapest] make 2 kg dough;
"""


def run_cli(*argv: str) -> None:
    with patch("sys.argv", ["rflow", *argv]):
        main()


@pytest.fixture
def plan_file(tmp_path):
    path = tmp_path / "f.rf"
    path.write_text(PLAN, encoding="utf-8")
    return str(path)


@pytest.fixture
def solved(monkeypatch):
    """Records which solver class every `solve` call ran on."""
    calls = []
    for cls in (RecipeSolver, LocalSearchSolver):
        original = cls.solve

        def spy(self, _original=original):
            calls.append(type(self))
            return _original(self)

        monkeypatch.setattr(cls, "solve", spy)
    return calls


def test_t020_exact_is_the_default(capsys, solved, plan_file):
    run_cli(plan_file, "--json")
    json.loads(capsys.readouterr().out)
    assert solved == [RecipeSolver]


def test_t021_local_uses_the_local_search_solver_with_the_same_json_shape(capsys, solved, plan_file):
    run_cli(plan_file, "--json")
    exact = json.loads(capsys.readouterr().out)
    run_cli(plan_file, "--solver", "local", "--json")
    local = json.loads(capsys.readouterr().out)

    assert solved == [RecipeSolver, LocalSearchSolver]
    assert local.keys() == exact.keys()
    assert local == exact


def test_t022_an_unknown_solver_is_a_usage_error(capsys, solved, plan_file):
    with pytest.raises(SystemExit) as exc:
        run_cli(plan_file, "--solver", "fast")
    assert exc.value.code == 2
    assert "--solver" in capsys.readouterr().err
    assert solved == []


def test_t023_variants_mode_honours_the_solver(capsys, solved):
    run_cli(str(BAKERY), "--variants", "10 bun [organic]", "--solver", "local", "--json")
    report = json.loads(capsys.readouterr().out)
    expected = json.loads((PROTOTYPES / "bakery-variants.json").read_text(encoding="utf-8"))

    assert report == {k: v for k, v in expected.items() if not k.startswith("_")}
    assert solved and set(solved) == {LocalSearchSolver}


def test_t024_cli_reference_documents_the_solver_flag():
    assert "--solver exact|local" in CLI_REFERENCE
    assert "| `--solver` |" in CLI_REFERENCE
    assert "**`exact`** (the default)" in CLI_REFERENCE
    assert "**`local`**" in CLI_REFERENCE
    assert "heuristic but always valid" in CLI_REFERENCE
    assert "No solution found by local search; try --solver exact" in CLI_REFERENCE
