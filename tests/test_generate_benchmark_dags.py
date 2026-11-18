import hashlib
import re
import sys
from pathlib import Path

import pytest

scripts_dir = Path(__file__).parent.parent / "scripts"
sys.path.append(str(scripts_dir))

import generate_benchmark_dags as gen
from resource_flow.models import RelationalGoal
from resource_flow.parser import RecipeParser
from resource_flow.solvers.recipe.recipe_solver import RecipeSolver


def generate(out: Path, *extra: str, nodes: int = 8, density: float = 0.4, files: int = 3, seed: int | None = 7) -> list[Path]:
    argv = ["--nodes", str(nodes), "--density", str(density), "--files", str(files), "--out", str(out)]
    if seed is not None:
        argv += ["--seed", str(seed)]
    gen.main(argv + list(extra))
    return sorted(out.glob("*.rf"))


def digest(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.read_bytes())
    return h.hexdigest()


# T-001
def test_t001_same_seed_is_byte_identical(tmp_path):
    a = generate(tmp_path / "a", "--slots", "2", "--intersect-ratio", "0.5")
    b = generate(tmp_path / "b", "--slots", "2", "--intersect-ratio", "0.5")
    assert [p.read_bytes() for p in a] == [p.read_bytes() for p in b]


# T-002: hashes come from the generator as it was before this ticket (with the stable resource dedupe, so --seed
# reproduces across processes), run with the same arguments and random.seed(seed).
@pytest.mark.parametrize(
    "seed, nodes, density, files, num_queries, expected",
    [
        (7, 8, 0.4, 3, 20, "a378c14f1955d4147ea079ca99525fb08f8d5f54bebb226f75b46e3d6e69804b"),
        (3, 12, 0.3, 4, 5, "358b450c21667204d621867c1c127c218fe53a12a04c78a279f632de894d0aac"),
    ],
    ids=["T-002-seed7", "T-002-seed3"],
)
def test_t002_back_compat(tmp_path, seed, nodes, density, files, num_queries, expected):
    paths = generate(tmp_path, "--slots", "0", "--intersect-ratio", "0", "--num_queries", str(num_queries),
                     nodes=nodes, density=density, files=files, seed=seed)
    assert digest(paths) == expected


# T-003
def test_t003_slot_count(tmp_path):
    for path in generate(tmp_path, "--slots", "3", "--options", "2"):
        text = path.read_text()
        assert set(re.findall(r"\?(slot_\d+) ", text)) == {"slot_0", "slot_1", "slot_2"}
        for i in range(3):
            assert len(re.findall(rf"^def 1 piece slot_{i}_opt_\d+ ", text, re.M)) == 2


# T-004
def test_t004_option_count(tmp_path):
    text = generate(tmp_path, "--slots", "1", "--options", "4")[0].read_text()
    defs = re.findall(r"^def .*$", text, re.M)
    assert len(defs) == 4
    assert all("slot_0_tag" in d for d in defs)


# T-005
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_t005_files_parse(tmp_path, seed):
    for path in generate(tmp_path, "--slots", "2", "--intersect-ratio", "0.5", seed=seed):
        ctx = RecipeParser().parse_file(str(path))
        wildcards = {r.slot for p in ctx.processes for _, r in p.inp if r.is_wildcard}
        assert wildcards == {"slot_0", "slot_1"}
        assert ctx.intersect_tags == {"flag_0", "flag_1"}


def declared_intersect(path: Path) -> list[str]:
    match = re.search(r"^intersect (.*);$", path.read_text(), re.M)
    return match.group(1).split(", ") if match else []


# T-006 (the generator declares from NUM_FLAGS = 4 flags)
def test_t006_intersect_ratio_rounds(tmp_path):
    for path in generate(tmp_path, "--slots", "1", "--intersect-ratio", "0.5"):
        assert declared_intersect(path) == ["flag_0", "flag_1"]
    assert len(declared_intersect(generate(tmp_path / "r", "--slots", "1", "--intersect-ratio", "0.3")[0])) == 1


# T-007
@pytest.mark.parametrize("ratio, expected", [("0", 0), ("1", 4)], ids=["T-007-zero", "T-007-one"])
def test_t007_intersect_bounds(tmp_path, ratio, expected):
    for path in generate(tmp_path, "--slots", "1", "--intersect-ratio", ratio):
        assert len(declared_intersect(path)) == expected
        if expected == 0:
            assert "intersect" not in path.read_text()
            assert "flag_" in path.read_text()  # flags still exist; they all combine by union


# T-008
@pytest.mark.parametrize(
    "bad",
    [["--intersect-ratio", "1.5"], ["--intersect-ratio", "-0.1"], ["--options", "0"], ["--slots", "-1"]],
    ids=["T-008-ratio-high", "T-008-ratio-low", "T-008-options", "T-008-slots"],
)
def test_t008_invalid_args(tmp_path, bad):
    with pytest.raises(SystemExit) as exc:
        gen.main(["--nodes", "5", "--density", "0.5", "--files", "1", "--out", str(tmp_path)] + bad)
    assert exc.value.code == 2


def test_t008_too_many_slots(tmp_path):
    with pytest.raises(SystemExit) as exc:
        gen.main(["--nodes", "3", "--density", "0.0", "--files", "1", "--out", str(tmp_path), "--slots", "1"])
    assert exc.value.code == 2


# T-009: until ticket 07 the solver neither expands wildcards nor propagates flags to outputs. The `off` case binds
# every slot to option 0 by hand (the binding the generator guarantees solvable) and drops the query flags. The `on`
# case uses the real wildcards and is a strict xfail: every seed below emits a flag query, so it must pass once 07 lands.
@pytest.mark.parametrize(
    "propagation",
    ["off", pytest.param("on", marks=pytest.mark.xfail(
        reason="ticket 07: the solver does not propagate flag tags to outputs yet", raises=ValueError, strict=True))],
    ids=["T-009-propagation-off", "T-009-propagation-on"],
)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_t009_generated_file_solves(tmp_path, seed, propagation):
    paths = generate(tmp_path, "--slots", "2", "--intersect-ratio", "0.5", "--num_queries", "3",
                     nodes=6, density=0.5, files=3, seed=seed)
    for path in paths:
        if propagation == "off":
            text = re.sub(r"\?(slot_\d+) \[slot_\d+_tag\]", r"\1_opt_0", path.read_text())
            text = re.sub(r" \[flag_\d+\]", "", text)
            path.write_text("propagation off;\n\n" + text)
        ctx = RecipeParser().parse_file(str(path))
        dag = RecipeSolver(ctx).solve()
        assert dag.processes, f"empty plan for {path.name}"
        relational = [g for g in ctx.query.goals if isinstance(g, RelationalGoal)]
        assert all(g.evaluate(dag) for g in relational), f"unmet target in {path.name}"


# T-010
def path_flags(ctx, resource: str) -> set[str]:
    """Independent oracle: flags `resource` carries on the option-0 path, by the spec's union/intersect rule."""
    producers = {r.name: p for p in ctx.processes for _, r in p.out}
    option_flags = {d.name: {t for t in d.resource.tags if t.startswith("flag_")} for d in ctx.defs}

    def flags_of(name: str) -> set[str]:
        if name in option_flags:
            return option_flags[name]
        if name not in producers:
            return set()  # a basic input carries no flags
        inputs = [flags_of(f"{r.slot}_opt_0" if r.is_wildcard else r.name) for _, r in producers[name].inp]
        union = set().union(*inputs) - ctx.intersect_tags
        common = set.intersection(*inputs) & ctx.intersect_tags
        return union | common

    return flags_of(resource)


def test_t010_query_flags_are_reachable(tmp_path):
    queried = 0
    for seed in range(6):
        for path in generate(tmp_path / str(seed), "--slots", "3", "--intersect-ratio", "0.5", files=6, seed=seed):
            ctx = RecipeParser().parse_file(str(path))
            for _, r in ctx.query.query:
                for flag in r.tags - {"basic"}:
                    queried += 1
                    assert flag in path_flags(ctx, r.name), f"{flag} unreachable for {r.name} in {path.name}"
    assert queried > 0, "generator never emitted a flag query; the check above proved nothing"


def test_t010_reachable_flags_follow_propagation_rules():
    def proc(name, inputs, out):
        return gen.Process(name=name, inputs=inputs, outputs=[(1.0, out)])

    def flags(intersect, res):
        return gen.reachable_flags(processes, scales, [slot], frozenset(intersect), res)

    slot = gen.Slot("slot_0", [gen.SlotOption("slot_0_opt_0", 1.0, ["flag_0", "flag_1"])])
    processes = [
        proc("p0", [(1.0, "?slot_0", 0.0)], "mid"),
        proc("p1", [(1.0, "mid", 0.0), (1.0, "base_1", 1.0)], "top"),
    ]
    scales = {"p0": 1.0, "p1": 1.0}
    assert flags([], "mid") == {"flag_0", "flag_1"}
    assert flags([], "top") == {"flag_0", "flag_1"}  # union flags flow past a flag-less input
    assert flags(["flag_0"], "mid") == {"flag_0", "flag_1"}
    assert flags(["flag_0"], "top") == {"flag_1"}  # intersect flag dies at the base input without it
