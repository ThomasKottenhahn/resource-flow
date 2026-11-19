"""Ticket 15-11: the examples, fixtures and doc snippets run under tag propagation (the default).

The existing suite is the real migration test. These rows pin what the migration decided:
negations (`[!state]`) instead of the `propagation off;` switch, unchanged plans, and the
visible effect of propagation on the plan JSON.

T-008 (doc snippets parse and solve) is `tests/test_doc_examples.py` itself, which runs every snippet.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver
from resource_flow.visualization import Visualizer

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
FIXTURES = ROOT / "tests" / "fixtures"
DOCS = ROOT / "docs"
TESTS = ROOT / "tests"

EXAMPLE_FILES = sorted(p for p in EXAMPLES.glob("*.rf") if "make " in p.read_text(encoding="utf-8"))
FIXTURE_FILES = sorted(FIXTURES.glob("*.rf"))
_TEXT_BLOCK = re.compile(r"^```text\s*\n(.*?)^```", re.MULTILINE | re.DOTALL)
PROPAGATION_OFF = re.compile(r"^\s*propagation\s+off\b", re.MULTILINE)


def solve(path: Path):
    ctx = RecipeParser().parse_file(str(path))
    solver = RecipeSolver(ctx)
    dag = solver.solve()
    return ctx, solver, dag


def plan_json(path: Path) -> dict:
    _ctx, solver, dag = solve(path)
    viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
    return json.loads(viz.generate_json())


def tags_of(plan: dict, process: str, side: str, resource: str) -> list[str]:
    step = next(s for s in plan["plan"] if s["process"] == process)
    return next(r["tags"] for r in step[side] if r["name"] == resource)


def doc_snippet(doc: str, marker: str) -> str:
    text = (DOCS / doc).read_text(encoding="utf-8")
    return next(m.group(1) for m in _TEXT_BLOCK.finditer(text) if marker in m.group(1))


# --- T-001, T-002: everything solves under propagation -----------------------

@pytest.mark.parametrize("path", EXAMPLE_FILES, ids=lambda p: f"T-001-{p.stem}")
def test_t001_example_solves_with_propagation_on(path):
    ctx, _solver, dag = solve(path)
    assert ctx.propagation is True
    assert dag.process_scales


def test_t002_multi_file_restaurant_example_solves():
    _ctx, _solver, dag = solve(EXAMPLES / "11_restaurant_modules" / "main.rf")
    assert "combine" in dag.process_scales


# --- T-003: negations, never the opt-out switch ------------------------------

def test_t003_no_propagation_off_in_examples_fixtures_or_runnable_doc_snippets():
    offenders = [str(p.relative_to(ROOT)) for base in (EXAMPLES, FIXTURES) for p in base.rglob("*.rf")
                 if PROPAGATION_OFF.search(p.read_text(encoding="utf-8"))]
    for md in sorted(DOCS.glob("*.md")):
        for block in _TEXT_BLOCK.finditer(md.read_text(encoding="utf-8")):
            if "make " in block.group(1) and PROPAGATION_OFF.search(block.group(1)):
                offenders.append(md.name)
    assert not offenders, f"migrate with [!tag] negations, not `propagation off;`: {offenders}"


# --- T-004, T-005: golden fixtures and plans stay put ------------------------

def serialise(solver, dag) -> dict:
    return {
        "process_scales": dict(sorted((k, float(v)) for k, v in dag.process_scales.items())),
        "final_demands": dict(sorted((k, {"value": q.val, "unit": q.unit}) for k, q in solver.final_demands.items())),
    }


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: f"T-004-{p.stem}")
def test_t004_fixture_matches_its_golden_json(path):
    _ctx, solver, dag = solve(path)
    golden = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    actual = serialise(solver, dag)
    assert actual["process_scales"] == golden["process_scales"]
    assert actual["final_demands"] == golden["final_demands"]


def test_t004_all_ten_fixtures_are_present():
    assert len(FIXTURE_FILES) == 10
    assert all(p.with_suffix(".json").exists() for p in FIXTURE_FILES)


# Process scales and demands of every example, taken before any migration edit (propagation already on).
# The golden JSON files were not regenerated: every fixture still matches its pre-migration snapshot (T-004).
BEFORE_MIGRATION = {
    "01_tea_brewing.rf": ({"add_sweetener": 1.0, "boil_water": 5.0, "steep_tea": 1.0},
                          {"honey": 10.0, "tea_leaves": 5.0, "water": 500.0}),
    "02_potion_brewing.rf": ({"distill_elixir": 2.0, "extract_essence": 0.666667},
                             {"crystal_dust": 4.0, "dragon_herb": 333.333333, "spring_water": 1.333333}),
    "03_carrot_soup.rf": ({"peel": 1.0, "roast_peelings": 1.0, "simmer_soup": 1.0},
                          {"carrots": 500.0, "olive_oil": 10.0, "vegetable_stock": 500.0}),
    "04_pcb_assembly.rf": ({"manual_solder": 1.0}, {"bare_pcb": 1.0, "microchips": 10.0}),
    "05_supply_chain.rf": ({"assemble_board": 12.0}, {"capacitors": 60.0, "resistors": 300.0}),
    "06_artisan_bread.rf": ({"bake": 1.0, "make_commercial_dough": 1.0, "rise_commercial": 1.0},
                            {"commercial_yeast": 10.0, "flour": 500.0, "water": 300.0}),
    "07_biofuel_refining.rf": ({"algae_processing": 2.0, "distill_fuel": 2.0}, {"algae_biomass": 20.0}),
    "08_blacksmith_sword.rf": ({"auto_quench_and_grind": 1.0, "power_hammer_forge": 1.0},
                               {"electricity": 10.0, "oil": 10.0, "steel_ingot": 2.0}),
    "09_software_ci_pipeline.rf": ({"serverless_build": 1.0}, {"ource_code": 1.0}),  # sic: the parser reads `1 s` (seconds) off `1 source_code`
    "10_gourmet_banquet.rf": ({"assemble_course_a": 1.0, "assemble_course_b": 1.0, "make_pan_sauce": 2.0,
                               "prep_protein_fast": 2.0, "prep_veggies": 1.0},
                              {"asparagus": 400.0, "beef_cut": 1600.0, "beef_stock": 200.0, "butter": 60.0,
                               "olive_oil": 10.0}),
    "12_space_station_synthesis.rf": ({"auto_thermal_molding": 1.0, "bio_fuel_cell_synth": 1.0,
                                       "cultured_protein_extract": 1.0, "enzymatic_hydrolysis": 1.0,
                                       "synth_vitamin_blend": 1.0},
                                      {"bio_slurry": 1200.0, "bio_vitamins": 10.0, "enzyme_catalyst": 50.0,
                                       "mineral_salts": 100.0, "raw_carbs": 1.0, "recycled_water": 500.0}),
    "11_restaurant_modules/main.rf": ({"boil_pasta": 1.0, "combine": 1.0, "sauces::make_tomato_sauce": 1.0},
                                      {"basil": 10.0, "dry_pasta": 250.0, "tomatoes": 250.0, "water": 1000.0}),
}


@pytest.mark.parametrize("name", sorted(BEFORE_MIGRATION), ids=lambda n: f"T-005-{n.split('.')[0]}")
def test_t005_plan_is_unchanged_by_the_migration(name):
    _ctx, solver, dag = solve(EXAMPLES / name)
    scales, demands = BEFORE_MIGRATION[name]
    assert {k: round(float(v), 6) for k, v in dag.process_scales.items()} == scales
    assert {k: round(q.val, 6) for k, q in solver.final_demands.items()} == demands


# --- T-006, T-007: consumed states do not leak -------------------------------

def test_t006_carrot_soup_does_not_carry_the_consumed_peeled_state():
    plan = plan_json(EXAMPLES / "03_carrot_soup.rf")
    assert "peeled" in tags_of(plan, "peel", "outputs", "carrots")
    assert "peeled" in tags_of(plan, "simmer_soup", "inputs", "carrots")
    assert "peeled" not in tags_of(plan, "simmer_soup", "outputs", "carrot_soup")
    assert "peeled" not in tags_of(plan, "peel", "outputs", "carrot_peelings")
    assert "peeled" not in tags_of(plan, "roast_peelings", "outputs", "roasted_peelings")


def test_t006_bread_does_not_carry_the_consumed_risen_state():
    plan = plan_json(EXAMPLES / "06_artisan_bread.rf")
    assert "risen" not in tags_of(plan, "bake", "outputs", "artisan_bread")


# (doc file, text that picks the snippet, process delivering the dish, dish, states the dish must not carry)
DOC_DISHES = [
    ("language-guide.md", "stir_fry", "stir_fry", "stir_fry", {"frozen", "chopped"}),
    ("language-guide.md", "-> 900 ml soup", "boil", "soup", {"chopped", "peeled"}),
    ("getting-started.md", "mix_salad", "mix_salad", "salad", {"sliced", "chopped"}),
]


@pytest.mark.parametrize("doc, marker, process, dish, consumed", DOC_DISHES,
                         ids=[f"T-007-{dish}" for _, _, _, dish, _ in DOC_DISHES])
def test_t007_doc_dish_carries_no_consumed_state(doc, marker, process, dish, consumed, tmp_path):
    path = tmp_path / f"{dish}.rf"
    path.write_text(doc_snippet(doc, marker), encoding="utf-8")
    tags = set(tags_of(plan_json(path), process, "outputs", dish))
    assert not tags & consumed, f"{dish} still carries {sorted(tags & consumed)}"


# --- T-009: the failure window is closed -------------------------------------

def test_t009_no_test_still_waits_for_ticket_07():
    stale = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        if re.search(r"(xfail|skip)\w*\([^)]*ticket 0?7", path.read_text(encoding="utf-8")):
            stale.append(path.name)
    assert not stale, f"markers waiting for propagation (ticket 07) must go now: {stale}"


# --- T-010: override mode stays covered --------------------------------------

OVERRIDE_RECIPE = """
thaw: 300 g vegetables * [frozen] -> 300 g vegetables;
chop: 300 g vegetables [!frozen] -> 280 g vegetables [chopped];
make 280 g vegetables [chopped];
"""


def test_t010_override_propagation_off_keeps_static_tags(tmp_path):
    path = tmp_path / "unmigrated.rf"
    path.write_text(OVERRIDE_RECIPE, encoding="utf-8")
    ctx = RecipeParser().parse_file(str(path))
    with pytest.raises(ValueError, match="No solution found"):
        RecipeSolver(ctx).solve()
    legacy = RecipeSolver(ctx.processes, ctx.query, ctx.defs, propagation=False)
    assert set(legacy.solve().process_scales) == {"thaw", "chop"}


# --- T-011, T-012: determinism and the visible effect ------------------------

@pytest.mark.parametrize("path", EXAMPLE_FILES, ids=lambda p: f"T-011-{p.stem}")
def test_t011_example_solves_to_identical_json_twice(path):
    assert plan_json(path) == plan_json(path)


def test_t012_cli_json_shows_propagated_tags_on_carrot_soup(capsys):
    with patch("sys.argv", ["rflow", str(EXAMPLES / "03_carrot_soup.rf"), "--json"]):
        main()
    plan = json.loads(capsys.readouterr().out)
    assert "organic" in tags_of(plan, "simmer_soup", "outputs", "carrot_soup")
    assert "organic" in tags_of(plan, "roast_peelings", "outputs", "roasted_peelings")
