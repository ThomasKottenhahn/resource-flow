"""The ``--variants`` report: list a product's variants and, given a quantity, price them.

Two layers: ``build_report`` orchestrates the solves; ``render_json`` and
``render_text`` are pure.
"""

from __future__ import annotations

import copy
import io
import json
import sys
from contextlib import redirect_stderr
from dataclasses import dataclass

from .models import ProgramContext, Quantity, Query, Resource, Tool
from .parser import RecipeParser
from .solvers import RecipeSolver, Solver
from .variants import VariantEntry, entries_for, entry_sort_key, expand
from .visualization import Visualizer

# Solver errors that mean "this entry has no valid plan", not "the recipe is broken".
_NO_PLAN_PREFIXES = ("No solution found", "No valid processes found")
# Raised when nothing produces a resource; only "no plan" when that resource is the product itself.
_NO_PRODUCER = "No process found to produce non-basic resource '{}'"


@dataclass(frozen=True)
class PassResult:
    cost: float
    time: float


@dataclass(frozen=True)
class ReportEntry:
    entry: VariantEntry
    cheapest: PassResult | None
    fastest: PassResult | None

    @property
    def priced(self) -> bool:
        """True when the entry carries both the cheapest and the fastest pass."""
        return self.cheapest is not None and self.fastest is not None


@dataclass(frozen=True)
class VariantsReport:
    product: str
    quantity: Quantity | None
    tags: tuple[str, ...]          # requested, sorted, "!tag" for negated
    currency: str | None
    time_unit: str
    slots: tuple[str, ...]
    entries: tuple[ReportEntry, ...]   # already sorted


# --- Orchestration ---------------------------------------------------------

def _product_unit(ctx: ProgramContext, product: str) -> str | None:
    """The product's unit: its first `def`, else its first producing output. None if it is neither."""
    for d in ctx.defs:
        if d.name == product:
            return d.quantity.unit
    for p in sorted(ctx.processes, key=lambda p: p.name):
        for qty, res in sorted(p.out, key=lambda entry: entry[1].name):
            if res.name == product:
                return qty.unit
    return None


def _base_currency(ctx: ProgramContext) -> str | None:
    """The first `convert` left-hand side, else the currency written on the cost tags."""
    if ctx.converts:
        return ctx.converts[0].from_qty.unit
    written = {r.cost_currency for r in ctx.resources}
    written |= {d.resource.cost_currency for d in ctx.defs}
    written |= {p.cost_currency for p in ctx.processes}
    written.discard(None)
    return min(written) if written else None


def _unlimited_tools(ctx: ProgramContext) -> frozenset[Tool]:
    """A tool set that satisfies every process's tool requirements."""
    return frozenset(
        Tool(t.name, Quantity(float("inf"), t.quantity.unit)) for p in ctx.processes for t in p.tools
    )


def _is_no_plan(error: ValueError, product: str) -> bool:
    """Does the error mean "this request has no valid plan" rather than "the recipe is broken"?

    A missing producer of the product itself is a tag filter nothing meets (with
    propagation off); a missing producer of an inner ingredient is a broken recipe.
    """
    message = str(error)
    return message.startswith(_NO_PLAN_PREFIXES) or message == _NO_PRODUCER.format(product)


def build_report(
    ctx: ProgramContext, arg: str, time_unit: str, solver_cls: type[Solver] = RecipeSolver
) -> VariantsReport:
    """Solve every variant of the requested product and collect the results.

    The file's own `make` statements and tool limits are ignored. Raises
    ``ValueError`` for a bad argument or a broken recipe.
    """
    quantity, request = RecipeParser().parse_variants_arg(arg)
    product = request.name

    product_unit = _product_unit(ctx, product)
    if product_unit is None:
        raise ValueError(f"'{product}' is not produced or defined anywhere")
    if quantity is not None:
        try:
            Quantity(1.0, quantity.unit).convert_to(product_unit)
        except ValueError:
            raise ValueError(f"'{quantity.unit}' is not compatible with '{product}' ({product_unit})") from None

    expansion = expand(list(ctx.processes), list(ctx.defs), ctx.propagation)
    entries = entries_for(expansion, product)
    slots = tuple(s for s in expansion.slot_order if any(c.slot == s for e in entries for c in e.choices))
    if not entries:
        entries = [VariantEntry(())]

    tools = _unlimited_tools(ctx)
    # Without a quantity, a feasibility check at 1 of the product's unit; never emitted.
    asked = quantity if quantity is not None else Quantity(1.0, product_unit)
    stderr_lines: dict[str, None] = dict.fromkeys(expansion.warnings)

    def solve(entry: VariantEntry, goal: str) -> Visualizer | None:
        """One solve of the entry's request; None if it has no valid plan."""
        tags = request.tags | {c.variant for c in entry.choices}
        res = Resource(product, tags=tags, negated_tags=request.negated_tags)
        run_ctx = copy.copy(ctx)
        run_ctx.query = Query({(asked, res)}, goals=[goal], tools=tools)
        captured = io.StringIO()
        try:
            with redirect_stderr(captured):
                solver = solver_cls(run_ctx)
                dag = solver.solve()
        except ValueError as error:
            if _is_no_plan(error, product):
                return None
            raise
        finally:
            stderr_lines.update(dict.fromkeys(line for line in captured.getvalue().splitlines() if line))
        return Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)

    def price(viz: Visualizer) -> PassResult:
        metrics = viz.get_metrics(time_unit=time_unit)
        return PassResult(round(float(metrics["total_cost"]), 2), round(float(metrics["total_time"]), 2))

    report_entries: list[ReportEntry] = []
    try:
        for entry in entries:
            if quantity is None:
                if solve(entry, "any") is not None:
                    report_entries.append(ReportEntry(entry, None, None))
                continue
            cheapest = solve(entry, "cheapest")
            fastest = solve(entry, "fastest") if cheapest is not None else None
            if cheapest is not None and fastest is not None:
                report_entries.append(ReportEntry(entry, price(cheapest), price(fastest)))
    finally:
        for line in stderr_lines:
            print(line, file=sys.stderr)

    report_entries.sort(key=lambda r: entry_sort_key(r.entry, expansion.slot_order))
    tag_labels = sorted(request.tags | {f"!{t}" for t in request.negated_tags})
    return VariantsReport(
        product=product,
        quantity=quantity,
        tags=tuple(tag_labels),
        currency=_base_currency(ctx),
        time_unit=time_unit,
        slots=slots,
        entries=tuple(report_entries),
    )


# --- Rendering -------------------------------------------------------------

def _number(value: float) -> int | float:
    """Whole numbers as ints, so `130.0` renders as `130`."""
    return int(value) if float(value).is_integer() else value


def _quantity_json(quantity: Quantity) -> dict:
    return {"value": _number(quantity.val), "unit": quantity.unit}


def render_json(report: VariantsReport) -> str:
    """The `--variants --json` document."""
    doc: dict = {"product": report.product}
    if report.quantity is not None:
        doc["quantity"] = _quantity_json(report.quantity)
    doc["tags"] = list(report.tags)
    if report.currency is not None:
        doc["currency"] = report.currency
    doc["time_unit"] = report.time_unit
    doc["slots"] = list(report.slots)

    variants = []
    for item in report.entries:
        row: dict = {
            "choices": {c.slot: {"variant": c.variant, "tags": list(c.tags)} for c in item.entry.choices}
        }
        if item.priced:
            row["cheapest"] = {"cost": _number(item.cheapest.cost), "time": _number(item.cheapest.time)}
            row["fastest"] = {"cost": _number(item.fastest.cost), "time": _number(item.fastest.time)}
        variants.append(row)
    doc["variants"] = variants
    return json.dumps(doc, indent=2, ensure_ascii=False)


def _tag_suffix(report: VariantsReport) -> str:
    return f" [{', '.join(report.tags)}]" if report.tags else ""


def _price(report: VariantsReport, label: str, result: PassResult) -> str:
    money = f"{_number(result.cost)} {report.currency}" if report.currency else f"{_number(result.cost)}"
    return f"{label}: {money} / {_number(result.time)} {report.time_unit}"


def render_text(report: VariantsReport) -> str:
    """The human-readable `--variants` layout."""
    if not report.entries:
        return f"no variants of {report.product}" + (f" satisfy{_tag_suffix(report)}" if report.tags else "")

    header = report.product
    if report.quantity is not None:
        header += f" ({_number(report.quantity.val)} {report.quantity.unit})"
    header += _tag_suffix(report)
    if report.slots:
        header += f" — slots: {', '.join(report.slots)}"

    lines = [header]
    for item in report.entries:
        parts = [", ".join(f"{c.slot}={c.variant}" for c in item.entry.choices) or "(no variants)"]
        if item.priced:
            parts.append(_price(report, "cheapest", item.cheapest))
            parts.append(_price(report, "fastest", item.fastest))
        lines.append("  ".join(parts))
    return "\n".join(lines)
