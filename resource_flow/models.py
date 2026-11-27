from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from .errors import RecipeError, Span

if TYPE_CHECKING:
    from .dag import DAG


def join_spans(first: Span | None, last: Span | None) -> Span | None:
    """The span from the start of ``first`` to the end of ``last``; either one if the other is missing."""
    if first is None or last is None:
        return first or last
    return Span(first.path, first.start, max(first.end, last.end))


class Resource:
    """Represents a tangible resource, either required or produced in the system."""
    def __init__(
        self,
        name: str,
        basic: bool = False,
        tags: set[str] | frozenset[str] | None = None,
        negated_tags: set[str] | frozenset[str] | None = None,
        cost: float = 0.0,
        cost_unit: str | None = None,
        cost_currency: str | None = None,
        slot: str | None = None,
        *,
        span: Span | None = None,
        name_span: Span | None = None,
        tag_spans: dict[str, Span] | None = None,
        basic_span: Span | None = None,
        macro_origin: Span | None = None,
    ) -> None:
        self.name = name
        self.slot = slot
        # Source spans. They never take part in __eq__, __hash__ or __repr__.
        self.span = span
        self.name_span = name_span
        self.tag_spans = dict(tag_spans) if tag_spans else {}
        self.basic_span = basic_span  # the `*` marker
        self.macro_origin = macro_origin  # the `let` name, for a resource expanded from a macro
        initial_tags = set(tags) if tags else set()
        if basic:
            initial_tags.add("basic")
        self.tags = frozenset(initial_tags)
        self.negated_tags = frozenset(negated_tags) if negated_tags else frozenset()
        self.cost = float(cost)
        self.cost_unit = cost_unit
        self.cost_currency = cost_currency

    @property
    def basic(self) -> bool:
        """Return True if this resource is basic (externally supplied)."""
        return "basic" in self.tags

    @property
    def is_wildcard(self) -> bool:
        """Return True if this is a wildcard input (``?slot``) that expands to variants."""
        return self.slot is not None

    def calculate_cost(self, qty: "Quantity") -> float:
        """Calculate the total cost of this resource for a given quantity."""
        if self.cost <= 0:
            return 0.0
        if self.cost_unit:
            return qty.convert_to(self.cost_unit).val * self.cost
        return qty.val * self.cost

    def __repr__(self) -> str:
        parts = [self.name]
        if self.basic:
            parts.append("(basic)")
        other_tags = [t for t in sorted(self.tags) if t != "basic"]
        tag_strs = list(other_tags)
        tag_strs.extend(f"!{t}" for t in sorted(self.negated_tags))
        if self.cost > 0:
            if self.cost_unit:
                tag_strs.append(f"cost: {self.cost:.4f}/{self.cost_unit}")
            else:
                tag_strs.append(f"cost: {self.cost:.2f}")
        if tag_strs:
            parts.append(f"[{', '.join(tag_strs)}]")
        return " ".join(parts)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Resource):
            return False
        return (
            self.name == other.name
            and self.tags == other.tags
            and self.negated_tags == other.negated_tags
            and self.cost == other.cost
            and self.cost_unit == other.cost_unit
            and getattr(self, "cost_currency", None) == getattr(other, "cost_currency", None)
        )

    def __hash__(self) -> int:
        return hash(
            (self.name, self.tags, self.negated_tags, self.cost, self.cost_unit, getattr(self, "cost_currency", None))
        )


class Quantity:
    """Represents a numeric value associated with a unit of measurement."""
    def __init__(self, val: float, unit: str | None) -> None:
        self.val = val
        self.unit = unit if unit else "piece"

    def __repr__(self) -> str:
        val_str = f"{int(self.val)}" if self.val.is_integer() else f"{self.val}"
        if self.unit == "piece":
            return val_str
        return f"{val_str} {self.unit}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Quantity):
            return False
        return self.val == other.val and self.unit == other.unit

    def __hash__(self) -> int:
        return hash((self.val, self.unit))

    def convert_to(self, target_unit: str) -> "Quantity":
        """Convert this quantity to a target unit, raising ValueError if units are incompatible."""
        if self.unit == target_unit:
            return Quantity(self.val, target_unit)

        weight_units = {"mg": 0.001, "g": 1.0, "kg": 1000.0}
        if self.unit in weight_units and target_unit in weight_units:
            val_in_g = self.val * weight_units[self.unit]
            return Quantity(val_in_g / weight_units[target_unit], target_unit)

        volume_units = {"ml": 1.0, "l": 1000.0}
        if self.unit in volume_units and target_unit in volume_units:
            val_in_ml = self.val * volume_units[self.unit]
            return Quantity(val_in_ml / volume_units[target_unit], target_unit)

        time_units = {"s": 1.0, "min": 60.0, "h": 3600.0}
        if self.unit in time_units and target_unit in time_units:
            val_in_s = self.val * time_units[self.unit]
            return Quantity(val_in_s / time_units[target_unit], target_unit)

        energy_units = {"kJ": 1.0, "kWh": 3600.0}
        if self.unit in energy_units and target_unit in energy_units:
            val_in_kj = self.val * energy_units[self.unit]
            return Quantity(val_in_kj / energy_units[target_unit], target_unit)

        raise RecipeError("unit-incompatible", f"Cannot convert unit '{self.unit}' to '{target_unit}'")

    def to_base_unit(self) -> "Quantity":
        """Convert this quantity to its canonical base unit (e.g., kg -> g)."""
        weight_units = {"mg": "g", "g": "g", "kg": "g"}
        if self.unit in weight_units:
            return self.convert_to("g")

        volume_units = {"ml": "ml", "l": "ml"}
        if self.unit in volume_units:
            return self.convert_to("ml")

        time_units = {"s": "s", "min": "s", "h": "s"}
        if self.unit in time_units:
            return self.convert_to("s")

        energy_units = {"kJ": "kJ", "kWh": "kJ"}
        if self.unit in energy_units:
            return self.convert_to("kJ")

        return Quantity(self.val, self.unit)

    def __add__(self, other: "Quantity") -> "Quantity":
        try:
            converted = other.convert_to(self.unit)
            return Quantity(self.val + converted.val, self.unit)
        except ValueError:
            raise RecipeError(
                "unit-incompatible", f"Incompatible units: '{self.unit}' and '{other.unit}'"
            )

    def __sub__(self, other: "Quantity") -> "Quantity":
        try:
            converted = other.convert_to(self.unit)
            return Quantity(self.val - converted.val, self.unit)
        except ValueError:
            raise RecipeError(
                "unit-incompatible", f"Incompatible units: '{self.unit}' and '{other.unit}'"
            )

    def __mul__(self, factor: float) -> "Quantity":
        return Quantity(self.val * factor, self.unit)

    def __rmul__(self, factor: float) -> "Quantity":
        return self.__mul__(factor)


class Tool:
    """Represents a non-consumable tool or equipment required by a process."""
    def __init__(self, name: str, quantity: Quantity, *, span: Span | None = None) -> None:
        self.name = name
        self.quantity = quantity
        self.span = span

    def __repr__(self) -> str:
        return f"{self.quantity} {self.name}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Tool):
            return False
        return self.name == other.name and self.quantity == other.quantity

    def __hash__(self) -> int:
        return hash((self.name, self.quantity))


class Process:
    """Represents a production process transforming input resources into output resources."""
    def __init__(
        self,
        original_label: str,
        inp: set[tuple[Quantity, Resource]],
        out: set[tuple[Quantity, Resource]],
        cost: float = 0.0,
        time: float = 0.0,
        time_unit: str = "min",
        tags: set[str] | frozenset[str] | None = None,
        tools: set["Tool"] | frozenset["Tool"] | None = None,
        fully_qualified_label: str | None = None,
        cost_currency: str | None = None,
        template_name: str | None = None,
        assignment: tuple[tuple[str, str], ...] = (),
        *,
        span: Span | None = None,
        name_span: Span | None = None,
        tag_spans: dict[str, Span] | None = None,
    ) -> None:
        self.span = span
        self.name_span = name_span  # the label
        self.tag_spans = dict(tag_spans) if tag_spans else {}
        self.original_label = original_label
        self.fully_qualified_label = fully_qualified_label or original_label
        self.name = self.fully_qualified_label
        self.inp = inp
        self.out = out
        self.cost = float(cost)
        self.time = float(time)
        self.time_unit = time_unit
        self.tags = frozenset(tags) if tags else frozenset()
        self.tools = frozenset(tools) if tools else frozenset()
        self.cost_currency = cost_currency
        self._template_name = template_name
        self.assignment = tuple(sorted(assignment))

    @property
    def template_name(self) -> str:
        """Name of the process template this process was expanded from (defaults to ``name``)."""
        return self._template_name if self._template_name is not None else self.name

    @template_name.setter
    def template_name(self, value: str) -> None:
        self._template_name = value

    def __repr__(self) -> str:
        tag_strs = [t for t in sorted(self.tags)]
        if self.cost > 0:
            tag_strs.append(f"cost: {self.cost:.2f}")
        if self.time > 0:
            tag_strs.append(f"time: {self.time:.2f} {self.time_unit}")
        metrics_str = f" [{', '.join(tag_strs)}]" if tag_strs else ""
        return f"{self.name}{metrics_str}: {self.inp} -> {self.out}"

    def has_required_tools(self, available_tools: frozenset["Tool"] | set["Tool"]) -> bool:
        """Check if the given available tools satisfy this process's tool requirements."""
        for required_tool in self.tools:
            tool_found = False
            for avail_tool in available_tools:
                if avail_tool.name == required_tool.name:
                    try:
                        converted_avail = avail_tool.quantity.convert_to(required_tool.quantity.unit)
                        if converted_avail.val >= required_tool.quantity.val:
                            tool_found = True
                            break
                    except ValueError:
                        pass
            if not tool_found:
                return False
        return True

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Process):
            return False
        return self.name == other.name

    def __hash__(self) -> int:
        return hash(self.name)


class Import:
    """Represents a use statement for bringing module contents into scope."""
    def __init__(
        self,
        module_name: str,
        items: list[str] | None = None,
        is_file: bool = False,
        *,
        span: Span | None = None,
        name_span: Span | None = None,
    ) -> None:
        self.span = span
        self.name_span = name_span  # the import source
        self.module_name = module_name
        self.items = items
        self.is_file = is_file

    def __repr__(self) -> str:
        name_repr = f'"{self.module_name}"' if self.is_file else self.module_name
        if self.items:
            return f"use {name_repr}::{{{', '.join(self.items)}}}"
        return f"use {name_repr}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Import):
            return False
        return self.module_name == other.module_name and self.items == other.items and self.is_file == other.is_file


class Module:
    """Represents an inline module containing processes and other modules."""
    def __init__(
        self,
        name: str,
        items: list[Any],
        tags: list[str] | None = None,
        supplier: str | None = None,
        *,
        span: Span | None = None,
        name_span: Span | None = None,
        tag_spans: dict[str, Span] | None = None,
    ) -> None:
        self.span = span
        self.name_span = name_span
        self.tag_spans = dict(tag_spans) if tag_spans else {}
        self.name = name
        self.items = items
        self.tags = tags or []
        self.supplier = supplier

    def __repr__(self) -> str:
        s = f"mod {self.name}"
        if self.tags:
            s += f" [{', '.join(self.tags)}]"
        if self.supplier:
            s += f" at {self.supplier}"
        s += f" {{ {len(self.items)} items }}"
        return s


class BasicResourceDef:
    """Represents a standalone definition of a basic resource with a specific quantity and optional supplier."""
    def __init__(
        self, resource: "Resource", quantity: "Quantity", supplier: str | None = None, *, span: Span | None = None
    ) -> None:
        self.span = span
        self.resource = resource
        self.quantity = quantity
        self.supplier = supplier

    @property
    def name(self) -> str:
        return self.resource.name

    @property
    def basic(self) -> bool:
        return self.resource.basic

    def __repr__(self) -> str:
        s = f"def {self.quantity} {self.resource.name}"
        if self.supplier:
            s += f" at {self.supplier}"
        return s

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BasicResourceDef):
            return False
        return self.resource == other.resource and self.quantity == other.quantity and self.supplier == other.supplier

    def __hash__(self) -> int:
        return hash((self.resource, self.quantity, self.supplier))


class MacroDef:
    """Represents a macro definition binding an identifier to a multiset."""
    def __init__(
        self, name: str, multiset: set, *, span: Span | None = None, name_span: Span | None = None
    ) -> None:
        self.span = span
        self.name_span = name_span
        self.name = name
        self.multiset = multiset

    def __repr__(self) -> str:
        return f"let {self.name} = {self.multiset}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MacroDef):
            return False
        return self.name == other.name and self.multiset == other.multiset


class Goal:
    """Abstract base class for optimization or constraint goals."""
    def evaluate(self, dag: Any) -> float | bool:
        """Evaluate the goal against a resolved DAG."""
        raise NotImplementedError


class AggregateGoal(Goal):
    """Represents an optimization goal (e.g., minimize cost)."""
    def __init__(self, op: str, tag: str) -> None:
        self.op = op.lower()
        self.tag = tag

    def evaluate(self, dag: Any) -> float:
        val = float(dag.calculate_metric(self.tag))
        return -val if self.op == "max" else val

    def __repr__(self) -> str:
        return f"{self.op} {self.tag}"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            if self.tag == "cost" and self.op == "min" and other in ("cheapest", "min cost"):
                return True
            if self.tag == "time" and self.op == "min" and other in ("fastest", "min time"):
                return True
            return f"{self.op} {self.tag}" == other
        if not isinstance(other, AggregateGoal):
            return False
        return self.op == other.op and self.tag == other.tag

    def __hash__(self) -> int:
        return hash((self.op, self.tag))


class RelationalGoal(Goal):
    """Represents a hard constraint goal (e.g., time <= 30 min)."""
    def __init__(self, tag: str, op: str, val: float, unit: str | None = None) -> None:
        self.tag = tag
        self.op = op
        self.val = float(val)
        self.unit = unit

    def evaluate(self, dag: Any) -> bool:
        target_val = self.val
        if self.unit:
            try:
                target_val = Quantity(self.val, self.unit).to_base_unit().val
                metric_val = float(dag.calculate_metric(self.tag, unit="s" if self.unit in {"s", "min", "h"} else self.unit))
            except ValueError:
                metric_val = float(dag.calculate_metric(self.tag, unit=self.unit))
        else:
            metric_val = float(dag.calculate_metric(self.tag))

        if self.op == "<=": return metric_val <= target_val
        if self.op == "<": return metric_val < target_val
        if self.op == ">=": return metric_val >= target_val
        if self.op == ">": return metric_val > target_val
        if self.op == "==": return metric_val == target_val
        if self.op == "!=": return metric_val != target_val
        return False

    def __repr__(self) -> str:
        unit_str = f" {self.unit}" if self.unit else ""
        return f"{self.tag} {self.op} {self.val}{unit_str}"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return str(self) == other
        if not isinstance(other, RelationalGoal):
            return False
        return (
            self.tag == other.tag
            and self.op == other.op
            and self.val == other.val
            and self.unit == other.unit
        )

    def __hash__(self) -> int:
        return hash((self.tag, self.op, self.val, self.unit))


class AnyGoal(Goal):
    """Represents a wildcard goal that accepts any valid solution."""
    def evaluate(self, dag: Any) -> float:
        return 0.0

    def __repr__(self) -> str:
        return "any"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return other == "any"
        return isinstance(other, AnyGoal)

    def __hash__(self) -> int:
        return hash("any")


GoalType = Goal | str


class Query:
    """Represents the end goal or target of a resource flow solver query."""
    def __init__(
        self,
        query: set[tuple[Quantity, Resource]],
        goals: tuple[GoalType, ...] | list[GoalType] | None = None,
        tools: set["Tool"] | frozenset["Tool"] | None = None,
        *,
        span: Span | None = None,
        tag_spans: dict[str, Span] | None = None,
    ) -> None:
        self.span = span
        self.tag_spans = dict(tag_spans) if tag_spans else {}
        self.query = query
        self.tools = frozenset(tools) if tools else frozenset()
        normalized: list[Goal] = []
        if goals:
            for g in goals:
                if isinstance(g, Goal):
                    normalized.append(g)
                elif g == "cheapest" or g == "min cost":
                    normalized.append(AggregateGoal("min", "cost"))
                elif g == "fastest" or g == "min time":
                    normalized.append(AggregateGoal("min", "time"))
                elif g == "any":
                    normalized.append(AnyGoal())
                elif isinstance(g, str):
                    normalized.append(AggregateGoal("min", g))
                else:
                    normalized.append(g)
        self.goals: tuple[Goal, ...] = tuple(normalized) if normalized else (AnyGoal(),)

    def __repr__(self) -> str:
        goal_str = f" [{', '.join(str(g) for g in self.goals)}]" if self.goals != (AnyGoal(),) else ""
        return f"Query{goal_str} for: {self.query}"

    def add(self, other: "Query") -> None:
        """Merge another query's requirements and tools into this one."""
        self.query = self.query | other.query
        self.tools = self.tools | other.tools
        if other.goals != (AnyGoal(),):
            self.goals = other.goals

    def calculate_missing_tools(self, processes: list["Process"]) -> dict[str, Quantity]:
        """Determine which tools required by the given processes are missing from this query's available tools."""
        req_tools: dict[str, Quantity] = {}
        for p in processes:
            for t in p.tools:
                if t.name not in req_tools:
                    req_tools[t.name] = t.quantity
                else:
                    try:
                        converted = t.quantity.convert_to(req_tools[t.name].unit)
                        if converted.val > req_tools[t.name].val:
                            req_tools[t.name] = converted
                    except ValueError:
                        pass
                        
        missing: dict[str, Quantity] = {}
        for name, req_qty in req_tools.items():
            avail_val = 0.0
            for avail_t in self.tools:
                if avail_t.name == name:
                    try:
                        avail_val = avail_t.quantity.convert_to(req_qty.unit).val
                        break
                    except ValueError:
                        pass
            if avail_val < req_qty.val:
                missing[name] = Quantity(req_qty.val - avail_val, req_qty.unit)
        return missing


class ConvertStatement:
    """Represents a currency/unit conversion statement."""
    def __init__(self, from_qty: "Quantity", to_qty: "Quantity", *, span: Span | None = None) -> None:
        self.span = span
        self.from_qty = from_qty
        self.to_qty = to_qty

    def __repr__(self) -> str:
        return f"convert {self.from_qty.val} {self.from_qty.unit} = {self.to_qty.val} {self.to_qty.unit}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ConvertStatement):
            return False
        return self.from_qty == other.from_qty and self.to_qty == other.to_qty

    def __hash__(self) -> int:
        return hash((self.from_qty, self.to_qty))


@dataclass
class ProgramContext:
    resources: set[Resource]
    processes: set[Process]
    query: Query
    defs: list[BasicResourceDef]
    converts: list["ConvertStatement"] = field(default_factory=list)
    intersect_tags: frozenset[str] = frozenset()
    propagation: bool = True

    def __post_init__(self) -> None:
        self.normalize_currencies()

    def _used_objects(self) -> "Iterator[Resource | Process]":
        """The resources and processes the program uses, including every separate copy of a resource."""
        yield from self.resources
        for p in self.processes:
            yield p
            for _, r in (*p.inp, *p.out):
                yield r
        for _, r in self.query.query:
            yield r

    def used_costed_objects(self) -> "list[Resource | Process]":
        """Costed objects the program uses. A def counts only if it equals a used resource,
        so a def in a module that nothing uses is left out.
        """
        used = list(self._used_objects())
        used_resources = {obj for obj in used if isinstance(obj, Resource)}
        used.extend(d.resource for d in self.defs if d.resource in used_resources)
        return _distinct_costed(used)

    def normalize_currencies(self) -> None:
        """Convert every cost that can be converted to the base currency.

        Costs without a conversion are left as they are; ``check_currencies``
        reports those the program uses.
        """
        if not self.converts:
            return
        base_currency, rates_to_base = _rates_to_base(self.converts)
        for obj in _distinct_costed([*self._used_objects(), *(d.resource for d in self.defs)]):
            if obj.cost_currency in rates_to_base:
                obj.cost = obj.cost * rates_to_base[obj.cost_currency]
                obj.cost_currency = base_currency


def _distinct_costed(objects: "Iterable[Resource | Process]") -> "list[Resource | Process]":
    """The objects that have a cost currency, each once.

    Equal resources can be separate objects (a macro expanded at two places, the
    same input written in two processes), so they are told apart by identity.
    """
    return list({id(obj): obj for obj in objects if obj.cost_currency is not None}.values())


def _rates_to_base(converts: list[ConvertStatement]) -> tuple[str, dict[str, float]]:
    """The base currency (the first convert's left-hand side) and the rate to it from each reachable currency."""
    base_currency = converts[0].from_qty.unit

    adj: dict[str, dict[str, float]] = {}
    for c in converts:
        from_c = c.from_qty.unit
        to_c = c.to_qty.unit
        rate = c.to_qty.val / c.from_qty.val
        if from_c not in adj: adj[from_c] = {}
        if to_c not in adj: adj[to_c] = {}
        adj[from_c][to_c] = rate
        adj[to_c][from_c] = 1.0 / rate

    rates_to_base: dict[str, float] = {base_currency: 1.0}

    def dfs(curr: str, current_rate: float, visited: set[str]) -> None:
        rates_to_base[curr] = current_rate
        for neighbor, rate_curr_to_neighbor in adj.get(curr, {}).items():
            rate_neighbor_to_curr = 1.0 / rate_curr_to_neighbor
            rate_neighbor_to_base = rate_neighbor_to_curr * current_rate
            if neighbor not in visited:
                visited.add(neighbor)
                dfs(neighbor, rate_neighbor_to_base, visited)

    visited = {base_currency}
    dfs(base_currency, 1.0, visited)
    return base_currency, rates_to_base


def _span_key(span: Span | None) -> tuple[bool, str, int, int]:
    return (True, "", 0, 0) if span is None else (False, span.path, span.start, span.end)


def check_currencies(ctx: ProgramContext) -> list[RecipeError]:
    """Currency errors of a program, ordered by location, each on a foreign-currency ``cost:`` tag.

    Only costs the program uses are checked. Without convert statements there is no
    base currency: every cost whose currency differs from that of the first cost (by
    path and offset) is an error. With them, every cost in a currency that can't be
    converted to the base currency is an error.
    """
    seen_spans: set[Span] = set()
    ordered: list[tuple[str, Span | None]] = []
    for obj in ctx.used_costed_objects():
        span = obj.tag_spans.get("cost") or obj.span
        if span is not None:
            if span in seen_spans:  # copies of one macro resource share a span; report it once
                continue
            seen_spans.add(span)
        ordered.append((obj.cost_currency, span))
    ordered.sort(key=lambda site: _span_key(site[1]))

    if not ctx.converts:
        if len({currency for currency, _ in ordered}) <= 1:
            return []
        first_currency = ordered[0][0]
        message = "Multiple currencies used but no convert statements provided."
        return [
            RecipeError("currency-no-convert", message, span)
            for currency, span in ordered
            if currency != first_currency
        ]

    base_currency, rates_to_base = _rates_to_base(ctx.converts)
    return [
        RecipeError(
            "currency-missing-rate",
            f"Missing conversion for currency '{currency}' to base currency '{base_currency}'.",
            span,
        )
        for currency, span in ordered
        if currency not in rates_to_base
    ]
