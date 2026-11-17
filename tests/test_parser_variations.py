from pathlib import Path

import pytest

from resource_flow.models import Quantity, Resource
from resource_flow.parser import RecipeParser

PROTOTYPES = Path(__file__).parent.parent / "docs" / "prototypes" / "variations"
VARIANTS_USAGE = r'--variants expects "\[QTY \[UNIT\]\] PRODUCT \[TAG, \.\.\.\]" with flag tags only'


@pytest.fixture(scope="module")
def parser():
    return RecipeParser()


def parse(parser, src, tmp_path, name="entry.rf"):
    return parser.parse_string(src, str(tmp_path / name))


def wildcards(ctx):
    return [r for p in ctx.processes for _, r in p.inp if r.is_wildcard]


# --- Wildcards -------------------------------------------------------------

def test_t001_wildcard_parse(parser, tmp_path):
    ctx = parse(parser, "fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];", tmp_path)
    (proc,) = ctx.processes
    qty, res = next((q, r) for q, r in proc.inp if r.is_wildcard)
    assert res.is_wildcard
    assert res.slot == "filling"
    assert res.name == "?filling"
    assert res.tags == {"butter_filling"}
    assert qty == Quantity(200, "g")


def test_t002_wildcard_required_and_negated(parser, tmp_path):
    ctx = parse(parser, "p: 1 g ?x [a, b, !c] -> 1 g out;", tmp_path)
    (res,) = wildcards(ctx)
    assert res.tags == {"a", "b"}
    assert res.negated_tags == {"c"}


@pytest.mark.parametrize("inp", ["1 g ?x", "1 g ?x [!c]"], ids=["T-003-no-tags", "T-003-only-negated"])
def test_t003_wildcard_needs_positive_tag(parser, tmp_path, inp):
    with pytest.raises(ValueError, match=r"p: wildcard \?x needs at least one required tag"):
        parse(parser, f"p: {inp} -> 1 g out;", tmp_path)


def test_t004_wildcard_in_output(parser, tmp_path):
    with pytest.raises(ValueError, match="wildcards are only allowed in process inputs"):
        parse(parser, "p: 1 g a -> 1 g ?x [t];", tmp_path)


@pytest.mark.parametrize(
    "src",
    [
        "def 1 g ?x [t];",
        "let m = 1 g ?x [t]; p: m -> 1 g out;",
        "make 1 g ?x [t];",
    ],
    ids=["T-005-def", "T-005-let", "T-005-make"],
)
def test_t005_wildcard_in_def_let_make(parser, tmp_path, src):
    with pytest.raises(ValueError, match="wildcards are only allowed in process inputs"):
        parse(parser, src, tmp_path)


def test_t006_wildcard_basic(parser, tmp_path):
    with pytest.raises(ValueError, match=r"p: wildcard \?x cannot be basic"):
        parse(parser, "p: 200 g ?x * [a] -> 1 g out;", tmp_path)


def test_t007_prototypes_parse(parser):
    bakery = parser.parse_file(str(PROTOTYPES / "bakery.rf"))
    chilli = parser.parse_file(str(PROTOTYPES / "chilli.rf"))
    assert len(wildcards(bakery)) == 1
    assert len(wildcards(chilli)) == 4


# --- Intersect -------------------------------------------------------------

def test_t008_intersect(parser, tmp_path):
    ctx = parse(parser, "intersect organic, vegan;", tmp_path)
    assert ctx.intersect_tags == {"organic", "vegan"}


def test_t009_intersect_merge_module_and_import(parser, tmp_path):
    (tmp_path / "dough.rf").write_text("intersect b;\nknead: 1 g flour -> 1 g dough;", encoding="utf-8")
    src = 'use "dough.rf";\nmod m { intersect a; }\n'
    ctx = parse(parser, src, tmp_path)
    assert ctx.intersect_tags == {"a", "b"}


def test_t010_intersect_idempotent(parser, tmp_path):
    ctx = parse(parser, "intersect a; intersect a, a;", tmp_path)
    assert ctx.intersect_tags == {"a"}


@pytest.mark.parametrize(
    "tag,message",
    [
        ("cost", "intersect: 'cost' is a metric, not a flag tag"),
        ("time", "intersect: 'time' is a metric, not a flag tag"),
        ("discrete", "intersect: 'discrete' is a definition property, not a flag tag"),
        ("basic", "intersect: 'basic' is a definition property, not a flag tag"),
    ],
    ids=["T-011-cost", "T-011-time", "T-011-discrete", "T-011-basic"],
)
def test_t011_intersect_invalid(parser, tmp_path, tag, message):
    with pytest.raises(ValueError, match=message):
        parse(parser, f"intersect {tag};", tmp_path)


# --- Propagation -----------------------------------------------------------

def test_t012_propagation_default(parser, tmp_path):
    assert parse(parser, "p: 1 g a -> 1 g b;", tmp_path).propagation is True


@pytest.mark.parametrize("mode,expected", [("off", False), ("on", True)], ids=["T-013-off", "T-013-on"])
def test_t013_propagation_set(parser, tmp_path, mode, expected):
    assert parse(parser, f"propagation {mode};", tmp_path).propagation is expected


def test_t014_propagation_in_imported_file(parser, tmp_path):
    (tmp_path / "dough.rf").write_text("propagation off;\nknead: 1 g flour -> 1 g dough;", encoding="utf-8")
    with pytest.raises(ValueError, match=r"propagation may only be set in the entry file \(found in dough\.rf\)"):
        parse(parser, 'use "dough.rf";', tmp_path)


def test_t015_propagation_in_module_block(parser, tmp_path):
    with pytest.raises(ValueError, match=r"propagation may only be set in the entry file \(found in entry\.rf\)"):
        parse(parser, "mod m { propagation off; }", tmp_path)


def test_t016_propagation_twice(parser, tmp_path):
    with pytest.raises(ValueError, match=r"propagation is already set \(line 1\)"):
        parse(parser, "propagation off;\npropagation off;", tmp_path)


# --- Output tags -----------------------------------------------------------

def test_t017_output_contradiction(parser, tmp_path):
    with pytest.raises(ValueError, match=r"p: output 'bun' both sets and negates 'frozen'"):
        parse(parser, "p: 1 g a -> 10 bun [frozen, !frozen];", tmp_path)


def test_t018_output_negation_allowed(parser, tmp_path):
    ctx = parse(parser, "p: 1 g a -> 300 g vegetables [!frozen];", tmp_path)
    (proc,) = ctx.processes
    (_, out) = next(iter(proc.out))
    assert out.negated_tags == {"frozen"}


# --- Process defaults ------------------------------------------------------

def test_t019_process_defaults(parser, tmp_path):
    (tmp_path / "mod1.rf").write_text("bake_bread: 1 g flour -> 1 g bread;", encoding="utf-8")
    ctx = parse(parser, 'use "mod1.rf";\nlocal: 1 g a -> 1 g b;\nmod m { inner: 1 g a -> 1 g c; }', tmp_path)
    names = {p.name for p in ctx.processes}
    assert "mod1::bake_bread" in names
    for p in ctx.processes:
        assert p.template_name == p.name
        assert p.assignment == ()


# --- --variants argument ---------------------------------------------------

def test_t020_variants_arg_full(parser):
    qty, res = parser.parse_variants_arg("10 bun [organic, !contains_nuts]")
    assert qty == Quantity(10, None)
    assert res == Resource("bun", tags={"organic"}, negated_tags={"contains_nuts"})


@pytest.mark.parametrize(
    "text,qty,res",
    [
        ("bun", None, Resource("bun")),
        ("2600 g chilli", Quantity(2600, "g"), Resource("chilli")),
    ],
    ids=["T-021-bare", "T-021-qty-unit"],
)
def test_t021_variants_arg_optional_parts(parser, text, qty, res):
    assert parser.parse_variants_arg(text) == (qty, res)


@pytest.mark.parametrize("text", ["", "0 bun", "-1 bun", "g bun"], ids=["T-022-empty", "T-022-zero", "T-022-negative", "T-022-unit-only"])
def test_t022_variants_arg_quantity(parser, text):
    with pytest.raises(ValueError, match=VARIANTS_USAGE):
        parser.parse_variants_arg(text)


@pytest.mark.parametrize(
    "text",
    ["bun [min cost]", "bun [cost: 2]", "bun [time <= 5]", "bun [cheapest]", "bun *"],
    ids=["T-023-min", "T-023-kv", "T-023-rel", "T-023-goal-keyword", "T-023-basic"],
)
def test_t023_variants_arg_tags(parser, text):
    with pytest.raises(ValueError, match=VARIANTS_USAGE):
        parser.parse_variants_arg(text)


def test_t024_variants_arg_junk(parser):
    with pytest.raises(ValueError, match=VARIANTS_USAGE):
        parser.parse_variants_arg("10 bun [organic] --json")


# --- Review additions (not test-plan rows) ---------------------------------

@pytest.mark.parametrize("tags", ["[weight: 2]", "[discrete]", "[discrete, !c]"], ids=["kv-only", "discrete-only", "discrete-and-negated"])
def test_wildcard_needs_flag_tag_not_kv_or_property(parser, tmp_path, tags):
    with pytest.raises(ValueError, match=r"p: wildcard \?x needs at least one required tag"):
        parse(parser, f"p: 1 g ?x {tags} -> 1 g out;", tmp_path)


def test_wildcard_with_flag_and_kv_tag_parses(parser, tmp_path):
    (res,) = wildcards(parse(parser, "p: 1 g ?x [a, weight: 2] -> 1 g out;", tmp_path))
    assert "a" in res.tags


@pytest.mark.parametrize(
    "src,message",
    [
        ("[fast]: 1 g ?x -> 1 g b;", r"^wildcard \?x needs at least one required tag$"),
        ("[fast]: 1 g a -> 1 g b [f, !f];", r"^output 'b' both sets and negates 'f'$"),
    ],
    ids=["wildcard", "output-contradiction"],
)
def test_tag_only_header_errors_have_no_empty_label(parser, tmp_path, src, message):
    with pytest.raises(ValueError, match=message):
        parse(parser, src, tmp_path)


@pytest.mark.parametrize(
    "text",
    ["bun [basic]", "bun [discrete]", "bun [!a, a]", "10 g"],
    ids=["basic", "discrete", "set-and-negated", "unit-as-product"],
)
def test_variants_arg_rejects_non_flag_tags_and_unit_product(parser, text):
    with pytest.raises(ValueError, match=VARIANTS_USAGE):
        parser.parse_variants_arg(text)
