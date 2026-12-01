"""The symbols of a program: where they are defined and where the entry file uses them.

Definition sites cover the whole import closure and come from the parsed items.
Occurrences cover only the entry file and come from its Lark tree, which has the
position of every token.
"""

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from lark import Token, Tree

from ..errors import Span
from ..models import BasicResourceDef, Import, MacroDef, Module, Process
from ..parser import (
    DEFINITION_PROPERTIES,
    GOAL_KEYWORDS,
    UNIT_NAMES,
    FileParse,
    IntersectDecl,
    ParseOutcome,
    file_key,
)
from .excise import excise
from .lexer import tokenize

SiteKind = Literal["def", "producer", "let", "mod", "label", "supplier-def", "import"]
OccurrenceKind = Literal[
    "resource",
    "basic_resource",
    "wildcard",
    "macro",
    "module",
    "supplier",
    "flag_tag",
    "metric_tag",
    "goal",
    "unit",
    "currency",
    "label",
    "number",
    "tool",
]

BUILTIN_METRIC_TAGS = frozenset({"cost", "time"})
BUILTIN_CURRENCIES = frozenset({"€", "$", "£"})


@dataclass(frozen=True)
class Site:
    """One definition site (CONTEXT.md, "Definition Sites")."""

    path: str  # as the parser reached the file
    span: Span  # the whole construct
    name_span: Span  # the name that navigation lands on
    kind: SiteKind
    detail: str  # pre-rendered, as completion shows it


@dataclass(frozen=True)
class Occurrence:
    """A symbol, keyword-like word or literal written in the entry file."""

    span: Span
    kind: OccurrenceKind
    name: str
    declaration: bool = False


# Tells whether a definition site is among the things a ``use`` source offers.
_Scope = Callable[[Site], bool]


@dataclass
class SymbolIndex:
    """The symbols of one parse.

    ``modules`` is keyed by what can be written after ``use`` in the entry file:
    ``kitchen``, ``kitchen::oven``, ``./shops/lidl``, ``./shops/lidl::sub``.
    """

    resources: dict[str, list[Site]] = field(default_factory=dict)
    macros: dict[str, list[Site]] = field(default_factory=dict)
    modules: dict[str, list[Site]] = field(default_factory=dict)
    suppliers: dict[str, list[Site]] = field(default_factory=dict)  # a supplier without defs has no sites
    labels: dict[str, list[Site]] = field(default_factory=dict)
    tools: set[str] = field(default_factory=set)
    flag_tags: set[str] = field(default_factory=lambda: set(DEFINITION_PROPERTIES))
    metric_tags: set[str] = field(default_factory=lambda: set(BUILTIN_METRIC_TAGS))
    intersect_tags: set[str] = field(default_factory=set)
    currencies: set[str] = field(default_factory=lambda: set(BUILTIN_CURRENCIES))
    slots: dict[int, set[str]] = field(default_factory=dict)  # entry transition start -> its ?slot names
    occurrences: list[Occurrence] = field(default_factory=list)  # entry file only, sorted by start

    def at(self, offset: int) -> Occurrence | None:
        """The innermost occurrence covering ``offset``, its end included.

        Where one occurrence ends and the next starts, the next one wins.
        """
        covering = [o for o in self.occurrences if o.span.start <= offset <= o.span.end]
        return min(covering, key=lambda o: (offset == o.span.end, o.span.end - o.span.start), default=None)

    @staticmethod
    def build(outcome: ParseOutcome, entry_path: str) -> "SymbolIndex":
        index = SymbolIndex()
        entry = outcome.per_file.get(file_key(entry_path))
        if entry is None:
            return index
        entry_dir = Path(entry_path).parent
        for parsed in outcome.per_file.values():
            _collect_sites(index, parsed)
        scopes = _collect_modules(index, outcome, entry, entry_dir)
        # The trees come last: what a name in ``use a::{name}`` is depends on all sites.
        for parsed in outcome.per_file.values():
            walker = _TreeWalker(index, parsed.path, entry=parsed is entry, scopes=scopes)
            if parsed.tree is not None:
                walker.walk(parsed.tree)
        index.occurrences.sort(key=lambda o: o.span.start)
        return index


def _walk_items(items: list) -> Iterator[object]:
    """Every item, including those inside modules, in source order."""
    for item in items:
        yield item
        if isinstance(item, Module):
            yield from _walk_items(item.items)


def _source_text(text: str, span: Span) -> str:
    """The source of ``span`` on one line, without comments."""
    chunk = text[span.start:span.end]
    for tok in tokenize(chunk):
        if tok.kind == "comment":
            chunk = excise(chunk, tok.start, tok.end)
    return " ".join(chunk.split())


def _def_detail(item: BasicResourceDef, text: str) -> str:
    parts = ["basic", repr(item.quantity)]
    cost_span = item.resource.tag_spans.get("cost")
    if cost_span is not None:  # as written: the model holds a converted unit cost
        parts.append(" ".join(_source_text(text, cost_span).replace(":", " ", 1).split()))
    if item.supplier:
        parts.append(f"at {item.supplier}")
    return " · ".join(parts)


def _collect_sites(index: SymbolIndex, parsed: FileParse) -> None:
    """Add the resource, supplier, macro, label and intersect sites of one file."""
    macros_seen: set[str] = set()
    for item in _walk_items(parsed.items):
        if isinstance(item, BasicResourceDef):
            detail = _def_detail(item, parsed.text)
            name_span = item.resource.name_span
            index.resources.setdefault(item.name, []).append(
                Site(parsed.path, item.span, name_span, "def", detail)
            )
            if item.supplier:
                index.suppliers.setdefault(item.supplier, []).append(
                    Site(parsed.path, item.span, name_span, "supplier-def", detail)
                )
        elif isinstance(item, Process):
            label = item.original_label
            produced_by = label or "an unlabelled process"
            # The outputs are a set: go by position, and list a process once per name.
            outputs: dict[str, Span] = {}
            for _, resource in sorted(item.out, key=lambda pair: pair[1].name_span.start):
                outputs.setdefault(resource.name, resource.name_span)
            for name, name_span in outputs.items():
                index.resources.setdefault(name, []).append(
                    Site(parsed.path, item.span, name_span, "producer", f"produced by {produced_by}")
                )
            if label:
                index.labels.setdefault(label, []).append(
                    Site(parsed.path, item.span, item.name_span, "label", "process")
                )
        elif isinstance(item, MacroDef):
            if item.name not in macros_seen:  # a redefinition is an error; the first one counts
                macros_seen.add(item.name)
                index.macros.setdefault(item.name, []).append(
                    Site(parsed.path, item.span, item.name_span, "let", _source_text(parsed.text, item.span))
                )
        elif isinstance(item, IntersectDecl):
            index.intersect_tags.update(item.tags)


def _module_detail(path: str, entry_dir: Path) -> str:
    try:
        shown = os.path.relpath(path, entry_dir)
    except ValueError:  # another drive on Windows
        shown = path
    return f"module · {Path(shown).as_posix()}"


def _file_module(parsed: FileParse) -> Module | None:
    """The explicit ``mod <stem>`` that configures the file itself, if there is one."""
    explicit = [item for item in parsed.items if isinstance(item, Module)]
    if len(explicit) == 1 and explicit[0].name == Path(parsed.path).stem:
        return explicit[0]
    return None


def _file_modules(parsed: FileParse) -> Iterator[tuple[str, Module]]:
    """The modules of a file with their ``::``-qualified paths, as the parser names them."""

    def walk(items: list, prefix: str) -> Iterator[tuple[str, Module]]:
        for item in items:
            if isinstance(item, Module):
                key = f"{prefix}::{item.name}" if prefix else item.name
                yield key, item
                yield from walk(item.items, key)

    own = _file_module(parsed)
    if own is not None:
        # Its children are not nested under it.
        yield own.name, own
        yield from walk(own.items, "")
    else:
        yield from walk(parsed.items, "")


def _imported_file(outcome: ParseOutcome, importer: str, source: str) -> FileParse | None:
    """The parsed file that ``use source`` in ``importer`` resolved to, if any."""
    target = Path(importer).parent / source
    found = outcome.per_file.get(file_key(target))
    if found is None and not target.name.endswith(".rf"):
        found = outcome.per_file.get(file_key(target.with_suffix(".rf")))
    return found


def _imported_files(outcome: ParseOutcome, importer: str, items: list) -> Iterator[FileParse]:
    """The files that the ``use`` statements among ``items`` resolved to."""
    for item in _walk_items(items):
        if isinstance(item, Import):
            target = _imported_file(outcome, importer, item.module_name)
            if target is not None:
                yield target


def _closure(outcome: ParseOutcome, files: list[FileParse]) -> set[str]:
    """The paths of ``files`` and of everything they import, directly or not."""
    paths: set[str] = set()
    pending = list(files)
    while pending:
        parsed = pending.pop()
        if parsed.path not in paths:
            paths.add(parsed.path)
            pending.extend(_imported_files(outcome, parsed.path, parsed.items))
    return paths


def _module_scope(outcome: ParseOutcome, entry: FileParse, module: Module) -> _Scope:
    """What a module of the entry file offers: its own definitions and what it imports."""
    imported = _closure(outcome, list(_imported_files(outcome, entry.path, module.items)))

    def offers(site: Site) -> bool:
        inside = module.span.start <= site.span.start and site.span.end <= module.span.end
        return site.path in imported or (site.path == entry.path and inside)

    return offers


def _file_scope(outcome: ParseOutcome, target: FileParse) -> _Scope:
    """What a used file offers: everything defined in it or in what it imports."""
    paths = _closure(outcome, [target])
    return lambda site: site.path in paths


def _collect_modules(
    index: SymbolIndex, outcome: ParseOutcome, entry: FileParse, entry_dir: Path
) -> dict[str, _Scope]:
    """Add the entry's own modules, then each file it uses and that file's modules.

    Returns what each source that a ``use`` can name offers.
    """

    def add(key: str, parsed: FileParse, module: Module) -> None:
        site = Site(parsed.path, module.span, module.name_span, "mod", _module_detail(parsed.path, entry_dir))
        index.modules.setdefault(key, []).append(site)

    local = dict(_file_modules(entry))
    scopes: dict[str, _Scope] = {}
    for key, module in local.items():
        add(key, entry, module)
        scopes[key] = _module_scope(outcome, entry, module)

    registered: set[str] = set()
    for item in _walk_items(entry.items):
        if not isinstance(item, Import) or item.module_name in registered:
            continue
        if not item.is_file and item.module_name in local:
            continue
        target = _imported_file(outcome, entry.path, item.module_name)
        if target is None:
            continue
        registered.add(item.module_name)
        scopes[item.module_name] = _file_scope(outcome, target)
        start = Span(target.path, 0, 0)
        index.modules.setdefault(item.module_name, []).append(
            Site(target.path, start, start, "import", _module_detail(target.path, entry_dir))
        )
        own = _file_module(target)
        for key, module in _file_modules(target):
            if module is not own:  # ``use x::x`` would import nothing
                add(f"{item.module_name}::{key}", target, module)
    return scopes


class _TreeWalker:
    """Reads names off one file's tree.

    Every file adds its tags, tools, currencies and supplier names to the index.
    The entry file also adds its occurrences and wildcard slots.
    """

    def __init__(self, index: SymbolIndex, path: str, entry: bool, scopes: dict[str, _Scope]) -> None:
        self.index = index
        self.path = path
        self.entry = entry
        self.scopes = scopes
        # The modules around the node being walked, named as ``SymbolIndex.modules`` keys them.
        self.modules: list[str] = []
        self.file_module: Tree | None = None

    def walk(self, program: Tree) -> None:
        explicit = [c for c in program.children if isinstance(c, Tree) and c.data == "module"]
        if len(explicit) == 1 and str(explicit[0].children[0]) == Path(self.path).stem:
            self.file_module = explicit[0]
        self._visit(program, in_query=False)

    def _visit(self, node: Tree, in_query: bool) -> None:
        handler = getattr(self, f"_{node.data}", None)
        if handler is not None:
            handler(node, in_query)
        else:
            self._children(node, in_query)

    def _children(self, node: Tree, in_query: bool) -> None:
        for child in node.children:
            if isinstance(child, Tree):
                self._visit(child, in_query)

    def _add(self, start: int, end: int, kind: OccurrenceKind, name: str, declaration: bool = False) -> None:
        if self.entry:
            self.index.occurrences.append(Occurrence(Span(self.path, start, end), kind, name, declaration))

    def _token(self, tok: Token, kind: OccurrenceKind, name: str | None = None, declaration: bool = False) -> None:
        self._add(tok.start_pos, tok.end_pos, kind, str(tok) if name is None else name, declaration)

    def _quantity_unit(self, tok: Token, money: bool = False) -> None:
        """A word after a number: a unit, or a currency where an amount of money stands."""
        word = str(tok)
        is_currency = tok.type == "CURRENCY_SYM" or (money and word not in UNIT_NAMES)
        self._token(tok, "currency" if is_currency else "unit")

    # One method per grammar rule that names something.

    def _query(self, node: Tree, in_query: bool) -> None:
        for child in node.children:
            if not isinstance(child, Tree):
                continue
            if child.data == "label":
                self._label(child, True)
            elif child.data == "tags":
                self._header_tags(child)
            else:
                self._visit(child, True)

    def _header_tags(self, tags: Tree) -> None:
        """The goals in front of ``make``: a bare tag there asks to minimise that metric."""
        for tag in tags.children:
            if tag.data == "flag_tag" and str(tag.children[0]) not in GOAL_KEYWORDS:
                self._metric(tag.children[0])
            else:
                self._visit(tag, True)

    def _label(self, node: Tree, in_query: bool) -> None:
        self._token(node.children[0], "label", declaration=True)

    def _transition(self, node: Tree, in_query: bool) -> None:
        if self.entry:
            slots = {str(w.children[0]) for w in node.find_data("wildcard")}
            if slots:
                self.index.slots[node.meta.start_pos] = slots
        self._children(node, in_query)

    def _def_stmt(self, node: Tree, in_query: bool) -> None:
        resource, *rest = node.children
        self._resource(resource, in_query, definition=True)
        for child in rest:
            self._visit(child, in_query)

    def _resource(self, node: Tree, in_query: bool, definition: bool = False) -> None:
        marked = any(isinstance(c, Token) and c.type == "BASIC" for c in node.children)
        tagged = any(str(t.children[0]) == "basic" for t in node.find_data("flag_tag"))
        basic = definition or marked or tagged
        for child in node.children:
            if isinstance(child, Token):
                if child.type == "NUMBER":
                    self._token(child, "number")
                elif child.type == "UNIT":
                    self._token(child, "unit")
            elif child.data == "name":
                self._name(child, "basic_resource" if basic else "resource", definition)
            else:
                self._visit(child, in_query)

    def _name(self, node: Tree, kind: OccurrenceKind, declaration: bool = False) -> None:
        words = node.children
        self._add(words[0].start_pos, words[-1].end_pos, kind, " ".join(map(str, words)), declaration)

    def _wildcard(self, node: Tree, in_query: bool) -> None:
        self._add(node.meta.start_pos, node.meta.end_pos, "wildcard", str(node.children[0]))

    def _macro_ref(self, node: Tree, in_query: bool) -> None:
        self._token(node.children[0], "macro")

    def _let_stmt(self, node: Tree, in_query: bool) -> None:
        self._token(node.children[0], "macro", declaration=True)
        self._children(node, in_query)

    def _module(self, node: Tree, in_query: bool) -> None:
        name = node.children[0]
        if node is self.file_module:
            self._token(name, "module", declaration=True)
            self._children(node, in_query)
            return
        self.modules.append(str(name))
        self._token(name, "module", "::".join(self.modules), declaration=True)
        self._children(node, in_query)
        self.modules.pop()

    def _supplier_clause(self, node: Tree, in_query: bool) -> None:
        supplier = node.children[0]
        self.index.suppliers.setdefault(str(supplier), [])
        self._token(supplier, "supplier")

    def _import_stmt(self, node: Tree, in_query: bool) -> None:
        source_token, *path = node.children
        source = str(source_token).strip('"')
        self._token(source_token, "module", source)
        items = [
            tok
            for child in path
            for tok in (child.children if isinstance(child, Tree) else [child])
        ]
        for tok in items:
            self._imported_name(tok, source)

    def _imported_name(self, tok: Token, source: str) -> None:
        name = str(tok)
        module = f"{source}::{name}"
        offers = self.scopes.get(source)
        if module not in self.index.modules and offers is not None:
            for kind, known in (
                ("macro", self.index.macros),
                ("label", self.index.labels),
                ("resource", self.index.resources),
            ):
                if any(offers(site) for site in known.get(name, ())):
                    self._token(tok, kind)
                    return
        self._token(tok, "module", module)

    def _tool(self, node: Tree, in_query: bool) -> None:
        for child in node.children:
            if isinstance(child, Tree):
                self.index.tools.add(" ".join(map(str, child.children)))
                self._name(child, "tool")
            elif child.type == "NUMBER":
                self._token(child, "number")
            else:
                self._quantity_unit(child)

    def _convert_stmt(self, node: Tree, in_query: bool) -> None:
        for tok in node.children:
            if tok.type == "NUMBER":
                self._token(tok, "number")
                continue
            if str(tok) not in UNIT_NAMES:
                self.index.currencies.add(str(tok))
            self._quantity_unit(tok, money=True)

    def _intersect_stmt(self, node: Tree, in_query: bool) -> None:
        for tok in node.children:
            if str(tok) in BUILTIN_METRIC_TAGS:
                self._metric(tok)
            else:
                self._flag(tok)

    def _flag(self, tok: Token) -> None:
        self.index.flag_tags.add(str(tok))
        self._token(tok, "flag_tag")

    def _metric(self, tok: Token) -> None:
        self.index.metric_tags.add(str(tok))
        self._token(tok, "metric_tag")

    def _flag_tag(self, node: Tree, in_query: bool) -> None:
        tok = node.children[0]
        if in_query and str(tok) in GOAL_KEYWORDS:
            self._token(tok, "goal")
        else:
            self._flag(tok)

    def _negated_tag(self, node: Tree, in_query: bool) -> None:
        self._flag(node.children[0])

    def _aggregate_goal(self, node: Tree, in_query: bool) -> None:
        # The keyword is not in the tree; the goal starts with it.
        keyword = node.data.removesuffix("_goal")
        start = node.meta.start_pos
        self._add(start, start + len(keyword), "goal", keyword)
        self._metric(node.children[0])

    _min_goal = _max_goal = _aggregate_goal

    def _kv_tag(self, node: Tree, in_query: bool) -> None:
        self._metric_value(*node.children)

    def _rel_goal(self, node: Tree, in_query: bool) -> None:
        key, _, *value_and_unit = node.children
        self._metric_value(key, *value_and_unit)

    def _metric_value(self, key: Token, value: Token, unit: Token | None = None) -> None:
        """A metric tag with the amount it is set to or compared with."""
        self._metric(key)
        self._token(value, "number")
        if unit is not None:
            self._quantity_unit(unit, money=str(key) == "cost")
