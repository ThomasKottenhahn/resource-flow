import json
import math
import multiprocessing
import sys
import time
from pathlib import Path

import pytest

scripts_dir = Path(__file__).parent.parent / "scripts"
sys.path.append(str(scripts_dir))

import benchmark_solvers as bs
from resource_flow.parser import RecipeParser
from resource_flow.solvers.recipe.recipe_solver import RecipeSolver

FIXTURES = Path(__file__).parent / "fixtures"
PREP = "prep [cost: 2.00, time: 10 min]: 500 g carrots * [cost: 10.00] -> 450 g chopped_carrots;\n"
RECIPE = PREP + "make 900 g chopped_carrots;\n"
TAGGED_RECIPE = PREP + "make 900 g chopped_carrots [organic];\n"
ORACLE, SUBJECT = "OracleSolver", "SubjectSolver"


# Stub solvers live at module level so the benchmark's worker process can unpickle them.
# They don't subclass Solver, so discover_solvers() never picks them up.
class RecipeSubject(RecipeSolver):
    """The exact solver under a second name, used as the subject next to the oracle."""


class SleepingSolver:
    def __init__(self, ctx):
        pass

    def solve(self):
        time.sleep(30)


class RaisingSolver:
    def __init__(self, ctx):
        pass

    def solve(self):
        raise RuntimeError("boom")


class RaisesOnFirstFileSolver:
    def __init__(self, ctx):
        self.ctx = ctx

    def solve(self):
        if any(r.name == "carrots" for p in self.ctx.processes for _, r in p.inp):
            raise RuntimeError("boom")
        return RecipeSolver(self.ctx).solve()


class UntaggedSolver:
    """Ignores the query's `[organic]` requirement by solving the untagged recipe."""

    def __init__(self, ctx):
        pass

    def solve(self):
        return RecipeSolver(RecipeParser().parse_string(RECIPE, "untagged.rf")).solve()


def row(value, goal="min cost", time_ms=100.0, found=True, timed_out=False):
    return {"success": found, "found": found, "valid": True if found else None,
            "timed_out": timed_out, "time_ms": time_ms, "goal": goal, "value": value}


MISS = {"success": False, "found": False, "valid": None, "timed_out": False}


def results_for(oracle_rows, subject_rows):
    return {
        f"f{i}.rf": {ORACLE: o, SUBJECT: s}
        for i, (o, s) in enumerate(zip(oracle_rows, subject_rows))
    }


def write(tmp_path, name, text=RECIPE):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_discover_solvers():
    names = [s.__name__ for s in bs.discover_solvers()]
    assert "RecipeSolver" in names


def test_run_benchmarks(tmp_path):
    write(tmp_path, "recipe.rf")

    results = bs.run_benchmarks(tmp_path)

    file_result = results["recipe.rf"]
    assert file_result["RecipeSolver"]["success"] is True
    assert file_result["RecipeSolver"]["valid"] is True
    assert "time_ms" in file_result["RecipeSolver"]


@pytest.mark.parametrize(
    "id_, goal, oracle, subject, expected",
    [
        ("T-001", "min cost", 10.0, 10.5, 0.05),
        ("T-002", "max x", 10.0, 9.0, 0.10),
        ("T-003a", "min cost", 0.0, 0.0, 0.0),
        ("T-003b", "min cost", 0.0, 1.0, math.inf),
    ],
)
def test_gap(id_, goal, oracle, subject, expected):
    results = results_for([row(oracle, goal)], [row(subject, goal)])
    bs.attach_gaps(results, ORACLE)
    assert results["f0.rf"][SUBJECT]["gap"] == pytest.approx(expected)
    assert "gap" not in results["f0.rf"][ORACLE]


def test_t004_find_rate():
    oracle = [row(1), row(1), row(1), row(1), MISS]
    subject = [row(1), row(1), row(1), MISS, row(1)]
    results = results_for(oracle, subject)
    bs.attach_gaps(results, ORACLE)
    assert bs.summarize(results, ORACLE)[SUBJECT]["find_rate"] == 0.75


def test_t005_invalid_plan(tmp_path):
    write(tmp_path, "tagged.rf", TAGGED_RECIPE)
    results = bs.run_benchmarks(tmp_path, solvers=[UntaggedSolver], timeout=60)
    res = results["tagged.rf"]["UntaggedSolver"]
    assert res["found"] is False
    assert res["valid"] is False
    assert "tag violation" in res["error"]


def test_t006_exception_does_not_abort(tmp_path):
    write(tmp_path, "a_carrots.rf")
    write(tmp_path, "b_tea.rf", "brew: 1 kg leaves * [cost: 1.00] -> 1 kg tea;\nmake 1 kg tea;\n")
    results = bs.run_benchmarks(tmp_path, solvers=[RaisingSolver, RaisesOnFirstFileSolver], timeout=60)
    assert set(results) == {"a_carrots.rf", "b_tea.rf"}
    for file_results in results.values():
        assert file_results["RaisingSolver"]["found"] is False
        assert file_results["RaisingSolver"]["valid"] is None
        assert "boom" in file_results["RaisingSolver"]["error"]
    assert results["a_carrots.rf"]["RaisesOnFirstFileSolver"]["found"] is False
    assert results["b_tea.rf"]["RaisesOnFirstFileSolver"]["found"] is True


def test_t007_timeout(tmp_path):
    rf = write(tmp_path, "a.rf")
    start = time.perf_counter()
    res = bs.run_with_timeout(SleepingSolver, str(rf), 1)
    assert time.perf_counter() - start < 20
    assert res["timed_out"] is True and res["found"] is False
    assert res["time_ms"] == 1000
    assert multiprocessing.active_children() == []  # the hung worker was killed

    # Timed-out oracle in a real run: excluded from gap, included in speed-up
    # with oracle_time = timeout.
    results = bs.run_benchmarks(tmp_path, oracle="SleepingSolver", timeout=1,
                                solvers=[SleepingSolver, RecipeSubject])
    subject = results["a.rf"]["RecipeSubject"]
    assert results["a.rf"]["SleepingSolver"]["timed_out"] is True
    assert subject["found"] is True and "gap" not in subject
    summary = bs.summarize(results, "SleepingSolver")["RecipeSubject"]
    assert summary["gap_files"] == 0
    assert summary["speedup_files"] == 1
    assert summary["median_speedup"] == pytest.approx(1.0 / (subject["time_ms"] / 1000))


def test_t008_speedup_filter():
    oracle = [row(1, time_ms=5000), row(1, time_ms=20000)]
    subject = [row(1, time_ms=1000), row(1, time_ms=2000)]
    summary = bs.summarize(results_for(oracle, subject), ORACLE)[SUBJECT]
    assert summary["speedup_files"] == 1
    assert summary["median_speedup"] == pytest.approx(10.0)


def test_t009_json_out(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "rf"
    data_dir.mkdir()
    write(data_dir, "a.rf")
    out = tmp_path / "out.json"
    monkeypatch.setattr(bs, "discover_solvers", lambda: [RecipeSolver, RecipeSubject])
    monkeypatch.setattr(sys, "argv", ["benchmark_solvers.py", str(data_dir), "--oracle", "exact",
                                      "--timeout", "60", "--json-out", str(out)])

    bs.main()

    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["oracle"] == "RecipeSolver"
    assert data["timeout"] == 60
    file_row = data["files"]["a.rf"]["RecipeSubject"]
    assert file_row["found"] is True and file_row["valid"] is True
    assert file_row["gap"] == 0.0
    summary = data["summary"]["RecipeSubject"]
    for key in ("median_gap", "max_gap", "find_rate", "median_speedup", "validity"):
        assert key in summary
    assert summary["median_gap"] == 0.0 and summary["max_gap"] == 0.0
    assert summary["find_rate"] == 1.0
    assert summary["validity"] == 1.0
    printed = capsys.readouterr().out
    assert "Details vs oracle RecipeSolver" in printed
    assert "Summary vs oracle RecipeSolver" in printed


def test_t010_back_compat(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["benchmark_solvers.py", "--dir", str(FIXTURES)])

    bs.main()

    lines = capsys.readouterr().out.splitlines()
    solvers = [s.__name__ for s in bs.discover_solvers()]
    header = f"{'File':<30} | " + " | ".join(f"{s:<15}" for s in solvers)
    assert header in lines
    names = sorted(f.name for f in FIXTURES.glob("*.rf"))
    rows = [line for line in lines if line.split(" ")[0] in names]
    assert len(rows) == len(names)
    for line in rows:
        cells = [c.strip() for c in line.split("|")[1:] if c.strip()]
        assert len(cells) == len(solvers)
        for cell in cells:
            assert cell in ("FAIL", "TIMEOUT") or float(cell) >= 0
    assert not any("oracle" in line.lower() or "gap" in line.lower() for line in lines)


def test_t011_exact_vs_itself_end_to_end(tmp_path):
    write(tmp_path, "a.rf")
    write(tmp_path, "b.rf", PREP + "[max cost] make 450 g chopped_carrots;\n")
    oracle = bs.resolve_solver_name("exact", bs.discover_solvers())

    results = bs.run_benchmarks(tmp_path, oracle=oracle, timeout=60,
                                solvers=[RecipeSolver, RecipeSubject])

    for file_results in results.values():
        assert file_results["RecipeSubject"]["gap"] == 0.0
    assert results["b.rf"]["RecipeSubject"]["goal"] == "max cost"
    summary = bs.summarize(results, oracle)["RecipeSubject"]
    assert summary["median_gap"] == 0.0 and summary["max_gap"] == 0.0
    assert summary["find_rate"] == 1.0
    assert summary["validity"] == 1.0


@pytest.mark.parametrize("argv", [["DIR"], ["--dir", "DIR"]])
def test_dir_positional_or_flag(tmp_path, monkeypatch, capsys, argv):
    write(tmp_path, "a.rf")
    argv = [str(tmp_path) if a == "DIR" else a for a in argv]
    monkeypatch.setattr(sys, "argv", ["benchmark_solvers.py", *argv])
    bs.main()
    assert "a.rf" in capsys.readouterr().out


def test_oracle_alias_resolves():
    assert bs.resolve_solver_name("exact", bs.discover_solvers()) == "RecipeSolver"
    with pytest.raises(ValueError):
        bs.resolve_solver_name("nope", bs.discover_solvers())
