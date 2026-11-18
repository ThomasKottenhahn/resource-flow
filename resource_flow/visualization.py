import re
from collections.abc import Iterable

from .dag import DAG, QUERY_TARGET, DAGEdge
from .models import Process, Quantity, Query, Resource

_MERMAID_UNSAFE = re.compile(r"[^A-Za-z0-9_]")


def _mermaid_safe(name: str) -> str:
    """Replace characters Mermaid doesn't accept in node ids (e.g. `<`, `=` in expansion ids)."""
    return _MERMAID_UNSAFE.sub("_", name)


def _unique_ids(bases: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Map each process name to its base id, suffixing `_2`, `_3`, ... on collisions."""
    ids: dict[str, str] = {}
    used: set[str] = set()
    for name, base in bases:
        candidate, n = base, 2
        while candidate in used:
            candidate = f"{base}_{n}"
            n += 1
        used.add(candidate)
        ids[name] = candidate
    return ids


def _tag_list(tags: Iterable[str], negated: Iterable[str] = ()) -> list[str]:
    """Sorted display tags without `basic`, followed by sorted `!tag` negations."""
    return sorted(set(tags) - {"basic"}) + [f"!{t}" for t in sorted(negated)]


class Visualizer:
    """Renders a solved result DAG as text or Mermaid diagram.

    Accepts pre-computed solver context (demands, surplus, basic_resources, query)
    so that no graph search or scale computation happens here.
    """

    def __init__(
        self,
        dag: DAG,
        demands: dict[str, Quantity],
        surplus: dict[str, Quantity],
        basic_resources: dict[str, list[Resource]],
        query: Query,
    ) -> None:
        self.dag = dag
        self.demands = demands
        self.surplus = surplus
        self.basic_resources = basic_resources
        self.query = query
        processes = dag.processes
        self._mermaid_ids = _unique_ids((p.name, _mermaid_safe(p.name)) for p in processes)
        self._json_ids = _unique_ids((p.name, p.template_name) for p in processes)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _format_resource_tags(self, res: Resource | None) -> str:
        """Format a resource's tags into a string representation for display."""
        if res is None:
            return ""
        other_tags = sorted([t for t in res.tags if t != "basic"])
        neg_tags = sorted([f"!{t}" for t in res.negated_tags])
        all_tags = other_tags + neg_tags
        if all_tags:
            return f" [{', '.join(all_tags)}]"
        return ""

    def _find_source_process(self, res: Resource, consumer: Process | str) -> Process | None:
        """Return the process node in the DAG that produces the given resource for the consumer."""
        for edge in self.dag.edges:
            if (
                edge.target == consumer
                and edge.resource.name == res.name
                and isinstance(edge.source, Process)
            ):
                return edge.source
        return None

    def _basic_resource_names(self) -> set[str]:
        """Extract the names of all basic resources utilized in the DAG."""
        return {
            edge.resource.name
            for edge in self.dag.edges
            if self.dag._is_basic_edge(edge)
        }

    def _mermaid_id(self, proc: Process) -> str:
        """Unique Mermaid node id: the process name with characters outside `[A-Za-z0-9_]` replaced."""
        return self._mermaid_ids.get(proc.name) or _mermaid_safe(proc.name)

    def _json_id(self, proc: Process) -> str:
        """Unique JSON graph node id: the template name, numbered when several expansions share it."""
        return self._json_ids.get(proc.name) or proc.template_name

    def _input_edge(self, proc: Process, res: Resource) -> DAGEdge | None:
        """Return the edge delivering `res` into `proc`, if the DAG has one."""
        return next(
            (e for e in self.dag.edges if e.targets(proc) and e.resource.name == res.name), None
        )

    def _edges_from(self, proc: Process, res: Resource) -> list[DAGEdge]:
        """Return every edge carrying `res` out of `proc`."""
        return [
            e
            for e in self.dag.edges
            if isinstance(e.source, Process)
            and e.source.name == proc.name
            and e.resource.name == res.name
        ]

    def _output_edge(self, proc: Process, res: Resource) -> DAGEdge | None:
        """Return the edge whose tags describe `res` leaving `proc`.

        All edges of one output carry the same real tags, but an output may also have
        unannotated edges, so prefer an annotated one, then the query edge.
        """
        candidates = self._edges_from(proc, res)
        candidates.sort(key=lambda e: (not e.tags, e.target != QUERY_TARGET))
        return candidates[0] if candidates else None

    def _is_query_output(self, proc: Process, res_out: Resource) -> bool:
        """True if the DAG has an edge from `proc` delivering `res_out` to the query."""
        return any(e.target == QUERY_TARGET for e in self._edges_from(proc, res_out))

    def _produced_by_dag(self, q_res: Resource) -> bool:
        """True if some process in the DAG delivers the query target `q_res`."""
        return any(
            self._is_query_output(proc, res_out)
            for proc in self.dag.processes
            for _, res_out in proc.out
            if res_out.name == q_res.name
        )

    def _input_tags(self, proc: Process, res: Resource) -> list[str]:
        """Real tags of the flow into `proc`, plus `!tag` for the requirement's negations.

        Negations stay on inputs because they are part of the requirement. Without an
        annotated edge (old DAGs) the written tags are shown instead.
        """
        edge = self._input_edge(proc, res)
        tags = edge.tags if edge is not None and edge.tags else res.tags
        return _tag_list(tags, res.negated_tags)

    def _output_tags(self, proc: Process, res: Resource) -> list[str]:
        """Real tags of the flow out of `proc`; falls back to the written tags without an annotated edge.

        An output's written `!tag` removes a tag during propagation, so the real tags
        already reflect it and only they are listed.
        """
        edge = self._output_edge(proc, res)
        if edge is not None and edge.tags:
            return _tag_list(edge.tags)
        return _tag_list(res.tags, res.negated_tags)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_metrics(self, time_unit: str = "min") -> dict[str, float | str]:
        """Calculate and return a summary of cost and time metrics for the resolved DAG."""
        res_cost = 0.0
        for name, qty in self.demands.items():
            # In the DAG, basic edges track the chosen resource variant.
            # We can grab it from the DAG edges!
            edge = next((e for e in self.dag.edges if self.dag._is_basic_edge(e) and e.resource.name == name), None)
            res = edge.resource if edge else None
            if not res and self.basic_resources.get(name):
                res = self.basic_resources[name][0]
            if res:
                res_cost += res.calculate_cost(qty)
        proc_cost = sum(node.process.cost * node.scale for node in self.dag.nodes)
        proc_time = self.dag.calculate_metric("time", unit=time_unit)
        return {
            "resource_cost": res_cost,
            "process_cost": proc_cost,
            "total_cost": res_cost + proc_cost,
            "total_time": proc_time,
            "time_unit": time_unit,
        }

    def print_plan(self, time_unit: str = "min") -> None:
        """Print the complete step-by-step execution plan to the console."""
        processes = self.dag.processes
        process_scales = self.dag.process_scales

        print("=== RECIPE EXECUTION PLAN ===")

        for i, proc in enumerate(processes, 1):
            scale = process_scales[proc.name]
            details = [f"Scale: {scale:.4f}"]
            if proc.cost > 0:
                details.append(f"Cost: {proc.cost * scale:.2f}")
            if proc.time > 0:
                details.append(f"Time: {proc.time * scale:.2f} {proc.time_unit}")
            header_params = f"({', '.join(details)})"
            tag_str = f" [{', '.join(sorted(proc.tags))}]" if proc.tags else ""
            print(f"\nStep {i}: {proc.original_label} {header_params}{tag_str}")
            if proc.tools:
                tools_str = ", ".join(str(t) for t in sorted(proc.tools, key=lambda x: x.name))
                print(f"  Tools: {tools_str}")
            print("  Inputs:")
            for qty, res in proc.inp:
                scaled_qty = qty * scale
                source = self._find_source_process(res, proc)
                is_basic_str = " *" if (res.basic or source is None) else ""
                res_tags_str = self._format_resource_tags(res)
                print(
                    f"    - {scaled_qty.val:.2f} {scaled_qty.unit} {res.name}{is_basic_str}{res_tags_str}"
                )
            print("  Outputs:")
            for qty, res in proc.out:
                scaled_qty = qty * scale
                res_tags_str = self._format_resource_tags(res)
                surplus_str = ""
                if res.name in self.surplus and self.surplus[res.name].val > 0.001:
                    surplus_qty = self.surplus[res.name]
                    try:
                        surplus_converted = surplus_qty.convert_to(qty.unit)
                        surplus_str = f" (Surplus: {surplus_converted.val:.2f} {qty.unit})"
                    except ValueError:
                        surplus_str = f" (Surplus: {surplus_qty.val:.2f} {surplus_qty.unit})"
                print(
                    f"    - {scaled_qty.val:.2f} {scaled_qty.unit} {res.name}{res_tags_str}{surplus_str}"
                )

        print("\n=== TOTAL BASIC RESOURCES REQUIRED ===")
        supplier_groups: dict[str, list[tuple[str, Quantity, Resource | None]]] = {}
        for name, qty in sorted(self.demands.items()):
            edge = next((e for e in self.dag.edges if self.dag._is_basic_edge(e) and e.resource.name == name), None)
            basic_res = edge.resource if edge else None
            supplier = edge.source if edge and isinstance(edge.source, str) else None
            if not basic_res and self.basic_resources.get(name):
                basic_res = self.basic_resources[name][0]
            
            group_name = supplier if supplier else "Global"
            if group_name not in supplier_groups:
                supplier_groups[group_name] = []
            supplier_groups[group_name].append((name, qty, basic_res))
            
        for supplier_name in sorted(supplier_groups.keys()):
            print(f"{supplier_name}:")
            for name, qty, basic_res in supplier_groups[supplier_name]:
                res_tags_str = self._format_resource_tags(basic_res)
                cost_str = ""
                if basic_res and basic_res.cost > 0:
                    cost_val = basic_res.calculate_cost(qty)
                    cost_str = f" (Cost: {cost_val:.2f})"
                print(f" - {qty.val:.2f} {qty.unit} {name}{res_tags_str}{cost_str}")
        print("======================================\n")

        metrics = self.get_metrics(time_unit=time_unit)
        print("=== METRICS SUMMARY ===")
        print(f"Resource Cost: {metrics['resource_cost']:.2f}")
        print(f"Process Cost:  {metrics['process_cost']:.2f}")
        print(f"Total Cost:    {metrics['total_cost']:.2f}")
        print(f"Total Time:    {metrics['total_time']:.2f} {metrics['time_unit']}")
        print("=======================\n")

    def generate_mermaid(self, time_unit: str = "min") -> str:
        """Generate a Mermaid flowchart visualizing the solved resource flow."""
        processes = self.dag.processes
        process_scales = self.dag.process_scales
        basic_reqs = self._basic_resource_names()

        lines = ["```mermaid", "graph TD"]

        for proc in processes:
            scale = process_scales[proc.name]
            node_parts = [f"{proc.original_label} (x{scale:.2f})"]
            proc_metrics = []
            if proc.cost > 0:
                proc_metrics.append(f"Cost: {proc.cost * scale:.2f}")
            if proc.time > 0:
                proc_metrics.append(f"Time: {proc.time * scale:.2f} {proc.time_unit}")
            if proc_metrics:
                node_parts.append(", ".join(proc_metrics))
            if proc.tags:
                node_parts.append(f"[{', '.join(sorted(proc.tags))}]")
            if proc.tools:
                tools_str = "using " + ", ".join(str(t) for t in sorted(proc.tools, key=lambda x: x.name))
                node_parts.append(tools_str)
            label = "\\n".join(node_parts)
            lines.append(f'    {self._mermaid_id(proc)}["{label}"]')

        supplier_nodes: set[str] = set()

        for name in sorted(basic_reqs):
            edge = next((e for e in self.dag.edges if self.dag._is_basic_edge(e) and e.resource.name == name), None)
            res = edge.resource if edge else None
            supplier = edge.source if edge and isinstance(edge.source, str) else None

            if not res and self.basic_resources.get(name):
                res = self.basic_resources[name][0]
            res_tags_str = self._format_resource_tags(res)
            if name in self.demands:
                qty = self.demands[name]
                cost_str = ""
                if res and res.cost > 0:
                    cost_val = res.calculate_cost(qty)
                    cost_str = f", Cost: {cost_val:.2f}"
                lines.append(
                    f'    basic_{name}["{name}*{res_tags_str} ({qty.val:.2f} {qty.unit}{cost_str})"]'
                )
            else:
                lines.append(f'    basic_{name}["{name}*{res_tags_str}"]')
                
            if supplier:
                supplier_id = supplier.replace(" ", "_")
                if supplier not in supplier_nodes:
                    supplier_nodes.add(supplier)
                    lines.append(f'    {supplier_id}["{supplier}"]')
                lines.append(f'    {supplier_id} --> basic_{name}')

        query_targets = []
        for qty, res in sorted(self.query.query, key=lambda item: item[1].name):
            res_tags_str = self._format_resource_tags(res)
            query_targets.append(f"{qty.val:.2f} {qty.unit} {res.name}{res_tags_str}")
        lines.append(f'    Query["Query: {", ".join(query_targets)}"]')

        for proc in processes:
            scale = process_scales[proc.name]
            for qty_in, res_in in proc.inp:
                scaled_qty = qty_in * scale
                res_tags_str = self._format_resource_tags(res_in)
                source = self._find_source_process(res_in, proc)
                if source is not None:
                    lines.append(
                        f'    {self._mermaid_id(source)} -->|"{scaled_qty.val:.2f} {scaled_qty.unit} {res_in.name}{res_tags_str}"| {self._mermaid_id(proc)}'
                    )
                else:
                    lines.append(
                        f'    basic_{res_in.name} -->|"{scaled_qty.val:.2f} {scaled_qty.unit} {res_in.name}{res_tags_str}"| {self._mermaid_id(proc)}'
                    )

            for qty_out, res_out in proc.out:
                if self._is_query_output(proc, res_out):
                    scaled_qty = qty_out * scale
                    res_tags_str = self._format_resource_tags(res_out)
                    lines.append(
                        f'    {self._mermaid_id(proc)} -->|"{scaled_qty.val:.2f} {scaled_qty.unit} {res_out.name}{res_tags_str}"| Query'
                    )

        for q_qty, q_res in sorted(self.query.query, key=lambda item: item[1].name):
            source = self._find_source_process(q_res, QUERY_TARGET)  # no consumer for query targets
            if q_res.basic or source is None:
                # check if any process in dag produces this
                if not self._produced_by_dag(q_res):
                    res_tags_str = self._format_resource_tags(q_res)
                    lines.append(
                        f'    basic_{q_res.name} -->|"{q_qty.val:.2f} {q_qty.unit} {q_res.name}{res_tags_str}"| Query'
                    )

        metrics = self.get_metrics(time_unit=time_unit)
        metrics_label = (
            f"Metrics Summary\\n"
            f"Resource Cost: {metrics['resource_cost']:.2f}\\n"
            f"Process Cost: {metrics['process_cost']:.2f}\\n"
            f"Total Cost: {metrics['total_cost']:.2f}\\n"
            f"Total Time: {metrics['total_time']:.2f} {metrics['time_unit']}"
        )
        lines.append(f'    Metrics["{metrics_label}"]')

        lines.append("```")
        return "\n".join(lines)

    def generate_json(self, time_unit: str = "min") -> str:
        """Generate a JSON representation of the plan and graph."""
        import json
        
        result = {}
        
        # 1. Plan
        processes = self.dag.processes
        process_scales = self.dag.process_scales
        plan = []
        for i, proc in enumerate(processes, 1):
            scale = process_scales[proc.name]
            step = {
                "step": i,
                "process": proc.template_name,
                "scale": scale,
                "cost": proc.cost,
                "time": proc.time * scale,
                "time_unit": proc.time_unit,
                "tags": sorted(list(proc.tags)) if proc.tags else [],
                "tools": [{"name": t.name, "quantity": t.quantity.val, "unit": t.quantity.unit} for t in sorted(proc.tools, key=lambda x: x.name)],
                "inputs": [],
                "outputs": []
            }
            for qty, res in proc.inp:
                scaled_qty = qty * scale
                source = self._find_source_process(res, proc)
                is_basic = res.basic or source is None
                step["inputs"].append({
                    "name": res.name,
                    "quantity": scaled_qty.val,
                    "unit": scaled_qty.unit,
                    "is_basic": is_basic,
                    "tags": self._input_tags(proc, res)
                })
            for qty, res in proc.out:
                scaled_qty = qty * scale
                surplus_val = 0.0
                if res.name in self.surplus and self.surplus[res.name].val > 0.001:
                    surplus_qty = self.surplus[res.name]
                    try:
                        surplus_val = surplus_qty.convert_to(qty.unit).val
                    except ValueError:
                        pass
                step["outputs"].append({
                    "name": res.name,
                    "quantity": scaled_qty.val,
                    "unit": scaled_qty.unit,
                    "tags": self._output_tags(proc, res),
                    "surplus": surplus_val
                })
            plan.append(step)
        result["plan"] = plan
        
        # 2. Basic Resources
        supplier_groups = {}
        for name, qty in sorted(self.demands.items()):
            edge = next((e for e in self.dag.edges if self.dag._is_basic_edge(e) and e.resource.name == name), None)
            basic_res = edge.resource if edge else None
            supplier = edge.source if edge and isinstance(edge.source, str) else None
            if not basic_res and self.basic_resources.get(name):
                basic_res = self.basic_resources[name][0]
            
            group_name = supplier if supplier else "Global"
            if group_name not in supplier_groups:
                supplier_groups[group_name] = []
                
            cost_val = basic_res.calculate_cost(qty) if basic_res and basic_res.cost > 0 else 0.0
            supplier_groups[group_name].append({
                "name": name,
                "quantity": qty.val,
                "unit": qty.unit,
                "cost": cost_val,
                "tags": _tag_list(basic_res.tags, basic_res.negated_tags) if basic_res else []
            })
        result["basic_resources"] = supplier_groups
        
        # 3. Metrics
        result["metrics"] = self.get_metrics(time_unit=time_unit)
        
        # 4. Graph
        nodes = []
        edges = []
        
        for proc in processes:
            scale = process_scales[proc.name]
            nodes.append({
                "id": self._json_id(proc),
                "type": "process",
                "name": proc.original_label,
                "scale": scale,
                "cost": proc.cost,
                "time": proc.time * scale,
                "time_unit": proc.time_unit,
                "tags": sorted(list(proc.tags)) if proc.tags else [],
                "tools": [{"name": t.name, "quantity": t.quantity.val, "unit": t.quantity.unit} for t in sorted(proc.tools, key=lambda x: x.name)]
            })
            
        basic_reqs = self._basic_resource_names()
        supplier_nodes = set()
        
        for name in sorted(basic_reqs):
            edge = next((e for e in self.dag.edges if self.dag._is_basic_edge(e) and e.resource.name == name), None)
            res = edge.resource if edge else None
            supplier = edge.source if edge and isinstance(edge.source, str) else None
            if not res and self.basic_resources.get(name):
                res = self.basic_resources[name][0]
                
            if name in self.demands:
                qty = self.demands[name]
                cost_val = res.calculate_cost(qty) if res and res.cost > 0 else 0.0
                nodes.append({
                    "id": f"basic_{name}",
                    "type": "basic_resource",
                    "name": name,
                    "quantity": qty.val,
                    "unit": qty.unit,
                    "cost": cost_val,
                    "tags": _tag_list(res.tags, res.negated_tags) if res else []
                })
            else:
                nodes.append({
                    "id": f"basic_{name}",
                    "type": "basic_resource",
                    "name": name,
                    "quantity": 0.0,
                    "unit": "piece",
                    "cost": 0.0,
                    "tags": _tag_list(res.tags, res.negated_tags) if res else []
                })
                
            if supplier:
                supplier_id = supplier.replace(" ", "_")
                if supplier not in supplier_nodes:
                    supplier_nodes.add(supplier)
                    nodes.append({
                        "id": supplier_id,
                        "type": "supplier",
                        "name": supplier
                    })
                edges.append({
                    "source": supplier_id,
                    "target": f"basic_{name}",
                    "resource": name,
                    "quantity": 0.0,
                    "unit": "piece",
                    "tags": []
                })
                
        query_targets = []
        for qty, res in sorted(self.query.query, key=lambda item: item[1].name):
            query_targets.append({
                "name": res.name,
                "quantity": qty.val,
                "unit": qty.unit,
                "tags": _tag_list(res.tags, res.negated_tags)
            })
        nodes.append({
            "id": "Query",
            "type": "query",
            "targets": query_targets
        })
        
        for proc in processes:
            scale = process_scales[proc.name]
            for qty_in, res_in in proc.inp:
                scaled_qty = qty_in * scale
                source = self._find_source_process(res_in, proc)
                source_id = self._json_id(source) if source is not None else f"basic_{res_in.name}"
                edges.append({
                    "source": source_id,
                    "target": self._json_id(proc),
                    "resource": res_in.name,
                    "quantity": scaled_qty.val,
                    "unit": scaled_qty.unit,
                    "tags": self._input_tags(proc, res_in)
                })
                
            for qty_out, res_out in proc.out:
                if self._is_query_output(proc, res_out):
                    scaled_qty = qty_out * scale
                    edges.append({
                        "source": self._json_id(proc),
                        "target": "Query",
                        "resource": res_out.name,
                        "quantity": scaled_qty.val,
                        "unit": scaled_qty.unit,
                        "tags": self._output_tags(proc, res_out)
                    })
                    
        for q_qty, q_res in sorted(self.query.query, key=lambda item: item[1].name):
            source = self._find_source_process(q_res, QUERY_TARGET)
            if q_res.basic or source is None:
                if not self._produced_by_dag(q_res):
                    edges.append({
                        "source": f"basic_{q_res.name}",
                        "target": "Query",
                        "resource": q_res.name,
                        "quantity": q_qty.val,
                        "unit": q_qty.unit,
                        "tags": _tag_list(q_res.tags, q_res.negated_tags)
                    })
                    
        result["graph"] = {
            "nodes": nodes,
            "edges": edges
        }
        
        return json.dumps(result, indent=2)
