from __future__ import annotations
from ...dag import DAG, QUERY_TARGET
from ...models import AggregateGoal, AnyGoal, Process, Query, Quantity, RelationalGoal, Resource, ProgramContext, BasicResourceDef
from ...tags import is_flag_tag
from ... import validation
from ...validation import Violation
from typing import Any
from ..base import Solver
from .. import common
from ..common import SolveContext, TagMatcher, Wiring, feeds_requirement


class Topology(tuple):
    """A candidate `(processes, basic_requirements)` pair that also carries its pinned `wiring`.

    Unpacks as a pair, so callers that only need processes and basics are unaffected.
    """
    wiring: Wiring

    def __new__(cls, procs: list[Process], basic_reqs: dict[str, Resource], wiring: Wiring | None = None) -> "Topology":
        self = super().__new__(cls, (procs, basic_reqs))
        self.wiring = dict(wiring or {})
        return self


class RecipeSolver(Solver):
    """Orchestrates the resolution of queries by searching topologies, scaling processes, and evaluating goals.

    Generate, then validate: with propagation on, the search prunes only on
    explicit tag contradictions; every scaled candidate is then annotated with
    its real tags and candidates with violations are discarded.
    """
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
        """Take a `ProgramContext`, or the legacy `(processes, query, defs)`.

        `propagation` and `intersect_tags` apply to the legacy form only; a
        `ProgramContext` brings its own.
        """
        if isinstance(ctx, ProgramContext):
            prepared = common.prepare(ctx)
        else:
            if ctx is not None:
                # Called as RecipeSolver(processes, query)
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

        filtered_processes = []
        for p in prepared.processes:
            if p.has_required_tools(self.query.tools):
                filtered_processes.append(p)

        self._all_processes = sorted(prepared.processes, key=lambda p: p.name)
        self.processes = sorted(filtered_processes, key=lambda p: p.name)
        self.processes_in_dag: list[Process] = []
        self.basic_requirements: set[str] = set()
        self.resource_defs: dict[Resource, BasicResourceDef] = {}
        self._result_dag: DAG | None = None
        self.basic_resource_names = self._identify_basic_resources()

    def _add_basic(self, r: Resource) -> None:
        """Register a resource as a basic resource."""
        if r.name not in self.basic_resources:
            self.basic_resources[r.name] = [r]
        elif r.cost > 0 and not any(br.cost == r.cost and br.tags == r.tags for br in self.basic_resources[r.name]):
            self.basic_resources[r.name].append(r)

    def _identify_basic_resources(self) -> set[str]:
        """Discover all resources marked as basic across processes, queries, and explicit defs."""
        basics = set()

        # Populate from explicit defs
        for d in self.defs:
            if isinstance(d, BasicResourceDef):
                basics.add(d.name)
                self._add_basic(d.resource)
                self.resource_defs[d.resource] = d
            else:
                basics.add(d.name)
                self._add_basic(d)

        for p in self.processes:
            for _, r in p.inp:
                if r.basic:
                    basics.add(r.name)
                    self._add_basic(r)
            for _, r in p.out:
                if r.basic:
                    basics.add(r.name)
                    self._add_basic(r)
        for _, r in self.query.query:
            if r.basic:
                basics.add(r.name)
                self._add_basic(r)
        return basics

    def is_basic(self, resource_name: str) -> bool:
        """Check if a resource name is known to be a basic resource."""
        return resource_name in self.basic_resource_names

    # --- Tag matching -------------------------------------------------------

    def _matches_tags_strict(self, required: Resource, provided: Resource) -> bool:
        """The written tags alone satisfy the requirement (the rule without propagation)."""
        req_tags = required.tags - {"basic"}
        prov_tags = provided.tags - {"basic"}
        if not req_tags.issubset(prov_tags):
            return False
        if not required.negated_tags.isdisjoint(prov_tags):
            return False
        return True

    def _matches_tags(self, required: Resource, provided: Resource) -> bool:
        """Check if a provided resource may satisfy the required resource's tags.

        - Propagation off: the written tags must satisfy the requirement.
        - Propagation on: reject only explicit contradictions (the output
          negates a required tag, or writes a negated one); a positive tag may
          still arrive through propagation, which validation checks later.
          Variant tags and non-flag tags (which never propagate) are matched
          strictly.
        """
        if not self.propagation:
            return self._matches_tags_strict(required, provided)
        req_tags = required.tags - {"basic"}
        prov_tags = provided.tags - {"basic"}
        if not provided.negated_tags.isdisjoint(req_tags):
            return False
        if not required.negated_tags.isdisjoint(prov_tags):
            return False
        static = {t for t in req_tags if t in self.variant_tags or not is_flag_tag(t)}
        return static.issubset(prov_tags)

    def _can_be_basic(self, res: Resource) -> bool:
        """Check if a resource can be satisfied as a basic (externally supplied) resource."""
        if res.basic:
            return True
        if res.name in self.basic_resources:
            for basic_res in self.basic_resources[res.name]:
                if self._matches_tags(res, basic_res):
                    return True
        return False

    def _get_basic_options(self, res: Resource) -> list[Resource]:
        """Get all valid basic resources that can satisfy the given resource requirement."""
        options = []
        if res.basic:
            options.append(res)
        if res.name in self.basic_resources:
            for basic_res in self.basic_resources[res.name]:
                if self._matches_tags(res, basic_res):
                    options.append(basic_res)

        seen = set()
        unique_options = []
        for opt in options:
            if opt not in seen:
                seen.add(opt)
                unique_options.append(opt)
        return unique_options

    def find_producer(self, target: Resource | str) -> Process | None:
        """Find the first process capable of producing the target resource."""
        producers = self._find_all_producers(target)
        return producers[0] if producers else None

    def _find_all_producers(self, target: Resource | str) -> list[Process]:
        """Find all processes that can produce the target resource."""
        if isinstance(target, str):
            target_name = target
            target_res = None
        else:
            target_name = target.name
            target_res = target

        producers = []
        for p in self.processes:
            for _, out_res in p.out:
                if out_res.name == target_name:
                    if target_res is None or self._matches_tags(target_res, out_res):
                        producers.append(p)
                        break
        return producers

    def _produces(self, proc: Process, res: Resource, matcher: TagMatcher) -> bool:
        return any(out_res.name == res.name and matcher(res, out_res) for _, out_res in proc.out)

    # --- Candidate search ---------------------------------------------------

    def _feed_edges(self, procs: list[Process], wiring: Wiring) -> dict[str, set[str]]:
        """Producer -> consumers among `procs`, as the DAG will be wired.

        Unpinned requirements are fed by written tags (see `common.feeds_requirement`).
        """
        adj: dict[str, set[str]] = {p.name: set() for p in procs}
        for p2 in procs:
            for _, ingr in p2.inp:
                for p1 in procs:
                    if p1.name != p2.name and any(
                        feeds_requirement(self._matches_tags_strict, wiring, p1, out, p2.name, ingr)
                        for _, out in p1.out
                    ):
                        adj[p1.name].add(p2.name)
        return adj

    def _closes_cycle(self, producer: Process, consumer: Process | None, procs: list[Process], wiring: Wiring) -> bool:
        """Would feeding `consumer` from `producer` make the wiring cyclic?"""
        if consumer is None:
            return False
        adj = self._feed_edges(procs, wiring)
        stack, seen = [consumer.name], set()
        while stack:
            node = stack.pop()
            if node == producer.name:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(adj.get(node, ()))
        return False

    def _topological_sort(self, procs: list[Process], wiring: Wiring | None = None) -> list[Process] | None:
        """Sort processes topologically based on resource dependencies. Returns None if a cycle exists."""
        if not procs:
            return []

        proc_map = {p.name: p for p in procs}
        adj = self._feed_edges(procs, wiring or {})
        in_degree = {p.name: 0 for p in procs}
        for targets in adj.values():
            for name in targets:
                in_degree[name] += 1

        queue = sorted([p.name for p in procs if in_degree[p.name] == 0])
        sorted_names = []

        while queue:
            node = queue.pop(0)
            sorted_names.append(node)
            for neighbor in sorted(adj[node]):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)
                    queue.sort()

        if len(sorted_names) == len(procs):
            return [proc_map[name] for name in sorted_names]
        return None

    def _find_candidate_topologies(self) -> tuple[list[Topology], set[str], set[str]]:
        """Search the graph and return all valid candidate topological orderings of processes.

        A requirement fed by a producer whose written tags don't satisfy it
        (possible only with propagation on) is pinned in the candidate's
        wiring, so the DAG and the topological order follow the search's choice.
        """
        results: list[Topology] = []
        seen_keys: set[tuple] = set()
        missing_resources: set[str] = set()
        cycle_procs: set[str] = set()
        strict = self._matches_tags_strict

        def wiring_key(consumer: Process | None, res: Resource) -> tuple[str | None, Resource]:
            return (consumer.name if consumer is not None else None, res)

        def search(
            needed: list[tuple[Process | None, Resource]],
            chosen_procs: list[Process],
            chosen_proc_names: set[str],
            active_stack: set[str],
            basic_reqs: dict[str, Resource],
            wiring: Wiring,
        ) -> None:
            # A chosen process whose written tags satisfy a need always feeds it.
            unresolved = []
            for consumer, res in needed:
                is_produced = any(proc != consumer and self._produces(proc, res, strict) for proc in chosen_procs)
                if not is_produced:
                    unresolved.append((consumer, res))

            if not unresolved:
                dag_key = (tuple(sorted(chosen_proc_names)), frozenset(basic_reqs.items()), frozenset(wiring.items()))
                if dag_key not in seen_keys:
                    seen_keys.add(dag_key)
                    results.append(Topology(list(chosen_procs), dict(basic_reqs), wiring))
                return

            consumer, res = unresolved[0]
            producers = [p for p in self._find_all_producers(res) if p != consumer]
            basic_options = self._get_basic_options(res)

            if not producers and not basic_options:
                missing_resources.add(res.name)
                return

            if res.name in basic_reqs:
                if self._matches_tags(res, basic_reqs[res.name]):
                    search(unresolved[1:], chosen_procs, chosen_proc_names, active_stack, basic_reqs, wiring)
            elif basic_options:
                for basic_res in basic_options:
                    new_reqs = dict(basic_reqs)
                    new_reqs[res.name] = basic_res
                    search(unresolved[1:], chosen_procs, chosen_proc_names, active_stack, new_reqs, wiring)

            for proc in producers:
                pinned = wiring if self._produces(proc, res, strict) else {**wiring, wiring_key(consumer, res): proc.name}

                if proc.name in active_stack:
                    # Only a producer that can't satisfy the need by its written
                    # tags gets here (otherwise it fed the need above). Reusing
                    # it is a real alternative unless it closes a cycle.
                    if self._closes_cycle(proc, consumer, chosen_procs, wiring):
                        cycle_procs.add(proc.name)
                    else:
                        search(unresolved[1:], chosen_procs, chosen_proc_names, active_stack, basic_reqs, pinned)
                    continue

                new_inputs = [(proc, r) for _, r in proc.inp]
                chosen_procs.append(proc)
                chosen_proc_names.add(proc.name)
                active_stack.add(proc.name)

                search(new_inputs + unresolved[1:], chosen_procs, chosen_proc_names, active_stack, basic_reqs, pinned)

                active_stack.remove(proc.name)
                chosen_proc_names.remove(proc.name)
                chosen_procs.pop()

        initial_needed: list[tuple[Process | None, Resource]] = [(None, res) for _, res in self.query.query]
        search(initial_needed, [], set(), set(), {}, {})

        valid_topologies = []
        for cand in results:
            procs, basic_reqs = cand
            topo_procs = self._topological_sort(procs, cand.wiring)
            if topo_procs is not None:
                valid_topologies.append(Topology(topo_procs, basic_reqs, cand.wiring))
            else:
                cycle_procs.update(p.name for p in procs)

        return valid_topologies, cycle_procs, missing_resources

    # --- Scaling, validation and scoring ------------------------------------

    def _solve_context(self) -> SolveContext:
        """Snapshot the solver state the shared scaling functions read.

        Unpinned requirements are wired by written tags (see `common.Wiring`).
        """
        return SolveContext(self.basic_resources, self.resource_defs, self.query, self._matches_tags_strict)

    def _scale_topology(
        self, processes: list[Process], basic_reqs: dict[str, Resource], wiring: Wiring | None = None
    ) -> tuple[DAG, dict[str, float], dict[str, Quantity], dict[str, Quantity]]:
        """Calculate scale factors for all processes in the topology and construct its fully scaled DAG."""
        return common.scale_topology(self._solve_context(), processes, basic_reqs, wiring)

    def _evaluate_dags(self, scaled_candidates: list[tuple[DAG, list[Process], dict[str, Resource], dict[str, float], dict[str, Quantity], dict[str, Quantity]]], relational_goals: list[Any], aggregate_goals: list[Any]) -> tuple[list[dict[str, Any]], tuple[Any, float] | None]:
        """Filter candidates by relational goals and compute scores for aggregate goals to rank them."""
        return common.evaluate_candidates(scaled_candidates, relational_goals, aggregate_goals)

    def _scale_and_validate(
        self, topologies: list[Topology]
    ) -> tuple[list[common.ScaledCandidate], list[tuple[list[Violation], common.ScaledCandidate]]]:
        """Scale every topology and split the results into tag-valid and tag-invalid candidates."""
        valid: list[common.ScaledCandidate] = []
        invalid: list[tuple[list[Violation], common.ScaledCandidate]] = []
        for topo in topologies:
            procs, basic_reqs = topo
            dag, scales, demands, surplus = self._scale_topology(procs, basic_reqs, topo.wiring)
            cand = (dag, procs, basic_reqs, scales, demands, surplus)
            violations = validation.validate(dag, self.query, self.intersect_tags, self.propagation)
            if violations:
                invalid.append((violations, cand))
            else:
                valid.append(cand)
        return valid, invalid

    def build_dag(self) -> tuple[list[Process], dict[str, Resource]]:
        """Build and cache the optimal process DAG. Returns (processes, basic_requirements)."""
        if self.processes_in_dag:
            return self.processes_in_dag, self.basic_requirements
        self.solve()
        return self.processes_in_dag, self.basic_requirements

    def _run_phase2_fallback(self, relational_goals: list[Any]) -> None:
        """Phase 2: Try solving with all processes to give a better error message about missing tools."""
        original_processes = self.processes
        original_basics = self.basic_resources
        original_basic_names = self.basic_resource_names

        self.processes = self._all_processes
        self.basic_resources = {}
        self.basic_resource_names = self._identify_basic_resources()

        try:
            topologies, _, _ = self._find_candidate_topologies()
            scaled_candidates, _ = self._scale_and_validate(topologies)

            p2_valid, _ = self._evaluate_dags(scaled_candidates, relational_goals, [])

            if p2_valid:
                valid_missing = []
                for cand in p2_valid:
                    procs = cand["processes"]
                    missing_tools = self.query.calculate_missing_tools(procs)
                    valid_missing.append((missing_tools, procs))

                valid_missing.sort(key=lambda item: len(item[0]))
                best_missing = valid_missing[0][0]
                tool_names = ", ".join(sorted(best_missing.keys()))

                raise ValueError(f"No solution found with available tools. Closest solution requires additional tools: {tool_names}")
        finally:
            self.processes = original_processes
            self.basic_resources = original_basics
            self.basic_resource_names = original_basic_names

    def _closest_invalid(
        self, invalid: list[tuple[list[Violation], common.ScaledCandidate]], aggregate_goals: list[Any]
    ) -> tuple[list[Violation], DAG]:
        """Fewest violations first, then the usual (scores, tie-breaker) order."""
        def key(item: tuple[list[Violation], common.ScaledCandidate]):
            violations, (dag, procs, *_) = item
            scores = tuple(g.evaluate(dag) for g in aggregate_goals)
            return (len(violations), scores, tuple(sorted(p.name for p in procs)))

        violations, cand = min(invalid, key=key)
        return violations, cand[0]

    def _tag_error(self, violation: Violation, dag: DAG) -> ValueError:
        """The 'no solution' message for the first violation of the closest candidate."""
        def fmt(tags: frozenset[str], prefix: str = "") -> str:
            return ", ".join(prefix + t for t in sorted(tags))

        problems = []
        if violation.missing:
            problems.append(f"is missing [{fmt(violation.missing)}]")
        if violation.forbidden:
            problems.append(f"carries forbidden [{fmt(violation.forbidden)}]")
        problem = " and ".join(problems)

        if violation.process is None:
            wanted = ", ".join(t for t in (fmt(violation.missing), fmt(violation.forbidden, "!")) if t)
            msg = (
                f"No solution found: no candidate plan gives '{violation.resource}' the tags [{wanted}]. "
                f"Closest candidate {problem} on '{violation.resource}'"
            )
            producers = sorted(
                e.source.template_name
                for e in dag.edges
                if e.target == QUERY_TARGET and isinstance(e.source, Process) and e.resource.name == violation.resource
            )
            if producers:
                msg += f" (via process '{producers[0]}')"
            return ValueError(msg)

        consumer = next((n.process for n in dag.nodes if n.process.name == violation.process), None)
        label = consumer.template_name if consumer is not None else violation.process
        return ValueError(
            f"No solution found: in the closest candidate plan, '{violation.resource}' entering '{label}' {problem}"
        )

    def solve(self) -> DAG:
        """Search candidate topologies, evaluate goals, and return the optimal result DAG."""
        self.processes_in_dag = []
        self._result_dag = None

        topologies, cycle_procs, missing_resources = self._find_candidate_topologies()
        scaled_candidates, invalid_candidates = self._scale_and_validate(topologies)

        relational_goals = [g for g in self.query.goals if isinstance(g, RelationalGoal)]
        aggregate_goals = [g for g in self.query.goals if not isinstance(g, RelationalGoal)]

        valid_candidates, closest_info = self._evaluate_dags(scaled_candidates, relational_goals, aggregate_goals)

        if not valid_candidates:
            if not scaled_candidates and len(self.processes) < len(self._all_processes):
                self._run_phase2_fallback(relational_goals)

            if not topologies:
                if cycle_procs:
                    proc_name = sorted(list(cycle_procs))[0]
                    raise ValueError(f"Cycle detected involving process '{proc_name}'")
                if missing_resources:
                    res_name = sorted(list(missing_resources))[0]
                    raise ValueError(f"No process found to produce non-basic resource '{res_name}'")
            if closest_info:
                g, val = closest_info
                raise ValueError(f"No solution found for {g}. Closest solution found: {g.tag} = {val}")
            if invalid_candidates:
                violations, dag = self._closest_invalid(invalid_candidates, aggregate_goals)
                raise self._tag_error(violations[0], dag)
            raise ValueError("No valid processes found to satisfy the request.")

        valid_candidates.sort(key=lambda item: (item["scores"], item["tie_breaker"]))
        best = valid_candidates[0]

        self.processes_in_dag = best["processes"]
        self.basic_requirements = best["basic_requirements"]
        self.final_demands = best["demands"]
        self.final_surplus = best["surplus"]
        self._result_dag = best["dag"]

        return self._result_dag
