import random
from pathlib import Path

import pytest

from resource_flow.dag import DAG, QUERY_TARGET, DAGEdge, DAGNode
from resource_flow.models import AggregateGoal, Process, Quantity, Query, Resource
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver
from resource_flow.validation import Violation, annotate_tags, validate

FIXTURES = Path(__file__).parent / "fixtures"

NONE = frozenset()
ORGANIC = frozenset({"organic"})
SUPPLIER = "Biomarkt"  # any supplier name; a str source marks a supplier edge
ONE = Quantity(1, "g")  # quantities don't matter to tag annotation


# --- builders --------------------------------------------------------------

def resource(name, tags=(), negated=(), basic=False):
    return Resource(name, basic=basic, tags=set(tags), negated_tags=set(negated))


def process(name, inputs, outputs, assignment=()):
    return Process(name, {(ONE, r) for r in inputs}, {(ONE, r) for r in outputs}, assignment=assignment)


def query_of(*items):
    return Query({(ONE, r) for r in items})


def build_dag(procs, supplies=(), query=(), top_ups=()):
    """Wire a DAG the way `solvers.common.build_dag_from_solution` does.

    - a producer edge for every input made by another process
    - an untargeted supplier edge per resource in `supplies`
    - a supplier edge aimed at one process per `(process name, resource)` in `top_ups`
    - a Query edge for every output whose name is in `query`
    """
    by_name = {p.name: p for p in procs}
    edges = []
    for consumer in procs:
        for _, needed in consumer.inp:
            for producer in procs:
                if producer is not consumer and any(o.name == needed.name for _, o in producer.out):
                    edges.append(DAGEdge(producer, consumer, needed, ONE))
    edges += [DAGEdge(SUPPLIER, None, supplied, ONE) for supplied in supplies]
    edges += [DAGEdge(SUPPLIER, by_name[target], supplied, ONE) for target, supplied in top_ups]
    for p in procs:
        edges += [DAGEdge(p, QUERY_TARGET, o, ONE) for _, o in p.out if o.name in query]
    return DAG([DAGNode(p) for p in procs], edges)


def tags_of(dag, product):
    """Real tags on the edge(s) leaving the producer of `product` (must agree)."""
    found = {e.tags for e in dag.edges if isinstance(e.source, Process) and e.resource.name == product}
    assert len(found) == 1, found
    return found.pop()


def _edge_key(e):
    def name(x):
        return x.name if isinstance(x, Process) else str(x)

    return (name(e.source), name(e.target), e.resource.name)


def _annotated(dag):
    return sorted((_edge_key(e), tuple(sorted(e.tags))) for e in dag.edges)


def _shuffled(dag, seed):
    random.Random(seed).shuffle(dag.edges)
    random.Random(seed).shuffle(dag.nodes)
    return dag


# --- DAG factories ---------------------------------------------------------

def bun_chain(butter_tags=()):
    """organic flour + butter -> knead -> bun_dough -> bake -> bun."""
    knead = process("knead", [resource("flour"), resource("butter")], [resource("bun_dough")])
    bake = process("bake", [resource("bun_dough")], [resource("bun")])
    supplies = [resource("flour", ["organic"], basic=True), resource("butter", butter_tags, basic=True)]
    return build_dag([knead, bake], supplies, query={"bun"})


def organic_bun_chain():
    return bun_chain(butter_tags=["organic"])


def cinnamon_fill():
    fill = process(
        "fill<filling=classic_cinnamon>",
        [resource("classic_cinnamon")],
        [resource("dough")],
        assignment=(("filling", "classic_cinnamon"),),
    )
    return build_dag([fill], [resource("classic_cinnamon", basic=True)], query={"dough"})


def thaw_then_chop():
    thaw = process("thaw", [resource("vegetables", ["frozen"])], [resource("vegetables", negated=["frozen"])])
    chop = process("chop", [resource("vegetables")], [resource("chopped")])
    return build_dag([thaw, chop], [resource("vegetables", ["frozen"], basic=True)], query={"chopped"})


def knead_written():
    knead = process("knead", [resource("flour")], [resource("bun_dough", ["kneaded"])])
    return build_dag([knead], [resource("flour", ["organic"], basic=True)], query={"bun_dough"})


def wash_then_chop():
    wash = process("wash", [resource("raw")], [resource("vegetables")])  # doesn't negate frozen
    chop = process("chop", [resource("vegetables", negated=["frozen"])], [resource("chopped")])
    return build_dag([wash, chop], [resource("raw", ["frozen"], basic=True)], query={"chopped"})


def bread_bound_by_wildcard():
    """`serve: ?bread [organic] -> meal` expanded with bread = bread; bake writes no organic."""
    bake = process("bake", [resource("flour")], [resource("bread")])
    serve = process(
        "serve<bread=bread>",
        [resource("bread", ["organic"])],
        [resource("meal")],
        assignment=(("bread", "bread"),),
    )
    return build_dag([bake, serve], [resource("flour", ["organic"], basic=True)], query={"meal"})


def two_bad_inputs():
    a = process("a", [resource("x")], [resource("mid")])
    b = process("b", [resource("mid", ["organic"])], [resource("mid2")])
    c = process("c", [resource("mid2", ["organic"])], [resource("bun")])
    return build_dag([a, b, c], [resource("x", basic=True)], query={"bun"})


def make_bun_all_organic():
    make = process("make", [resource("flour"), resource("butter")], [resource("bun")])
    supplies = [resource("flour", ["organic"], basic=True), resource("butter", ["organic"], basic=True)]
    return build_dag([make], supplies, query={"bun"})


def filled_bun(variant, **dough_requirement):
    """`fill<filling=variant>` feeds `bake`, which requires `dough [...]`."""
    fill = process(
        f"fill<filling={variant}>", [resource(variant)], [resource("dough")], assignment=(("filling", variant),)
    )
    bake = process("bake", [resource("dough", **dough_requirement)], [resource("bun")])
    return build_dag([fill, bake], [resource(variant, basic=True)], query={"bun"})


# --- annotate_tags ---------------------------------------------------------

def test_t001_basic_edge_carries_only_flag_tags():
    butter = Resource("butter", basic=True, tags={"organic", "discrete", "cost: 3"})
    dag = DAG(edges=[DAGEdge(SUPPLIER, None, butter, ONE)])
    annotate_tags(dag, NONE, True)
    assert dag.edges[0].tags == ORGANIC


@pytest.mark.parametrize(
    "make_dag, intersect, propagation, product, expected",
    [
        pytest.param(bun_chain, NONE, True, "bun_dough", ORGANIC, id="T-002-union"),
        pytest.param(bun_chain, ORGANIC, True, "bun_dough", NONE, id="T-003-intersect-needs-every-input"),
        pytest.param(organic_bun_chain, ORGANIC, True, "bun", ORGANIC, id="T-004-cascade"),
        pytest.param(cinnamon_fill, NONE, True, "dough", frozenset({"classic_cinnamon"}), id="T-005-variant-on"),
        pytest.param(cinnamon_fill, NONE, False, "dough", frozenset({"classic_cinnamon"}), id="T-005-variant-off"),
        pytest.param(thaw_then_chop, NONE, True, "vegetables", NONE, id="T-006-negation"),
        pytest.param(thaw_then_chop, NONE, True, "chopped", NONE, id="T-006-negation-downstream"),
        pytest.param(knead_written, NONE, False, "bun_dough", frozenset({"kneaded"}), id="T-008-propagation-off"),
    ],
)
def test_annotate_output_tags(make_dag, intersect, propagation, product, expected):
    dag = make_dag()
    annotate_tags(dag, intersect, propagation)
    assert tags_of(dag, product) == expected


def test_t007_multi_feed_intersects_per_input():
    prep = process("prep", [resource("flour")], [resource("dough")])
    make = process("make", [resource("dough")], [resource("bun")])
    dag = build_dag(
        [prep, make],
        [resource("flour", ["organic"], basic=True)],
        query={"bun"},
        top_ups=[("make", resource("dough", basic=True))],
    )
    annotate_tags(dag, NONE, True)
    assert next(e for e in dag.edges if e.source is prep).tags == ORGANIC
    assert tags_of(dag, "bun") == NONE


def test_t007_untargeted_supply_does_not_dilute_a_producer():
    """The solver's aggregated demand edge (target None) only feeds inputs without a producer."""
    prep = process("prep", [resource("flour")], [resource("dough", ["proofed"])])
    make = process("make", [resource("dough")], [resource("bun")])
    supplies = [resource("flour", basic=True), resource("dough", basic=True)]
    dag = build_dag([prep, make], supplies, query={"bun"})
    annotate_tags(dag, NONE, True)
    assert tags_of(dag, "bun") == frozenset({"proofed"})


def test_t009_order_independence():
    reference = organic_bun_chain()
    annotate_tags(reference, ORGANIC, True)
    for seed in range(5):
        dag = _shuffled(organic_bun_chain(), seed)
        annotate_tags(dag, ORGANIC, True)
        assert _annotated(dag) == _annotated(reference)


def test_t018_back_compat_edge_without_tags():
    edge = DAGEdge(None, None, resource("x"), ONE)
    assert edge.tags == frozenset()


def test_t020_idempotent():
    dag = organic_bun_chain()
    annotate_tags(dag, ORGANIC, True)
    first = [e.tags for e in dag.edges]
    annotate_tags(dag, ORGANIC, True)
    assert [e.tags for e in dag.edges] == first


def test_long_chain_has_no_recursion_limit():
    steps = [process(f"p{i:04d}", [resource(f"r{i}")], [resource(f"r{i + 1}")]) for i in range(2000)]
    dag = build_dag(steps, [resource("r0", ["organic"], basic=True)], query={"r2000"})
    annotate_tags(dag, NONE, True)
    assert tags_of(dag, "r2000") == ORGANIC


def test_cycle_is_annotated_deterministically():
    def cyclic():
        a = process("a", [resource("x"), resource("y")], [resource("z")])
        b = process("b", [resource("z")], [resource("y")])
        return build_dag([a, b], [resource("x", ["organic"], basic=True)], query={"z"})

    results = set()
    for seed in range(5):
        dag = _shuffled(cyclic(), seed)
        annotate_tags(dag, NONE, True)
        results.add(tuple(_annotated(dag)))
    assert len(results) == 1


def test_outputs_sharing_a_name_keep_common_tags():
    split = Process(
        "split",
        {(ONE, resource("dough"))},
        {(Quantity(1, "g"), resource("piece", ["small", "round"])), (Quantity(2, "g"), resource("piece", ["round"]))},
    )
    dag = build_dag([split], [resource("dough", basic=True)], query={"piece"})
    annotate_tags(dag, NONE, True)
    assert tags_of(dag, "piece") == frozenset({"round"})


# --- validate --------------------------------------------------------------

@pytest.mark.parametrize(
    "make_dag, query, intersect, expected",
    [
        pytest.param(
            organic_bun_chain, query_of(resource("bun", ["organic"])), ORGANIC, [], id="T-010-valid"
        ),
        pytest.param(
            bun_chain,
            query_of(resource("bun", ["organic"])),
            ORGANIC,
            [Violation(None, "bun", ORGANIC, NONE)],
            id="T-011-query-violation",
        ),
        pytest.param(
            wash_then_chop,
            query_of(resource("chopped")),
            NONE,
            [Violation("chop", "vegetables", NONE, frozenset({"frozen"}))],
            id="T-012-input-forbidden",
        ),
        pytest.param(
            bread_bound_by_wildcard, query_of(resource("meal")), NONE, [], id="T-013-written-equals-propagated"
        ),
        pytest.param(
            make_bun_all_organic,
            query_of(resource("bun", ["organic"])),
            ORGANIC,
            [],
            id="T-015-intersect-satisfied",
        ),
        pytest.param(
            lambda: filled_bun("classic_cinnamon", tags=["classic_cinnamon"]),
            query_of(resource("bun")),
            NONE,
            [],
            id="T-016-variant-requirement-met",
        ),
        pytest.param(
            lambda: filled_bun("cardamom", tags=["classic_cinnamon"]),
            query_of(resource("bun")),
            NONE,
            [Violation("bake", "dough", frozenset({"classic_cinnamon"}), NONE)],
            id="T-016-variant-requirement-missing",
        ),
        pytest.param(
            lambda: filled_bun("cardamom", negated=["cardamom"]),
            query_of(resource("bun")),
            NONE,
            [Violation("bake", "dough", NONE, frozenset({"cardamom"}))],
            id="T-017-negated-variant",
        ),
    ],
)
def test_validate(make_dag, query, intersect, expected):
    assert validate(make_dag(), query, intersect, True) == expected


def test_t014_several_violations_sorted_regardless_of_order():
    query = query_of(resource("bun", ["organic"]))
    expected = [
        Violation(None, "bun", ORGANIC, NONE),
        Violation("b", "mid", ORGANIC, NONE),
        Violation("c", "mid2", ORGANIC, NONE),
    ]
    for seed in range(5):
        assert validate(_shuffled(two_bad_inputs(), seed), query, NONE, True) == expected


# --- real solver DAGs (parse_string + RecipeSolver) --------------------------

BUN_RECIPE = """
propagation off;
intersect organic;
mill [time: 10 min, manual_labour]: 500 g grain * [organic, manual_labour, cost: 1.00] -> 500 g flour [milled];
knead [time: 5 min]: 500 g flour [milled], 100 g butter * [cost: 0.50] -> 600 g bun_dough;
[min manual_labour] make 600 g bun_dough;
"""


def _solve(text):
    ctx = RecipeParser().parse_string(text, str(FIXTURES / "inline.rf"))
    return ctx, RecipeSolver(ctx).solve()


def test_solver_dag_annotated_with_propagation_off():
    ctx, dag = _solve(BUN_RECIPE)
    assert ctx.propagation is False and ctx.intersect_tags == ORGANIC
    assert validate(dag, ctx.query, ctx.intersect_tags, ctx.propagation) == []
    assert {e.resource.name: e.tags for e in dag.edges} == {
        "grain": frozenset({"organic", "manual_labour"}),
        "butter": NONE,
        "flour": frozenset({"milled"}),
        "bun_dough": NONE,
    }


def test_t019_flag_metric_goal_unchanged_by_annotation():
    ctx, dag = _solve(BUN_RECIPE.replace("propagation off;", ""))
    goal = AggregateGoal("min", "manual_labour")
    assert goal in ctx.query.goals
    before = goal.evaluate(dag)
    annotate_tags(dag, ctx.intersect_tags, True)
    assert "manual_labour" in tags_of(dag, "bun_dough")  # propagated onto an intermediate edge
    assert goal.evaluate(dag) == before


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.rf")), ids=lambda p: p.stem)
def test_fixture_plans_are_valid_with_propagation_off(path):
    ctx = RecipeParser().parse_file(str(path))
    dag = RecipeSolver(ctx).solve()
    assert validate(dag, ctx.query, ctx.intersect_tags, False) == []
