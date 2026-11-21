"""Ticket 15-13: local search solver, phase 1 (greedy, lazy, memoized sub-queries)."""

import json
import sys
from pathlib import Path

import pytest

from resource_flow import validation
from resource_flow.dag import DAG
from resource_flow.parser import RecipeParser
from resource_flow.solvers import LocalSearchSolver, RecipeSolver, common
from resource_flow.solvers.local.local_search_solver import NO_SOLUTION, Metric, memo_key
from resource_flow.visualization import Visualizer

sys.path.append(str(Path(__file__).parent.parent / "scripts"))
import benchmark_solvers as bs  # noqa: E402

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"
BAKERY = (PROTOTYPES / "bakery.rf").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src):
    return parser.parse_string(src, "entry.rf")


def bakery(parser, query):
    return parser.parse_string(BAKERY + "\n" + query + "\n", str(PROTOTYPES / "bakery.rf"))


def solve(ctx):
    return LocalSearchSolver(ctx).solve()


def names(dag):
    return sorted(p.name for p in dag.processes)


def cost(dag):
    return round(dag.calculate_metric("cost"), 2)


def is_valid(dag, ctx):
    return not validation.validate(dag, ctx.query, ctx.intersect_tags, ctx.propagation)


@pytest.fixture
def computed(monkeypatch):
    """Records the memo key of every sub-query the solver actually computes."""
    keys = []
    original = LocalSearchSolver._compute_estimate

    def spy(self, req):
        keys.append(memo_key(req))
        return original(self, req)

    monkeypatch.setattr(LocalSearchSolver, "_compute_estimate", spy)
    return keys


# --- T-001 registration ---------------------------------------------------------------

def test_t001_discover_solvers_includes_local_search():
    assert LocalSearchSolver in bs.discover_solvers()


# --- T-002 interface --------------------------------------------------------------------

def test_t002_solve_returns_a_dag_the_visualizer_can_render(parser):
    ctx = bakery(parser, "make 10 bun [organic, classic_cinnamon];")
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()

    assert isinstance(dag, DAG)
    assert solver.query is ctx.query
    assert set(solver.final_demands) == {"butter", "classic_cinnamon", "flour"}
    assert "butter" in solver.final_surplus
    assert {"butter", "flour", "classic_cinnamon"} <= set(solver.basic_resources)
    viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
    plan = json.loads(viz.generate_json())
    assert sorted(step["process"] for step in plan["plan"]) == ["bake_oven", "fill", "knead"]
    assert round(plan["metrics"]["total_cost"], 2) == 8.74


# --- T-003 linear chain -----------------------------------------------------------------

CHAIN = """
def 1 kg grain [cost: 1];
mill [cost: 0.5, time: 10 min]: 1 kg grain -> 900 g flour;
mix [cost: 0.2, time: 5 min]: 900 g flour, 500 ml water * -> 1400 g dough;
bake [cost: 1, time: 30 min]: 1400 g dough -> 1 bread;
[cheapest] make 3 bread;
"""


def test_t003_linear_chain_matches_the_exact_solver(parser):
    local = solve(parse(parser, CHAIN))
    exact = RecipeSolver(parse(parser, CHAIN)).solve()

    assert names(local) == names(exact) == ["bake", "mill", "mix"]
    assert local.process_scales == exact.process_scales
    assert cost(local) == cost(exact)


# --- T-004 producer choice ----------------------------------------------------------------

def test_t004_picks_the_producer_with_the_cheaper_estimate(parser):
    src = """
def 1 kg flour [cost: 1];
knead_slow [cost: 3]: 1 kg flour -> 1 kg dough;
knead_fast [cost: 1]: 1 kg flour -> 1 kg dough;
[cheapest] make 2 kg dough;
"""
    assert names(solve(parse(parser, src))) == ["knead_fast"]


# --- T-005 basic vs produced ----------------------------------------------------------------

@pytest.mark.parametrize(
    "tomato_cost, expected",
    [
        pytest.param(2, ["cook", "plate"], id="T-005-produce-is-cheaper"),
        pytest.param(6, ["plate"], id="T-005-buy-is-cheaper"),
    ],
)
def test_t005_suppliers_compete_with_producers(parser, tomato_cost, expected):
    src = f"""
def 1 l sauce [cost: 5] at Shop;
def 1 kg tomatoes [cost: {tomato_cost}] at Market;
cook [cost: 1]: 1 kg tomatoes -> 1 l sauce;
plate: 1 l sauce -> 1 meal;
[cheapest] make 2 meal;
"""
    ctx = parse(parser, src)
    dag = solve(ctx)
    assert names(dag) == expected
    assert is_valid(dag, ctx)


# --- T-006, T-007 memoization -----------------------------------------------------------------

SHARED_DOUGH = """
def 1 kg flour [cost: 1];
knead: 1 kg flour -> 1 kg dough;
bake_bread: 500 g dough -> 1 bread;
bake_roll: 100 g dough -> 1 roll;
assemble: 1 bread, 1 roll -> 1 basket;
[cheapest] make 1 basket;
"""


def test_t006_a_shared_sub_query_is_computed_once(parser, computed):
    dag = solve(parse(parser, SHARED_DOUGH))

    assert {"bake_bread", "bake_roll"} <= set(names(dag))
    assert computed.count(("dough", frozenset(), frozenset())) == 1
    assert len(computed) == len(set(computed))


def test_t007_tags_are_part_of_the_memo_key(parser, computed):
    src = SHARED_DOUGH.replace("100 g dough ->", "100 g dough [organic] ->").replace(
        "def 1 kg flour [cost: 1];", "def 1 kg flour [cost: 1];\ndef 1 kg flour [organic, cost: 2];"
    )
    ctx = parse(parser, src)
    _, res = next(iter(ctx.query.query))
    LocalSearchSolver(ctx).estimate(res)

    assert computed.count(("dough", frozenset(), frozenset())) == 1
    assert computed.count(("dough", frozenset({"organic"}), frozenset())) == 1


# --- T-008, T-009 cycles ----------------------------------------------------------------------

CYCLE = """
loop_a: 1 kg b -> 1 kg a;
loop_b: 1 kg a -> 1 kg b;
use: 1 kg a -> 1 x;
[cheapest] make 1 x;
"""


def test_t008_the_basic_route_beats_a_cycle(parser):
    ctx = parse(parser, "def 1 kg a [cost: 5];\n" + CYCLE)
    dag = solve(ctx)
    assert names(dag) == ["use"]
    assert cost(dag) == 5.0
    assert is_valid(dag, ctx)


def test_t009_only_a_cyclic_route_fails_with_the_heuristic_message(parser):
    with pytest.raises(ValueError) as exc:
        solve(parse(parser, CYCLE))
    assert str(exc.value) == NO_SOLUTION == "No solution found by local search; try --solver exact"


# --- T-010 .. T-013 primary metric ------------------------------------------------------------

TWO_BREWS = """
def 1 l water [cost: 0.1];
brew_slow [cost: 1, time: 60 min, quality: 3, x: 6, y: 5]: 1 l water -> 1 l tea;
brew_fast [cost: 4, time: 5 min, quality: 8, x: 9, y: 2]: 1 l water -> 1 l tea;
{goal} make 1 l tea;
"""


def brews(parser, goal):
    ctx = parse(parser, TWO_BREWS.format(goal=goal))
    dag = solve(ctx)
    assert is_valid(dag, ctx)
    return names(dag)


def test_t010_fastest_picks_the_fast_producer(parser):
    assert brews(parser, "[fastest]") == ["brew_fast"]


def test_t011_max_goal_picks_the_higher_value(parser):
    assert brews(parser, "[max quality]") == ["brew_fast"]
    assert brews(parser, "[min quality]") == ["brew_slow"]


@pytest.mark.parametrize(
    "goal, expected",
    [
        pytest.param("[time <= 60 min]", ["brew_fast"], id="T-012-minimise-time"),
        pytest.param("[x >= 5]", ["brew_fast"], id="T-012-maximise-x"),
        pytest.param("[x > 5]", ["brew_fast"], id="T-012-maximise-x-strict"),
        pytest.param("[y <= 10]", ["brew_fast"], id="T-012-minimise-y"),
        pytest.param("[y == 2]", ["brew_fast"], id="T-012-minimise-y-equal"),
    ],
)
def test_t012_relational_goal_sets_the_direction(parser, goal, expected):
    # The cost default would pick brew_slow: every case here must override it.
    assert brews(parser, "[cheapest]") == ["brew_slow"]
    assert brews(parser, goal) == expected


def test_t013_any_returns_a_valid_plan(parser):
    ctx = bakery(parser, "[any] make 10 bun [organic];")
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()
    assert solver.metric == Metric("cost", maximise=False)
    assert dag.processes
    assert is_valid(dag, ctx)


# --- T-014 laziness ---------------------------------------------------------------------------

def test_t014_unreachable_resources_are_never_estimated(parser, computed):
    src = """
def 1 kg flour [cost: 1];
def 1 kg gold [cost: 1000];
knead: 1 kg flour -> 1 kg dough;
gild: 1 kg gold, 1 kg dough -> 1 kg fancy_dough;
refine: 1 kg ore * -> 1 kg gold;
[cheapest] make 1 kg dough;
"""
    solve(parse(parser, src))
    assert {name for name, _, _ in computed} == {"dough", "flour"}


# --- T-015, T-016 determinism -------------------------------------------------------------------

def test_t015_ties_go_to_the_alphabetically_first_process(parser):
    src = """
def 1 kg flour [cost: 1];
zeta_knead [cost: 1]: 1 kg flour -> 1 kg dough;
alpha_knead [cost: 1]: 1 kg flour -> 1 kg dough;
[cheapest] make 1 kg dough;
"""
    assert names(solve(parse(parser, src))) == ["alpha_knead"]


def test_t016_solving_twice_gives_identical_json(parser):
    def render():
        solver = LocalSearchSolver(bakery(parser, "[cheapest] make 10 bun [organic];"))
        dag = solver.solve()
        viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
        return viz.generate_json()

    solver = LocalSearchSolver(bakery(parser, "[cheapest] make 10 bun [organic];"))
    assert names(solver.solve()) == names(solver.solve())
    assert render() == render()


# --- T-017 validation ---------------------------------------------------------------------------

UNION_ORGANIC = """
def 1 kg grain [organic, cost: 2] at Biomarkt;
def 1 kg grain [cost: 1] at Lidl;
def 1 l water [organic, cost: 3] at Biomarkt;
def 1 l water [cost: 0.5] at Lidl;
mill: 1 kg grain, 1 l water -> 1 kg flour;
[cheapest] make 1 kg flour [organic];
"""


def test_t017_an_invalid_greedy_plan_is_never_returned(parser):
    # `organic` is a union tag here and either input could bring it in, so it
    # isn't pushed down: phase 1 buys the cheaper non-organic grain and water.
    # `max_evaluations=0` keeps phase 2 from scoring any neighbour; phase 2
    # repairs this (ticket 14, T-006).
    with pytest.raises(ValueError, match=r"^No solution found by local search; try --solver exact$"):
        LocalSearchSolver(parse(parser, UNION_ORGANIC), max_evaluations=0).solve()
    # A plan exists; the heuristic just didn't find it.
    assert cost(RecipeSolver(parse(parser, UNION_ORGANIC)).solve()) == 2.5


def test_t017_negated_union_tags_are_pushed_to_the_inputs(parser):
    src = """
def 1 kg peas [frozen, cost: 1] at Lidl;
def 1 kg peas [cost: 2] at Market;
cook: 1 kg peas -> 1 kg soup;
[cheapest] make 1 kg soup [!frozen];
"""
    ctx = parse(parser, src)
    dag = solve(ctx)
    assert cost(dag) == 2.0
    assert is_valid(dag, ctx)


# --- T-018 .. T-020 variants and expansion ------------------------------------------------------

def test_t018_bakery_classic_is_valid_at_the_catalog_price(parser):
    ctx = bakery(parser, "make 10 bun [organic, classic_cinnamon];")
    dag = solve(ctx)
    assert is_valid(dag, ctx)
    assert cost(dag) == 8.74


def test_t019_a_variant_request_only_considers_that_variant(parser, computed):
    dag = solve(bakery(parser, "make 10 bun [classic_cinnamon];"))

    variant_procs = [p for p in dag.processes if p.assignment]
    assert variant_procs
    assert all(dict(p.assignment) == {"filling": "classic_cinnamon"} for p in variant_procs)
    # Another variant's producer would pose a sub-query tagged with that variant.
    other_variants = {"cardamom", "brown_butter_cinnamon"}
    assert ("dough", frozenset({"classic_cinnamon", "filled"}), frozenset()) in computed
    assert not any(tags & other_variants for _, tags, _ in computed)


def test_t020_the_context_constructor_reuses_common_prepare(parser, monkeypatch):
    calls = []
    original = common.prepare

    def spy(ctx):
        calls.append(ctx)
        return original(ctx)

    monkeypatch.setattr(common, "prepare", spy)
    ctx = bakery(parser, "make 10 bun [organic];")
    solver = LocalSearchSolver(ctx)

    assert calls == [ctx]
    assert solver.processes
    assert not any(res.is_wildcard for p in solver.processes for _, res in p.inp)


# --- Review regressions and gaps (not test plan rows) -------------------------------------------

def test_a_cycle_cut_is_not_reused_off_the_cycle(parser):
    # Estimating c cuts the c -> pc -> d -> pd -> c loop; d itself is still makeable from c.
    src = """
def 1 kg c [cost: 5];
pc: 1 kg d -> 1 kg c;
pd: 1 kg c -> 1 kg d;
[cheapest] make 1 kg c, 1 kg d;
"""
    ctx = parse(parser, src)
    dag = solve(ctx)
    assert names(dag) == ["pd"]
    assert cost(dag) == 10.0
    assert is_valid(dag, ctx)


def test_supplier_tag_values_are_per_written_unit(parser):
    src = """
def 1 kg tea [quality: 2];
def 1 kg leaves;
brew [quality: 500]: 1 kg leaves -> 1 kg tea;
[max quality] make 1 kg tea;
"""
    dag = solve(parse(parser, src))
    assert names(dag) == ["brew"]
    assert dag.calculate_metric("quality") == 500.0


def test_one_supplier_serves_every_requirement_of_a_name(parser):
    src = """
def 1 kg flour [cost: 1];
def 1 kg flour [organic, cost: 2];
a: 1 kg flour -> 1 a;
b: 1 kg flour [organic] -> 1 b;
[cheapest] make 1 a, 1 b;
"""
    ctx = parse(parser, src)
    dag = solve(ctx)
    assert names(dag) == ["a", "b"]
    assert cost(dag) == 4.0
    assert is_valid(dag, ctx)


def test_legacy_constructor_matches_the_context_constructor(parser):
    ctx = parse(parser, CHAIN)
    legacy = LocalSearchSolver(ctx.processes, ctx.query, ctx.defs).solve()
    modern = solve(parse(parser, CHAIN))
    assert names(legacy) == names(modern)
    assert cost(legacy) == cost(modern)


def test_producer_estimates_convert_units(parser):
    # Per base unit: 2 kg of syrup for 1.50 beats 500 g for 0.50 (0.75 vs 1.00 per kg).
    src = """
def 1 kg sugar [cost: 0];
boil_big [cost: 1.5]: 1 kg sugar -> 2 kg syrup;
boil_small [cost: 0.5]: 250 g sugar -> 500 g syrup;
[cheapest] make 4 kg syrup;
"""
    dag = solve(parse(parser, src))
    assert names(dag) == ["boil_big"]
    assert cost(dag) == 3.0
