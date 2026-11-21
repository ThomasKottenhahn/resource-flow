"""Ticket 15-14: local search solver, phase 2 (hill climbing on whole plans)."""

import json
from pathlib import Path

import pytest

from resource_flow import validation
from resource_flow.parser import RecipeParser
from resource_flow.solvers import LocalSearchSolver, RecipeSolver
from resource_flow.solvers.local.local_search_solver import NO_SOLUTION, _NoPlan, memo_key
from resource_flow.visualization import Visualizer

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"
BAKERY = (PROTOTYPES / "bakery.rf").read_text(encoding="utf-8")
CHILLI = (PROTOTYPES / "chilli.rf").read_text(encoding="utf-8")
BAKERY_VARIANTS = json.loads((PROTOTYPES / "bakery-variants.json").read_text(encoding="utf-8"))
CHILLI_VARIANTS = json.loads((PROTOTYPES / "chilli-variants.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src):
    return parser.parse_string(src, "entry.rf")


def bakery(parser, query):
    return parser.parse_string(BAKERY + "\n" + query + "\n", str(PROTOTYPES / "bakery.rf"))


def chilli(parser, query):
    return parser.parse_string(CHILLI + "\n" + query + "\n", str(PROTOTYPES / "chilli.rf"))


def names(dag):
    return sorted(p.name for p in dag.processes)


def cost(dag):
    return round(dag.calculate_metric("cost"), 2)


def is_valid(dag, ctx):
    return not validation.validate(dag, ctx.query, ctx.intersect_tags, ctx.propagation)


def phase1_dag(ctx):
    """The phase 1 plan, when it is valid: phase 2 may score no neighbour."""
    return LocalSearchSolver(ctx, max_evaluations=0).solve()


def invalid_phase1_dag(ctx):
    """The phase 1 plan even when it is invalid (`solve` would refuse to return it)."""
    solver = LocalSearchSolver(ctx)
    return solver._score(solver._assemble()).dag


def supplier_of(dag, name):
    return next(e.source for e in dag.edges if e.from_supplier and e.resource.name == name)


@pytest.fixture
def scored(monkeypatch):
    """Records every plan the solver scores (the phase 1 plan first)."""
    plans = []
    original = LocalSearchSolver._score

    def spy(self, plan):
        result = original(self, plan)
        plans.append(result)
        return result

    monkeypatch.setattr(LocalSearchSolver, "_score", spy)
    return plans


@pytest.fixture
def scans(monkeypatch):
    """Counts the neighbourhood scans."""
    calls = []
    original = LocalSearchSolver._neighbours

    def spy(self, plan):
        calls.append(plan)
        return original(self, plan)

    monkeypatch.setattr(LocalSearchSolver, "_neighbours", spy)
    return calls


# --- T-001 producer swap --------------------------------------------------------------------

# Per kg, big_mixer estimates to 1.5 and hand_mix to 2, but 2 kg take a whole
# 10 kg batch of big_mixer (15) against two hand_mix runs (4).
SETUP_COST = """
def 1 kg flour [cost: 1];
big_mixer [cost: 5]: 10 kg flour -> 10 kg dough [discrete];
hand_mix [cost: 1]: 1 kg flour -> 1 kg dough [discrete];
[cheapest] make 2 kg dough;
"""


def test_t001_producer_swap_fixes_a_misleading_estimate(parser):
    assert names(phase1_dag(parse(parser, SETUP_COST))) == ["big_mixer"]

    ctx = parse(parser, SETUP_COST)
    local = LocalSearchSolver(ctx).solve()
    exact = RecipeSolver(parse(parser, SETUP_COST)).solve()

    assert names(local) == names(exact) == ["hand_mix"]
    assert cost(local) == cost(exact) == 4.0
    assert is_valid(local, ctx)


# --- T-002 supplier swap --------------------------------------------------------------------

# Per gram, Bulk (0.002) beats Corner (0.003), but 150 g cost one 2.00 bag at
# Bulk against two 0.30 bags at Corner.
TWO_PACKS = """
def 1 kg flour [cost: 2, discrete] at Bulk;
def 100 g flour [cost: 0.3, discrete] at Corner;
knead: 150 g flour -> 150 g dough;
[cheapest] make 150 g dough;
"""


def test_t002_supplier_swap_prices_the_real_quantity(parser):
    assert supplier_of(phase1_dag(parse(parser, TWO_PACKS)), "flour") == "Bulk"

    ctx = parse(parser, TWO_PACKS)
    dag = LocalSearchSolver(ctx).solve()

    assert supplier_of(dag, "flour") == "Corner"
    assert cost(dag) == 0.6 == cost(RecipeSolver(parse(parser, TWO_PACKS)).solve())


# --- T-003 shared packs -----------------------------------------------------------------------

# A 1 kg block is cheaper per gram (0.011 vs 0.012), so phase 1 buys it for
# both branches. The 320 g they share fit two 250 g packs: 6.00 instead of 11.00.
METRO_BUTTER = "def 1 kg butter [organic, cost: 11.00 €, discrete] at Metro;"


def test_t003_shared_butter_packs_across_branches(parser):
    query = METRO_BUTTER + "\n[cheapest] make 10 bun [organic, brown_butter_cinnamon];"
    assert supplier_of(phase1_dag(bakery(parser, query)), "butter") == "Metro"

    ctx = bakery(parser, query)
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()

    assert {"knead", "brown_butter"} <= {p.template_name for p in dag.processes}
    assert supplier_of(dag, "butter") == "Biomarkt"
    assert cost(dag) == 8.38 == cost(RecipeSolver(bakery(parser, query)).solve())
    # 200 g (knead) + 4 x 30 g (brown_butter) = 320 g: two 250 g packs in total.
    assert solver.final_demands["butter"].convert_to("g").val == 500
    assert is_valid(dag, ctx)


# --- T-004, T-005 slot swap -------------------------------------------------------------------

# Per gram, jalapeno (0.012) beats chipotle (0.0167), but the 30 g that salsa
# and cook need take one 1.20 pack of jalapeno against one 0.50 pack of chipotle.
SALSA = """
def 100 g jalapeno [chili_pepper, cost: 1.20, discrete] at Lidl;
def 30 g chipotle [chili_pepper, smoked, cost: 0.50, discrete] at Lidl;
def 1 kg tomatoes [cost: 2] at Lidl;
salsa: 10 g ?pepper [chili_pepper], 300 g tomatoes -> 310 g salsa;
cook: 20 g ?pepper [chili_pepper], 310 g salsa -> 1500 g chilli;
[cheapest] make 1500 g chilli;
"""


def peppers(dag):
    return sorted(dict(p.assignment).get("pepper") for p in dag.processes)


def test_t004_slot_swap_switches_every_occurrence(parser):
    assert peppers(phase1_dag(parse(parser, SALSA))) == ["jalapeno", "jalapeno"]

    ctx = parse(parser, SALSA)
    local = LocalSearchSolver(ctx).solve()
    exact = RecipeSolver(parse(parser, SALSA)).solve()

    assert peppers(local) == ["chipotle", "chipotle"]
    assert names(local) == names(exact)
    assert cost(local) == cost(exact)
    assert is_valid(local, ctx)


def test_t004_slot_swap_alone_rebinds_every_occurrence(parser):
    ctx = parse(parser, SALSA)
    solver = LocalSearchSolver(ctx)
    plan = solver._assemble()
    (decisions, suppliers), = list(solver._slot_swaps(plan))

    swapped = solver._assemble(decisions, suppliers)
    assert sorted(dict(p.assignment)["pepper"] for p in swapped.processes) == ["chipotle", "chipotle"]
    assert sorted(swapped.supplied) == ["chipotle", "tomatoes"]


# `sugar` is a nested slot: it only exists when filling = caramel_filling.
# Phase 1 picks caramel with white sugar (1.04 per 200 g against 4.00 for classic).
NESTED = """
def 1 kg brown_sugar [sugar, cost: 2];
def 1 kg white_sugar [sugar, cost: 1];
def 250 g butter [cost: 2];
def 50 g classic_cinnamon [butter_filling, cinnamon, cost: 1];
def 1 kg bun_dough [cost: 1];
caramelise: 20 g ?sugar [sugar], 30 g butter -> 50 g caramel_filling [butter_filling];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake: 1000 g dough [filled] -> 10 bun;
[cheapest] make 10 bun;
"""

SLOT_CASES = [
    pytest.param(SALSA, id="T-005-salsa"),
    pytest.param(NESTED, id="T-005-nested"),
    pytest.param(CHILLI + "\n[cheapest] make 2600 g chilli;", id="T-005-chilli"),
]


def slot_values(plan):
    values: dict[str, set[str]] = {}
    for proc in plan.processes:
        for slot, value in proc.assignment:
            values.setdefault(slot, set()).add(value)
    return values


def slot_swapped(solver, plan):
    """Every slot swap of `plan`, assembled on its own."""
    swapped = []
    for decisions, suppliers in solver._slot_swaps(plan):
        try:
            swapped.append(solver._assemble(decisions, suppliers))
        except _NoPlan:
            pass
    return swapped


@pytest.mark.parametrize("src", SLOT_CASES)
def test_t005_no_scored_plan_mixes_values_of_one_slot(parser, scored, src):
    LocalSearchSolver(parse(parser, src)).solve()

    assert len(scored) > 1
    for plan in scored:
        values = slot_values(plan.plan)
        assert all(len(v) == 1 for v in values.values()), values


@pytest.mark.parametrize("src", SLOT_CASES)
def test_t005_every_slot_swap_changes_the_slot_and_keeps_one_value(parser, src):
    solver = LocalSearchSolver(parse(parser, src))
    start = solver._assemble()
    for plan in [start, *solver._neighbours(start)]:
        swaps = slot_swapped(solver, plan)
        assert swaps
        for swapped in swaps:
            assert swapped.signature != plan.signature
            values = slot_values(swapped)
            assert all(len(v) == 1 for v in values.values()), values


def test_t005_nested_slot_swaps_rebind_across_the_nested_slot(parser):
    solver = LocalSearchSolver(parse(parser, NESTED))
    start = solver._assemble()
    assert slot_values(start) == {"filling": {"caramel_filling"}, "sugar": {"white_sugar"}}

    to_classic, to_brown = slot_swapped(solver, start)
    # No `fill<filling=classic_cinnamon,sugar=white_sugar>` exists: the sugar slot goes away.
    assert slot_values(to_classic) == {"filling": {"classic_cinnamon"}}
    assert slot_values(to_brown) == {"filling": {"caramel_filling"}, "sugar": {"brown_sugar"}}

    # Back to caramel: two expansions fit, and the estimate prefers white sugar.
    (back,) = slot_swapped(solver, to_classic)
    assert slot_values(back) == {"filling": {"caramel_filling"}, "sugar": {"white_sugar"}}


# --- T-006 .. T-008 infeasible starts and validity --------------------------------------------

# Either input of `mill` could bring the union tag `organic` in, so phase 1
# doesn't push it down and buys the cheaper non-organic grain and water.
WATER = """
def 1 l water [organic, cost: 3] at Biomarkt;
def 1 l water [cost: 0.5] at Lidl;
"""

UNION_ORGANIC = WATER + """
def 1 kg grain [organic, cost: 2] at Biomarkt;
def 1 kg grain [cost: 1] at Lidl;
mill: 1 kg grain, 1 l water -> 1 kg flour;
[cheapest] make 1 kg flour [organic];
"""


def test_t006_an_invalid_phase1_plan_is_repaired(parser):
    ctx = parse(parser, UNION_ORGANIC)
    assert not is_valid(invalid_phase1_dag(ctx), ctx)

    dag = LocalSearchSolver(ctx).solve()
    assert is_valid(dag, ctx)
    assert supplier_of(dag, "grain") == "Biomarkt"
    assert cost(dag) == 2.5


TWO_UNION_ORGANIC = WATER + """
def 1 kg grain [organic, cost: 2] at Biomarkt;
def 1 kg grain [cost: 1] at Lidl;
def 1 kg milk [organic, cost: 3] at Biomarkt;
def 1 kg milk [cost: 1] at Lidl;
def 1 kg salt [organic, cost: 3] at Biomarkt;
def 1 kg salt [cost: 0.5] at Lidl;
mill: 1 kg grain, 1 l water -> 1 kg flour;
churn: 1 kg milk, 1 kg salt -> 1 kg butter;
[cheapest] make 1 kg flour [organic], 1 kg butter [organic];
"""


def test_t007_violations_never_increase_until_zero(parser):
    ctx = parse(parser, TWO_UNION_ORGANIC)
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()

    violations = [score[0] for score in solver.trajectory]
    assert violations[0] == 2
    assert violations[-1] == 0
    assert violations == sorted(violations, reverse=True)
    assert is_valid(dag, ctx)
    assert cost(dag) == 6.0


# Union organic again, but here the per-gram estimate prefers the organic bulk
# bag: the valid start has a cheaper, non-organic neighbour (Lidl, 2.5 vs 10.5).
CHEAPER_INVALID = WATER + """
def 10 kg grain [organic, cost: 10, discrete] at Biomarkt;
def 1 kg grain [cost: 2] at Lidl;
mill: 1 kg grain, 1 l water -> 1 kg flour;
[cheapest] make 1 kg flour [organic];
"""


def test_t008_a_cheaper_invalid_neighbour_is_never_accepted(parser, scored):
    ctx = parse(parser, CHEAPER_INVALID)
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()

    cheaper_invalid = [p for p in scored if not p.valid and cost(p.dag) < 10]
    assert cheaper_invalid, "the cheaper invalid neighbour must have been scored"
    assert solver.trajectory == [scored[0].score]
    assert is_valid(dag, ctx)
    assert supplier_of(dag, "grain") == "Biomarkt"
    assert cost(dag) == 10.5


# --- T-009 .. T-012 stopping and failure -------------------------------------------------------

def test_t009_an_optimal_start_stops_after_one_scan(parser, scans):
    src = """
def 1 kg flour [cost: 1];
knead_slow [cost: 3]: 1 kg flour -> 1 kg dough;
knead_fast [cost: 1]: 1 kg flour -> 1 kg dough;
[cheapest] make 2 kg dough;
"""
    solver = LocalSearchSolver(parse(parser, src))
    dag = solver.solve()

    assert names(dag) == ["knead_fast"]
    assert len(scans) == 1
    assert solver.evaluations == 1
    assert len(solver.trajectory) == 1


# Phase 1 picks big_mixer (1.5 per kg, 15 for 2 kg). The first scan tries
# mix_a .. mix_g in name order; mix_f (4) is the best but comes sixth.
MANY_MIXERS = """
def 1 kg flour [cost: 1];
big_mixer [cost: 5]: 10 kg flour -> 10 kg dough [discrete];
mix_a [cost: 3]: 1 kg flour -> 1 kg dough [discrete];
mix_b [cost: 2]: 1 kg flour -> 1 kg dough [discrete];
mix_c [cost: 2.5]: 1 kg flour -> 1 kg dough [discrete];
mix_d [cost: 4]: 1 kg flour -> 1 kg dough [discrete];
mix_e [cost: 3.5]: 1 kg flour -> 1 kg dough [discrete];
mix_f [cost: 1]: 1 kg flour -> 1 kg dough [discrete];
mix_g [cost: 1.2]: 1 kg flour -> 1 kg dough [discrete];
[cheapest] make 2 kg dough;
"""


def test_t010_the_cap_warns_and_returns_the_best_valid_plan_seen(parser, scored, capsys):
    ctx = parse(parser, MANY_MIXERS)
    solver = LocalSearchSolver(ctx, max_evaluations=5)
    dag = solver.solve()

    assert "local search stopped after 5 evaluations" in capsys.readouterr().err
    assert solver.evaluations == 5
    assert [names(p.dag) for p in scored] == [["big_mixer"], ["mix_a"], ["mix_b"], ["mix_c"], ["mix_d"], ["mix_e"]]
    best = min((p for p in scored if p.valid), key=lambda p: p.score)
    assert dag is best.dag
    assert names(dag) == ["mix_b"]
    assert cost(dag) == 6.0
    assert is_valid(dag, ctx)

    # Uncapped, the search goes on to the best producer.
    assert names(LocalSearchSolver(parse(parser, MANY_MIXERS)).solve()) == ["mix_f"]


def test_t010_the_default_cap_is_10000_with_the_spec_warning(parser, capsys):
    solver = LocalSearchSolver(parse(parser, MANY_MIXERS))
    assert solver.max_evaluations == 10_000

    # Start the climb as if 10,000 neighbours had been scored already.
    start = solver._score(solver._assemble())
    solver.evaluations = 10_000
    assert solver._hill_climb(start) is start
    assert capsys.readouterr().err == "local search stopped after 10000 evaluations\n"


# Lidl is the phase 1 pick; Aldi, the first neighbour, isn't organic either.
THREE_GRAINS = WATER + """
def 1 kg grain [organic, cost: 2] at Biomarkt;
def 1 kg grain [cost: 1.5] at Aldi;
def 1 kg grain [cost: 1] at Lidl;
mill: 1 kg grain, 1 l water -> 1 kg flour;
[cheapest] make 1 kg flour [organic];
"""


def test_t011_the_cap_without_a_valid_plan_fails(parser, capsys):
    with pytest.raises(ValueError) as exc:
        LocalSearchSolver(parse(parser, THREE_GRAINS), max_evaluations=1).solve()
    assert str(exc.value) == NO_SOLUTION
    assert "local search stopped after 1 evaluation\n" in capsys.readouterr().err

    # One more evaluation reaches the organic grain.
    dag = LocalSearchSolver(parse(parser, THREE_GRAINS), max_evaluations=2).solve()
    assert supplier_of(dag, "grain") == "Biomarkt"


def test_t012_no_valid_plan_gives_the_heuristic_message(parser):
    src = """
def 1 kg grain [cost: 1] at Lidl;
def 1 kg grain [cost: 1.5] at Aldi;
mill: 1 kg grain -> 1 kg flour;
[cheapest] make 1 kg flour [organic];
"""
    with pytest.raises(ValueError) as local:
        LocalSearchSolver(parse(parser, src)).solve()
    assert str(local.value) == "No solution found by local search; try --solver exact"

    with pytest.raises(ValueError) as exact:
        RecipeSolver(parse(parser, src)).solve()
    assert str(exact.value) != str(local.value)


# --- T-013 .. T-015 goals ------------------------------------------------------------------------

def test_t013_relational_goal_and_tags_are_respected(parser):
    ctx = bakery(parser, "[time <= 60 min] make 10 bun [organic];")
    dag = LocalSearchSolver(ctx).solve()

    assert {p.template_name for p in dag.processes} == {"knead", "fill", "bake_convection"}
    assert {dict(p.assignment).get("filling") for p in dag.processes if p.assignment} == {"classic_cinnamon"}
    assert dag.calculate_metric("time", unit="min") == 55
    assert is_valid(dag, ctx)


def test_t014_the_goal_cascade_breaks_cost_ties_by_time(parser):
    # Equally cheap; phase 1 ranks by cost alone, so the tie goes to `boil` by name.
    src = """
def 1 l water [cost: 0.1];
boil [cost: 1, time: 60 min]: 1 l water -> 1 l tea;
steep [cost: 1, time: 5 min]: 1 l water -> 1 l tea;
[cheapest, fastest] make 1 l tea;
"""
    assert names(phase1_dag(parse(parser, src))) == ["boil"]
    assert names(LocalSearchSolver(parse(parser, src)).solve()) == ["steep"]
    assert names(RecipeSolver(parse(parser, src)).solve()) == ["steep"]


def test_t015_any_skips_phase2(parser, scans):
    ctx = bakery(parser, "[any] make 10 bun [organic];")
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()

    assert scans == []
    assert solver.evaluations == 0
    assert is_valid(dag, ctx)


# --- T-016 determinism -----------------------------------------------------------------------------

def plan_json(ctx):
    solver = LocalSearchSolver(ctx)
    dag = solver.solve()
    viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
    return viz.generate_json()


def test_t016_identical_json_twice_and_with_shuffled_processes(parser):
    query = "[cheapest] make 10 bun [organic];"
    lines = BAKERY.splitlines()
    process_lines = [i for i, line in enumerate(lines) if "->" in line]
    shuffled = list(lines)
    for i, j in zip(process_lines, reversed(process_lines)):
        shuffled[i] = lines[j]
    assert shuffled != lines

    first = plan_json(bakery(parser, query))
    assert plan_json(bakery(parser, query)) == first
    reordered = parser.parse_string("\n".join(shuffled) + "\n" + query + "\n", str(PROTOTYPES / "bakery.rf"))
    assert plan_json(reordered) == first


# --- T-017, T-018 golden prototypes ------------------------------------------------------------------

def priced(ctx, solver_cls):
    solver = solver_cls(ctx)
    dag = solver.solve()
    viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
    metrics = viz.get_metrics(time_unit="min")
    return round(float(metrics["total_cost"]), 2), round(float(metrics["total_time"]), 2)


def golden_cases(variants_doc, goals=("cheapest", "fastest")):
    for row in variants_doc["variants"]:
        values = [choice["variant"] for choice in row["choices"].values()]
        for goal in goals:
            yield pytest.param(
                values, goal, (row[goal]["cost"], row[goal]["time"]), id=f"{goal}-{'-'.join(values)}"
            )


@pytest.mark.parametrize("values, goal, expected", list(golden_cases(BAKERY_VARIANTS)))
def test_t017_golden_bakery_matches_exact(parser, values, goal, expected):
    query = f"[{goal}] make 10 bun [organic, {', '.join(values)}];"
    assert priced(bakery(parser, query), LocalSearchSolver) == expected
    assert priced(bakery(parser, query), RecipeSolver) == expected


@pytest.mark.parametrize("values, goal, expected", list(golden_cases(CHILLI_VARIANTS)))
def test_t018_golden_chilli_matches_exact(parser, values, goal, expected):
    query = f"[{goal}] make 2600 g chilli [{', '.join(values)}];"
    assert priced(chilli(parser, query), LocalSearchSolver) == expected
    assert priced(chilli(parser, query), RecipeSolver) == expected


def test_t017_t018_cover_every_golden_number():
    assert len(list(golden_cases(BAKERY_VARIANTS))) == 4
    assert len(list(golden_cases(CHILLI_VARIANTS))) == 8


# --- T-019 re-derivation ----------------------------------------------------------------------------

# Like SETUP_COST, but the per-unit loser needs rye instead of flour.
NEW_INPUT = """
def 1 kg flour [cost: 1];
def 1 kg rye [cost: 1] at Mill;
def 100 g rye [cost: 0.5] at Corner;
big_mixer [cost: 5]: 10 kg flour -> 10 kg dough [discrete];
rye_mix [cost: 1]: 1 kg rye -> 1 kg dough [discrete];
[cheapest] make 2 kg dough;
"""


def test_t019_a_producer_swap_rederives_new_inputs_and_drops_old_ones(parser):
    solver = LocalSearchSolver(parse(parser, NEW_INPUT))
    plan = solver._assemble()
    assert [p.name for p in plan.processes] == ["big_mixer"]
    assert "flour" in plan.basic_reqs

    swapped = next(n for n in solver._neighbours(plan) if [p.name for p in n.processes] == ["rye_mix"])
    rye = next(res for res in swapped.requirements.values() if res.name == "rye")
    _, estimated = solver.estimate(rye)

    assert swapped.decisions[memo_key(rye)] is None  # bought
    assert swapped.basic_reqs["rye"] == estimated.supplier
    assert solver._supplier_name(swapped.basic_reqs["rye"]) == "Mill"
    assert "flour" not in swapped.basic_reqs
    assert not any(res.name == "flour" for res in swapped.requirements.values())

    dag = LocalSearchSolver(parse(parser, NEW_INPUT)).solve()
    assert names(dag) == ["rye_mix"]
    assert cost(dag) == 4.0
