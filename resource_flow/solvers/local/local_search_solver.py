"""Heuristic local search solver (ADR-0010), phase 1: greedy, lazy, memoized sub-queries.

`estimate(req)` poses a Sub-query for one requirement in isolation and returns
its per-unit value under the primary metric plus the choice behind it (a
supplier, or a producer whose inputs are sub-queries in turn). Starting at the
query and following the chosen producers gives a plan, which is then scaled,
validated and goal-checked like any exact candidate. A plan that fails is
reported, never returned: the result may be sub-optimal, but it is always valid.

Per-unit values are per base unit (g, ml, s, kJ, piece, ...) of the resource,
so quantities written in different units of one dimension combine directly.

Tag push-down: a requirement's tags that every input must satisfy are added to
the input sub-queries, unless the chosen output writes (or negates) them.
That covers required intersect tags (an output carries them only if all inputs
do) and negated non-intersect tags (any input carrying one passes it on).
Required union tags are not pushed: one input is enough, and which one is a
choice phase 1 doesn't make. Suppliers propagate nothing, so they are matched
against a sub-query strictly, by their written tags.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ... import validation
from ...dag import DAG
from ...models import (
    AggregateGoal,
    BasicResourceDef,
    Process,
    ProgramContext,
    Quantity,
    Query,
    RelationalGoal,
    Resource,
)
from ...tags import is_flag_tag
from .. import common
from ..base import Solver
from ..common import SolveContext, Wiring

NO_SOLUTION = "No solution found by local search; try --solver exact"

SubQueryKey = tuple[str, frozenset[str], frozenset[str]]
"""Memo key of a sub-query: (name, tags, negated tags)."""


@dataclass(frozen=True)
class Metric:
    """The metric phase 1 ranks picks by."""
    tag: str
    maximise: bool


@dataclass(frozen=True)
class Choice:
    """How one requirement is met: by a supplier, or by a producer whose inputs are sub-queries."""
    supplier: Resource | None = None
    process: Process | None = None
    inputs: tuple[tuple[Resource, Resource], ...] = ()
    """Per input of `process`: (the input as written, the sub-query posed for it)."""


def primary_metric(query: Query) -> Metric:
    """The first `min`/`max` goal; else the first relational goal's tag; else `cost`.

    A relational goal is minimised for `<`, `<=` and `==` (and `!=`), maximised for `>` and `>=`.
    """
    for goal in query.goals:
        if isinstance(goal, AggregateGoal):
            return Metric(goal.tag, goal.op == "max")
    for goal in query.goals:
        if isinstance(goal, RelationalGoal):
            return Metric(goal.tag, goal.op in (">", ">="))
    return Metric("cost", False)


def memo_key(req: Resource) -> SubQueryKey:
    """The sub-query `req` poses: its name and written tags, quantities left out."""
    return (req.name, frozenset(req.tags), frozenset(req.negated_tags))


def _resource_order(qty: Quantity, res: Resource) -> tuple:
    return (res.name, sorted(res.tags), sorted(res.negated_tags), qty.unit, qty.val)


def _sorted_items(items: Iterable[tuple[Quantity, Resource]]) -> list[tuple[Quantity, Resource]]:
    """Process inputs/outputs and query items are sets; walk them in a fixed order."""
    return sorted(items, key=lambda item: _resource_order(*item))


def _in_base_units(qty: Quantity) -> float:
    return qty.to_base_unit().val


def _tag_value(tags: Iterable[str], tag: str) -> float:
    """Sum of the `tag: value` metrics among `tags` (bare flags count per DAG, not per unit)."""
    prefix = tag + ":"
    return sum(float(t.split(":")[1].strip()) for t in tags if t.startswith(prefix))


class LocalSearchSolver(Solver):
    """Heuristic but always valid: a greedy plan from memoized sub-queries (phase 1)."""

    def __init__(
        self,
        ctx: ProgramContext | set[Process] | None = None,
        processes: set[Process] | Query | None = None,
        query: Query | list[Resource] | None = None,
        defs: list[Resource | BasicResourceDef] | None = None,
        *,
        propagation: bool = True,
        intersect_tags: frozenset[str] = frozenset(),
    ) -> None:
        """Take a `ProgramContext`, or the legacy `(processes, query, defs)`, like `RecipeSolver`.

        `propagation` and `intersect_tags` apply to the legacy form only; a
        `ProgramContext` brings its own.
        """
        if isinstance(ctx, ProgramContext):
            prepared = common.prepare(ctx)
        else:
            if ctx is not None:
                actual_defs = query if isinstance(query, list) else defs
                actual_query = processes
                actual_processes = ctx
            else:
                actual_processes = set()
                actual_query = Query(set())
                actual_defs = defs
            prepared = common.prepare_parts(actual_processes, actual_query, actual_defs, intersect_tags, propagation)

        super().__init__(prepared.processes, prepared.query, prepared.defs)
        self.propagation = prepared.propagation
        self.intersect_tags = prepared.intersect_tags
        self.variant_tags = prepared.variant_tags
        self.processes = sorted(
            (p for p in prepared.processes if p.has_required_tools(self.query.tools)), key=lambda p: p.name
        )
        self.metric = primary_metric(self.query)

        self.resource_defs: dict[Resource, BasicResourceDef] = {}
        self._inline_basics: set[Resource] = set()
        self._supplier_unit: dict[Resource, str] = {}
        """The unit a supplier's `tag: value` metrics are written per (the def's or the input's)."""
        self._identify_basic_resources()

        self._producers_of: dict[str, list[Process]] = {}
        for p in self.processes:
            for name in sorted({res.name for _, res in p.out}):
                self._producers_of.setdefault(name, []).append(p)

        self._memo: dict[SubQueryKey, tuple[float, Choice | None]] = {}
        self._active: set[SubQueryKey] = set()
        self._active_procs: dict[str, SubQueryKey | None] = {}
        """Processes on the current path -> the sub-query that chose them (None: assembly's path)."""
        self._cuts: list[set[SubQueryKey | None]] = []
        """Per active sub-query: the path entries its result was cut by (see `estimate`)."""
        self.processes_in_dag: list[Process] = []
        self.basic_requirements: dict[str, Resource] = {}

    # --- Suppliers and tag matching ---------------------------------------------
    # Private copies of RecipeSolver's catalog and matchers; to move into
    # `solvers.common` once both solvers can change together.

    def _add_basic(self, r: Resource) -> None:
        if r.name not in self.basic_resources:
            self.basic_resources[r.name] = [r]
        elif r.cost > 0 and not any(br.cost == r.cost and br.tags == r.tags for br in self.basic_resources[r.name]):
            self.basic_resources[r.name].append(r)

    def _identify_basic_resources(self) -> None:
        for d in self.defs:
            if isinstance(d, BasicResourceDef):
                self._add_basic(d.resource)
                self.resource_defs[d.resource] = d
                self._supplier_unit.setdefault(d.resource, d.quantity.unit)
            else:
                self._add_basic(d)
        written = [qr for p in self.processes for qr in _sorted_items((*p.inp, *p.out))]
        written += _sorted_items(self.query.query)
        for qty, r in written:
            if r.basic:
                self._add_basic(r)
                self._inline_basics.add(r)
                self._supplier_unit.setdefault(r, qty.unit)

    @staticmethod
    def _matches_strict(required: Resource, provided: Resource) -> bool:
        """The written tags alone satisfy the requirement."""
        req_tags = required.tags - {"basic"}
        prov_tags = provided.tags - {"basic"}
        return req_tags.issubset(prov_tags) and required.negated_tags.isdisjoint(prov_tags)

    def _matches(self, required: Resource, provided: Resource) -> bool:
        """The exact solver's producer matching: only explicit contradictions rule an output out.

        A flag tag may still arrive through propagation; variant and non-flag
        tags are matched strictly. Without propagation, the written tags decide.
        """
        if not self.propagation:
            return self._matches_strict(required, provided)
        req_tags = required.tags - {"basic"}
        prov_tags = provided.tags - {"basic"}
        if not provided.negated_tags.isdisjoint(req_tags):
            return False
        if not required.negated_tags.isdisjoint(prov_tags):
            return False
        static = {t for t in req_tags if t in self.variant_tags or not is_flag_tag(t)}
        return static.issubset(prov_tags)

    def _supplier_options(self, req: Resource) -> list[Resource]:
        """Suppliers whose written tags satisfy `req`; an inline `basic` requirement supplies itself."""
        options = [req] if req in self._inline_basics else []
        options += [r for r in self.basic_resources.get(req.name, []) if self._matches_strict(req, r)]
        return list(dict.fromkeys(options))

    def _supplier_name(self, res: Resource) -> str:
        d = self.resource_defs.get(res)
        return (d.supplier if d is not None else None) or ""

    def _producers(self, req: Resource) -> list[tuple[Process, Quantity, Resource]]:
        """(process, output quantity, output) per process with an output that may feed `req`."""
        found = []
        for p in self._producers_of.get(req.name, []):
            outs = [(q, o) for q, o in _sorted_items(p.out) if o.name == req.name and self._matches(req, o)]
            if outs:
                found.append((p, *outs[0]))
        return found

    # --- Per-unit values ----------------------------------------------------------

    def _supplier_value(self, res: Resource) -> float:
        """Per base unit: the normalised unit cost, 0 time, or the `tag: value` metric.

        A supplier's `tag: value` is written per unit of its def (or inline
        input) quantity, which is what the DAG multiplies it by.
        """
        tag = self.metric.tag
        if tag == "cost":
            if res.cost <= 0:
                return 0.0
            return res.cost / _in_base_units(Quantity(1.0, res.cost_unit)) if res.cost_unit else res.cost
        if tag == "time":
            return 0.0
        unit = self._supplier_unit.get(res, "piece")
        return _tag_value(res.tags, tag) / _in_base_units(Quantity(1.0, unit))

    def _supplier_order(self, sup: Resource) -> tuple[Any, ...]:
        """Best supplier first: by value, then supplier name, then its tags and cost."""
        return (self._rank(self._supplier_value(sup)), self._supplier_name(sup), 0, sorted(sup.tags), sup.cost)

    def _process_value(self, proc: Process) -> float:
        """Per run: the process cost, its time in seconds, or its `tag: value` metric."""
        tag = self.metric.tag
        if tag == "cost":
            return proc.cost
        if tag == "time":
            return _in_base_units(Quantity(proc.time, proc.time_unit)) if proc.time > 0 else 0.0
        return _tag_value(proc.tags, tag)

    def _rank(self, value: float) -> float:
        return -value if self.metric.maximise else value

    # --- Sub-queries ----------------------------------------------------------------

    def _pushed(self, req: Resource, proc: Process, out: Resource) -> tuple[frozenset[str], frozenset[str]]:
        """Tags of `req` that every input of `proc` must satisfy: (required, negated)."""
        if not self.propagation:
            return frozenset(), frozenset()
        provided = out.tags | {v for _, v in proc.assignment}
        required = frozenset(
            t for t in req.tags
            if is_flag_tag(t) and t in self.intersect_tags and t not in provided and t not in self.variant_tags
        )
        negated = frozenset(
            t for t in req.negated_tags
            if is_flag_tag(t) and t not in self.intersect_tags and t not in out.negated_tags
        )
        return required, negated

    @staticmethod
    def _sub_requirement(inp: Resource, required: frozenset[str], negated: frozenset[str]) -> Resource | None:
        """`inp` with the pushed tags added; None if they contradict what `inp` is written with.

        An inline `basic` input keeps its written negations: it supplies itself,
        and the written resource is what the DAG will carry.
        """
        required = required - inp.tags
        negated = frozenset() if inp.basic else negated - inp.negated_tags
        if required & inp.negated_tags or negated & inp.tags:
            return None
        if not required and not negated:
            return inp
        return Resource(
            inp.name,
            tags=inp.tags | required,
            negated_tags=inp.negated_tags | negated,
            cost=inp.cost,
            cost_unit=inp.cost_unit,
            cost_currency=inp.cost_currency,
            slot=inp.slot,
        )

    def estimate(self, req: Resource) -> tuple[float, Choice | None]:
        """Per-unit value of the best way to meet `req`, and that way; `(inf, None)` if there is none.

        Memoized per `memo_key`. A key already on the active stack is a cycle and estimates to `+inf`.

        Such a cut depends on the path: a result that relied on cutting a key
        (or a process) further up the stack is not memoized, so the same
        sub-query reached off that cycle is computed afresh. A cut of the
        sub-query's own key (or of a process it chose) holds wherever the
        sub-query is posed, so it doesn't prevent memoizing.
        """
        key = memo_key(req)
        if key in self._memo:
            return self._memo[key]
        if key in self._active:
            self._note_cut(key)
            return math.inf, None
        self._active.add(key)
        self._cuts.append(set())
        try:
            result = self._compute_estimate(req)
        finally:
            self._active.discard(key)
            cuts = self._cuts.pop()
        cuts.discard(key)
        if cuts:
            for cut in cuts:
                self._note_cut(cut)
        else:
            self._memo[key] = result
        return result

    def _note_cut(self, cut: SubQueryKey | None) -> None:
        """The sub-query being computed was cut by `cut`, an entry of the current path."""
        if self._cuts:
            self._cuts[-1].add(cut)

    def _compute_estimate(self, req: Resource) -> tuple[float, Choice | None]:
        """Rank every supplier and producer of `req`; ties go to the lower supplier or process name."""
        options: list[tuple[tuple[Any, ...], float, Choice]] = []
        for sup in self._supplier_options(req):
            options.append((self._supplier_order(sup), self._supplier_value(sup), Choice(supplier=sup)))

        for proc, out_qty, out in self._producers(req):
            if _in_base_units(out_qty) <= 0:
                continue
            if proc.name in self._active_procs:
                # A process already on the path would feed its own ancestor: a cycle.
                self._note_cut(self._active_procs[proc.name])
                continue
            value_and_inputs = self._producer_estimate(req, proc, out)
            if value_and_inputs is not None:
                per_run, inputs = value_and_inputs
                value = per_run / _in_base_units(out_qty)
                options.append(((self._rank(value), proc.name, 1), value, Choice(process=proc, inputs=inputs)))

        if not options:
            return math.inf, None
        _, value, choice = min(options, key=lambda o: o[0])
        return value, choice

    def _producer_estimate(
        self, req: Resource, proc: Process, out: Resource
    ) -> tuple[float, tuple[tuple[Resource, Resource], ...]] | None:
        """Metric of one run of `proc` including its inputs' estimates; None if an input can't be met."""
        required, negated = self._pushed(req, proc, out)
        total = self._process_value(proc)
        inputs: list[tuple[Resource, Resource]] = []
        self._active_procs[proc.name] = memo_key(req)
        try:
            for qty_in, inp in _sorted_items(proc.inp):
                sub = self._sub_requirement(inp, required, negated)
                if sub is None:
                    return None
                value, choice = self.estimate(sub)
                if choice is None:
                    return None
                total += _in_base_units(qty_in) * value
                inputs.append((inp, sub))
        finally:
            del self._active_procs[proc.name]
        return total, tuple(inputs)

    # --- Assembly ---------------------------------------------------------------------

    def _assemble(self) -> tuple[list[Process], dict[str, Resource], Wiring]:
        """Follow the chosen producers and suppliers from the query.

        Returns the processes in topological order (producers first), the
        supplier per basic resource and the wiring that pins every
        producer-fed requirement to its chosen producer. A process reached
        twice keeps the inputs of its first visit.

        Sub-queries not memoized (see `estimate`) are computed again here,
        with the processes on the assembly path counted as active, so they
        can't lead back into it.
        """
        order: list[Process] = []
        placed: set[str] = set()
        basic_reqs: dict[str, Resource] = {}
        supplied: dict[str, list[Resource]] = {}
        wiring: Wiring = {}

        def visit(consumer: str | None, written: Resource, req: Resource) -> None:
            _, choice = self.estimate(req)
            if choice is None:
                raise ValueError(NO_SOLUTION)
            if choice.supplier is not None:
                basic_reqs.setdefault(written.name, choice.supplier)
                supplied.setdefault(written.name, []).append(req)
                return
            proc = choice.process
            assert proc is not None
            wiring[(consumer, written)] = proc.name
            if proc.name in self._active_procs:
                # A memoized choice made on another path leads back here.
                raise ValueError(NO_SOLUTION)
            if proc.name in placed:
                return
            self._active_procs[proc.name] = None
            try:
                for inp, sub in choice.inputs:
                    visit(proc.name, inp, sub)
            finally:
                del self._active_procs[proc.name]
            placed.add(proc.name)
            order.append(proc)

        for _, res in _sorted_items(self.query.query):
            visit(None, res, res)
        for name, reqs in supplied.items():
            basic_reqs[name] = self._shared_supplier(reqs, basic_reqs[name])
        return order, basic_reqs, wiring

    def _shared_supplier(self, reqs: list[Resource], first: Resource) -> Resource:
        """One supplier for every supplied requirement of a name (the DAG has one per name).

        Keeps `first` if it satisfies them all, else the best supplier that
        does; if none does, `first`, and validation reports the conflict.
        """
        fitting = [set(self._supplier_options(r)) for r in reqs]
        if all(first in f for f in fitting):
            return first
        common_fit = set.intersection(*fitting)
        return min(common_fit, key=self._supplier_order) if common_fit else first

    def solve(self) -> DAG:
        """Build the phase 1 plan; raise `ValueError(NO_SOLUTION)` unless it is valid."""
        self._memo.clear()
        processes, basic_reqs, wiring = self._assemble()

        ctx = SolveContext(self.basic_resources, self.resource_defs, self.query, self._matches_strict)
        dag, scales, demands, surplus = common.scale_topology(ctx, processes, basic_reqs, wiring)
        if validation.validate(dag, self.query, self.intersect_tags, self.propagation):
            raise ValueError(NO_SOLUTION)

        relational = [g for g in self.query.goals if isinstance(g, RelationalGoal)]
        aggregate = [g for g in self.query.goals if not isinstance(g, RelationalGoal)]
        candidate: common.ScaledCandidate = (dag, processes, basic_reqs, scales, demands, surplus)
        valid, _ = common.evaluate_candidates([candidate], relational, aggregate)
        if not valid:
            raise ValueError(NO_SOLUTION)

        self.processes_in_dag = processes
        self.basic_requirements = basic_reqs
        self.final_demands = demands
        self.final_surplus = surplus
        return dag
