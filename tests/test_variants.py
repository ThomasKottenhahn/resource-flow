"""Tests for ticket 15-05: expansion of process templates and the Variant Catalog."""

import random
from pathlib import Path

import pytest

from resource_flow.models import Quantity
from resource_flow.parser import RecipeParser
from resource_flow.variants import (
    ExpansionResult,
    VariantChoice,
    VariantEntry,
    entries_for,
    expand,
    find_bindings,
    possible_tags,
)

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"

NESTED = """
def 1 kg brown_sugar [sugar];
def 1 kg white_sugar [sugar];
def 250 g butter;
def 50 g classic_cinnamon [butter_filling, cinnamon];
def 1 kg bun_dough;
caramelise: 20 g ?sugar [sugar], 30 g butter -> 50 g caramel_filling [butter_filling];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake: 1000 g dough [filled] -> 10 bun;
"""


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src, tmp_path):
    return parser.parse_string(src, str(tmp_path / "entry.rf"))


def bakery(parser, extra=""):
    src = (PROTOTYPES / "bakery.rf").read_text(encoding="utf-8") + extra
    return parser.parse_string(src, str(PROTOTYPES / "bakery.rf"))


def run(ctx, propagation=None):
    return expand(list(ctx.processes), ctx.defs, ctx.propagation if propagation is None else propagation)


def by_template(result, template):
    return [p for p in result.processes if p.template_name == template]


def process(result, name):
    return next(p for p in result.processes if p.name == name)


def input_named(proc, name):
    return next((q, r) for q, r in proc.inp if r.name == name)


def output_named(proc, name):
    return next(r for _, r in proc.out if r.name == name)


def template_and_wildcard(ctx, name):
    template = next(p for p in ctx.processes if p.name == name)
    wildcard = next(r for _, r in template.inp if r.is_wildcard)
    return template, wildcard


def bindings(ctx):
    template, wildcard = next(
        (p, r) for p in ctx.processes for _, r in p.inp if r.is_wildcard
    )
    procs = list(ctx.processes)
    return find_bindings(wildcard, template, procs, ctx.defs, possible_tags(procs, ctx.defs, ctx.propagation))


def signature(result):
    def res(qr):
        q, r = qr
        return (r.name, q.val, q.unit, tuple(sorted(r.tags)), tuple(sorted(r.negated_tags)))

    return [
        (p.name, p.template_name, p.assignment, tuple(sorted(map(res, p.inp))), tuple(sorted(map(res, p.out))))
        for p in result.processes
    ]


def variants(entries):
    return [tuple(c.variant for c in e.choices) for e in entries]


# --- possible_tags ---------------------------------------------------------

def test_t001_possible_tags_only_flags(parser, tmp_path):
    ctx = parse(parser, "def 1 kg flour [organic, discrete, cost: 2 €];", tmp_path)
    assert possible_tags(list(ctx.processes), ctx.defs, True)["flour"] == {"organic"}


GRAPH_T002 = """
def 1 kg flour [organic];
knead: 1 kg flour [organic] -> 1 kg dough [kneaded];
thaw: 1 kg x [frozen] -> 1 kg x [!frozen];
"""


def test_t002_possible_tags_propagation_on(parser, tmp_path):
    ctx = parse(parser, GRAPH_T002, tmp_path)
    possible = possible_tags(list(ctx.processes), ctx.defs, True)
    assert possible["dough"] >= {"organic", "kneaded"}
    assert "frozen" not in possible["x"]


def test_t003_possible_tags_propagation_off(parser, tmp_path):
    ctx = parse(parser, GRAPH_T002, tmp_path)
    assert possible_tags(list(ctx.processes), ctx.defs, False)["dough"] == {"kneaded"}


def test_t004_possible_tags_cycle_terminates(parser, tmp_path):
    ctx = parse(parser, "a_to_b: 1 a -> 1 b [x];\nb_to_a: 1 b -> 1 a [y];", tmp_path)
    possible = possible_tags(list(ctx.processes), ctx.defs, True)
    assert possible["a"] == possible["b"] == {"x", "y"}


# --- find_bindings ---------------------------------------------------------

def test_t005_binding_defs_and_outputs(parser):
    names, warnings = bindings(bakery(parser))
    assert names == ["brown_butter_cinnamon", "cardamom", "classic_cinnamon"]
    assert warnings == []


def test_t006_binding_via_propagation(parser, tmp_path):
    src = """
    def 1 kg flour [organic];
    bake: 1 kg flour [organic] -> 1 kg bread;
    toast: 1 kg ?bread [organic] -> 1 kg toast;
    """
    names, _ = bindings(parse(parser, src, tmp_path))
    assert "bread" in names


def test_t007_negated_wildcard_tag_excludes_writers_only(parser, tmp_path):
    src = """
    def 50 g hazelnut_filling [butter_filling, contains_nuts];
    def 10 g nuts [contains_nuts];
    nutty: 10 g nuts -> 50 g nut_butter [butter_filling];
    fill: 200 g ?f [butter_filling, !contains_nuts], 1 g base -> 1 g dough;
    """
    names, _ = bindings(parse(parser, src, tmp_path))
    assert names == ["nut_butter"]


def test_t008_no_self_binding(parser, tmp_path):
    src = "def 1 g sugar [sweet];\ncandy: 1 g ?s [sweet] -> 1 g candy [sweet];"
    names, _ = bindings(parse(parser, src, tmp_path))
    assert names == ["sugar"]


def test_t009_unit_mismatch_skipped_with_warning(parser, tmp_path):
    src = "def 1 g a [x];\ndef 1 ml b [x];\np: 200 g ?f [x] -> 1 g out;"
    names, warnings = bindings(parse(parser, src, tmp_path))
    assert names == ["a"]
    assert warnings == ["p: ?f cannot bind 'b' (ml vs g)"]


@pytest.mark.parametrize(
    "src",
    [
        "def 1 g a [y];\np: 200 g ?f [x] -> 1 g out;",
        "def 1 ml b [x];\np: 200 g ?f [x] -> 1 g out;",
    ],
    ids=["T-010-no-tagged-resource", "T-010-only-unit-incompatible"],
)
def test_t010_zero_candidates(parser, tmp_path, src):
    ctx = parse(parser, src, tmp_path)
    with pytest.raises(ValueError, match=r"p: \?f \[x\] matches no resource"):
        bindings(ctx)
    with pytest.raises(ValueError, match=r"p: \?f \[x\] matches no resource"):
        run(ctx)


def test_t011_same_name_two_sources_one_variant(parser, tmp_path):
    src = """
    def 50 g classic_cinnamon [butter_filling];
    make_cc: 1 g sugar -> 50 g classic_cinnamon [butter_filling];
    fill: 200 g ?filling [butter_filling], 1 g base -> 1 g dough;
    """
    ctx = parse(parser, src, tmp_path)
    assert bindings(ctx)[0] == ["classic_cinnamon"]
    assert [p.name for p in by_template(run(ctx), "fill")] == ["fill<filling=classic_cinnamon>"]


# --- expand ----------------------------------------------------------------

FILLINGS = ["brown_butter_cinnamon", "cardamom", "classic_cinnamon"]


def test_t012_template_expansion(parser):
    fills = by_template(run(bakery(parser)), "fill")
    assert [p.name for p in fills] == [f"fill<filling={v}>" for v in FILLINGS]
    assert [p.assignment for p in fills] == [(("filling", v),) for v in FILLINGS]


def test_t013_wildcard_input_replaced(parser):
    proc = process(run(bakery(parser)), "fill<filling=classic_cinnamon>")
    assert not any(r.is_wildcard for _, r in proc.inp)
    qty, res = input_named(proc, "classic_cinnamon")
    assert qty == Quantity(200, "g")
    assert res.tags == {"butter_filling"}
    assert res.negated_tags == frozenset()


def test_t014_output_tags_carry_variant(parser):
    proc = process(run(bakery(parser)), "fill<filling=classic_cinnamon>")
    assert output_named(proc, "dough").tags >= {"filled", "classic_cinnamon"}


@pytest.mark.parametrize("template", ["bake_oven", "bake_convection"], ids=["T-015-oven", "T-015-convection"])
def test_t015_downstream_cascade(parser, template):
    procs = by_template(run(bakery(parser)), template)
    assert len(procs) == 3
    for proc, variant in zip(procs, FILLINGS):
        assert proc.assignment == (("filling", variant),)
        _, dough = input_named(proc, "dough")
        assert dough.tags == {"filled", variant}
        assert dough.negated_tags == frozenset()
        assert output_named(proc, "bun").tags == {variant}


def test_t016_plain_process_never_consumes_variant(parser):
    result = run(bakery(parser, "plain_fill: 800 g bun_dough -> 1000 g dough [filled];\n"))
    plain = process(result, "bake_oven")
    assert plain.assignment == ()
    _, dough = input_named(plain, "dough")
    assert dough.tags == {"filled"}
    assert dough.negated_tags == set(FILLINGS)


def test_t017_two_slots_cross_product(parser):
    ctx = parser.parse_file(str(PROTOTYPES / "chilli.rf"))
    simmers = by_template(run(ctx), "simmer")
    assert len(simmers) == 4
    assert all({s for s, _ in p.assignment} == {"beans", "pepper"} for p in simmers)
    assert len({p.assignment for p in simmers}) == 4


def test_t018_slot_consistency(parser, tmp_path):
    src = """
    def 100 g jalapeno [chili_pepper];
    def 100 g chipotle [chili_pepper];
    def 400 g kidney_beans [beans];
    def 400 g black_beans [beans];
    def 400 g tomatoes;
    def 500 g minced_beef;
    let base = 500 g minced_beef, 400 g tomatoes;
    salsa: 10 g ?pepper [chili_pepper], 300 g tomatoes -> 310 g salsa;
    cook: 20 g ?pepper [chili_pepper], 400 g ?beans [beans], 310 g salsa, base -> 1500 g chilli;
    """
    cooks = by_template(run(parse(parser, src, tmp_path)), "cook")
    assert len(cooks) == 4
    for proc in cooks:
        pepper = dict(proc.assignment)["pepper"]
        input_names = {r.name for _, r in proc.inp}
        assert pepper in input_names
        assert not ({"jalapeno", "chipotle"} - {pepper}) & input_names
        _, salsa = input_named(proc, "salsa")
        assert salsa.tags == {pepper}


def test_t019_alternative_templates_share_slot(parser):
    result = run(bakery(parser, "fill_quick: 250 g ?filling [butter_filling], 750 g bun_dough -> 1000 g dough [filled];\n"))
    assert result.slot_order == ["filling"]
    entries = entries_for(result, "bun")
    assert len(entries) == 3
    assert all([c.slot for c in e.choices] == ["filling"] for e in entries)


def test_t020_nested_slot_only_on_its_path(parser, tmp_path):
    entries = entries_for(run(parse(parser, NESTED, tmp_path)), "bun")
    assert len(entries) == 3
    assert sorted(variants(entries)) == sorted(
        [("caramel_filling", "brown_sugar"), ("caramel_filling", "white_sugar"), ("classic_cinnamon",)]
    )


def test_t021_untouched_process_unchanged(parser):
    ctx = bakery(parser)
    original = next(p for p in ctx.processes if p.name == "knead")
    proc = process(run(ctx), "knead")
    assert proc.name == "knead"
    assert proc.assignment == ()
    assert proc.inp == original.inp
    assert proc.out == original.out


def test_t022_idempotent(parser):
    ctx = bakery(parser)
    once = run(ctx)
    twice = expand(once.processes, ctx.defs, ctx.propagation)
    assert signature(twice) == signature(once)


def test_t023_deterministic_under_shuffle(parser):
    ctx = bakery(parser)
    first = run(ctx)
    shuffled = list(ctx.processes)
    random.Random(7).shuffle(shuffled)
    second = expand(shuffled, list(reversed(ctx.defs)), ctx.propagation)
    assert signature(second) == signature(first)
    assert second.slot_order == first.slot_order
    assert second.catalog == first.catalog


def test_t024_propagation_off_same_expansions(parser):
    ctx = bakery(parser)
    on, off = run(ctx, propagation=True), run(ctx, propagation=False)
    assert signature(off) == signature(on)
    assert off.catalog == on.catalog


# --- Catalog ---------------------------------------------------------------

def test_t025_catalog_guaranteed_tags(parser):
    choices = {e.choices[0].variant: e.choices[0] for e in entries_for(run(bakery(parser)), "bun")}
    assert choices["brown_butter_cinnamon"].tags == ("butter_filling", "cinnamon")
    assert "organic" in choices["classic_cinnamon"].tags


def test_t026_catalog_sorting(parser, tmp_path):
    entries = entries_for(run(parse(parser, NESTED, tmp_path)), "bun")
    assert variants(entries) == [
        ("caramel_filling", "brown_sugar"),
        ("caramel_filling", "white_sugar"),
        ("classic_cinnamon",),
    ]


def test_t027_missing_slot_sorts_first():
    with_sugar = VariantEntry((VariantChoice("filling", "b", ()), VariantChoice("sugar", "a", ())))
    without_sugar = VariantEntry((VariantChoice("filling", "b", ()),))
    result = ExpansionResult(
        processes=[], slot_order=["filling", "sugar"], catalog={"bun": [with_sugar, without_sugar]}, warnings=[]
    )
    assert entries_for(result, "bun") == [without_sugar, with_sugar]


@pytest.mark.parametrize("product", ["bun_dough", "nonexistent"], ids=["T-028-plain", "T-028-unknown"])
def test_t028_no_variants(parser, product):
    assert entries_for(run(bakery(parser)), product) == []


# --- Decisions made during implementation (not in the test plan) -----------

def test_same_assignment_from_two_combinations_merges(parser):
    """Plain dough and a-dough both give A=(filling=a): one process accepting either."""
    result = run(bakery(parser, (
        "plain_fill: 800 g bun_dough -> 1000 g dough [filled];\n"
        "top: 10 g ?filling [butter_filling], 1000 g dough -> 1 x;\n"
    )))
    (proc,) = [p for p in result.processes if p.name == "top<filling=cardamom>"]
    _, dough = input_named(proc, "dough")
    assert dough.tags == frozenset()
    assert dough.negated_tags == {"brown_butter_cinnamon", "classic_cinnamon"}


def test_nested_binding_requires_its_sub_assignment(parser, tmp_path):
    result = run(parse(parser, NESTED, tmp_path))
    proc = process(result, "fill<filling=caramel_filling,sugar=brown_sugar>")
    _, caramel = input_named(proc, "caramel_filling")
    assert caramel.tags == {"butter_filling", "brown_sugar"}
