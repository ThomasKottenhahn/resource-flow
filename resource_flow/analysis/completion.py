"""Completion items for a cursor position (ADR-0011 D5).

The context comes from the cursor scanner and the symbols from the index of the
prepared document, so nothing here parses. The items are unsorted and not filtered
by the word under the cursor: the client does that.
"""

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from ..parser import UNIT_NAMES, file_key
from .context import CompletionContext, ContextKind, cursor_context
from .prepare import Prepared
from .symbols import Site
from .types import CompletionItem, CompletionKind, Range

_log = logging.getLogger("resource_flow.analysis")

_STATEMENT_KEYWORDS = ("def", "let", "mod", "use", "make", "convert", "intersect", "propagation")
_MODULE_KEYWORDS = ("def", "let", "mod", "use", "convert", "intersect")
_GOAL_KEYWORDS = ("min", "max", "cheapest", "fastest", "any")
_TIME_UNITS = ("s", "min", "h")
_UNTITLED = "untitled:"
_SKIPPED_DIRECTORIES = frozenset({"__pycache__", "node_modules"})


def complete_at(prep: Prepared, offset: int) -> list[CompletionItem]:
    """Return what can be inserted at ``offset`` of ``prep.text``."""
    offset = max(0, min(offset, len(prep.text)))
    context = cursor_context(prep.text, offset)
    start = context.prefix_start
    if _is_negated(prep, context):  # the label of a negated tag contains the "!" that is already typed
        start -= 1
    replace_range = Range(prep.lines.position(start), prep.lines.position(offset))

    seen: set[tuple[str, CompletionKind]] = set()
    result: list[CompletionItem] = []
    for entry in _entries(prep, context):
        if (entry.label, entry.kind) in seen or _tag_name(entry.label) in context.already_listed:
            continue
        seen.add((entry.label, entry.kind))
        result.append(
            CompletionItem(entry.label, entry.kind, entry.detail, entry.insert_text or entry.label, replace_range)
        )
    return result


class _Entry(NamedTuple):
    """What an item is made of, before it gets its range."""

    label: str
    kind: CompletionKind
    detail: str = ""
    insert_text: str = ""  # the label if empty


def _is_negated(prep: Prepared, context: CompletionContext) -> bool:
    """Tell whether the tag being typed follows a ``!``, which its label then includes."""
    start = context.prefix_start
    return context.kind is ContextKind.RESOURCE_TAGS and prep.text[max(start - 1, 0):start] == "!"


def _tag_name(label: str) -> str:
    """The tag a label stands for: ``cost:`` and ``!organic`` are ``cost`` and ``organic``."""
    return label.removeprefix("!").removesuffix(":")


def _entries(prep: Prepared, context: CompletionContext) -> list[_Entry]:
    index = prep.index
    kind = context.kind
    if kind is ContextKind.STATEMENT_START:
        return _keywords(_STATEMENT_KEYWORDS)
    if kind is ContextKind.MODULE_STATEMENT_START:
        return _keywords(_MODULE_KEYWORDS)
    if kind is ContextKind.USE_SOURCE:
        return _use_sources(prep, prep.text[context.prefix_start:])
    if kind is ContextKind.USE_PATH:
        return _sub_modules(prep, "::".join(context.module_path))
    if kind is ContextKind.SUPPLIER:
        return [_Entry(name, "supplier", f"supplier · {len(sites)} defs") for name, sites in index.suppliers.items()]
    if kind is ContextKind.AFTER_NUMBER:
        return [*_units(UNIT_NAMES), *_resources(prep)]
    if kind is ContextKind.AFTER_UNIT:
        return _resources(prep)
    if kind is ContextKind.MULTISET_ITEM:
        return [*_resources(prep), *_macros(prep)]
    if kind is ContextKind.WILDCARD:
        slots = index.slots.get(context.process_start, set()) if context.process_start is not None else set()
        return [_Entry(name, "resource", "wildcard") for name in sorted(slots)]
    if kind is ContextKind.RESOURCE_TAGS:
        return _negated_flags(prep) if _is_negated(prep, context) else _resource_tags(prep)
    if kind is ContextKind.MAKE_TAGS:
        return [*_keywords(_GOAL_KEYWORDS), *_tags(prep, flags=False)]
    if kind is ContextKind.GOAL_METRIC:
        return _tags(prep, flags=False)
    if kind is ContextKind.TAG_VALUE_UNIT:
        return _tag_value_units(prep, context.tag_key)
    if kind is ContextKind.TOOL:
        return [*(_Entry(name, "resource", "tool") for name in sorted(index.tools)), *_resources(prep)]
    if kind is ContextKind.PROPAGATION_MODE:
        return _keywords(("on", "off"))
    if kind is ContextKind.INTERSECT_TAG:
        return _tags(prep, metrics=False)
    if kind is ContextKind.CONVERT_UNIT:
        return _currencies(prep)
    return []  # comments, strings and process labels


def _keywords(words: tuple[str, ...]) -> list[_Entry]:
    return [_Entry(word, "keyword") for word in words]


def _units(units: Iterable[str]) -> list[_Entry]:
    return [_Entry(unit, "unit") for unit in sorted(units)]


def _currencies(prep: Prepared) -> list[_Entry]:
    return [_Entry(currency, "currency") for currency in sorted(prep.index.currencies)]


def _resources(prep: Prepared) -> list[_Entry]:
    return [_Entry(name, "resource", _resource_detail(sites)) for name, sites in prep.index.resources.items()]


def _resource_detail(sites: list[Site]) -> str:
    """The first definition, or else the processes that produce the resource."""
    for site in sites:
        if site.kind == "def":
            return site.detail
    producers = dict.fromkeys(site.detail.removeprefix("produced by ") for site in sites)
    return f"produced by {', '.join(producers)}" if producers else ""


def _macros(prep: Prepared) -> list[_Entry]:
    return [_Entry(name, "macro", sites[0].detail) for name, sites in prep.index.macros.items() if sites]


def _tag_detail(prep: Prepared, name: str) -> str:
    if name in prep.index.metric_tags:
        return "metric"
    return "intersect flag" if name in prep.index.intersect_tags else "flag"


def _tags(prep: Prepared, flags: bool = True, metrics: bool = True) -> list[_Entry]:
    names = (prep.index.flag_tags if flags else set()) | (prep.index.metric_tags if metrics else set())
    return [_Entry(name, "tag", _tag_detail(prep, name)) for name in sorted(names)]


def _resource_tags(prep: Prepared) -> list[_Entry]:
    """Metrics are written with a value, so they come with their colon."""
    metrics = [_Entry(f"{name}:", "tag", "metric", f"{name}: ") for name in sorted(prep.index.metric_tags)]
    return [*metrics, *_tags(prep, metrics=False)]


def _negated_flags(prep: Prepared) -> list[_Entry]:
    return [_Entry(f"!{entry.label}", "tag", entry.detail) for entry in _tags(prep, metrics=False)]


def _tag_value_units(prep: Prepared, key: str | None) -> list[_Entry]:
    if key == "cost":
        return _currencies(prep)
    return _units(_TIME_UNITS if key == "time" else UNIT_NAMES)


def _sub_modules(prep: Prepared, path: str) -> list[_Entry]:
    prefix = f"{path}::"
    entries: list[_Entry] = []
    for key, sites in prep.index.modules.items():
        rest = key.removeprefix(prefix)
        if key.startswith(prefix) and rest and "::" not in rest and sites:
            entries.append(_Entry(rest, "module", sites[0].detail))
    return entries


def _use_sources(prep: Prepared, partial: str) -> list[_Entry]:
    """Modules of this file, then files and directories next to it."""
    entries: list[_Entry] = [
        _Entry(key, "module", sites[0].detail)
        for key, sites in prep.index.modules.items()
        if "::" not in key and any(site.kind == "mod" for site in sites)
    ]
    if prep.path.startswith(_UNTITLED):  # no place to look for neighbours
        return entries
    directory = Path(prep.path).parent
    # Once a "./dir/" is typed, the sources are listed there, and written out in full.
    typed = partial[: partial.rfind("/") + 1] if partial.startswith(".") else ""
    shown = directory / typed
    stems: dict[str, str] = {}
    try:
        for child in sorted(shown.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in _SKIPPED_DIRECTORIES:
                entries.append(_Entry(f"{typed or './'}{child.name}/", "module", f"module · {typed}{child.name}/"))
            elif child.suffix == ".rf" and child.is_file():
                stems[child.stem] = child.name
    except OSError:
        _log.debug("could not list %s", shown, exc_info=True)
    for path in prep.files:  # unsaved files count, even if they are not on disk
        written = Path(path)
        if written.suffix == ".rf" and file_key(written.parent) == file_key(shown):
            stems.setdefault(written.stem, written.name)
    for stem, name in sorted(stems.items()):
        if file_key(shown / name) != file_key(prep.path):  # a file does not import itself
            entries.append(_Entry(f"{typed}{stem}", "module", f"module · {typed}{name}"))
    if not typed:
        entries.append(_Entry("../", "module", "module · ../"))
    return entries
