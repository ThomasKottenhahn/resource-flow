import io
import json
import re
import sys

from resource_flow.dag import DAG, DAGEdge, DAGNode
from resource_flow.models import Process, Quantity, Query, Resource
from resource_flow.visualization import Visualizer

EXPANSION_ID = "fill<filling=classic_cinnamon>"


def _q(val: float = 1.0, unit: str = "piece") -> Quantity:
    return Quantity(val, unit)


def _fill_dag(annotated: bool = True, query_tags: set[str] | None = None, out_tags: set[str] | None = None):
    """dough + classic_cinnamon -> bun via the expansion `fill<filling=classic_cinnamon>`."""
    dough = Resource("dough")
    cinnamon = Resource("classic_cinnamon", basic=True, cost=1.0)
    veg = Resource("vegetables", negated_tags={"frozen"})
    bun = Resource("bun", tags=out_tags if out_tags is not None else set())

    proc = Process(
        original_label="fill",
        inp={(_q(), dough), (_q(), cinnamon), (_q(), veg)},
        out={(_q(), bun)},
        template_name="fill",
        fully_qualified_label=EXPANSION_ID,
        assignment=(("filling", "classic_cinnamon"),),
    )
    dough_proc = Process("mix", inp=set(), out={(_q(), dough)})

    edges = [
        DAGEdge(dough_proc, proc, dough, _q()),
        DAGEdge(None, proc, cinnamon, _q()),
        DAGEdge(None, proc, veg, _q()),
        DAGEdge(proc, "Query", bun, _q()),
    ]
    if annotated:
        edges[3].tags = frozenset({"organic", "filled", "classic_cinnamon"})
        edges[1].tags = frozenset()
        edges[2].tags = frozenset({"organic"})
    dag = DAG(nodes=[DAGNode(dough_proc, 1.0), DAGNode(proc, 1.0)], edges=edges)
    query = Query(query={(_q(), Resource("bun", tags=query_tags or set()))})
    demands = {"classic_cinnamon": _q(), "vegetables": _q()}
    basics = {"classic_cinnamon": [cinnamon]}
    return Visualizer(dag, demands, {}, basics, query)


def _json(viz: Visualizer) -> dict:
    return json.loads(viz.generate_json())


def _step(data: dict, name: str = "fill") -> dict:
    return next(s for s in data["plan"] if s["process"] == name)


def _plan_text(viz: Visualizer) -> str:
    buf = io.StringIO()
    sys.stdout = buf
    try:
        viz.print_plan()
    finally:
        sys.stdout = sys.__stdout__
    return buf.getvalue()


def _walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_keys(v)


def test_t001_json_name_is_template_name():
    viz = _fill_dag()
    out = viz.generate_json()
    data = json.loads(out)
    assert _step(data)["process"] == "fill"
    assert "<" not in out
    # Graph ids come from the template name too, so the expansion leaves no trace.
    assert "filling" not in out
    fill_node = next(n for n in data["graph"]["nodes"] if n.get("name") == "fill")
    assert fill_node["id"] == "fill"


def test_t002_json_input_shows_chosen_variant():
    viz = _fill_dag()
    step = _step(_json(viz))
    variant_inputs = [i for i in step["inputs"] if i["name"] == "classic_cinnamon"]
    assert len(variant_inputs) == 1
    assert variant_inputs[0]["is_basic"] is True
    # The variant is visible only as the input name, not as a slot or extra field.
    assert "filling" not in json.dumps(step)


def test_t003_json_output_tags_are_real_tags():
    viz = _fill_dag()
    out = _step(_json(viz))["outputs"][0]
    assert out["tags"] == ["classic_cinnamon", "filled", "organic"]


def test_t004_json_input_keeps_negations():
    viz = _fill_dag()
    veg = next(i for i in _step(_json(viz))["inputs"] if i["name"] == "vegetables")
    assert "!frozen" in veg["tags"]
    assert "organic" in veg["tags"]


def test_t005_no_variant_key():
    viz = _fill_dag()
    assert "variant" not in set(_walk_keys(_json(viz)))


def test_t006_text_plan_uses_source_label():
    viz = _fill_dag()
    text = _plan_text(viz)
    assert "Step 2: fill " in text
    assert EXPANSION_ID not in text
    assert "<" not in text


def test_t007_mermaid_two_expansions_unique_valid_ids():
    procs = []
    edges = []
    for variant in ("mild", "hot"):
        p = Process(
            original_label="season",
            inp=set(),
            out={(_q(), Resource("sauce"))},
            template_name="season",
            fully_qualified_label=f"season<consistency={variant}>",
            assignment=(("consistency", variant),),
        )
        procs.append(p)
        edges.append(DAGEdge(p, "Query", Resource("sauce"), _q()))
    dag = DAG(nodes=[DAGNode(p, 1.0) for p in procs], edges=edges)
    query = Query(query={(_q(), Resource("sauce"))})
    viz = Visualizer(dag, {}, {}, {}, query)
    mermaid = viz.generate_mermaid()

    assert "<" not in mermaid and "consistency=" not in mermaid
    decls = re.findall(r"^    (\S+)\[\"season", mermaid, flags=re.M)
    assert len(decls) == 2
    assert len(set(decls)) == 2
    assert all(re.fullmatch(r"[A-Za-z0-9_]+", d) for d in decls)
    assert mermaid.count("season (x1.00)") == 2
    # Edge lines use the same declared ids.
    edge_sources = re.findall(r"^    (\S+) -->\|.*\| Query$", mermaid, flags=re.M)
    assert sorted(edge_sources) == sorted(decls)

    # JSON ids stay unique as well, numbered from the template name.
    json_ids = [n["id"] for n in _json(viz)["graph"]["nodes"] if n["type"] == "process"]
    assert sorted(json_ids) == ["season", "season_2"]


def test_t008_module_labels_unchanged():
    res = Resource("bread")
    proc = Process(
        original_label="bake_bread",
        inp=set(),
        out={(_q(), res)},
        fully_qualified_label="mod1_bake_bread",
    )
    dag = DAG(nodes=[DAGNode(proc, 1.0)], edges=[DAGEdge(proc, "Query", res, _q())])
    viz = Visualizer(dag, {}, {}, {}, Query(query={(_q(), Resource("bread"))}))
    data = _json(viz)
    assert data["plan"][0]["process"] == "mod1_bake_bread"
    node = data["graph"]["nodes"][0]
    assert node["id"] == "mod1_bake_bread"
    assert node["name"] == "bake_bread"
    edge = next(e for e in data["graph"]["edges"] if e["target"] == "Query")
    assert edge["source"] == "mod1_bake_bread"

    mermaid = viz.generate_mermaid()
    assert '    mod1_bake_bread["bake_bread (x1.00)"]' in mermaid
    assert re.search(r"^    mod1_bake_bread -->\|.*bread.*\| Query$", mermaid, flags=re.M)
    assert "Step 1: bake_bread " in _plan_text(viz)


def test_t009_unannotated_edges_fall_back():
    viz = _fill_dag(annotated=False, out_tags={"filled"})
    data = _json(viz)
    step = _step(data)
    assert step["outputs"][0]["tags"] == ["filled"]
    veg = next(i for i in step["inputs"] if i["name"] == "vegetables")
    assert veg["tags"] == ["!frozen"]

    graph_edges = {(e["resource"], e["target"]): e["tags"] for e in data["graph"]["edges"]}
    assert graph_edges[("bun", "Query")] == ["filled"]
    assert graph_edges[("vegetables", "fill")] == ["!frozen"]


def test_t010_query_output_does_not_rematch_static_tags():
    # Unannotated, so nothing but the edge to Query says the bun is the query output.
    viz = _fill_dag(annotated=False, query_tags={"organic"}, out_tags=set())
    data = _json(viz)
    to_query = [e for e in data["graph"]["edges"] if e["target"] == "Query"]
    assert [(e["source"], e["resource"]) for e in to_query] == [("fill", "bun")]

    mermaid = viz.generate_mermaid()
    query_lines = [line for line in mermaid.splitlines() if line.endswith("| Query")]
    assert len(query_lines) == 1
    assert re.fullmatch(r'    fill_filling_classic_cinnamon_ -->\|"1\.00 piece bun"\| Query', query_lines[0])
    # Not reported as a missing basic resource either.
    assert "basic_bun" not in mermaid
