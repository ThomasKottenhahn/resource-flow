import json
from pathlib import Path

import pytest

from resource_flow.models import BasicResourceDef, Process, Query, Quantity, RelationalGoal, Resource
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver
from resource_flow.solvers import common

FIXTURES = Path(__file__).parent / "fixtures"
RF_FILES = sorted(FIXTURES.glob("*.rf"))


def _solver(path: Path) -> RecipeSolver:
    return RecipeSolver(RecipeParser().parse_file(str(path)))


def _scaled(solver: RecipeSolver) -> list[common.ScaledCandidate]:
    topologies, _, _ = solver._find_candidate_topologies()
    out = []
    for procs, basic_reqs in topologies:
        dag, scales, demands, surplus = common.scale_topology(solver._solve_context(), procs, basic_reqs)
        out.append((dag, procs, basic_reqs, scales, demands, surplus))
    return out


def _split_goals(solver: RecipeSolver) -> tuple[list, list]:
    rel = [g for g in solver.query.goals if isinstance(g, RelationalGoal)]
    agg = [g for g in solver.query.goals if not isinstance(g, RelationalGoal)]
    return rel, agg


def _q(q: Quantity) -> dict:
    return {"value": q.val, "unit": q.unit}


def test_t001_scale_topology_matches_solver_attributes():
    solver = _solver(FIXTURES / "05_artisan_bread.rf")
    dag = solver.solve()
    dag2, scales, demands, surplus = common.scale_topology(
        solver._solve_context(), solver.processes_in_dag, solver.basic_requirements
    )
    assert scales == dag.process_scales
    assert demands == solver.final_demands
    assert surplus == solver.final_surplus
    assert dag2.calculate_metric("cost") == dag.calculate_metric("cost")


def test_t002_evaluate_candidates_goal_cascade_matches_solve():
    ctx = RecipeParser().parse_file(str(FIXTURES / "09_gourmet_banquet.rf"))
    query = Query(ctx.query.query, goals=["cheapest", "fastest"], tools=ctx.query.tools)
    solver = RecipeSolver(ctx.processes, query, ctx.defs)
    dag = solver.solve()

    rel, agg = _split_goals(solver)
    assert rel == [] and len(agg) == 2
    valid, closest = common.evaluate_candidates(_scaled(solver), rel, agg)
    assert closest is None
    valid.sort(key=lambda c: (c["scores"], c["tie_breaker"]))
    best = valid[0]
    assert best["processes"] == solver.processes_in_dag
    assert len(best["scores"]) == 2
    assert best["scores"] == tuple(g.evaluate(dag) for g in agg)


@pytest.mark.parametrize("rf_file", RF_FILES, ids=lambda p: f"T-003-{p.name}")
def test_t003_scale_topology_reproduces_golden_json(rf_file):
    # Built the same way as tests/test_fixtures.py, which produced the golden JSON.
    ctx = RecipeParser().parse_file(str(rf_file))
    solver = RecipeSolver(ctx.processes, ctx.query)
    solver.solve()
    dag, _, demands, surplus = common.scale_topology(
        solver._solve_context(), solver.processes_in_dag, solver.basic_requirements
    )
    actual = {
        "process_scales": dict(sorted((p, float(s)) for p, s in dag.process_scales.items())),
        "final_demands": dict(sorted((r, _q(q)) for r, q in demands.items())),
        "final_surplus": dict(sorted((r, _q(q)) for r, q in surplus.items())),
    }
    expected = json.loads(rf_file.with_suffix(".json").read_text(encoding="utf-8"))
    assert actual == expected


def test_t004_closest_info_error_message(tmp_path):
    f = tmp_path / "bake.rf"
    f.write_text(
        "bake [time: 60 min]: 100 g dough -> 100 g bread;\n"
        "base: 100 g flour * -> 100 g dough;\n"
        "[time <= 45 min] make 100 g bread;\n",
        encoding="utf-8",
    )
    solver = _solver(f)
    rel, _ = _split_goals(solver)
    valid, closest = common.evaluate_candidates(_scaled(solver), rel, [])
    assert valid == []
    g, val = closest
    assert str(g) == "time <= 45.0 min"
    assert val == 60.0
    with pytest.raises(ValueError, match=r"No solution found for time <= 45\.0 min\. Closest solution found: time = 60\.0"):
        solver.solve()


def test_t005_discrete_batch_surplus():
    pack = Resource("pack", basic=True, tags={"discrete"})
    final_a = Resource("final_a")
    proc = Process("process_a", {(Quantity(1.1, "piece"), pack)}, {(Quantity(1, "piece"), final_a)})
    solver = RecipeSolver({proc}, Query({(Quantity(1, "piece"), final_a)}))
    solver.solve()
    _, _, demands, surplus = common.scale_topology(
        solver._solve_context(), solver.processes_in_dag, solver.basic_requirements
    )
    assert demands["pack"] == Quantity(2.0, "piece")
    assert surplus["pack"].val == pytest.approx(0.9)


def test_t005_discrete_custom_batch_size_from_def():
    flour = Resource("Flour", basic=True, tags={"discrete"})
    flour_def = BasicResourceDef(flour, Quantity(200, "g"), supplier="Farm")
    final = Resource("final")
    cook = Process("cook", {(Quantity(300, "g"), flour)}, {(Quantity(1, "piece"), final)})
    solver = RecipeSolver({cook}, Query({(Quantity(1, "piece"), final)}), defs=[flour_def])
    solver.solve()
    _, _, demands, surplus = common.scale_topology(
        solver._solve_context(), solver.processes_in_dag, solver.basic_requirements
    )
    assert demands["Flour"] == Quantity(400.0, "g")
    assert surplus["Flour"] == Quantity(100.0, "g")
    assert demands == solver.final_demands
    assert surplus == solver.final_surplus


def test_t006_cheapest_supplier_chosen(tmp_path):
    f = tmp_path / "suppliers.rf"
    f.write_text(
        "def 1 kg Flour [cost: 10.00] at ExpensiveFarm;\n"
        "def 1 kg Flour [cost: 5.00] at CheapFarm;\n"
        "make_dough: 1 kg Flour -> 1 kg Dough;\n"
        "[cheapest] make 1 kg Dough;\n",
        encoding="utf-8",
    )
    solver = _solver(f)
    rel, agg = _split_goals(solver)
    valid, _ = common.evaluate_candidates(_scaled(solver), rel, agg)
    valid.sort(key=lambda c: (c["scores"], c["tie_breaker"]))

    sources = [
        next(e.source for e in c["dag"].edges if e.resource.name == "Flour" and e.target is None)
        for c in valid
    ]
    assert sources == ["CheapFarm", "ExpensiveFarm"]

    dag = solver.solve()
    edge = next(e for e in dag.edges if e.resource.name == "Flour" and e.target is None)
    assert edge.source == "CheapFarm"


def test_t007_determinism():
    path = FIXTURES / "09_gourmet_banquet.rf"
    runs = []
    for _ in range(2):
        s = _solver(path)
        dag = s.solve()
        runs.append(([p.name for p in s.processes_in_dag], dag.process_scales))
    assert runs[0] == runs[1]


def test_t008_wrappers_return_common_results():
    solver = _solver(FIXTURES / "09_gourmet_banquet.rf")
    scaled = _scaled(solver)
    assert len(scaled) > 1

    for dag, procs, reqs, scales, demands, surplus in scaled:
        w_dag, w_scales, w_demands, w_surplus = solver._scale_topology(procs, reqs)
        assert (w_scales, w_demands, w_surplus) == (scales, demands, surplus)
        assert w_dag.process_scales == dag.process_scales

    rel, agg = _split_goals(solver)
    wrapped_valid, wrapped_closest = solver._evaluate_dags(scaled, rel, agg)
    direct_valid, direct_closest = common.evaluate_candidates(scaled, rel, agg)
    assert wrapped_closest == direct_closest
    assert [(c["scores"], c["tie_breaker"]) for c in wrapped_valid] == [
        (c["scores"], c["tie_breaker"]) for c in direct_valid
    ]
