"""Heuristic local search solver (ADR-0010): greedy sub-queries, then hill climbing.

Phase 1: `estimate(req)` poses a Sub-query for one requirement in isolation and
returns its per-unit value under the primary metric plus the choice behind it (a
supplier, or a producer whose inputs are sub-queries in turn). Starting at the
query and following the chosen producers gives a plan.

Phase 2 (skipped for `[any]`): best-improvement hill climbing on whole plans. A
plan is a decision per requirement (a producer, or buying) plus a supplier per
basic resource; whatever a decision leaves open is filled by `estimate`. Every
neighbour (a producer swap, a supplier swap or a slot swap) is scaled,
validated and scored with the full goal cascade, violations first. A plan
that fails is reported, never returned: the result may be sub-optimal, but it
is always valid.

Per-unit values are per base unit (g, ml, s, kJ, piece, ...) of the resource,
so quantities written in different units of one dimension combine directly.

Tag push-down: a requirement's tags that every input must satisfy are added to
the input sub-queries, unless the chosen output writes (or negates) them.
That covers required intersect tags (an output carries them only if all inputs
do) and negated non-intersect tags (any input carrying one passes it on).
Required union tags are not pushed: one input is enough, and which one is a
choice phase 1 doesn't make. The exception is a union tag that only one input
can ever carry (see `_carriers`): it is pushed to that input, and a producer
none of whose inputs can carry it is skipped. Suppliers propagate nothing, so
they are matched against a sub-query strictly, by their written tags.
"""
from __future__ import annotations

import math
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from ... import validation
from ...dag import DAG
from ...models import (
    AggregateGoal,
    AnyGoal,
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
MAX_EVALUATIONS = 10_000

SubQueryKey = tuple[str, frozenset[str], frozenset[str]]
"""Memo key of a sub-query: (name, tags, negated tags)."""

Decision = str | None
"""How a plan meets one requirement: a producer's name, or None to buy it from a supplier."""

Move = tuple[dict[SubQueryKey, Decision], Mapping[str, Resource]]
"""The decisions and preferred suppliers a phase 2 neighbour is assembled from."""


class _NoPlan(Exception):
    """Assembly found no complete, acyclic plan for the given decisions."""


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
    inputs: tuple[tuple[Quantity, Resource, Resource], ...] = ()
    """Per input of `process`: (its quantity, the input as written, the sub-query posed for it)."""


@dataclass(frozen=True)
class Plan:
    """An assembled plan: the decisions that make it, and the topology they give."""
    decisions: dict[SubQueryKey, Decision]
    """Per requirement the plan meets: its producer, or None if it is bought."""
    requirements: dict[SubQueryKey, Resource]
    """The requirement behind each decision key."""
    supplied: dict[str, list[Resource]]
    """Per bought resource name: every requirement of that name the plan buys."""
    processes: list[Process]
    """Topological order, producers first."""
    basic_reqs: dict[str, Resource]
    """The one supplier per bought resource name."""
    wiring: Wiring

    @property
    def signature(self) -> tuple:
        """Plans with equal signatures scale to the same DAG."""
        return (
            tuple(p.name for p in self.processes),
            frozenset(self.basic_reqs.items()),
            frozenset(self.wiring.items()),
        )


@dataclass(frozen=True)
class ScoredPlan:
    """A plan scaled, validated and scored: `(violations, *goal scores)`, lower is better."""
    plan: Plan
    dag: DAG
    demands: dict[str, Quantity]
    surplus: dict[str, Quantity]
    violations: int
    """Tag violations plus failed relational goals."""
    score: tuple[float, ...]

    @property
    def valid(self) -> bool:
        return self.violations == 0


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


def _retagged(res: Resource, tags: Iterable[str], negated: Iterable[str] | None = None) -> Resource:
    """`res` with other tags (and negated tags, if given)."""
    return Resource(
        res.name,
        tags=set(tags),
        negated_tags=set(res.negated_tags if negated is None else negated),
        cost=res.cost,
        cost_unit=res.cost_unit,
        cost_currency=res.cost_currency,
        slot=res.slot,
    )


def _tag_value(tags: Iterable[str], tag: str) -> float:
    """Sum of the `tag: value` metrics among `tags` (bare flags count per DAG, not per unit)."""
    prefix = tag + ":"
    return sum(float(t.split(":")[1].strip()) for t in tags if t.startswith(prefix))


class LocalSearchSolver(Solver):
    """Heuristic but always valid: a greedy plan from memoized sub-queries (phase 1), then hill climbing (phase 2)."""

    def __init__(
        self,
        ctx: ProgramContext | set[Process] | None = None,
        processes: set[Process] | Query | None = None,
        query: Query | list[Resource] | None = None,
        defs: list[Resource | BasicResourceDef] | None = None,
        *,
        propagation: bool = True,
        intersect_tags: frozenset[str] = frozenset(),
        max_evaluations: int = MAX_EVALUATIONS,
    ) -> None:
        """Take a `ProgramContext`, or the legacy `(processes, query, defs)`, like `RecipeSolver`.

        `propagation` and `intersect_tags` apply to the legacy form only; a
        `ProgramContext` brings its own. `max_evaluations` caps the neighbours
        phase 2 scores.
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
        self.max_evaluations = max_evaluations
        self._relational_goals = [g for g in self.query.goals if isinstance(g, RelationalGoal)]
        self._aggregate_goals = [g for g in self.query.goals if not isinstance(g, RelationalGoal)]

        self._process_named = {p.name: p for p in self.processes}
        self._siblings = {(p.template_name, p.assignment): p for p in self.processes if p.assignment}
        """Expansions by (template, assignment): the targets of a slot swap."""
        self._slot_values: dict[str, list[str]] = {}
        for p in self.processes:
            for slot, value in p.assignment:
                self._slot_values.setdefault(slot, [])
                if value not in self._slot_values[slot]:
                    self._slot_values[slot].append(value)
        for values in self._slot_values.values():
            values.sort()

        self.resource_defs: dict[Resource, BasicResourceDef] = {}
        self._inline_basics: set[Resource] = set()
        self._supplier_unit: dict[Resource, str] = {}
        """The unit a supplier's `tag: value` metrics are written per (the def's or the input's)."""
        self._identify_basic_resources()

        self._producers_of: dict[str, list[Process]] = {}
        for p in self.processes:
            for name in sorted({res.name for _, res in p.out}):
                self._producers_of.setdefault(name, []).append(p)

        self._carriers: dict[str, frozenset[str]] = {}
        """Per flag tag: the resource names that can ever carry it (see `_carriers_of`)."""
        self._memo: dict[SubQueryKey, tuple[float, Choice | None]] = {}
        self._active: set[SubQueryKey] = set()
        self._active_procs: dict[str, SubQueryKey | None] = {}
        """Processes on the current path -> the sub-query that chose them (None: assembly's path)."""
        self._cuts: list[set[SubQueryKey | None]] = []
        """Per active sub-query: the path entries its result was cut by (see `estimate`)."""
        self.processes_in_dag: list[Process] = []
        self.basic_requirements: dict[str, Resource] = {}
        self.evaluations = 0
        """Neighbours scored by the last `solve`."""
        self.trajectory: list[tuple[float, ...]] = []
        """Scores of the last `solve`'s phase 1 plan and of every move phase 2 accepted."""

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
        """(process, output quantity, output) per process with an output that may feed `req`.

        A process whose first such output has no positive quantity is left out.
        """
        found = []
        for p in self._producers_of.get(req.name, []):
            outs = [(q, o) for q, o in _sorted_items(p.out) if o.name == req.name and self._matches(req, o)]
            if outs and _in_base_units(outs[0][0]) > 0:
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

    def _carriers_of(self, tag: str) -> frozenset[str]:
        """Resource names that can ever carry the flag `tag`, from any supplier or producer.

        A name carries it if a supplier (or an inline `basic` input) of it is
        written with it, or an output of it writes it, gets it as a variant
        tag, or receives it by propagation: a union tag from any input, an
        intersect tag from all of them. An output that negates it can't carry
        it. A least fixed point, computed once per tag.
        """
        if tag in self._carriers:
            return self._carriers[tag]
        names = {name for name, sups in self.basic_resources.items() if any(tag in s.tags for s in sups)}
        names |= {r.name for r in self._inline_basics if tag in r.tags}
        changed = True
        while changed:
            changed = False
            for proc in self.processes:
                carried = [self._can_carry(inp, tag, names) for _, inp in proc.inp]
                propagated = all(carried) if tag in self.intersect_tags else any(carried)
                assigned = any(value == tag for _, value in proc.assignment)
                for _, out in proc.out:
                    if out.name in names:
                        continue
                    if assigned or (tag not in out.negated_tags and (tag in out.tags or propagated)):
                        names.add(out.name)
                        changed = True
        self._carriers[tag] = frozenset(names)
        return self._carriers[tag]

    @staticmethod
    def _can_carry(inp: Resource, tag: str, carriers: Iterable[str]) -> bool:
        """Whether a resource meeting the input `inp` can carry `tag`, given the names that can."""
        if tag in inp.negated_tags:
            return False
        if tag in inp.tags:
            return True
        return not inp.basic and inp.name in carriers

    def _forced_union_tags(
        self, req: Resource, proc: Process, out: Resource, inputs: list[tuple[Quantity, Resource]]
    ) -> list[frozenset[str]] | None:
        """Per input of `proc`, the required union tags of `req` that only it can bring in.

        A required union tag the output doesn't write must arrive from some
        input. If only one input can ever carry it, it is pushed to that
        input; if none can, `proc` can't make `req` and this returns None.
        """
        forced: list[set[str]] = [set() for _ in inputs]
        if not self.propagation:
            return [frozenset()] * len(inputs)
        provided = out.tags | {v for _, v in proc.assignment}
        for tag in sorted(req.tags):
            if not is_flag_tag(tag) or tag in self.intersect_tags or tag in self.variant_tags or tag in provided:
                continue
            names = self._carriers_of(tag)
            able = [i for i, (_, inp) in enumerate(inputs) if self._can_carry(inp, tag, names)]
            if not able:
                return None
            if len(able) == 1:
                forced[able[0]].add(tag)
        return [frozenset(tags) for tags in forced]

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
        return _retagged(inp, inp.tags | required, inp.negated_tags | negated)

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
            if proc.name in self._active_procs:
                # A process already on the path would feed its own ancestor: a cycle.
                self._note_cut(self._active_procs[proc.name])
                continue
            estimated = self._producer_estimate(req, proc, out)
            if estimated is not None:
                per_run, choice = estimated
                value = per_run / _in_base_units(out_qty)
                options.append(((self._rank(value), proc.name, 1), value, choice))

        if not options:
            return math.inf, None
        _, value, choice = min(options, key=lambda o: o[0])
        return value, choice

    def _producer_estimate(self, req: Resource, proc: Process, out: Resource) -> tuple[float, Choice] | None:
        """Metric of one run of `proc` including its inputs' estimates, and the choice to make `req` with it.

        None if an input can't be met.
        """
        choice = self._producer_choice(req, proc, out)
        if choice is None:
            return None
        total = self._process_value(proc)
        self._active_procs[proc.name] = memo_key(req)
        try:
            for qty_in, _, sub in choice.inputs:
                value, sub_choice = self.estimate(sub)
                if sub_choice is None:
                    return None
                total += _in_base_units(qty_in) * value
        finally:
            del self._active_procs[proc.name]
        return total, choice

    def _producer_choice(self, req: Resource, proc: Process, out: Resource) -> Choice | None:
        """`proc` making `req` from `out`, with a sub-query per input.

        None if pushed tags contradict an input, or a required union tag can't reach the output.
        """
        required, negated = self._pushed(req, proc, out)
        written = _sorted_items(proc.inp)
        forced = self._forced_union_tags(req, proc, out, written)
        if forced is None:
            return None
        inputs = []
        for (qty_in, inp), only_here in zip(written, forced):
            sub = self._sub_requirement(inp, required | only_here, negated)
            if sub is None:
                return None
            inputs.append((qty_in, inp, sub))
        return Choice(process=proc, inputs=tuple(inputs))

    # --- Assembly ---------------------------------------------------------------------

    def _decided_choice(self, req: Resource, decision: Decision) -> Choice | None:
        """The choice a plan's decision makes for `req`; None if it no longer applies."""
        if decision is None:
            options = self._supplier_options(req)
            return Choice(supplier=min(options, key=self._supplier_order)) if options else None
        for proc, _, out in self._producers(req):
            if proc.name == decision:
                return self._producer_choice(req, proc, out)
        return None

    def _assemble(
        self,
        decisions: Mapping[SubQueryKey, Decision] | None = None,
        suppliers: Mapping[str, Resource] | None = None,
    ) -> Plan:
        """Follow the decided (else estimated) producers and suppliers from the query.

        A decision applies to the requirement with its key; one that no longer
        applies (a stale producer) is replaced by the requirement's estimate.
        `suppliers` names the preferred supplier per bought resource, used if it
        meets every bought requirement of that name. Decisions nothing reaches
        are dropped from the returned plan.

        A process reached twice keeps the inputs of its first visit. Sub-queries
        not memoized (see `estimate`) are computed again here, with the
        processes on the assembly path counted as active, so they can't lead
        back into it. Raises `_NoPlan` if a requirement can't be met or the
        decisions close a cycle.
        """
        decisions = decisions or {}
        suppliers = suppliers or {}
        order: list[Process] = []
        placed: set[str] = set()
        chosen: dict[SubQueryKey, Decision] = {}
        requirements: dict[SubQueryKey, Resource] = {}
        basic_reqs: dict[str, Resource] = {}
        supplied: dict[str, list[Resource]] = {}
        wiring: Wiring = {}

        def visit(consumer: str | None, written: Resource, req: Resource) -> None:
            key = memo_key(req)
            choice = self._decided_choice(req, decisions[key]) if key in decisions else None
            if choice is None:
                _, choice = self.estimate(req)
            if choice is None:
                raise _NoPlan
            requirements.setdefault(key, req)
            if choice.supplier is not None:
                chosen.setdefault(key, None)
                basic_reqs.setdefault(written.name, choice.supplier)
                supplied.setdefault(written.name, []).append(req)
                return
            proc = choice.process
            assert proc is not None
            chosen.setdefault(key, proc.name)
            wiring[(consumer, written)] = proc.name
            if proc.name in self._active_procs:
                # A memoized choice made on another path, or a decision, leads back here.
                raise _NoPlan
            if proc.name in placed:
                return
            self._active_procs[proc.name] = None
            try:
                for _, inp, sub in choice.inputs:
                    visit(proc.name, inp, sub)
            finally:
                del self._active_procs[proc.name]
            placed.add(proc.name)
            order.append(proc)

        for _, res in _sorted_items(self.query.query):
            visit(None, res, res)
        for name, reqs in supplied.items():
            fitting = self._fitting_suppliers(reqs)
            preferred = suppliers.get(name)
            basic_reqs[name] = preferred if preferred in fitting else self._shared_supplier(fitting, basic_reqs[name])
        return Plan(chosen, requirements, supplied, order, basic_reqs, wiring)

    def _fitting_suppliers(self, reqs: list[Resource]) -> set[Resource]:
        """Suppliers that meet every one of `reqs` (bought requirements of one name)."""
        return set.intersection(*(set(self._supplier_options(r)) for r in reqs))

    def _shared_supplier(self, fitting: set[Resource], first: Resource) -> Resource:
        """One supplier for every bought requirement of a name (the DAG has one per name).

        Keeps `first` if it is among the `fitting` ones, else the best fitting
        one; if none fits, `first`, and validation reports the conflict.
        """
        if first in fitting or not fitting:
            return first
        return min(fitting, key=self._supplier_order)

    # --- Phase 2: neighbourhood -------------------------------------------------------

    def _neighbours(self, plan: Plan) -> Iterator[Plan]:
        """Producer swaps, then supplier swaps, then slot swaps, each in name order.

        Lazy, so a capped search assembles no more than it scores. Swaps that
        leave no complete, acyclic plan are skipped.
        """
        for decisions, suppliers in self._moves(plan):
            try:
                yield self._assemble(decisions, suppliers)
            except _NoPlan:
                continue

    def _moves(self, plan: Plan) -> Iterator[Move]:
        """Every swap from `plan`, in neighbourhood order, as the inputs to assemble it from."""
        yield from self._producer_swaps(plan)
        yield from self._supplier_swaps(plan)
        yield from self._slot_swaps(plan)

    def _producer_swaps(self, plan: Plan) -> Iterator[Move]:
        """Per requirement (by name, then tags): buy it instead, or make it with another producer.

        Inputs the new producer needs are filled with their estimates; inputs
        only the old one needed drop out when the plan is assembled.
        """
        for key in sorted(plan.decisions, key=lambda k: (k[0], sorted(k[1]), sorted(k[2]))):
            req, current = plan.requirements[key], plan.decisions[key]
            candidates: list[Decision] = []
            if current is not None and self._supplier_options(req):
                candidates.append(None)
            candidates += [p.name for p, _, _ in self._producers(req) if p.name != current]
            for candidate in candidates:
                yield {**plan.decisions, key: candidate}, plan.basic_reqs

    def _supplier_swaps(self, plan: Plan) -> Iterator[Move]:
        """Per bought resource (by name): each other supplier that meets every bought requirement of it."""
        for name in sorted(plan.supplied):
            fitting = self._fitting_suppliers(plan.supplied[name])
            fitting.discard(plan.basic_reqs[name])
            for supplier in sorted(fitting, key=self._supplier_name_order):
                yield plan.decisions, {**plan.basic_reqs, name: supplier}

    def _supplier_name_order(self, sup: Resource) -> tuple[Any, ...]:
        """Swap order: by supplier name (not by value, unlike `_supplier_order`), then tags and cost."""
        return (self._supplier_name(sup), sorted(sup.tags), sup.cost, repr(sup))

    def _slot_swaps(self, plan: Plan) -> Iterator[Move]:
        """Per slot value in the plan (by slot, then value): each other value, for every occurrence at once."""
        for slot, value in sorted({pair for p in plan.processes for pair in p.assignment}):
            for new_value in self._slot_values.get(slot, []):
                if new_value != value:
                    yield self._rebind(plan, slot, value, new_value), plan.basic_reqs

    def _rebind(self, plan: Plan, slot: str, value: str, new_value: str) -> dict[SubQueryKey, Decision]:
        """The plan's decisions with `slot` moved from `value` to `new_value`.

        A requirement tagged with `value` is tagged with `new_value` instead,
        and a producer carrying the slot is moved to its sibling expansion (see
        `_sibling`). A producer without one is dropped, so the estimate
        re-derives that requirement.
        """
        kept: dict[SubQueryKey, Decision] = {}
        rebound: dict[SubQueryKey, Decision] = {}
        for key, decision in plan.decisions.items():
            req = plan.requirements[key]
            touched = value in req.tags
            if touched:
                req = _retagged(req, (req.tags - {value}) | {new_value})
            if decision is not None:
                proc = self._process_named[decision]
                if (slot, value) in proc.assignment:
                    touched = True
                    sibling = self._sibling(proc, req, slot, new_value)
                    if sibling is None:
                        continue
                    decision = sibling.name
            (rebound if touched else kept)[memo_key(req)] = decision
        return {**kept, **rebound}

    def _sibling(self, proc: Process, req: Resource, slot: str, new_value: str) -> Process | None:
        """The expansion that replaces `proc` (making `req`) when `slot` takes `new_value`.

        The expansion of the same template whose assignment differs only in
        `slot`. With nested slots there may be none: then any expansion of the
        template with `slot` = `new_value` that agrees on every slot both
        assignments carry, the best by estimate (ties by name).
        """
        old = dict(proc.assignment)
        exact = self._siblings.get((proc.template_name, tuple(sorted({**old, slot: new_value}.items()))))
        if exact is not None:
            return exact
        best: tuple[tuple[float, str], Process] | None = None
        for cand, out_qty, out in self._producers(req):
            assignment = dict(cand.assignment)
            if cand.template_name != proc.template_name or assignment.get(slot) != new_value:
                continue
            if any(old[s] != v for s, v in assignment.items() if s in old and s != slot):
                continue
            estimated = self._producer_estimate(req, cand, out)
            if estimated is not None:
                rank = (self._rank(estimated[0] / _in_base_units(out_qty)), cand.name)
                if best is None or rank < best[0]:
                    best = (rank, cand)
        return best[1] if best is not None else None

    # --- Phase 2: scoring and search --------------------------------------------------

    def _score(self, plan: Plan) -> ScoredPlan:
        """Scale, validate and score `plan` with the full goal cascade, violations first.

        A failed relational goal counts as a violation, like a tag violation.
        `evaluate_candidates` drops a plan that fails one, so such a plan's
        failures and scores are counted here.
        """
        ctx = SolveContext(self.basic_resources, self.resource_defs, self.query, self._matches_strict)
        dag, scales, demands, surplus = common.scale_topology(ctx, plan.processes, plan.basic_reqs, plan.wiring)
        violations = len(validation.validate(dag, self.query, self.intersect_tags, self.propagation))

        candidate: common.ScaledCandidate = (dag, plan.processes, plan.basic_reqs, scales, demands, surplus)
        passed, _ = common.evaluate_candidates([candidate], self._relational_goals, self._aggregate_goals)
        if passed:
            scores = passed[0]["scores"]
        else:
            violations += sum(1 for g in self._relational_goals if not g.evaluate(dag))
            scores = tuple(g.evaluate(dag) for g in self._aggregate_goals)
        return ScoredPlan(plan, dag, demands, surplus, violations, (violations, *scores))

    def _hill_climb(self, start: ScoredPlan) -> ScoredPlan | None:
        """Best-improvement from `start`; returns the best valid plan seen, or None.

        Stops at a local optimum, or when one more neighbour would exceed
        `max_evaluations` (with a warning on stderr). Neighbours that assemble
        to the current plan or repeat one in the same scan aren't scored.
        """
        current = start
        best_valid = start if start.valid else None
        while True:
            best_neighbour: ScoredPlan | None = None
            seen = {current.plan.signature}
            for plan in self._neighbours(current.plan):
                if plan.signature in seen:
                    continue
                seen.add(plan.signature)
                if self.evaluations >= self.max_evaluations:
                    plural = "" if self.max_evaluations == 1 else "s"
                    print(f"local search stopped after {self.max_evaluations} evaluation{plural}", file=sys.stderr)
                    return best_valid
                self.evaluations += 1
                scored = self._score(plan)
                if scored.valid and (best_valid is None or scored.score < best_valid.score):
                    best_valid = scored
                if scored.score < (best_neighbour or current).score:
                    best_neighbour = scored
            if best_neighbour is None:
                return best_valid
            current = best_neighbour
            self.trajectory.append(current.score)

    def solve(self) -> DAG:
        """Build the phase 1 plan, improve it with phase 2 (unless `[any]`), return the best valid plan.

        Raises `ValueError(NO_SOLUTION)` if no valid plan is found.
        """
        self._memo.clear()
        self.evaluations = 0
        try:
            start = self._score(self._assemble())
        except _NoPlan:
            raise ValueError(NO_SOLUTION) from None
        self.trajectory = [start.score]

        if all(isinstance(g, AnyGoal) for g in self.query.goals):
            best = start if start.valid else None
        else:
            best = self._hill_climb(start)
        if best is None:
            raise ValueError(NO_SOLUTION)

        self.processes_in_dag = best.plan.processes
        self.basic_requirements = best.plan.basic_reqs
        self.final_demands = best.demands
        self.final_surplus = best.surplus
        return best.dag
