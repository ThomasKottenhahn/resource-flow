"""Editor-only checks (ADR-0011 D10): they never fail the CLI.

Each takes the prepared entry document and returns ``RecipeError``s, which
``validate`` turns into diagnostics. The entry file is the document being edited.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from ..errors import RecipeError
from ..models import ConvertStatement, Import, MacroDef, Query
from ..parser import FileParse, IntersectDecl, file_key
from .prepare import Prepared
from .symbols import _closure, _file_modules, _imported_file, _walk_items

# Index names of what a use can bring in, by the kind of occurrence that mentions it.
_OCCURRENCE_GROUP = {
    "resource": "resources",
    "basic_resource": "resources",
    "macro": "macros",
    "supplier": "suppliers",
}
_NAME_GROUPS = ("resources", "macros", "suppliers")


@dataclass(frozen=True)
class _Use:
    """A ``use`` of the entry that names a file."""

    use: Import
    target: FileParse
    files: frozenset[str]  # keys of the files it brings in: the target and its imports, never the entry


def macro_unused(prep: Prepared) -> list[RecipeError]:
    """Warn about a ``let`` that nothing in the file refers to.

    Only in a file with a ``make``: in a library, macros are exported.
    """
    entry = _entry(prep)
    if entry is None or not any(isinstance(item, Query) for item in _walk_items(entry.items)):
        return []
    used = {o.name for o in prep.index.occurrences if o.kind == "macro" and not o.declaration}
    excised = _excised_text(prep)
    errors: list[RecipeError] = []
    seen: set[str] = set()
    for item in _walk_items(entry.items):
        if not isinstance(item, MacroDef) or item.name in seen or item.name_span is None:
            continue
        seen.add(item.name)  # a redefinition is an error of its own; the first one counts
        if item.name not in used and not _mentioned(item.name, excised):
            errors.append(
                RecipeError(
                    "macro-unused",
                    f"Macro '{item.name}' is never used",
                    item.name_span,
                    severity="warning",
                )
            )
    return errors


def import_has_errors(prep: Prepared) -> list[RecipeError]:
    """One error per ``use`` whose file, or a file that one imports, has errors."""
    result: list[RecipeError] = []
    for entry_use in _file_uses(prep):
        errors = _errors_in(prep, entry_use)
        if errors:
            module = entry_use.use.module_name
            source_file = module if module.endswith(".rf") else f"{module}.rf"
            count = f"{len(errors)} error" + ("s" if len(errors) != 1 else "")
            result.append(
                RecipeError(
                    "import-has-errors",
                    f"{source_file} has {count}",
                    entry_use.use.name_span,
                    related=tuple((error.message, error.span) for error in errors if error.span),
                )
            )
    return result


def import_unused(prep: Prepared) -> list[RecipeError]:
    """Hint at a ``use`` of which nothing is mentioned in the file.

    What a use brings in is the resources, macros and suppliers defined in its
    file and in what that imports. It counts as used when the file mentions one
    of those names outside a ``use`` statement. Where that can't be told, it
    counts as used, so that no live import is ever faded:

    - the files bring in a ``convert``, ``intersect`` or ``make``, which act without being named;
    - the entry has a ``?wildcard``, which can match any resource;
    - the use lists a process or a module (``use x::{wash}``), whose outputs are not tracked.

    A use that failed to import, or whose file has errors, is reported as that already.
    """
    uses = _file_uses(prep)
    use_spans = [(u.use.span.start, u.use.span.end) for u in uses if u.use.span is not None]
    mentioned = {
        (_OCCURRENCE_GROUP[o.kind], o.name)
        for o in prep.index.occurrences
        if o.kind in _OCCURRENCE_GROUP and not any(start <= o.span.start < end for start, end in use_spans)
    }
    wildcards = any(o.kind == "wildcard" for o in prep.index.occurrences)
    excised = _excised_text(prep)

    errors: list[RecipeError] = []
    for entry_use in uses:
        use = entry_use.use
        if use.span is None or _errors_in(prep, entry_use):
            continue
        if wildcards or _acts_without_names(prep, entry_use) or _lists_process_or_module(prep, use):
            continue
        if any(
            (group, name) in mentioned or _mentioned(name, excised)
            for group, name in _names_brought_in(prep, entry_use)
        ):
            continue
        errors.append(
            RecipeError("import-unused", f"Nothing from '{use.module_name}' is used", use.span, severity="hint")
        )
    return errors


def _entry(prep: Prepared) -> FileParse | None:
    return prep.outcome.per_file.get(file_key(prep.path))


def _file_uses(prep: Prepared) -> list[_Use]:
    """The ``use`` statements of the entry that name a file, with what each brings in."""
    entry = _entry(prep)
    if entry is None:
        return []
    entry_key = file_key(entry.path)
    local = {key for key, _ in _file_modules(entry)}
    uses: list[_Use] = []
    for item in _walk_items(entry.items):
        if not isinstance(item, Import) or item.name_span is None:
            continue
        if not item.is_file and item.module_name in local:
            continue  # a module of the entry itself
        target = _imported_file(prep.outcome, entry.path, item.module_name)
        if target is not None:
            files = {file_key(path) for path in _closure(prep.outcome, [target])} - {entry_key}
            uses.append(_Use(item, target, frozenset(files)))
    return uses


def _errors_in(prep: Prepared, entry_use: _Use) -> list[RecipeError]:
    """The errors of the files that ``entry_use`` brings in, in the parser's order."""
    return [
        error
        for error in prep.outcome.errors
        if error.severity == "error" and error.span is not None and file_key(error.span.path) in entry_use.files
    ]


def _acts_without_names(prep: Prepared, entry_use: _Use) -> bool:
    """Tell whether the files bring in something that works without being named."""
    return any(
        isinstance(item, (ConvertStatement, IntersectDecl, Query))
        for parsed in prep.outcome.per_file.values()
        if file_key(parsed.path) in entry_use.files
        for item in _walk_items(parsed.items)
    )


def _lists_process_or_module(prep: Prepared, use: Import) -> bool:
    return any(
        f"{use.module_name}::{name}" in prep.index.modules or name in prep.index.labels for name in use.items or ()
    )


def _names_brought_in(prep: Prepared, entry_use: _Use) -> Iterator[tuple[str, str]]:
    """``(index group, name)`` of every resource, macro and supplier that the use brings in."""
    use = entry_use.use
    for group in _NAME_GROUPS:
        for name, sites in getattr(prep.index, group).items():
            if (use.items is None or name in use.items) and any(
                file_key(site.path) in entry_use.files for site in sites
            ):
                yield group, name


def _excised_text(prep: Prepared) -> str:
    """The text the parser cut out of the entry, whitespace collapsed: its names can't be seen in the tree."""
    return " ".join(" ".join(prep.text[start:end] for start, end in prep.excised).split())


def _mentioned(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None
