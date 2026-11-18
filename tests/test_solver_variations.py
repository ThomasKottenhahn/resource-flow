"""Ticket 15-07: the exact solver on expanded variants (prototypes, slots, tag errors, prepare)."""

import re
from pathlib import Path

import pytest

from resource_flow.dag import QUERY_TARGET
from resource_flow.parser import RecipeParser
from resource_flow.solvers import common
from resource_flow.solvers.recipe.recipe_solver import RecipeSolver

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"
BAKERY = (PROTOTYPES / "bakery.rf").read_text(encoding="utf-8")
CHILLI = (PROTOTYPES / "chilli.rf").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src, path="entry.rf"):
    return parser.parse_string(src, path)


def bakery(parser, query, src=BAKERY):
    return parse(parser, src + "\n" + query + "\n", str(PROTOTYPES / "bakery.rf"))


def solve(ctx):
    return RecipeSolver(ctx).solve()


def cost_time(dag):
    return round(dag.calculate_metric("cost"), 2), round(dag.calculate_metric("time", "min"), 2)


def assignments(dag):
    """Slot -> variant over every process in the plan."""
    found = {}
    for p in dag.processes:
        for slot, value in p.assignment:
            found.setdefault(slot, set()).add(value)
    return found


def templates(dag):
    return sorted(p.template_name for p in dag.processes)


def query_tags(dag, resource):
    return set().union(*(e.tags for e in dag.edges if e.target == QUERY_TARGET and e.resource.name == resource))


# --- T-001 prepare ---------------------------------------------------------------

def test_t001_prepare_expands_once_and_reports_warnings(parser, capsys):
    ctx = bakery(parser, "def 1 l liquid_filling [butter_filling, cost: 1];\nmake 10 bun;")
    prepared = common.prepare(ctx)

    assert not any(res.is_wildcard for p in prepared.processes for _, res in p.inp)
    assert len(prepared.expansion.catalog["bun"]) == 3
    assert prepared.query is ctx.query and prepared.defs == ctx.defs
    assert prepared.intersect_tags == frozenset({"organic"}) and prepared.propagation is True
    assert "fill: ?filling cannot bind 'liquid_filling'" in capsys.readouterr().err


def test_t001_solver_expands_once_and_reports_warnings(parser, capsys, monkeypatch):
    calls = []
    original = common.variants.expand

    def counting_expand(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(common.variants, "expand", counting_expand)
    ctx = bakery(parser, "def 1 l liquid_filling [butter_filling, cost: 1];\n[cheapest] make 10 bun;")
    solver = RecipeSolver(ctx)
    solver.solve()
    solver.solve()

    assert len(calls) == 1
    assert not any(res.is_wildcard for p in solver.processes for _, res in p.inp)
    assert "fill: ?filling cannot bind 'liquid_filling'" in capsys.readouterr().err


# --- T-006 strict variants -------------------------------------------------------

def test_t006_variant_tags_do_not_widen_the_search(parser, monkeypatch):
    seen = []
    original = RecipeSolver._find_candidate_topologies

    def spy(self):
        result = original(self)
        seen.extend(p for procs, _ in result[0] for p in procs)
        return result

    monkeypatch.setattr(RecipeSolver, "_find_candidate_topologies", spy)
    solve(bakery(parser, "make 10 bun [classic_cinnamon];"))

    variant_procs = [p for p in seen if p.assignment]
    assert variant_procs
    assert all(dict(p.assignment) == {"filling": "classic_cinnamon"} for p in variant_procs)


# --- T-011, T-014, T-018 no-solution messages ------------------------------------

def test_t011_query_violation_message_is_exact_and_deterministic(parser):
    src = BAKERY.replace("def 250 g butter [organic, cost: 3.00 €, discrete] at Biomarkt;\n", "")
    messages = set()
    for _ in range(2):
        with pytest.raises(ValueError) as exc:
            solve(bakery(parser, "make 10 bun [organic];", src))
        messages.add(str(exc.value))
    assert len(messages) == 1
    assert re.fullmatch(
        r"No solution found: no candidate plan gives 'bun' the tags \[organic\]\. "
        r"Closest candidate is missing \[organic\] on 'bun' \(via process '(bake_convection|bake_oven)'\)",
        messages.pop(),
    )


def test_t014_unknown_tag_gives_the_no_solution_message(parser):
    with pytest.raises(ValueError, match=r"no candidate plan gives 'bun' the tags \[pistachio\]"):
        solve(bakery(parser, "make 10 bun [pistachio];"))


def test_t018_cardamom_is_excluded_under_intersect_organic(parser):
    with pytest.raises(ValueError, match=r"^No solution found: no candidate plan gives 'bun' the tags \[organic\]"):
        solve(bakery(parser, "make 10 bun [organic, cardamom];"))


# --- T-015 per-tag combine --------------------------------------------------------

def test_t015_intersect_and_union_combine_per_tag_in_a_real_solve(parser):
    dag = solve(parse(parser, """
intersect organic;
def 1 kg bun_dough [organic, cost: 2];
def 50 g hazelnut_filling [butter_filling, contains_nuts, cost: 1];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
make 1000 g dough;
"""))
    tags = query_tags(dag, "dough")
    assert "contains_nuts" in tags
    assert "organic" not in tags
    assert {"filled", "hazelnut_filling"} <= tags


# --- T-016, T-017, T-020 bakery golden numbers ------------------------------------

@pytest.mark.parametrize(
    "query, expected",
    [
        pytest.param("[cheapest] make 10 bun [organic, brown_butter_cinnamon];", (8.38, 130), id="T-016-brown-cheapest"),
        pytest.param("[fastest] make 10 bun [organic, brown_butter_cinnamon];", (8.98, 115), id="T-017-brown-fastest"),
        pytest.param("[cheapest] make 10 bun [organic, classic_cinnamon];", (8.74, 70), id="T-017-classic-cheapest"),
        pytest.param("[fastest] make 10 bun [organic, classic_cinnamon];", (9.34, 55), id="T-017-classic-fastest"),
    ],
)
def test_t016_t017_bakery_matches_the_prototype(parser, query, expected):
    assert cost_time(solve(bakery(parser, query))) == expected


def test_t020_shared_ordinary_tag_selects_among_variants(parser):
    dag = solve(bakery(parser, "[cheapest] make 10 bun [organic, cinnamon];"))
    assert assignments(dag) == {"filling": {"brown_butter_cinnamon"}}
    assert cost_time(dag)[0] == 8.38


# --- T-019 chilli golden numbers -------------------------------------------------

CHILLI_EXPECTED = {
    ("black_beans", "chipotle"): ((14.98, 180), (15.58, 60)),
    ("black_beans", "jalapeno"): ((14.46, 180), (15.06, 60)),
    ("kidney_beans", "chipotle"): ((14.18, 180), (14.78, 60)),
    ("kidney_beans", "jalapeno"): ((13.66, 180), (14.26, 60)),
}


@pytest.mark.parametrize(
    "beans, pepper, goal",
    [
        pytest.param(beans, pepper, goal, id=f"T-019-{beans}-{pepper}-{goal}")
        for beans, pepper in CHILLI_EXPECTED
        for goal in ("cheapest", "fastest")
    ],
)
def test_t019_chilli_matches_the_prototype(parser, beans, pepper, goal):
    ctx = parse(parser, CHILLI + f"\n[{goal}] make 2600 g chilli [{beans}, {pepper}];\n")
    dag = solve(ctx)
    cheapest, fastest = CHILLI_EXPECTED[(beans, pepper)]
    assert cost_time(dag) == (cheapest if goal == "cheapest" else fastest)
    assert assignments(dag) == {"beans": {beans}, "pepper": {pepper}}


# --- T-021..T-024 choosing variants ------------------------------------------------

def test_t021_without_a_variant_request_the_cheapest_variant_wins(parser):
    src = BAKERY.replace("intersect organic;\n", "")
    dag = solve(bakery(parser, "[cheapest] make 10 bun;", src))
    # brown butter 5.48 < classic 6.84 < cardamom 9.24 with the cheapest suppliers.
    assert assignments(dag) == {"filling": {"brown_butter_cinnamon"}}
    assert cost_time(dag)[0] == 5.48


def test_t022_a_shared_slot_binds_one_pepper_on_the_whole_path(parser):
    dag = solve(parse(parser, """
def 100 g jalapeno [chili_pepper, cost: 0.10];
def 100 g chipotle [chili_pepper, cost: 5.00];
def 400 g kidney_beans [beans, cost: 1];
def 400 g tomatoes [cost: 1];
def 500 g minced_beef [cost: 4];
let base = 500 g minced_beef;
salsa: 10 g ?pepper [chili_pepper], 300 g tomatoes -> 310 g salsa;
cook: 20 g ?pepper [chili_pepper], 400 g ?beans [beans], 310 g salsa, base -> 1500 g chilli;
[cheapest] make 1500 g chilli [chipotle];
"""))
    peppers = {
        res.name
        for p in dag.processes
        for _, res in p.inp
        if res.name in {"jalapeno", "chipotle"}
    }
    assert templates(dag) == ["cook", "salsa"]
    assert peppers == {"chipotle"}  # the cheaper jalapeno salsa is not mixed in
    assert assignments(dag)["pepper"] == {"chipotle"}


def test_t023_nested_slot_forces_its_parent_choice(parser):
    dag = solve(parse(parser, """
def 1 kg brown_sugar [sugar, cost: 3];
def 1 kg white_sugar [sugar, cost: 1];
def 250 g butter [cost: 2];
def 50 g classic_cinnamon [butter_filling, cinnamon, cost: 0.10];
def 1 kg bun_dough [cost: 1];
caramelise: 20 g ?sugar [sugar], 30 g butter -> 50 g caramel_filling [butter_filling];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake: 1000 g dough [filled] -> 10 bun;
[cheapest] make 10 bun [brown_sugar];
"""))
    assert assignments(dag) == {"filling": {"caramel_filling"}, "sugar": {"brown_sugar"}}
    assert "caramelise" in templates(dag)


def test_t024_relational_goals_are_evaluated_on_valid_candidates(parser):
    dag = solve(bakery(parser, "[time <= 60 min] make 10 bun [organic];"))
    assert assignments(dag) == {"filling": {"classic_cinnamon"}}
    assert "bake_convection" in templates(dag)
    assert cost_time(dag)[1] == 55


# --- T-025 determinism ------------------------------------------------------------

def test_t025_solving_twice_gives_the_same_plan(parser):
    runs = []
    for _ in range(2):
        dag = solve(bakery(parser, "[cheapest] make 10 bun [organic];"))
        runs.append([(n.process.name, n.scale) for n in dag.nodes])
    assert runs[0] == runs[1]
    assert any("<filling=" in name for name, _ in runs[0])


# --- T-026 expansion errors -------------------------------------------------------

def test_t026_wildcard_with_no_candidate_raises_from_prepare(parser):
    ctx = parse(parser, """
def 1 kg bun_dough [cost: 1];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough;
make 1000 g dough;
""")
    with pytest.raises(ValueError, match="matches no resource"):
        common.prepare(ctx)
    with pytest.raises(ValueError, match="matches no resource"):
        RecipeSolver(ctx)
