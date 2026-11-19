"""Tests for ticket 15-10: the `--variants` CLI and its report."""

import dataclasses
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver
from resource_flow.variants_report import build_report, render_json, render_text

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"
BAKERY = PROTOTYPES / "bakery.rf"
CHILLI = PROTOTYPES / "chilli.rf"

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

# `mix` makes `m` from an organic and a non-organic input: `m` is possibly organic (union over-approximation)
# but never really organic (organic is an intersect tag).
OVER_APPROXIMATED = """
intersect organic;
def 100 g a [organic];
def 100 g b;
def 100 g real [organic, filling];
mix: 10 g a, 10 g b -> 20 g m [filling];
fill: 20 g ?f [organic, filling] -> 1 cake;
"""


def run_cli(*argv: str) -> None:
    with patch("sys.argv", ["rflow", *argv]):
        main()


def cli_output(capsys, *argv: str) -> str:
    run_cli(*argv)
    return capsys.readouterr().out


def cli_json(capsys, *argv: str) -> dict:
    return json.loads(cli_output(capsys, *argv, "--json"))


def cli_error(capsys, *argv: str) -> str:
    with pytest.raises(SystemExit) as exc:
        run_cli(*argv)
    assert exc.value.code == 1
    return capsys.readouterr().err


def write_rf(tmp_path: Path, source: str, name: str = "recipe.rf") -> str:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return str(path)


def golden(name: str) -> dict:
    data = json.loads((PROTOTYPES / name).read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def golden_text(name: str) -> str:
    return json.dumps(golden(name), indent=2, ensure_ascii=False)


def report_for(source: str, arg: str, tmp_path: Path, **kwargs):
    ctx = RecipeParser().parse_string(source, str(tmp_path / "entry.rf"))
    return build_report(ctx, arg, kwargs.pop("time_unit", "min"), **kwargs)


class TestGolden:
    """Compare the raw text, so key order and number format (`130`, not `130.0`) are part of the contract."""

    def test_t001_bakery(self, capsys):
        out = cli_output(capsys, str(BAKERY), "--variants", "10 bun [organic]", "--json")
        assert out.strip() == golden_text("bakery-variants.json")

    def test_t002_chilli(self, capsys):
        out = cli_output(capsys, str(CHILLI), "--variants", "2600 g chilli", "--json")
        assert out.strip() == golden_text("chilli-variants.json")


class TestQuantityAndUnits:
    def test_t003_no_quantity(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "bun [organic]")
        assert [v["choices"]["filling"]["variant"] for v in data["variants"]] == [
            "brown_butter_cinnamon",
            "classic_cinnamon",
        ]
        assert "quantity" not in data
        for v in data["variants"]:
            assert "cheapest" not in v and "fastest" not in v

    @pytest.mark.parametrize(
        "source, product, expected_unit",
        [
            pytest.param("def 100 g x;\nmake_it: 1 y -> 1 z;", "x", "g", id="T-004-def-only"),
            pytest.param("p: 1 y* -> 3 piece x;", "x", "piece", id="T-004-produced-only"),
            pytest.param("def 1 kg x;\np: 1 y* -> 500 g x;", "x", "kg", id="T-004-def-wins"),
            pytest.param("b: 1 y* -> 2 kg x;\na: 1 y* -> 500 g x;", "x", "g", id="T-004-first-output-by-process-name"),
        ],
    )
    def test_t004_feasibility_unit(self, tmp_path, source, product, expected_unit):
        seen = []

        class Spy(RecipeSolver):
            def __init__(self, ctx):
                super().__init__(ctx)
                seen.extend((qty, res.name) for qty, res in ctx.query.query)

        report_for(source, product, tmp_path, solver_cls=Spy)
        assert seen, "the solver was never asked"
        qty, name = seen[0]
        assert name == product
        assert (qty.val, qty.unit) == (1.0, expected_unit)

    def test_t010_unit_mismatch(self, capsys):
        err = cli_error(capsys, str(BAKERY), "--variants", "10 kg bun")
        assert "'kg' is not compatible with 'bun' (piece)" in err

    def test_t009_unknown_product(self, capsys):
        err = cli_error(capsys, str(BAKERY), "--variants", "bunn")
        assert "'bunn' is not produced or defined anywhere" in err

    def test_t021_time_unit(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "10 bun [organic]", "--time-unit", "h")
        assert data["time_unit"] == "h"
        brown = data["variants"][0]
        assert brown["choices"]["filling"]["variant"] == "brown_butter_cinnamon"
        assert brown["cheapest"]["time"] == 2.17


class TestFeasibility:
    def test_t005_infeasible_entry_excluded(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "bun [organic]")
        assert "cardamom" not in [v["choices"]["filling"]["variant"] for v in data["variants"]]

    def test_t006_over_approximated_binding_never_leaks(self, tmp_path, capsys):
        path = write_rf(tmp_path, OVER_APPROXIMATED)
        # `m` is in the catalog (possible tags cover [organic, filling]) ...
        ctx = RecipeParser().parse_file(path)
        report = build_report(ctx, "cake", "min")
        # ... but only the real organic filling has a valid plan.
        assert [e.entry.choices[0].variant for e in report.entries] == ["real"]
        data = cli_json(capsys, path, "--variants", "cake")
        assert [v["choices"]["f"]["variant"] for v in data["variants"]] == ["real"]

    def test_t007_no_slots_feasible(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "800 g bun_dough")
        assert data["slots"] == []
        assert len(data["variants"]) == 1
        entry = data["variants"][0]
        assert entry["choices"] == {}
        assert "cheapest" in entry and "fastest" in entry

    def test_t008_no_slots_infeasible(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "bun_dough [nonexistent_tag]")
        assert data["variants"] == []

    def test_t015_tools_ignored(self, tmp_path, capsys):
        path = write_rf(tmp_path, "def 1 kg flour;\nbake: 1 kg flour -> 10 bun with 1 oven;")
        data = cli_json(capsys, path, "--variants", "10 bun")
        assert len(data["variants"]) == 1

    def test_t016_make_ignored(self, tmp_path, capsys):
        base = "def 1 kg flour [cost: 1.00];\nbake [time: 10 min]: 1 kg flour -> 10 cake;\n"
        plain = write_rf(tmp_path, base, "plain.rf")
        with_make = write_rf(tmp_path, base + "[fastest] make 1 cake;\n", "with_make.rf")
        a = cli_json(capsys, plain, "--variants", "10 cake")
        b = cli_json(capsys, with_make, "--variants", "10 cake")
        assert a == b

    def test_t017_no_make(self, tmp_path, capsys):
        path = write_rf(tmp_path, "def 1 kg flour;\nbake: 1 kg flour -> 10 cake;\n")
        data = cli_json(capsys, path, "--variants", "cake")
        assert len(data["variants"]) == 1


class TestRendering:
    def test_t011_text_output(self, capsys):
        out = cli_output(capsys, str(BAKERY), "--variants", "10 bun [organic]")
        assert out.splitlines() == [
            "bun (10 piece) [organic] — slots: filling",
            "filling=brown_butter_cinnamon  cheapest: 8.38 € / 130 min  fastest: 8.98 € / 115 min",
            "filling=classic_cinnamon  cheapest: 8.74 € / 70 min  fastest: 9.34 € / 55 min",
        ]

    def test_t012_text_empty(self, capsys):
        out = cli_output(capsys, str(BAKERY), "--variants", "10 bun [pistachio]")
        assert out.strip() == "no variants of bun satisfy [pistachio]"

    def test_t012_text_empty_without_tags(self, tmp_path):
        report = report_for(NESTED, "bun", tmp_path)
        empty = dataclasses.replace(report, tags=(), entries=())
        assert render_text(empty) == "no variants of bun"

    @pytest.mark.parametrize(
        "sugar_slot, expected",
        [
            pytest.param(
                "sugar",
                [
                    "bun — slots: filling, sugar",
                    "filling=caramel_filling, sugar=brown_sugar",
                    "filling=caramel_filling, sugar=white_sugar",
                    "filling=classic_cinnamon",
                ],
                id="T-013-alphabetical-by-filling",
            ),
            pytest.param(
                # The nested slot now comes first in slot order, so the entry without it sorts first.
                "base_sugar",
                [
                    "bun — slots: base_sugar, filling",
                    "filling=classic_cinnamon",
                    "base_sugar=brown_sugar, filling=caramel_filling",
                    "base_sugar=white_sugar, filling=caramel_filling",
                ],
                id="T-013-absent-slot-first",
            ),
        ],
    )
    def test_t013_nested_sort(self, tmp_path, sugar_slot, expected):
        source = NESTED.replace("?sugar", f"?{sugar_slot}")
        assert render_text(report_for(source, "bun", tmp_path)).splitlines() == expected

    def test_t014_tags_header(self, capsys):
        data = cli_json(capsys, str(BAKERY), "--variants", "bun [organic, !contains_nuts]")
        assert data["tags"] == ["!contains_nuts", "organic"]

    def test_no_variants_entry_text(self, tmp_path):
        report = report_for("def 1 kg flour;\nbake: 1 kg flour -> 10 cake;", "cake", tmp_path)
        assert render_text(report) == "cake\n(no variants)"

    def test_json_omits_absent_currency_and_empty_choices(self, tmp_path):
        report = report_for("def 1 kg flour;\nbake: 1 kg flour -> 10 cake;", "10 cake", tmp_path)
        data = json.loads(render_json(report))
        assert "currency" not in data
        assert data["variants"][0]["choices"] == {}


class TestPasses:
    def _flaky(self, error: str, fail_on: str):
        class Flaky(RecipeSolver):
            def solve(self):
                (_, res), = self.query.query
                if fail_on in res.tags and self.query.goals[0] == "fastest":
                    raise ValueError(error)
                return super().solve()

        return Flaky

    def test_t018_both_passes_needed(self, tmp_path):
        flaky = self._flaky("No solution found: stubbed", "classic_cinnamon")
        source = BAKERY.read_text(encoding="utf-8")
        report = report_for(source, "10 bun", tmp_path, solver_cls=flaky)
        names = [e.entry.choices[0].variant for e in report.entries]
        assert "classic_cinnamon" not in names
        assert "brown_butter_cinnamon" in names

    def test_t019_other_errors_abort(self, tmp_path):
        flaky = self._flaky("Cycle detected involving process 'bake_oven'", "classic_cinnamon")
        source = BAKERY.read_text(encoding="utf-8")
        with pytest.raises(ValueError, match="Cycle detected involving process 'bake_oven'"):
            report_for(source, "10 bun", tmp_path, solver_cls=flaky)

    def test_t019_cli_exit_1(self, tmp_path, capsys):
        path = write_rf(tmp_path, "a: 1 g x -> 1 g y;\nb: 1 g y -> 1 g x;\n")
        err = cli_error(capsys, path, "--variants", "10 g x")
        assert err.startswith("Error: Cycle detected involving process")

    def test_missing_inner_ingredient_aborts(self, tmp_path, capsys):
        # `flour` has no def and no producer: a broken recipe, not an empty result.
        path = write_rf(tmp_path, "bake: 1 kg flour -> 10 cake;\n")
        err = cli_error(capsys, path, "--variants", "10 cake")
        assert "No process found to produce non-basic resource 'flour'" in err

    def test_unproducible_product_tags_give_empty_result(self, tmp_path, capsys):
        # With propagation off, nothing writes `organic` on `cake`: no plan, so an empty list and exit 0.
        path = write_rf(tmp_path, "propagation off;\ndef 1 kg flour;\nbake: 1 kg flour -> 10 cake;\n")
        data = cli_json(capsys, path, "--variants", "10 cake [organic]")
        assert data["variants"] == []


class TestOutputFiles:
    @pytest.mark.parametrize(
        "json_flag, target, expected",
        [
            pytest.param(True, "out/", "out/variants.json", id="T-020-json-dir"),
            pytest.param(True, "out/run", "out/run_variants.json", id="T-020-json-prefix"),
            pytest.param(False, "out/", "out/variants.txt", id="T-020-text-dir"),
            pytest.param(False, "out/run", "out/run_variants.txt", id="T-020-text-prefix"),
        ],
    )
    def test_t020_output_file(self, tmp_path, json_flag, target, expected):
        argv = [str(BAKERY), "--variants", "10 bun [organic]", "-o", str(tmp_path / target)]
        if target.endswith("/"):
            argv[-1] += "/"
        if json_flag:
            argv.append("--json")
        run_cli(*argv)
        written = tmp_path / expected
        assert written.exists()
        content = written.read_text(encoding="utf-8")
        if json_flag:
            assert json.loads(content) == golden("bakery-variants.json")
        else:
            assert content.splitlines()[0].startswith("bun (10 piece) [organic]")

    @pytest.mark.parametrize(
        "source, expected",
        [
            pytest.param(
                "convert 1 € = 7.48 DKK;\ndef 1 kg flour [cost: 2.00 €];\ndef 1 kg rye [cost: 15.00 DKK];\n"
                "bake: 1 kg flour, 1 kg rye -> 10 cake;",
                "€",
                id="T-022-convert",
            ),
            pytest.param("def 1 kg flour [cost: 2.00 €];\nbake: 1 kg flour -> 10 cake;", "€", id="T-022-cost-tags"),
            pytest.param("def 1 kg flour [cost: 2.00];\nbake: 1 kg flour -> 10 cake;", None, id="T-022-none"),
        ],
    )
    def test_t022_currency(self, tmp_path, capsys, source, expected):
        data = cli_json(capsys, write_rf(tmp_path, source), "--variants", "10 cake")
        assert data.get("currency") == expected
        assert ("currency" in data) == (expected is not None)
