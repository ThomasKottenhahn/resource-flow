"""Preparation, scaling and goal-scoring pieces shared by the exact and the local search solver."""
from __future__ import annotations
import math
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable

from .. import variants
from ..dag import DAG, DAGEdge, DAGNode, QUERY_TARGET
from ..models import BasicResourceDef, ProgramContext, Process, Quantity, Query, Resource
from ..variants import ExpansionResult

TagMatcher = Callable[[Resource, Resource], bool]

Wiring = dict[tuple[str | None, Resource], str]
"""Pinned feeds of one candidate: (consumer process name, or None for the query; requirement) -> producer name.

A requirement missing from the wiring is fed by any producer whose output the
tag matcher accepts (see `feeds_requirement`).
"""


def feeds_requirement(
    matches: TagMatcher,
    wiring: Wiring,
    producer: Process,
    output: Resource,
    consumer: str | None,
    requirement: Resource,
) -> bool:
    """Does `output` of `producer` feed `requirement` of `consumer` (None = the query)?

    A pinned requirement is fed by its pinned producer only; any other one by
    every output of the same name that `matches` accepts.
    """
    if output.name != requirement.name:
        return False
    pinned = wiring.get((consumer, requirement))
    if pinned is not None:
        return producer.name == pinned
    return matches(requirement, output)


@dataclass(frozen=True)
class PreparedProgram:
    """A program ready to solve: process templates expanded once, plus the tag flags."""
    processes: list[Process]                  # expanded
    defs: list[BasicResourceDef | Resource]   # the legacy constructor also accepts plain resources
    query: Query
    intersect_tags: frozenset[str]
    propagation: bool
    expansion: ExpansionResult

    @property
    def variant_tags(self) -> frozenset[str]:
        """Every variant value an expansion carries; matched strictly by the solvers."""
        return frozenset(v for p in self.expansion.processes for _, v in p.assignment)


def prepare_parts(
    processes: Iterable[Process],
    query: Query,
    defs: list[BasicResourceDef | Resource] | None = None,
    intersect_tags: frozenset[str] = frozenset(),
    propagation: bool = True,
) -> PreparedProgram:
    """Expand the templates once and write expansion warnings to stderr."""
    defs = list(defs or [])
    basic_defs = [d for d in defs if isinstance(d, BasicResourceDef)]
    expansion = variants.expand(list(processes), basic_defs, propagation)
    for warning in expansion.warnings:
        print(warning, file=sys.stderr)
    return PreparedProgram(
        processes=list(expansion.processes),
        defs=defs,
        query=query,
        intersect_tags=frozenset(intersect_tags),
        propagation=propagation,
        expansion=expansion,
    )


def prepare(ctx: ProgramContext) -> PreparedProgram:
    """Prepare a parsed program for solving."""
    return prepare_parts(ctx.processes, ctx.query, ctx.defs, ctx.intersect_tags, ctx.propagation)

ScaledCandidate = tuple[
    DAG, list[Process], dict[str, Resource], dict[str, float], dict[str, Quantity], dict[str, Quantity]
]


@dataclass(frozen=True)
class SolveContext:
    """Everything the scaling functions read from a solver."""
    basic_resources: dict[str, list[Resource]]
    resource_defs: dict[Resource, BasicResourceDef]
    query: Query
    matches_tags: TagMatcher


def _default_basic(ctx: SolveContext, name: str) -> Resource | None:
    global_res_list = ctx.basic_resources.get(name, [])
    return next((r for r in global_res_list if r.cost > 0), global_res_list[0] if global_res_list else None)


def build_dag_from_solution(
    ctx: SolveContext,
    processes: list[Process],
    process_scales: dict[str, float],
    demands: dict[str, Quantity],
    dag_basic_resources: dict[str, Resource],
    wiring: Wiring | None = None,
) -> DAG:
    """Construct a DAG with nodes (process + scale) and edges (resource flows).

    Each requirement is fed by its first feeding producer (see `feeds_requirement`).
    """
    wiring = wiring or {}
    nodes = [DAGNode(process=p, scale=process_scales[p.name]) for p in processes]
    edges: list[DAGEdge] = []

    for proc in processes:
        scale = process_scales[proc.name]
        for qty_in, res_in in proc.inp:
            source = next(
                (
                    p
                    for p in processes
                    if any(feeds_requirement(ctx.matches_tags, wiring, p, out, proc.name, res_in) for _, out in p.out)
                ),
                None,
            )
            if source is not None and source != proc:
                edges.append(DAGEdge(source=source, target=proc, resource=res_in, quantity=qty_in * scale))

    for name, qty in demands.items():
        basic_res = dag_basic_resources.get(name)
        if not basic_res:
            basic_res = _default_basic(ctx, name)
        if basic_res:
            supplier = None
            if basic_res in ctx.resource_defs:
                supplier = ctx.resource_defs[basic_res].supplier
            edges.append(DAGEdge(source=supplier, target=None, resource=basic_res, quantity=qty))

    for proc in processes:
        scale = process_scales[proc.name]
        for qty_out, res_out in proc.out:
            if any(
                feeds_requirement(ctx.matches_tags, wiring, proc, res_out, None, q_res)
                for _, q_res in ctx.query.query
            ):
                edges.append(DAGEdge(source=proc, target=QUERY_TARGET, resource=res_out, quantity=qty_out * scale))

    return DAG(nodes=nodes, edges=edges)


def scale_topology(
    ctx: SolveContext,
    processes: list[Process],
    basic_reqs: dict[str, Resource],
    wiring: Wiring | None = None,
) -> tuple[DAG, dict[str, float], dict[str, Quantity], dict[str, Quantity]]:
    """Calculate scale factors for all processes in the topology and construct its fully scaled DAG."""
    demands: dict[str, Quantity] = {}
    for qty, res in ctx.query.query:
        if res.name in demands:
            demands[res.name] += qty
        else:
            demands[res.name] = qty

    surplus: dict[str, Quantity] = {}
    process_scales: dict[str, float] = {}

    for proc in reversed(processes):
        scale_factor = 0.0
        for qty_out, res_out in proc.out:
            if res_out.name in demands:
                demand_qty = demands[res_out.name]
                converted_demand = demand_qty.convert_to(qty_out.unit)
                scale = converted_demand.val / qty_out.val
                if scale > scale_factor:
                    scale_factor = scale

        if any("discrete" in res_out.tags for _, res_out in proc.out):
            scale_factor = float(math.ceil(scale_factor))

        process_scales[proc.name] = scale_factor

        for qty_out, res_out in proc.out:
            produced = qty_out * scale_factor
            demanded = Quantity(0.0, qty_out.unit)
            if res_out.name in demands:
                demanded = demands[res_out.name].convert_to(qty_out.unit)
                del demands[res_out.name]

            if produced.val > demanded.val:
                excess = produced - demanded
                if res_out.name in surplus:
                    surplus[res_out.name] += excess
                else:
                    surplus[res_out.name] = excess

        for qty_in, res_in in proc.inp:
            needed = qty_in * scale_factor

            if res_in.name in surplus and surplus[res_in.name].val > 0:
                available = surplus[res_in.name].convert_to(qty_in.unit)
                if available.val >= needed.val:
                    surplus[res_in.name] = (available - needed).convert_to(surplus[res_in.name].unit)
                    needed = Quantity(0.0, qty_in.unit)
                else:
                    needed -= available
                    surplus[res_in.name] = Quantity(0.0, surplus[res_in.name].unit)

            if needed.val > 0:
                if res_in.name in demands:
                    demands[res_in.name] += needed
                else:
                    demands[res_in.name] = needed

    for name, qty in demands.items():
        basic_res = basic_reqs.get(name)
        if not basic_res:
            basic_res = _default_basic(ctx, name)

        if basic_res and "discrete" in basic_res.tags:
            batch_qty = Quantity(1.0, qty.unit)
            if basic_res in ctx.resource_defs:
                batch_qty = ctx.resource_defs[basic_res].quantity.convert_to(qty.unit)

            scale = qty.val / batch_qty.val
            rounded_scale = math.ceil(scale)
            if rounded_scale > scale:
                actual_qty = Quantity(rounded_scale * batch_qty.val, qty.unit)
                excess = Quantity(actual_qty.val - qty.val, qty.unit)
                if name in surplus:
                    surplus[name] += excess
                else:
                    surplus[name] = excess
                demands[name] = actual_qty

    dag = build_dag_from_solution(ctx, processes, process_scales, demands, basic_reqs, wiring)
    return dag, process_scales, demands, surplus


def evaluate_candidates(
    scaled_candidates: list[ScaledCandidate],
    relational_goals: list[Any],
    aggregate_goals: list[Any],
) -> tuple[list[dict[str, Any]], tuple[Any, float] | None]:
    """Filter candidates by relational goals and compute scores for aggregate goals to rank them."""
    valid_candidates = []
    closest_diff = float("inf")
    closest_info = None

    for dag, procs, basic_reqs, scales, demands, surplus in scaled_candidates:
        passed_all = True
        for g in relational_goals:
            passed = g.evaluate(dag)
            if not passed:
                passed_all = False
                target_val = g.val
                if g.unit:
                    target_val = Quantity(g.val, g.unit).to_base_unit().val
                metric_val = dag.calculate_metric(g.tag, unit="s" if g.unit in {"s", "min", "h"} else g.unit)
                diff = abs(metric_val - target_val)
                if diff < closest_diff:
                    closest_diff = diff
                    display_val = dag.calculate_metric(g.tag, unit=g.unit) if g.unit else dag.calculate_metric(g.tag)
                    closest_info = (g, display_val)
                break

        if passed_all:
            scores = tuple(g.evaluate(dag) for g in aggregate_goals)
            tie_breaker = tuple(sorted(p.name for p in procs))
            valid_candidates.append({
                "dag": dag,
                "processes": procs,
                "basic_requirements": basic_reqs,
                "demands": demands,
                "surplus": surplus,
                "scores": scores,
                "tie_breaker": tie_breaker,
            })

    return valid_candidates, closest_info
