"""Real-tag annotation and tag validation of a scaled DAG.

Shared by both solvers for generate-then-validate: `annotate_tags` fills
`DAGEdge.tags` bottom-up, `validate` checks every requirement against them.

Which edges feed an input
-------------------------
Edges are matched to a requirement by resource name:

- a producer edge into the process, and a supplier edge aimed at the process
  (a basic top-up), always feed it; several feeds are intersected;
- a supplier edge with no target is the solver's demand for that resource,
  aggregated by name (`solvers.common.build_dag_from_solution`). It feeds only
  requirements that have no direct feed. Otherwise a raw supply would cancel
  the work of a same-named process, e.g. `thaw: vegetables [frozen] ->
  vegetables [!frozen]` would never yield thawed vegetables downstream.

A requirement with no feeding edge contributes nothing and cannot be violated.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass

from .dag import DAG, QUERY_TARGET, DAGEdge
from .models import Process, Query, Resource
from .tags import combine_output_tags, is_flag_tag


@dataclass(frozen=True)
class Violation:
    """A tag requirement that the real tags of the feeding edge(s) don't satisfy.

    Not orderable: `validate` returns violations sorted by `sort_key`.
    """

    process: str | None  # None = the query
    resource: str
    missing: frozenset[str]  # required tags absent
    forbidden: frozenset[str]  # negated tags present

    def sort_key(self) -> tuple[bool, str, str, tuple[str, ...], tuple[str, ...]]:
        """Query violations first, then by process, resource and tag names."""
        return (
            self.process is not None,
            self.process or "",
            self.resource,
            tuple(sorted(self.missing)),
            tuple(sorted(self.forbidden)),
        )


def _flag_tags(res: Resource) -> frozenset[str]:
    return frozenset(t for t in res.tags if is_flag_tag(t))


def _intersect(tag_sets: list[frozenset[str]]) -> frozenset[str]:
    return frozenset.intersection(*tag_sets) if tag_sets else frozenset()


def _direct_or_demand(direct: list[DAGEdge], demand: list[DAGEdge]) -> list[DAGEdge]:
    """Direct feeds win; the untargeted demand edge only fills in when there are none."""
    return direct if direct else demand


def _feeding_edges(dag: DAG, proc: Process, res: Resource) -> list[DAGEdge]:
    """Edges that supply input `res` of `proc` (see the module docstring)."""
    direct: list[DAGEdge] = []
    demand: list[DAGEdge] = []
    for e in dag.edges:
        if e.resource.name != res.name:
            continue
        if e.targets(proc):
            direct.append(e)
        elif e.from_supplier and e.target is None:
            demand.append(e)
    return _direct_or_demand(direct, demand)


def _query_feeding_edges(dag: DAG, res: Resource) -> list[DAGEdge]:
    direct: list[DAGEdge] = []
    demand: list[DAGEdge] = []
    for e in dag.edges:
        if e.resource.name != res.name:
            continue
        if e.target == QUERY_TARGET:
            direct.append(e)
        elif e.from_supplier and e.target is None:
            demand.append(e)
    return _direct_or_demand(direct, demand)


def _topological_order(dag: DAG) -> list[Process]:
    """Producers before consumers; ties and cycle members in name order."""
    procs: dict[str, Process] = {n.process.name: n.process for n in dag.nodes}
    for e in dag.edges:
        if isinstance(e.source, Process):
            procs.setdefault(e.source.name, e.source)

    consumers: dict[str, set[str]] = {name: set() for name in procs}
    pending: dict[str, int] = {name: 0 for name in procs}
    for e in dag.edges:
        if isinstance(e.source, Process) and isinstance(e.target, Process):
            src, tgt = e.source.name, e.target.name
            if src != tgt and tgt in procs and tgt not in consumers[src]:
                consumers[src].add(tgt)
                pending[tgt] += 1

    ready = [name for name, n in pending.items() if n == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for tgt in consumers[name]:
            pending[tgt] -= 1
            if pending[tgt] == 0:
                heapq.heappush(ready, tgt)

    # A DAG shouldn't contain a cycle; if it does, evaluate the rest in name order.
    seen = set(order)
    order.extend(sorted(name for name in procs if name not in seen))
    return [procs[name] for name in order]


def annotate_tags(dag: DAG, intersect_tags: frozenset[str], propagation: bool) -> None:
    """Fill `DAGEdge.tags` with the real flag tags, bottom-up in topological order.

    Overwrites any earlier annotation, so it is safe to call repeatedly.
    """
    output_tags: dict[str, dict[str, frozenset[str]]] = {}

    def edge_tags(e: DAGEdge) -> frozenset[str]:
        if isinstance(e.source, Process):
            # A producer not yet evaluated can only happen inside a cycle.
            return output_tags.get(e.source.name, {}).get(e.resource.name, frozenset())
        return _flag_tags(e.resource)

    for proc in _topological_order(dag):
        input_sets: list[frozenset[str]] = []
        for _, res_in in sorted(proc.inp, key=lambda qr: qr[1].name):
            feeds = _feeding_edges(dag, proc, res_in)
            if feeds:
                input_sets.append(_intersect([edge_tags(e) for e in feeds]))
        variant_tags = frozenset(v for _, v in proc.assignment)

        # Outputs sharing a name can't be told apart on an edge: keep what all of them carry.
        by_name: dict[str, list[frozenset[str]]] = {}
        for _, res_out in proc.out:
            by_name.setdefault(res_out.name, []).append(
                combine_output_tags(
                    input_sets,
                    _flag_tags(res_out),
                    frozenset(res_out.negated_tags),
                    variant_tags,
                    intersect_tags,
                    propagation,
                )
            )
        output_tags[proc.name] = {name: _intersect(sets) for name, sets in by_name.items()}

    for e in dag.edges:
        e.tags = edge_tags(e)


def _check(process: str | None, res: Resource, feeds: list[DAGEdge]) -> Violation | None:
    if not feeds:
        return None
    tags = _intersect([e.tags for e in feeds])
    missing = _flag_tags(res) - tags
    forbidden = frozenset(res.negated_tags) & tags
    if missing or forbidden:
        return Violation(process, res.name, missing, forbidden)
    return None


def validate(
    dag: DAG, query: Query, intersect_tags: frozenset[str], propagation: bool
) -> list[Violation]:
    """Return the tag violations of `dag`, sorted by `Violation.sort_key`. Empty means valid.

    Checks every process input and every query item against the real tags of the
    edge(s) feeding it. Tool requirements and relational goals are out of scope.
    """
    annotate_tags(dag, intersect_tags, propagation)
    found: list[Violation | None] = []
    for node in dag.nodes:
        proc = node.process
        for _, res_in in proc.inp:
            found.append(_check(proc.name, res_in, _feeding_edges(dag, proc, res_in)))
    for _, res_q in query.query:
        found.append(_check(None, res_q, _query_feeding_edges(dag, res_q)))
    return sorted((v for v in found if v is not None), key=Violation.sort_key)
