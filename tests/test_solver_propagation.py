"""Ticket 15-07: generate-then-validate in the exact solver (propagation, matching, tag errors).

Variant-specific rows (bakery, chilli, slots) live in test_solver_variations.py.
"""

import pytest

from resource_flow.dag import QUERY_TARGET
from resource_flow.models import Process
from resource_flow.parser import RecipeParser
from resource_flow.solvers.recipe.recipe_solver import RecipeSolver

STIR_FRY = """
thaw: 300 g vegetables * [frozen] -> 300 g vegetables;
chop: 300 g vegetables [!frozen] -> 280 g vegetables [chopped];
stir_fry: 280 g vegetables [chopped], 15 ml oil * -> 280 g stir_fry;
make 280 g stir_fry;
"""

STIR_FRY_MIGRATED = STIR_FRY.replace("-> 300 g vegetables;", "-> 300 g vegetables [!frozen];")


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src):
    return parser.parse_string(src, "entry.rf")


def solve(parser, src):
    return RecipeSolver(parse(parser, src)).solve()


def names(dag):
    return [p.name for p in dag.processes]


def feeds(dag):
    """(source, target, resource) of every process-to-process or process-to-query edge."""
    return {
        (e.source.name, e.target.name if isinstance(e.target, Process) else e.target, e.resource.name)
        for e in dag.edges
        if isinstance(e.source, Process)
    }


def query_tags(dag, resource):
    return set().union(*(e.tags for e in dag.edges if e.target == QUERY_TARGET and e.resource.name == resource))


def candidate_process_names(solver):
    topologies, _, _ = solver._find_candidate_topologies()
    return {p.name for procs, _ in topologies for p in procs}


# --- T-002 legacy constructor ------------------------------------------------

def test_t002_legacy_constructor_propagation_off_matches_context(parser):
    ctx_off = parse(parser, "propagation off;\n" + STIR_FRY)
    via_ctx = RecipeSolver(ctx_off)
    dag_ctx = via_ctx.solve()

    ctx = parse(parser, STIR_FRY)
    legacy = RecipeSolver(ctx.processes, ctx.query, ctx.defs, propagation=False)
    dag_legacy = legacy.solve()

    assert names(dag_legacy) == names(dag_ctx)
    assert dag_legacy.process_scales == dag_ctx.process_scales
    assert legacy.final_demands == via_ctx.final_demands
    assert feeds(dag_legacy) == feeds(dag_ctx)
    # The default stays propagation on, which breaks this unmigrated recipe (T-008).
    with pytest.raises(ValueError, match="No solution found"):
        RecipeSolver(ctx.processes, ctx.query, ctx.defs).solve()


BUTTER_CHOICE = """
def 1 kg flour [organic, cost: 2];
def 250 g butter [cost: 1] at Lidl;
def 250 g butter [organic, cost: 3] at Biomarkt;
knead: 500 g flour, 250 g butter -> 750 g dough;
[cheapest] make 750 g dough [organic];
"""


@pytest.mark.parametrize("intersect, organic_butter", [(frozenset(), False), (frozenset({"organic"}), True)])
def test_t002_legacy_constructor_takes_intersect_tags(parser, intersect, organic_butter):
    ctx = parse(parser, BUTTER_CHOICE)
    solver = RecipeSolver(ctx.processes, ctx.query, ctx.defs, intersect_tags=intersect)
    solver.solve()
    # Union: organic flour alone makes the dough organic. Intersect: the butter must be organic too.
    assert ("organic" in solver.basic_requirements["butter"].tags) is organic_butter


# --- T-003..T-005 matching -----------------------------------------------------

def test_t003_relaxed_matching_lets_positive_tags_arrive_by_propagation(parser):
    dag = solve(parser, """
def 1 kg flour [organic, cost: 2];
bake: 500 g flour -> 1 bread;
make 1 bread [organic];
""")
    assert names(dag) == ["bake"]
    assert "organic" in query_tags(dag, "bread")


def test_t004_producer_negating_a_required_tag_is_never_chosen(parser):
    ctx = parse(parser, """
def 1 kg flour [organic, cost: 2];
cheap_bake [cost: 0.10]: 500 g flour -> 1 bread [!organic];
bake [cost: 5]: 500 g flour -> 1 bread;
[cheapest] make 1 bread [organic];
""")
    solver = RecipeSolver(ctx)
    assert "cheap_bake" not in candidate_process_names(solver)
    assert names(solver.solve()) == ["bake"]


def test_t005_producer_writing_a_negated_tag_is_pruned_statically(parser):
    ctx = parse(parser, """
def 1 kg raw_veg [cost: 1];
freeze [cost: 0]: 300 g raw_veg -> 300 g vegetables [frozen];
wash [cost: 3]: 300 g raw_veg -> 300 g vegetables;
chop: 300 g vegetables [!frozen] -> 280 g pieces;
[cheapest] make 280 g pieces;
""")
    solver = RecipeSolver(ctx)
    assert "freeze" not in candidate_process_names(solver)
    assert names(solver.solve()) == ["wash", "chop"]


# --- T-007..T-009 stir-fry: override, breaking change, migration ---------------

def test_t007_propagation_off_solves_the_stir_fry_as_before(parser):
    solver = RecipeSolver(parse(parser, "propagation off;\n" + STIR_FRY))
    dag = solver.solve()
    assert names(dag) == ["thaw", "chop", "stir_fry"]
    assert dag.process_scales == {"thaw": 1.0, "chop": 1.0, "stir_fry": 1.0}
    assert {("thaw", "chop", "vegetables"), ("chop", "stir_fry", "vegetables")} <= feeds(dag)
    assert {name: str(q) for name, q in solver.final_demands.items()} == {"vegetables": "300 g", "oil": "15 ml"}


def test_t008_propagation_on_breaks_the_unmigrated_stir_fry(parser):
    with pytest.raises(ValueError) as exc:
        solve(parser, STIR_FRY)
    msg = str(exc.value)
    assert msg.startswith("No solution found")
    assert "vegetables" in msg and "frozen" in msg


def test_t009_negation_escape_hatch_solves_end_to_end(parser):
    dag = solve(parser, STIR_FRY_MIGRATED)
    assert names(dag) == ["thaw", "chop", "stir_fry"]
    # Wired as the search chose: chop (not thaw) feeds stir_fry.
    assert ("chop", "stir_fry", "vegetables") in feeds(dag)
    assert ("thaw", "stir_fry", "vegetables") not in feeds(dag)
    chopped = next(
        e for e in dag.edges
        if isinstance(e.target, Process) and e.target.name == "stir_fry" and e.resource.name == "vegetables"
    )
    assert chopped.tags == frozenset({"chopped"})


# --- T-010 invalid candidates are discarded -------------------------------------

def test_t010_cheaper_invalid_plan_loses_to_dearer_valid_plan(parser):
    solver = RecipeSolver(parse(parser, "intersect organic;\n" + BUTTER_CHOICE))
    dag = solver.solve()
    assert solver.basic_requirements["butter"].tags >= {"organic"}
    assert "organic" in query_tags(dag, "dough")


# --- T-012, T-013 tag errors ------------------------------------------------------

def test_t012_input_violation_is_reported(parser):
    with pytest.raises(ValueError) as exc:
        solve(parser, """
def 1 kg raw_veg [frozen, cost: 1];
prep: 300 g raw_veg -> 300 g vegetables;
chop: 300 g vegetables [!frozen] -> 280 g pieces;
make 280 g pieces;
""")
    assert str(exc.value) == (
        "No solution found: in the closest candidate plan, 'vegetables' entering 'chop' carries forbidden [frozen]"
    )


def test_t013_closest_candidate_has_the_fewest_violations(parser):
    # bake_a is cheaper but has two violations (x and y); bake_b has one (z).
    with pytest.raises(ValueError) as exc:
        solve(parser, """
def 1 kg raw [frozen, cost: 1];
mk_x: 100 g raw -> 100 g x;
mk_y: 100 g raw -> 100 g y;
mk_z: 100 g raw -> 100 g z;
bake_a [cost: 0]: 100 g x [!frozen], 100 g y [!frozen] -> 1 cake;
bake_b [cost: 10]: 100 g z [!frozen] -> 1 cake;
[cheapest] make 1 cake;
""")
    assert str(exc.value) == "No solution found: in the closest candidate plan, 'z' entering 'bake_b' carries forbidden [frozen]"


# --- Decision recorded in the ticket: the tools hint wins over the tag error ----

def test_tools_fallback_runs_when_no_candidate_is_tag_valid(parser):
    with pytest.raises(ValueError, match="requires additional tools: oven"):
        solve(parser, """
intersect organic;
def 1 kg flour [cost: 1];
def 1 kg organic_flour [organic, cost: 2];
plain: 500 g flour -> 1 bread;
fancy: 500 g organic_flour -> 1 bread with oven;
make 1 bread [organic];
""")


# --- Decisions recorded in the ticket's Comments ------------------------------------

def test_query_violation_with_a_forbidden_tag(parser):
    with pytest.raises(ValueError) as exc:
        solve(parser, """
def 1 kg raw [frozen, cost: 1];
bake: 500 g raw -> 1 bread;
make 1 bread [!frozen];
""")
    assert str(exc.value) == (
        "No solution found: no candidate plan gives 'bread' the tags [!frozen]. "
        "Closest candidate carries forbidden [frozen] on 'bread' (via process 'bake')"
    )


def test_query_violation_fed_by_a_supplier_has_no_via_clause(parser):
    with pytest.raises(ValueError) as exc:
        solve(parser, """
def 1 bread [cost: 1];
make 1 bread [organic];
""")
    assert str(exc.value) == (
        "No solution found: no candidate plan gives 'bread' the tags [organic]. "
        "Closest candidate is missing [organic] on 'bread'"
    )


def test_non_flag_required_tags_are_matched_strictly(parser):
    # `discrete` never propagates, so a producer that doesn't write it can't feed `[discrete]`.
    ctx = parse(parser, """
def 1 kg x [cost: 1];
cheap [cost: 0]: 100 g x -> 1 widget;
batched [cost: 5]: 100 g x -> 1 widget [discrete];
[cheapest] make 1 widget [discrete];
""")
    solver = RecipeSolver(ctx)
    assert "cheap" not in candidate_process_names(solver)
    assert names(solver.solve()) == ["batched"]


def test_reusing_a_producer_that_closes_a_cycle_is_detected(parser):
    # Pruning only: a cyclic candidate would be dropped by the topological sort anyway,
    # so this checks the private helper directly.
    solver = RecipeSolver(parse(parser, STIR_FRY_MIGRATED))
    procs = {p.name: p for p in solver.processes}
    chosen = [procs["stir_fry"], procs["chop"], procs["thaw"]]
    # thaw feeds chop by written tags, so chop feeding thaw would close a cycle.
    assert solver._closes_cycle(procs["chop"], procs["thaw"], chosen, {})
    assert not solver._closes_cycle(procs["thaw"], procs["chop"], chosen, {})
    assert not solver._closes_cycle(procs["chop"], None, chosen, {})
