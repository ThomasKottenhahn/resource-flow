"""Expansion of process templates into concrete processes, and the Variant Catalog.

Pure: no solver and no I/O. Problems the caller should surface are returned as
warnings; a wildcard that matches nothing raises ``RecipeError`` (a ``ValueError``).

An *assignment* is a tuple of ``(slot, variant)`` pairs sorted by slot name.
Slot order is alphabetical, so an assignment is already in slot order.
"""

from __future__ import annotations

import itertools
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from .errors import RecipeError
from .models import BasicResourceDef, Process, Quantity, Resource, join_spans
from .tags import is_flag_tag

Assignment = tuple[tuple[str, str], ...]
ProcessInput = tuple[Quantity, Resource]
# Resource name -> every source of it: (quantity, written flag tags).
Sources = dict[str, list[tuple[Quantity, frozenset[str]]]]
# Resource name -> every assignment it can be produced with.
Reachable = dict[str, set[Assignment]]


@dataclass(frozen=True)
class VariantChoice:
    slot: str
    variant: str               # bound resource name
    tags: tuple[str, ...]      # guaranteed tags: flag tags written on its def / producing output, sorted


@dataclass(frozen=True)
class VariantEntry:
    choices: tuple[VariantChoice, ...]   # only slots on this entry's path, in slot order


@dataclass
class ExpansionResult:
    processes: list[Process]
    slot_order: list[str]                # alphabetical
    catalog: dict[str, list[VariantEntry]]   # unsorted; use entries_for
    warnings: list[str]


class _InputOption(NamedTuple):
    """One way to feed one process input."""
    consumed: str              # resource name the input consumes
    sub: Assignment            # that resource's own assignment
    contributed: Assignment    # what the input adds to the process assignment


# --- Small helpers ---------------------------------------------------------

def _flags(tags: Iterable[str]) -> frozenset[str]:
    return frozenset(t for t in tags if is_flag_tag(t))


def _by_name(processes: Iterable[Process]) -> list[Process]:
    return sorted(processes, key=lambda p: p.name)


def _sorted_inputs(process: Process) -> list[ProcessInput]:
    """The process inputs in a deterministic order."""
    def key(entry: ProcessInput):
        qty, res = entry
        return (res.name, sorted(res.tags), sorted(res.negated_tags), qty.unit, qty.val)

    return sorted(process.inp, key=key)


def _merge(a: Assignment, b: Assignment) -> Assignment | None:
    """Merge two assignments, or None if one slot gets two different values."""
    merged = dict(a)
    for slot, value in b:
        if merged.setdefault(slot, value) != value:
            return None
    return tuple(sorted(merged.items()))


def _units_compatible(a: str, b: str) -> bool:
    try:
        Quantity(1.0, a).convert_to(b)
        return True
    except ValueError:
        return False


def _sources(processes: Iterable[Process], defs: Iterable[BasicResourceDef]) -> Sources:
    sources: Sources = defaultdict(list)
    for d in defs:
        sources[d.name].append((d.quantity, _flags(d.resource.tags)))
    for p in _by_name(processes):
        for qty, res in sorted(p.out, key=lambda entry: entry[1].name):
            sources[res.name].append((qty, _flags(res.tags)))
    return sources


def _consumers(processes: Iterable[Process]) -> dict[str, list[Process]]:
    """Resource name -> processes consuming it through a named (non-wildcard) input."""
    index: dict[str, list[Process]] = defaultdict(list)
    for p in processes:
        for _, res in p.inp:
            if not res.is_wildcard:
                index[res.name].append(p)
    return index


def _named_downstream(template: Process, consumers: dict[str, list[Process]]) -> set[str]:
    """The template's outputs and every resource produced from them through named inputs."""
    reached = {res.name for _, res in template.out}
    queue = deque(reached)
    while queue:
        for p in consumers.get(queue.popleft(), ()):
            for _, res in p.out:
                if res.name not in reached:
                    reached.add(res.name)
                    queue.append(res.name)
    return reached


def _writes_any(name: str, tags: frozenset[str], sources: Sources) -> bool:
    return any(tags & written for _, written in sources[name])


def _unmatched_by_tags(name: str, excluded: set[str], negated: frozenset[str], sources: Sources) -> bool:
    """Static reasons a candidate can't bind: downstream of the template, or writes a negated tag."""
    return name in excluded or _writes_any(name, negated, sources)


# --- possible_tags ---------------------------------------------------------

def possible_tags(
    processes: Iterable[Process], defs: list[BasicResourceDef], propagation: bool
) -> dict[str, frozenset[str]]:
    """Over-approximation of the flag tags each resource name can carry.

    A def contributes its flag tags. An output gets
    written ∪ (⋃ possible tags of its inputs, if propagation is on) − negated,
    with `intersect` treated as union. A wildcard input contributes the union of
    the possible tags of every resource it could bind. Unioned across sources;
    a least fixpoint, so it terminates on cyclic graphs.
    """
    processes = _by_name(processes)
    sources = _sources(processes, defs)
    consumers = _consumers(processes)

    # Per process, what each input inherits from: a named resource, or a
    # wildcard's required tags plus the candidates not ruled out statically.
    feeds: dict[str, list[tuple[frozenset[str], list[str]]]] = {}
    for p in processes:
        excluded = _named_downstream(p, consumers) if any(r.is_wildcard for _, r in p.inp) else set()
        feeds[p.name] = [
            (
                _flags(res.tags),
                [n for n in sorted(sources) if not _unmatched_by_tags(n, excluded, res.negated_tags, sources)],
            )
            if res.is_wildcard
            else (frozenset(), [res.name])
            for _, res in p.inp
        ]

    possible: dict[str, set[str]] = defaultdict(set)
    for d in defs:
        possible[d.name] |= _flags(d.resource.tags)

    changed = True
    while changed:
        changed = False
        for p in processes:
            inherited: set[str] = set()
            if propagation:
                for required, names in feeds[p.name]:
                    for name in names:
                        tags = possible.get(name, set())
                        if required <= tags:
                            inherited |= tags
            for _, out in p.out:
                tags = (_flags(out.tags) | inherited) - out.negated_tags
                if not tags <= possible[out.name]:
                    possible[out.name] |= tags
                    changed = True
    return {name: frozenset(tags) for name, tags in possible.items()}


# --- find_bindings ---------------------------------------------------------

def _format_tags(resource: Resource) -> str:
    parts = sorted(_flags(resource.tags)) + [f"!{t}" for t in sorted(resource.negated_tags)]
    return ", ".join(parts)


def find_bindings(
    wildcard: Resource,
    template: Process,
    processes: Iterable[Process],
    defs: list[BasicResourceDef],
    possible: dict[str, frozenset[str]],
) -> tuple[list[str], list[str]]:
    """Resource names the wildcard of ``template`` can bind, plus unit warnings.

    Candidates are every def and process output name, except the template's
    outputs and anything produced from them. A candidate matches when its
    possible tags cover the required tags and it doesn't write a negated tag.
    A candidate whose every source is unit-incompatible is skipped with a warning.
    """
    processes = list(processes)
    excluded = _named_downstream(template, _consumers(processes))
    return _bind(wildcard, template, _sources(processes, defs), excluded, possible)


def _bind(
    wildcard: Resource,
    template: Process,
    sources: Sources,
    excluded: set[str],
    possible: dict[str, frozenset[str]],
) -> tuple[list[str], list[str]]:
    qty = next(q for q, r in template.inp if r is wildcard)
    required = _flags(wildcard.tags)

    names: list[str] = []
    warnings: list[str] = []
    for name in sorted(sources):
        if _unmatched_by_tags(name, excluded, wildcard.negated_tags, sources):
            continue
        if not required <= possible.get(name, frozenset()):
            continue
        if not any(_units_compatible(q.unit, qty.unit) for q, _ in sources[name]):
            warnings.append(
                f"{template.name}: ?{wildcard.slot} cannot bind '{name}' ({sources[name][0][0].unit} vs {qty.unit})"
            )
            continue
        names.append(name)

    if not names:
        raise RecipeError(
            "wildcard-no-match",
            f"{template.name}: ?{wildcard.slot} [{_format_tags(wildcard)}] matches no resource",
            join_spans(wildcard.name_span, wildcard.span),  # "?slot [tags]"
        )
    return names, warnings


# --- expand ----------------------------------------------------------------

Bindings = dict[tuple[str, int], list[str]]   # (process name, input index) -> bound names


def _feeding_names(process: Process, idx: int, res: Resource, bindings: Bindings) -> list[str]:
    """Resource names that can feed input ``idx`` of the process."""
    return bindings[(process.name, idx)] if res.is_wildcard else [res.name]


def _input_options(
    process: Process, inputs: list[ProcessInput], bindings: Bindings, reachable: Reachable
) -> list[list[_InputOption]] | None:
    """Per input, the ways it can be fed. None if an input can't be fed yet."""
    per_input: list[list[_InputOption]] = []
    for idx, (_, res) in enumerate(inputs):
        names = _feeding_names(process, idx, res, bindings)
        if not any(reachable.get(n) for n in names):
            return None
        if res.is_wildcard:
            options = []
            for bound in names:
                for sub in sorted(reachable.get(bound, ())):
                    merged = _merge(((res.slot, bound),), sub)
                    if merged is not None:
                        options.append(_InputOption(bound, sub, merged))
        else:
            options = [_InputOption(res.name, sub, sub) for sub in sorted(reachable[res.name])]
        per_input.append(options)
    return per_input


def _combinations(per_input: list[list[_InputOption]]) -> dict[Assignment, list[tuple[_InputOption, ...]]]:
    """Consistent combinations of input options, grouped by merged assignment."""
    groups: dict[Assignment, list[tuple[_InputOption, ...]]] = defaultdict(list)
    for combo in itertools.product(*per_input):
        merged: Assignment | None = ()
        for option in combo:
            merged = _merge(merged, option.contributed)
            if merged is None:
                break
        if merged is not None:
            groups[merged].append(combo)
    return groups


def _requirement(name: str, subs: list[Assignment], reachable: Reachable) -> tuple[frozenset[str], frozenset[str]]:
    """Variant tags an input must have / must not have, given the sub-assignments it may carry.

    Positive: values present in every sub. Negated: reachable values of the
    slots some sub lacks, except values some sub carries.
    """
    sub_sets = [set(s) for s in subs]
    positive = frozenset(v for _, v in set.intersection(*sub_sets))
    present = {v for s in sub_sets for _, v in s}
    lacking = {
        slot
        for a in reachable.get(name, ())
        for slot, _ in a
        if any(slot not in dict(s) for s in subs)
    }
    negated = frozenset(
        v for a in reachable.get(name, ()) for slot, v in a if slot in lacking and v not in present
    )
    return positive, negated


def _copy_resource(res: Resource, name: str, tags: frozenset[str], negated: frozenset[str]) -> Resource:
    return Resource(
        name,
        tags=tags,
        negated_tags=negated,
        cost=res.cost,
        cost_unit=res.cost_unit,
        cost_currency=res.cost_currency,
    )


def _concretize(
    process: Process,
    inputs: list[ProcessInput],
    assignment: Assignment,
    combos: list[tuple[_InputOption, ...]],
    reachable: Reachable,
) -> Process:
    """The concrete process for one merged assignment.

    With an empty assignment and no extra requirements, the process itself.
    """
    inp = set()
    changed = bool(assignment)
    for idx, (qty, res) in enumerate(inputs):
        consumed = combos[0][idx].consumed
        positive, negated = _requirement(consumed, [c[idx].sub for c in combos], reachable)
        if res.is_wildcard or positive or negated:
            changed = True
            inp.add((qty, _copy_resource(res, consumed, res.tags | positive, res.negated_tags | negated)))
        else:
            inp.add((qty, res))
    if not changed:
        return process

    values = frozenset(v for _, v in assignment)
    out = {(qty, _copy_resource(res, res.name, res.tags | values, res.negated_tags)) for qty, res in process.out}
    name = process.name
    if assignment:
        name = f"{process.name}<{','.join(f'{s}={v}' for s, v in assignment)}>"
    return Process(
        process.original_label,
        inp,
        out,
        cost=process.cost,
        time=process.time,
        time_unit=process.time_unit,
        tags=process.tags,
        tools=process.tools,
        fully_qualified_label=name,
        cost_currency=process.cost_currency,
        template_name=process.template_name,
        assignment=assignment,
    )


def _guaranteed_tags(name: str, sources: Sources) -> tuple[str, ...]:
    written = [w for _, w in sources.get(name, ())]
    if not written:
        return ()
    return tuple(sorted(frozenset.intersection(*written)))


def _reachable_assignments(
    processes: list[Process],
    inputs: dict[str, list[ProcessInput]],
    defs: list[BasicResourceDef],
    bindings: Bindings,
) -> Reachable:
    """Worklist fixpoint: every assignment each resource name can be produced with."""
    produced = {res.name for p in processes for _, res in p.out}
    reachable: Reachable = defaultdict(set)
    for d in defs:
        reachable[d.name].add(())

    dependents: dict[str, list[Process]] = defaultdict(list)
    for p in processes:
        for idx, (_, res) in enumerate(inputs[p.name]):
            for name in _feeding_names(p, idx, res, bindings):
                dependents[name].append(p)
                if not res.is_wildcard and name not in produced:
                    reachable[name].add(())   # a raw input: neither defined nor produced

    pending = deque(processes)
    queued = {p.name for p in processes}

    def enqueue_dependents(name: str) -> None:
        for d in dependents[name]:
            if d.name not in queued:
                queued.add(d.name)
                pending.append(d)

    can_run: dict[str, bool] = {}
    while True:
        while pending:
            p = pending.popleft()
            queued.discard(p.name)
            options = _input_options(p, inputs[p.name], bindings, reachable)
            can_run[p.name] = options is not None
            if options is None:
                continue
            for assignment in _combinations(options):
                for _, res in p.out:
                    if assignment not in reachable[res.name]:
                        reachable[res.name].add(assignment)
                        enqueue_dependents(res.name)

        # Names produced only inside a cycle never get fed. Seed them as plain,
        # unless one of their producers ran and every combination was inconsistent.
        fed_by_a_producer = {res.name for p in processes if can_run.get(p.name) for _, res in p.out}
        starved = {
            name
            for p in processes
            for idx, (_, res) in enumerate(inputs[p.name])
            for name in _feeding_names(p, idx, res, bindings)
            if not reachable.get(name) and name not in fed_by_a_producer
        }
        if not starved:
            return reachable
        for name in sorted(starved):
            reachable[name].add(())
            enqueue_dependents(name)


def expand(processes: list[Process], defs: list[BasicResourceDef], propagation: bool) -> ExpansionResult:
    """Expand process templates (and everything downstream) into concrete processes."""
    processes = _by_name(processes)
    inputs = {p.name: _sorted_inputs(p) for p in processes}
    sources = _sources(processes, defs)
    consumers = _consumers(processes)

    warnings: list[str] = []
    bindings: Bindings = {}
    slots: set[str] = set()
    for p in processes:
        wildcard_inputs = [(idx, res) for idx, (_, res) in enumerate(inputs[p.name]) if res.is_wildcard]
        if not wildcard_inputs:
            continue
        # Possible tags without this template: a candidate must get its tags without it.
        possible = possible_tags([q for q in processes if q is not p], defs, propagation)
        excluded = _named_downstream(p, consumers)
        for idx, res in wildcard_inputs:
            names, unit_warnings = _bind(res, p, sources, excluded, possible)
            bindings[(p.name, idx)] = names
            warnings.extend(unit_warnings)
            slots.add(res.slot)

    reachable = _reachable_assignments(processes, inputs, defs, bindings)

    expanded: list[Process] = []
    for p in processes:
        options = _input_options(p, inputs[p.name], bindings, reachable)
        if options is None:
            continue   # an input can never be fed (e.g. no consistent variant upstream)
        groups = _combinations(options)
        for assignment in sorted(groups):
            expanded.append(_concretize(p, inputs[p.name], assignment, groups[assignment], reachable))

    catalog: dict[str, list[VariantEntry]] = {}
    for name in sorted(reachable):
        entries = [
            VariantEntry(tuple(VariantChoice(s, v, _guaranteed_tags(v, sources)) for s, v in a))
            for a in sorted(reachable[name])
            if a
        ]
        if entries:
            catalog[name] = entries

    return ExpansionResult(
        processes=_by_name(expanded), slot_order=sorted(slots), catalog=catalog, warnings=warnings
    )


# --- Catalog queries -------------------------------------------------------

def entry_sort_key(entry: VariantEntry, slot_order: list[str]) -> tuple:
    """Alphabetical by variant per slot in slot order; a missing slot sorts first."""
    values = {c.slot: c.variant for c in entry.choices}
    return tuple((0, "") if s not in values else (1, values[s]) for s in slot_order)


def entries_for(result: ExpansionResult, product: str) -> list[VariantEntry]:
    """The product's variant entries, sorted. Empty for unknown or plain products."""
    return sorted(result.catalog.get(product, []), key=lambda e: entry_sort_key(e, result.slot_order))
