from typing import Any
from .models import Process, Quantity, Resource

QUERY_TARGET = "Query"
"""`DAGEdge.target` of an edge that delivers a product to the query."""


class DAGNode:
    """Represents a process node within the resolved Directed Acyclic Graph (DAG."""
    
    def __init__(self, process: Process, scale: float = 1.0) -> None:
        self.process = process
        self.scale = float(scale)

    def __repr__(self) -> str:
        return f"DAGNode({self.process.name}, scale={self.scale:.4f})"


class DAGEdge:
    """Represents a resource flow edge between nodes in the DAG."""
    
    def __init__(
        self,
        source: Process | str | None,
        target: Process | str | None,
        resource: Resource,
        quantity: Quantity,
        tags: frozenset[str] = frozenset(),
    ) -> None:
        self.source = source
        self.target = target
        self.resource = resource
        self.quantity = quantity
        # Real flag tags of the resource flowing along this edge. Filled in by
        # `validation.annotate_tags`; `resource` keeps the requirement as written.
        self.tags = frozenset(tags)

    @property
    def from_supplier(self) -> bool:
        """True if a supplier (or an unnamed source) delivers this edge, not a process."""
        return self.source is None or isinstance(self.source, str)

    def targets(self, proc: Process) -> bool:
        """True if this edge delivers into `proc`."""
        return isinstance(self.target, Process) and self.target.name == proc.name

    def __repr__(self) -> str:
        src_name = self.source.name if isinstance(self.source, Process) else str(self.source)
        tgt_name = self.target.name if isinstance(self.target, Process) else str(self.target)
        return f"DAGEdge({src_name} -> {tgt_name}: {self.quantity} {self.resource.name})"


class DAG:
    """A Directed Acyclic Graph representing the fully resolved production plan."""
    
    def __init__(
        self,
        nodes: list[DAGNode] | None = None,
        edges: list[DAGEdge] | None = None,
    ) -> None:
        self.nodes: list[DAGNode] = nodes if nodes is not None else []
        self.edges: list[DAGEdge] = edges if edges is not None else []

    @property
    def processes(self) -> list[Process]:
        """Return a list of all processes in the DAG."""
        return [n.process for n in self.nodes]

    @property
    def process_scales(self) -> dict[str, float]:
        """Return a mapping of process names to their scale factors."""
        return {n.process.name: n.scale for n in self.nodes}

    # Backward-compat dict-like interface so existing code using solve() result
    # as a dict[str, float] continues to work.
    def __getitem__(self, key: str) -> float:
        return self.process_scales[key]

    def __contains__(self, key: object) -> bool:
        return key in self.process_scales

    def __iter__(self):
        return iter(self.process_scales)

    def _is_basic_edge(self, edge: DAGEdge) -> bool:
        """Check if an edge represents a basic resource input."""
        return edge.source is None or isinstance(edge.source, str) or edge.resource.basic

    def calculate_metric(self, tag: str, unit: str | None = None) -> float:
        """Calculate the total value of a specific tag metric across the entire DAG."""
        if tag == "cost":
            res_cost = 0.0
            for edge in self.edges:
                if self._is_basic_edge(edge):
                    res_cost += edge.resource.calculate_cost(edge.quantity)
            proc_cost = 0.0
            for node in self.nodes:
                proc_cost += node.process.cost * node.scale
            return res_cost + proc_cost

        elif tag == "time":
            target_unit = unit if unit is not None else "min"
            total_time = 0.0
            for node in self.nodes:
                proc = node.process
                if proc.time > 0:
                    scaled_time = proc.time * node.scale
                    q_time = Quantity(scaled_time, proc.time_unit)
                    converted = q_time.convert_to(target_unit)
                    total_time += converted.val
            return total_time

        else:
            val = 0.0
            prefix = tag + ":"

            for node in self.nodes:
                proc = node.process
                if tag in proc.tags:
                    val += 1.0
                for t in proc.tags:
                    if t.startswith(prefix):
                        kv_val = float(t.split(":")[1].strip())
                        val += kv_val * node.scale

            for edge in self.edges:
                if self._is_basic_edge(edge):
                    res = edge.resource
                    if tag in res.tags:
                        val += 1.0
                    for t in res.tags:
                        if t.startswith(prefix):
                            kv_val = float(t.split(":")[1].strip())
                            val += kv_val * edge.quantity.val

            if unit:
                try:
                    base_unit = Quantity(1.0, unit).to_base_unit().unit
                    q_val = Quantity(val, base_unit).convert_to(unit)
                    return q_val.val
                except ValueError:
                    pass

            return val

