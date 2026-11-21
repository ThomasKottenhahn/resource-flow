"""Ticket 15-15: local search acceptance against the exact solver (ADR-0010).

T-001 to T-004 run in the normal suite. T-005 to T-010 are measured on the full
benchmark set (see `.scratch/15-variations/acceptance.md`); the `slow` smoke
test below repeats a small slice of it.
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow import validation
from resource_flow.cli import main
from resource_flow.models import AggregateGoal
from resource_flow.parser import RecipeParser
from resource_flow.solvers import LocalSearchSolver, RecipeSolver
from resource_flow.visualization import Visualizer

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.rf")) + [ROOT / "examples" / "11_restaurant_modules" / "main.rf"]
EXAMPLE_IDS = [p.parent.name if p.name == "main.rf" else p.stem for p in EXAMPLES]
PROTOTYPES = ROOT / "docs" / "prototypes" / "variations"

sys.path.append(str(ROOT / "scripts"))

import benchmark_solvers as bench  # noqa: E402
import generate_benchmark_dags as gen  # noqa: E402


def solve(solver_cls, path: Path):
    ctx = RecipeParser().parse_file(str(path))
    solver = solver_cls(ctx)
    return ctx, solver, solver.solve()


def primary_value(ctx, dag) -> float:
    """The first `min`/`max` goal's metric, else cost (as the benchmark scores it)."""
    goal = next((g for g in ctx.query.goals if isinstance(g, AggregateGoal)), None)
    return dag.calculate_metric(goal.tag if goal else "cost")


def plan_json(path: Path) -> str:
    _, solver, dag = solve(LocalSearchSolver, path)
    return Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query).generate_json()


@pytest.mark.parametrize("path", EXAMPLES, ids=[f"T-001-{i}" for i in EXAMPLE_IDS])
def test_t001_local_plans_are_valid_on_every_example(path):
    ctx, _, dag = solve(LocalSearchSolver, path)
    assert validation.validate(dag, ctx.query, ctx.intersect_tags, ctx.propagation) == []


@pytest.mark.parametrize("path", EXAMPLES, ids=[f"T-002-{i}" for i in EXAMPLE_IDS])
def test_t002_local_matches_the_exact_primary_goal_on_every_example(path):
    exact_ctx, _, exact = solve(RecipeSolver, path)
    local_ctx, _, local = solve(LocalSearchSolver, path)
    assert primary_value(local_ctx, local) == pytest.approx(primary_value(exact_ctx, exact))


@pytest.mark.parametrize(
    "rf, product, golden",
    [
        pytest.param("bakery.rf", "10 bun [organic]", "bakery-variants.json", id="T-003-bakery"),
        pytest.param("chilli.rf", "2600 g chilli", "chilli-variants.json", id="T-003-chilli"),
    ],
)
def test_t003_prototype_variants_under_local_match_the_golden_json(capsys, rf, product, golden):
    with patch("sys.argv", ["rflow", str(PROTOTYPES / rf), "--variants", product, "--solver", "local", "--json"]):
        main()
    expected = json.loads((PROTOTYPES / golden).read_text(encoding="utf-8"))
    expected = {k: v for k, v in expected.items() if not k.startswith("_")}
    assert capsys.readouterr().out.strip() == json.dumps(expected, indent=2, ensure_ascii=False)


@pytest.mark.parametrize("path", EXAMPLES, ids=[f"T-004-{i}" for i in EXAMPLE_IDS])
def test_t004_local_is_deterministic_on_every_example(path):
    assert plan_json(path) == plan_json(path)


# --- Benchmark smoke (T-005 to T-010 run in full from acceptance.md) ---------------------------

SMOKE_TIMEOUT = 120


@pytest.mark.slow
@pytest.mark.parametrize("slots", [0, 2, 4], ids=lambda s: f"slots-{s}")
def test_benchmark_smoke_local_is_valid_and_within_20_percent(tmp_path, slots):
    gen.main(["--nodes", "20", "--density", "0.3", "--files", "1", "--seed", "1",
              "--slots", str(slots), "--intersect-ratio", "0.5", "--out", str(tmp_path)])
    (rf,) = tmp_path.glob("*.rf")

    exact = bench.run_with_timeout(RecipeSolver, str(rf), SMOKE_TIMEOUT)
    local = bench.run_with_timeout(LocalSearchSolver, str(rf), SMOKE_TIMEOUT)

    assert exact["found"], exact.get("error")
    assert local["found"] and local["valid"], local.get("error")
    op = exact["goal"].split()[0]
    assert bench.compute_gap(op, local["value"], exact["value"]) <= 0.20
