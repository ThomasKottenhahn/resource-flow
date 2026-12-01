"""Static checks over a parsed program (ADR-0011 D10): label-duplicate,
resource-no-source and unit-incompatible.

Pure: no solver and no I/O. Each check returns its errors; the parser reports them.

"Reachable" means reachable backwards from the entry file's ``make`` statements:
the resources they ask for, the inputs of every process producing those, and so
on. A wildcard input reaches every resource it can bind.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path

from . import variants
from .errors import RecipeError, Span
from .models import Module, Process, ProgramContext, Quantity, Resource
from .parser import FileParse, RecipeParser, file_key

# A parse that reported one of these may have lost a producer, so a missing source
# could be a mere follow-on error.
_PRODUCER_LOSING_CODES = frozenset({"syntax-error", "import-not-found", "macro-undefined", "macro-cycle"})


def static_checks(
    program: ProgramContext,
    per_file: dict[str, FileParse],
    entry_path: str,
    parse_errors: Iterable[RecipeError],
) -> list[RecipeError]:
    """All static checks. ``resource_no_source`` is left out if ``parse_errors`` may have lost a producer."""
    errors = label_duplicate(per_file) + unit_incompatible(program, entry_path)
    if not any(error.code in _PRODUCER_LOSING_CODES for error in parse_errors):
        errors += resource_no_source(program, entry_path, also_produced=_colliding_outputs(per_file, entry_path))
    return errors


# --- label-duplicate -------------------------------------------------------

def label_duplicate(per_file: dict[str, FileParse]) -> list[RecipeError]:
    """Processes whose label their module (the file module or a nested ``mod``) already has."""
    return [
        RecipeError(
            "label-duplicate",
            f"Process label '{duplicate.original_label}' is already defined in module '{module}'",
            duplicate.name_span,
            related=((f"'{first.original_label}' is first defined here", first.name_span),),
        )
        for module, first, duplicate in _duplicates(per_file)
    ]


def _duplicates(per_file: dict[str, FileParse]) -> Iterator[tuple[str, Process, Process]]:
    """``(module name, first process, duplicate)`` for every repeated label, in source order."""
    for parsed in per_file.values():
        items, _, _ = RecipeParser._merge_implicit_file_module(parsed.items, parsed.path)
        first: dict[tuple[tuple[str, ...], str], Process] = {}
        for module, process in _processes_by_module(items, ()):
            if not process.original_label:  # a tags-only header names nothing
                continue
            original = first.setdefault((module, process.original_label), process)
            if original is not process:
                yield "::".join(module) or Path(parsed.path).stem, original, process


def _processes_by_module(items: list, module: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], Process]]:
    for item in items:
        if isinstance(item, Process):
            yield module, item
        elif isinstance(item, Module):
            yield from _processes_by_module(item.items, (*module, item.name))


def _colliding_outputs(per_file: dict[str, FileParse], entry_path: str) -> set[str]:
    """Outputs of the processes that share their name in the program with another one.

    The program keeps only one process per name, so it may not list these outputs. Names
    collide for a repeated label, for two tags-only headers in a module, and for the same
    label in two imported files with the same file name.
    """
    entry = file_key(entry_path)
    by_name: dict[str, list[Process]] = defaultdict(list)
    for key, parsed in per_file.items():
        prefix = "" if key == entry else f"{Path(parsed.path).stem}::"  # as an import names them
        for _, process in _processes_by_module(parsed.items, ()):
            by_name[prefix + process.fully_qualified_label].append(process)
    return {res.name for group in by_name.values() if len(group) > 1 for p in group for _, res in p.out}


# --- Reachability ----------------------------------------------------------

def _walk_from_make(program: ProgramContext, entry_path: str) -> tuple[set[str], list[tuple[Quantity, Resource]]]:
    """The reachable resource names, and every requiring occurrence on the way.

    The occurrences are the entry file's ``make`` items and the inputs of the
    reachable processes. Wildcard inputs aren't listed; they only add names.
    """
    processes = sorted(program.processes, key=lambda p: p.name)
    producers: dict[str, list[Process]] = defaultdict(list)
    for process in processes:
        for _, res in process.out:
            producers[res.name].append(process)

    # The program's query also holds the imported files' `make` items.
    entry = file_key(entry_path)
    pending: list[tuple[Process | None, Quantity, Resource]] = [
        (None, qty, res) for qty, res in program.query.query if file_key(res.span.path) == entry
    ]
    names: set[str] = set()
    visited: set[str] = set()
    required: list[tuple[Quantity, Resource]] = []
    while pending:
        consumer, qty, res = pending.pop()
        if res.is_wildcard:
            found = _bindings(res, consumer, processes, program)
        else:
            required.append((qty, res))
            found = [res.name]
        for name in found:
            names.add(name)
            for producer in producers.get(name, ()):
                if producer.name not in visited:
                    visited.add(producer.name)
                    pending.extend((producer, q, r) for q, r in producer.inp)
    return names, required


def _bindings(wildcard: Resource, template: Process, processes: list[Process], program: ProgramContext) -> list[str]:
    """The resources the wildcard input of ``template`` can bind, as the expansion decides it."""
    others = [p for p in processes if p is not template]
    possible = variants.possible_tags(others, program.defs, program.propagation)
    try:
        names, _ = variants.find_bindings(wildcard, template, processes, program.defs, possible)
    except RecipeError:  # wildcard-no-match, which the expansion reports when solving
        return []
    return names


def _unique_sorted(errors: Iterable[RecipeError]) -> list[RecipeError]:
    """Each error once, ordered by location and message, whatever order the program's sets came in."""
    unique = {(e.span.path, e.span.start, e.span.end, e.message): e for e in errors}
    return [unique[key] for key in sorted(unique)]


# --- resource-no-source ----------------------------------------------------

def resource_no_source(
    program: ProgramContext, entry_path: str, *, also_produced: Collection[str] = ()
) -> list[RecipeError]:
    """Reachable resources that nothing supplies, each on every occurrence requiring them.

    Matching is by name: a process output, a ``def``, a ``*`` mention anywhere in
    the program, or a name in ``also_produced``. A cycle counts as its own source
    (every member is produced), so one without an outside source isn't reported;
    the solver rejects it. Tags are the solver's business, and so is a wildcard
    that matches nothing.
    """
    _, required = _walk_from_make(program, entry_path)
    mentions = [*program.query.query, *(item for p in program.processes for item in (*p.inp, *p.out))]
    sourced = (
        {d.name for d in program.defs}
        | {res.name for p in program.processes for _, res in p.out}
        | {res.name for _, res in mentions if res.basic}
        | set(also_produced)
    )
    return _unique_sorted(
        RecipeError("resource-no-source", f"No process or definition provides '{res.name}'", res.span)
        for _, res in required
        if res.name not in sourced
    )


# --- unit-incompatible -----------------------------------------------------

def _dimension_order(occurrence: tuple[int, Quantity, Resource]) -> tuple[int, str, int, str]:
    """Sort key of a ``(rank, quantity, resource)``: by rank, then location (the unit breaks ties)."""
    rank, qty, res = occurrence
    return rank, res.span.path, res.span.start, qty.unit


def unit_incompatible(program: ProgramContext, entry_path: str) -> list[RecipeError]:
    """Quantities of a reachable resource whose unit dimension differs from the first one of that name.

    ``def`` quantities come first, then process outputs and requiring occurrences,
    each group by path and offset. So a use is blamed rather than a definition.
    """
    names, required = _walk_from_make(program, entry_path)
    defined = ((d.quantity, d.resource) for d in program.defs)
    used = [*(item for p in program.processes for item in p.out), *required]
    occurrences = sorted(
        (
            (rank, qty, res)
            for rank, group in enumerate((defined, used))
            for qty, res in group
            if res.name in names
        ),
        key=_dimension_order,
    )

    first_units: dict[str, str] = {}
    errors = []
    for _, qty, res in occurrences:
        try:
            qty.convert_to(first_units.setdefault(res.name, qty.unit))
        except RecipeError as error:
            span = Span(res.span.path, res.span.start, res.name_span.end)  # "200 ml flour"
            errors.append(RecipeError(error.code, error.message, span))
    return _unique_sorted(errors)
