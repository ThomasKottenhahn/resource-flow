from collections.abc import Callable, Mapping
from pathlib import Path
import copy
import os
import re
from typing import Protocol
from lark import Lark, Token, Transformer, Tree, v_args
from lark.exceptions import UnexpectedInput, VisitError
from .errors import RecipeError, RecipeErrors, Span
from .models import AggregateGoal, Process, Query, Quantity, RelationalGoal, Resource, Tool, Module, Import, ProgramContext, BasicResourceDef, MacroDef, ConvertStatement, check_currencies, join_spans
from dataclasses import dataclass, field

WILDCARD_ONLY_IN_INPUTS = "wildcards are only allowed in process inputs"
VARIANTS_ARG_USAGE = '--variants expects "[QTY [UNIT]] PRODUCT [TAG, ...]" with flag tags only'
GOAL_KEYWORDS = frozenset({"cheapest", "fastest", "any"})
UNIT_NAMES = frozenset({"mg", "g", "kg", "ml", "l", "piece", "min", "s", "h", "kWh", "kJ"})
DEFINITION_PROPERTIES = frozenset({"basic", "discrete"})
# How often analyse_string cuts a broken statement out and parses again (ADR-0011 D7).
MAX_EXCISIONS = 8

Report = Callable[[RecipeError], None]


def _raise(error: RecipeError) -> None:
    raise error


class FileSource(Protocol):
    """Where the parser reads source files from (the seam for unsaved editor buffers)."""

    def exists(self, path: Path) -> bool: ...

    def read(self, path: Path) -> str:
        """The file's text. Raises ``FileNotFoundError`` if there is no such file."""
        ...


class DiskSource(FileSource):
    """Reads files from disk."""

    def exists(self, path: Path) -> bool:
        return Path(path).exists()

    def read(self, path: Path) -> str:
        return Path(path).read_text(encoding="utf-8")


def file_key(path: str | Path) -> str:
    """The key that identifies a file: ``ParseOutcome.per_file`` and the overlay use it.

    A relative path resolves against the working directory. On Windows, case is ignored.
    """
    return os.path.normcase(str(Path(path).resolve()))


class OverlaySource(FileSource):
    """Texts given by path, which win over ``fallback`` (by default the disk)."""

    def __init__(self, files: Mapping[str, str], fallback: FileSource = DiskSource()) -> None:
        self._files = {file_key(path): text for path, text in files.items()}
        self._fallback = fallback

    def exists(self, path: Path) -> bool:
        return file_key(path) in self._files or self._fallback.exists(path)

    def read(self, path: Path) -> str:
        text = self._files.get(file_key(path))
        return self._fallback.read(path) if text is None else text


@dataclass
class FileParse:
    """The raw parse of one file of an import closure."""
    path: str  # as the parser reached it, not resolved
    text: str  # the original text, before any excision
    items: list  # transformed top-level items, in source order
    syntax_error: RecipeError | None
    excised: tuple[tuple[int, int], ...] = ()  # the (start, end) spans cut out to make the file parse
    tree: Tree | None = field(default=None, repr=False)  # the Lark tree behind items, for token positions


@dataclass
class ParseOutcome:
    """Everything ``analyse_string`` found out about a file and its import closure."""
    program: ProgramContext | None  # None if the entry file has a syntax error and nothing of it parsed
    per_file: dict[str, FileParse]  # file_key(path) -> raw parse
    errors: list[RecipeError]  # syntax and semantic errors of all files, sorted like RecipeErrors


class _ErrorSink:
    """Collects errors, each once (the same error can be found through several paths)."""

    def __init__(self) -> None:
        self.errors: list[RecipeError] = []
        self._seen: set[tuple] = set()

    def report(self, error: RecipeError) -> None:
        key = (error.code, error.message, error.span)
        if key not in self._seen:
            self._seen.add(key)
            self.errors.append(error)


@dataclass
class _ParseRun:
    """State shared by all files of one parse."""
    sink: _ErrorSink = field(default_factory=_ErrorSink)
    excise: bool = False  # cut broken statements out instead of raising the syntax error
    per_file: dict[str, FileParse] = field(default_factory=dict)
    entry_path: str = ""  # the entry file, as given


def _sorted_errors(errors: list[RecipeError]) -> list[RecipeError]:
    """``errors`` in ``RecipeErrors`` order (by path, start, code)."""
    return list(RecipeErrors(errors).errors) if errors else []


def is_flag_tag(tag: str) -> bool:
    """A flag tag is a plain tag: not a definition property and not a key:value tag."""
    return tag not in DEFINITION_PROPERTIES and ":" not in tag


def _span_field():
    """A span field that never takes part in equality, hashing or repr (spec invariant I6)."""
    return field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class IntersectDecl:
    tags: frozenset[str]
    span: Span | None = _span_field()


@dataclass(frozen=True)
class PropagationDecl:
    enabled: bool
    line: int
    span: Span | None = _span_field()


class _SpannedStr(str):
    """A transformed piece of source text that remembers its span."""
    span: Span | None = None


class _SpannedTuple(tuple):
    """A transformed tag or wildcard tuple that remembers its span."""
    span: Span | None = None


def _spanned(value, span: Span):
    """Wrap a str or tuple so that it carries ``span``."""
    wrapped = _SpannedStr(value) if isinstance(value, str) else _SpannedTuple(value)
    wrapped.span = span
    return wrapped


def _negated_key(tag: str) -> str:
    """The ``tag_spans`` key of a negated tag."""
    return f"!{tag}"


def _tag_spans(parsed_tags) -> dict[str, Span]:
    """Spans keyed by tag name (``!name`` if negated). A repeated tag keeps the last, like its value."""
    spans: dict[str, Span] = {}
    for t in parsed_tags:
        span = getattr(t, "span", None)
        if span is not None:
            spans[_negated_key(t[1]) if t[0] == "negated" else t[1]] = span
    return spans


def _without_cost(resource: Resource) -> Resource:
    """A copy without the cost (recovery for a cost where none is allowed).

    Recovery always changes a copy: the original may sit in a set, and its hash covers the cost and tags.
    """
    stripped = copy.copy(resource)
    stripped.cost = 0.0
    stripped.cost_unit = None
    stripped.cost_currency = None
    return stripped


def _check_query_cost(resource: Resource, report: Report = _raise) -> Resource:
    """A ``make`` target may only carry a cost if it is basic. Returns it, without the cost if it isn't."""
    if resource.cost > 0 and not resource.basic:
        report(RecipeError(
            "cost-on-produced",
            f"Cost can only be specified on basic resources, but '{resource.name}' is not basic",
            resource.tag_spans.get("cost"),
        ))
        return _without_cost(resource)
    return resource


def _checked_query_multiset(multiset: set, report: Report) -> set:
    """The multiset with every query cost error reported and its cost removed."""
    return {(qty, _check_query_cost(res, report)) for qty, res in multiset}


@dataclass
class ModuleScope:
    processes: list[Process] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    defs: list[BasicResourceDef] = field(default_factory=list)
    macros: dict[str, MacroDef] = field(default_factory=dict)
    converts: list[ConvertStatement] = field(default_factory=list)

@dataclass
class ParseResult:
    resources: set[Resource] = field(default_factory=set)
    global_processes: set[Process] = field(default_factory=set)
    query: Query = field(default_factory=lambda: Query(set()))
    owned_processes: list[Process] = field(default_factory=list)
    reexported_processes: list[Process] = field(default_factory=list)
    defs: list[BasicResourceDef] = field(default_factory=list)
    reexported_defs: list[BasicResourceDef] = field(default_factory=list)
    macros: dict[str, MacroDef] = field(default_factory=dict)
    reexported_macros: dict[str, MacroDef] = field(default_factory=dict)
    converts: list[ConvertStatement] = field(default_factory=list)
    reexported_converts: list[ConvertStatement] = field(default_factory=list)
    intersect_tags: frozenset[str] = frozenset()
    propagation: bool | None = None

@dataclass(frozen=True)
class MacroRef:
    ident: str
    span: Span | None = _span_field()

@dataclass
class ModuleExports:
    processes: set[Process] = field(default_factory=set)
    defs: list[BasicResourceDef] = field(default_factory=list)
    macros: dict[str, MacroDef] = field(default_factory=dict)
    converts: list[ConvertStatement] = field(default_factory=list)


class RecipeTransformer(Transformer):
    """Transforms the parsed syntax tree into domain models.

    Every model object built from source gets the span of its construct, with
    ``Span.path`` set to the ``file_path`` the parser was given.

    Every error goes to ``report``, which raises by default. A collecting
    ``report`` returns instead, and the transformer recovers by leaving out the
    offending part, so no error causes a follow-on error.
    """
    def __init__(self, file_path: str = "<string>", *args, report: Report = _raise, **kwargs):
        super().__init__(*args, **kwargs)
        self.file_path = file_path
        self.report = report
        self.macros = {}

    def _span(self, start: int, end: int) -> Span:
        return Span(self.file_path, start, end)

    def _meta_span(self, meta) -> Span | None:
        if getattr(meta, "empty", True):
            return None
        return self._span(meta.start_pos, meta.end_pos)

    def _misplaced_wildcard(self, res: Resource) -> bool:
        """Report a wildcard outside process inputs. Returns whether ``res`` is one (and so is left out)."""
        if res.is_wildcard:
            self.report(RecipeError("wildcard-outside-inputs", WILDCARD_ONLY_IN_INPUTS, res.name_span))
        return res.is_wildcard

    def _tok_span(self, tok) -> Span | None:
        if isinstance(tok, Token) and tok.start_pos is not None:
            return self._span(tok.start_pos, tok.end_pos)
        return getattr(tok, "span", None)

    @v_args(meta=True)
    def let_stmt(self, meta, items):
        """Parse a let statement."""
        ident = str(items[0])
        name_span = self._tok_span(items[0])
        if ident in self.macros:
            # The first definition stays in effect (see the walk in _parse_string_internal).
            self.report(RecipeError("macro-redefined", f"Macro '{ident}' is already defined.", name_span))
        multiset = set()
        for item in items[1]:
            if isinstance(item, MacroRef) or not self._misplaced_wildcard(item[1]):
                multiset.add(item)
        self.macros.setdefault(ident, multiset)
        return MacroDef(ident, multiset, span=self._meta_span(meta), name_span=name_span)

    @v_args(meta=True)
    def convert_stmt(self, meta, items):
        """Parse a convert statement."""
        val1 = float(items[0])
        unit1 = str(items[1])
        val2 = float(items[2])
        unit2 = str(items[3])
        return ConvertStatement(Quantity(val1, unit1), Quantity(val2, unit2), span=self._meta_span(meta))

    @v_args(meta=True)
    def intersect_stmt(self, meta, items):
        """Parse an intersect declaration listing flag tags."""
        tags = set()
        for tok in items:
            tag = str(tok)
            if tag in ("cost", "time"):
                self.report(RecipeError(
                    "intersect-metric", f"intersect: '{tag}' is a metric, not a flag tag", self._tok_span(tok)
                ))
            elif tag in ("basic", "discrete"):
                self.report(RecipeError(
                    "intersect-property", f"intersect: '{tag}' is a definition property, not a flag tag", self._tok_span(tok)
                ))
            else:
                tags.add(tag)
        return IntersectDecl(frozenset(tags), span=self._meta_span(meta))

    @v_args(meta=True)
    def propagation_stmt(self, meta, items):
        """Parse a propagation on/off declaration."""
        return PropagationDecl(str(items[0]) == "on", items[0].line, span=self._meta_span(meta))

    @v_args(meta=True)
    def wildcard(self, meta, items):
        """Parse a wildcard slot (?slot)."""
        return _spanned(("wildcard", str(items[0])), self._meta_span(meta))

    def macro_ref(self, items):
        """Resolve a macro reference."""
        ident = str(items[0])
        return MacroRef(ident, span=self._tok_span(items[0]))

    @v_args(meta=True)
    def min_goal(self, meta, items):
        """Parse a minimize goal."""
        return _spanned(("min_goal", str(items[0])), self._meta_span(meta))

    @v_args(meta=True)
    def max_goal(self, meta, items):
        """Parse a maximize goal."""
        return _spanned(("max_goal", str(items[0])), self._meta_span(meta))

    @v_args(meta=True)
    def rel_goal(self, meta, items):
        """Parse a relational constraint goal."""
        tag = str(items[0])
        op = str(items[1])
        val = float(items[2])
        unit = str(items[3]) if len(items) > 3 and items[3] is not None else None
        return _spanned(("rel_goal", tag, op, val, unit), self._meta_span(meta))

    @v_args(meta=True)
    def negated_tag(self, meta, items):
        """Parse a negated tag."""
        return _spanned(("negated", str(items[0])), self._meta_span(meta))

    @v_args(meta=True)
    def flag_tag(self, meta, items):
        """Parse a boolean flag tag."""
        return _spanned(("flag", str(items[0])), self._meta_span(meta))

    @v_args(meta=True)
    def kv_tag(self, meta, items):
        """Parse a key-value tag."""
        key = str(items[0])
        val = float(items[1])
        unit = str(items[2]) if len(items) == 3 and items[2] is not None else None
        return _spanned(("kv", key, val, unit), self._meta_span(meta))

    def tags(self, items):
        """Return a list of parsed tags."""
        return list(items)

    @v_args(meta=True)
    def resource(self, meta, items):
        """Parse a resource and its quantity."""
        val = float(items[0])
        unit = "piece"
        name = ""
        name_span = None
        basic_span = None
        is_basic = False
        slot = None
        parsed_tags = []

        for item in items[1:]:
            if item is None:
                continue
            if isinstance(item, tuple) and item[0] == "wildcard":
                slot = item[1]
                name = "?" + slot
                name_span = item.span
            elif getattr(item, "type", "") == "UNIT":
                unit = str(item)
            elif isinstance(item, list):
                parsed_tags = item
            elif str(item) == "*":
                is_basic = True
                basic_span = self._tok_span(item)
            elif isinstance(item, str):
                name = str(item)
                name_span = self._tok_span(item)

        tags = set()
        negated_tags = set()
        cost = 0.0
        cost_currency = None

        qty = Quantity(val, unit)
        base_resource_qty = qty.to_base_unit()

        for t in parsed_tags:
            tag_type = t[0]
            if tag_type == "flag":
                tags.add(t[1])
            elif tag_type == "negated":
                negated_tags.add(t[1])
            elif tag_type == "kv":
                key, val_num, unit_str = t[1], t[2], t[3]
                if key == "cost":
                    cost = val_num
                    cost_currency = unit_str
                elif key == "time":
                    self.report(RecipeError("time-on-resource", "Resources cannot have a time tag", t.span))
                else:
                    tag_val = Quantity(val_num, unit_str).to_base_unit().val if unit_str else val_num
                    if is_basic and qty.val > 0:
                        tag_val = tag_val / qty.val
                    tags.add(f"{key}:{tag_val}")

        if is_basic:
            tags.add("basic")

        qty = Quantity(val, unit)
        unit_cost = 0.0
        cost_unit = None

        if cost > 0:
            base_qty = qty.to_base_unit()
            unit_cost = cost / base_qty.val
            cost_unit = base_qty.unit

        return qty, Resource(
            name,
            basic=is_basic,
            tags=tags,
            negated_tags=negated_tags,
            cost=unit_cost,
            cost_unit=cost_unit,
            cost_currency=cost_currency,
            slot=slot,
            span=self._meta_span(meta),
            name_span=name_span,
            tag_spans=_tag_spans(parsed_tags),
            basic_span=basic_span,
        )

    def multiset(self, items):
        """Parse a multiset of resources."""
        result = set()
        for item in items:
            if isinstance(item, set):
                result.update(item)
            else:
                result.add(item)
        return result

    def label(self, items):
        """Parse a label."""
        return _spanned(str(items[0]), self._tok_span(items[0]))

    def proc_header(self, items):
        """Parse a process header including name and tags."""
        if len(items) == 2:
            return items[0], items[1]
        elif isinstance(items[0], list):
            return "", items[0]
        else:
            return items[0], []

    def name(self, items):
        """Parse a multi-word name; its span runs from the first to the last identifier."""
        return _spanned(" ".join(str(i) for i in items), self._span(items[0].start_pos, items[-1].end_pos))

    @v_args(meta=True)
    def tool(self, meta, items):
        """Parse a tool requirement."""
        if len(items) == 1:
            qty_val = 1.0
            unit = "piece"
            name = items[0]
        elif len(items) == 2:
            try:
                qty_val = float(items[0])
                unit = "piece"
            except ValueError:
                qty_val = 1.0
                unit = str(items[0])
            name = items[1]
        else:
            qty_val = float(items[0])
            unit = str(items[1])
            name = items[2]
        return Tool(str(name), Quantity(qty_val, unit), span=self._meta_span(meta))

    def tool_clause(self, items):
        """Parse a 'with tools' clause for processes."""
        return set(items)

    def using_clause(self, items):
        """Parse a 'using tools' clause for queries."""
        return set(items)

    def supplier_clause(self, items):
        """Parse a 'at supplier' clause."""
        return ("supplier", str(items[0]))

    @v_args(meta=True)
    def transition(self, meta, items):
        """Parse a process transition (inputs -> outputs)."""
        name = ""
        name_span = None
        parsed_tags = []
        inp = None
        out = None
        tools = set()

        for item in items:
            if item is None:
                continue
            if isinstance(item, tuple):
                label, parsed_tags = item
                name, name_span = str(label), getattr(label, "span", None)
            elif isinstance(item, set):
                if len(item) > 0 and type(list(item)[0]).__name__ == "Tool":
                    tools = item
                elif inp is None:
                    inp = item
                else:
                    out = item

        if inp is None:
            inp = set()
        if out is None:
            out = set()

        proc_tags = set()
        cost = 0.0
        cost_currency = None
        proc_time = 0.0
        time_unit = "min"

        if parsed_tags:
            for t in parsed_tags:
                tag_type = t[0]
                if tag_type == "flag":
                    proc_tags.add(t[1])
                elif tag_type == "negated":
                    proc_tags.add(f"!{t[1]}")
                elif tag_type == "kv":
                    key, val_num, unit_str = t[1], t[2], t[3]
                    if key == "cost":
                        cost = val_num
                        cost_currency = unit_str
                    elif key == "time":
                        proc_time = val_num
                        if unit_str:
                            time_unit = unit_str
                    else:
                        if unit_str:
                            base_qty = Quantity(val_num, unit_str).to_base_unit()
                            proc_tags.add(f"{key}:{base_qty.val}")
                        else:
                            proc_tags.add(f"{key}:{val_num}")

        # Tag-only headers have no label; drop the "<label>: " prefix rather than print ": ...".
        prefix = f"{name}: " if name else ""
        inp = self._checked_side(inp, lambda res: self._checked_input(res, prefix))
        out = self._checked_side(out, lambda res: self._checked_output(res, prefix))

        return Process(
            name,
            inp,
            out,
            cost=cost,
            time=proc_time,
            time_unit=time_unit,
            tags=proc_tags,
            tools=tools,
            cost_currency=cost_currency,
            span=self._meta_span(meta),
            name_span=name_span,
            tag_spans=_tag_spans(parsed_tags),
        )

    def _checked_side(self, multiset: set, check: Callable[[Resource], Resource | None]) -> set:
        """One side of a process with its errors reported and the offending parts left out.

        ``check`` returns the resource to keep (a copy if something was removed), or None to leave it out.
        """
        checked = set()
        for item in multiset:
            if isinstance(item, MacroRef):
                checked.add(item)
                continue
            qty, res = item
            res = check(res)
            if res is None:
                continue
            if not res.basic and res.cost > 0:
                self.report(RecipeError(
                    "cost-on-produced",
                    f"Non-basic resource '{res.name}' cannot have a cost in a transition.",
                    res.tag_spans.get("cost"),
                ))
                res = _without_cost(res)
            checked.add((qty, res))
        return checked

    def _checked_output(self, res: Resource, prefix: str) -> Resource | None:
        if self._misplaced_wildcard(res):
            return None
        contradicted = sorted(res.tags & res.negated_tags)
        if not contradicted:
            return res
        for tag in contradicted:
            self.report(RecipeError(
                "output-tag-contradiction",
                f"{prefix}output '{res.name}' both sets and negates '{tag}'",
                res.tag_spans.get(_negated_key(tag)),
            ))
        res = copy.copy(res)
        res.negated_tags = res.negated_tags - set(contradicted)
        return res

    def _checked_input(self, res: Resource, prefix: str) -> Resource | None:
        if not res.is_wildcard:
            return res
        if res.basic:
            self.report(RecipeError(
                "wildcard-basic", f"{prefix}wildcard {res.name} cannot be basic", join_spans(res.name_span, res.basic_span)
            ))
            res = copy.copy(res)
            res.tags = res.tags - {"basic"}
        if not any(is_flag_tag(t) for t in res.tags):
            self.report(RecipeError(
                "wildcard-no-tags", f"{prefix}wildcard {res.name} needs at least one required tag", res.name_span
            ))
            return None
        return res

    @v_args(meta=True)
    def query(self, meta, items):
        """Parse a query instruction."""
        multiset = set()
        parsed_tags = []
        using = set()
        
        for item in items:
            if item is None:
                continue
            if isinstance(item, list):
                parsed_tags = item
            elif isinstance(item, set):
                if len(item) > 0 and type(list(item)[0]).__name__ == "Tool":
                    using = item
                else:
                    multiset = item

        # Ensure no non-basic resource has cost in the query
        checked = set()
        for item in multiset:
            if not isinstance(item, MacroRef):
                qty, res = item
                if self._misplaced_wildcard(res):
                    continue
                item = (qty, _check_query_cost(res, self.report))
            checked.add(item)
        multiset = checked

        goals = []
        if parsed_tags:
            for t in parsed_tags:
                tag_type = t[0]
                if tag_type == "min_goal":
                    goals.append(AggregateGoal("min", t[1]))
                elif tag_type == "max_goal":
                    goals.append(AggregateGoal("max", t[1]))
                elif tag_type == "rel_goal":
                    goals.append(RelationalGoal(t[1], t[2], t[3], t[4]))
                elif tag_type == "flag":
                    flag_name = t[1]
                    if flag_name == "cheapest":
                        goals.append(AggregateGoal("min", "cost"))
                    elif flag_name == "fastest":
                        goals.append(AggregateGoal("min", "time"))
                    elif flag_name == "any":
                        goals.append("any")
                    else:
                        goals.append(AggregateGoal("min", flag_name))
                elif tag_type == "kv":
                    key, val_num = t[1], t[2]
                    unit_str = t[3] if len(t) > 3 else None
                    goals.append(RelationalGoal(key, "<=", val_num, unit_str))

        return Query(
            multiset,
            goals=goals if goals else ("any",),
            tools=using,
            span=self._meta_span(meta),
            tag_spans=_tag_spans(parsed_tags),
        )


    @v_args(meta=True)
    def def_stmt(self, meta, items):
        """Parse a standalone basic resource definition."""
        qty, resource = items[0]
        if self._misplaced_wildcard(resource):
            return None  # the definition is left out
        supplier = None
        for item in items[1:]:
            if isinstance(item, tuple) and item[0] == "supplier":
                supplier = item[1]
        
        tags = set(resource.tags)
        tags.add("basic")
        resource.tags = frozenset(tags)
        return BasicResourceDef(resource, qty, supplier, span=self._meta_span(meta))

    def program_item(self, items):
        return items[0]

    def module_item(self, items):
        return items[0]

    @v_args(meta=True)
    def module(self, meta, items):
        name = str(items[0])
        name_span = self._tok_span(items[0])
        parsed_tags = []
        supplier = None
        module_items = []
        for item in items[1:]:
            if item is None:
                continue
            if isinstance(item, list):
                parsed_tags = item
            elif isinstance(item, tuple) and item[0] == "supplier":
                supplier = item[1]
            else:
                module_items.append(item)
                
        tags = []
        for t in parsed_tags:
            tag_type = t[0]
            if tag_type == "flag":
                tags.append(t[1])
            elif tag_type == "kv":
                key, val_num, unit_str = t[1], t[2], t[3]
                if unit_str:
                    tags.append(f"{key}:{Quantity(val_num, unit_str).to_base_unit().val}")
                else:
                    tags.append(f"{key}:{val_num}")
            elif tag_type == "negated":
                tags.append(f"!{t[1]}")
                
        return Module(
            name,
            module_items,
            tags=tags,
            supplier=supplier,
            span=self._meta_span(meta),
            name_span=name_span,
            tag_spans=_tag_spans(parsed_tags),
        )

    @v_args(meta=True)
    def import_stmt(self, meta, items):
        spans = {"span": self._meta_span(meta), "name_span": self._tok_span(items[0])}
        module_name_raw = str(items[0])
        is_file = False
        if module_name_raw.startswith('"') and module_name_raw.endswith('"'):
            module_name = module_name_raw[1:-1]
            is_file = True
        elif module_name_raw.startswith('./') or module_name_raw.startswith('../'):
            module_name = module_name_raw
            is_file = True
        else:
            module_name = module_name_raw

        if len(items) > 1:
            import_path = items[1]
            if isinstance(import_path, str):
                return Import(module_name, [import_path], is_file=is_file, **spans)
            return Import(module_name, import_path, is_file=is_file, **spans)
        return Import(module_name, is_file=is_file, **spans)

    def import_path(self, items):
        if len(items) == 1:
            return str(items[0])
        return [str(i) for i in items]

    def program(self, items):
        """Parse a complete resource flow program."""
        return [item for item in items if item is not None]



class VariantsArgTransformer(RecipeTransformer):
    """Transforms the --variants argument: [QTY [UNIT]] PRODUCT [flag tags]."""
    def variants_arg(self, items):
        qty_val = None
        unit = None
        name = ""
        parsed_tags = []
        for item in items:
            if item is None:
                continue
            if isinstance(item, list):
                parsed_tags = item
            elif getattr(item, "type", "") == "NUMBER":
                qty_val = float(item)
            elif getattr(item, "type", "") == "UNIT":
                unit = str(item)
            else:
                name = str(item)

        if qty_val is None and unit is not None:
            raise RecipeError("variants-arg", VARIANTS_ARG_USAGE)
        if qty_val is not None and qty_val <= 0:
            raise RecipeError("variants-arg", VARIANTS_ARG_USAGE)
        # "g bun" / "10 g" can parse with the unit word as part of the product name.
        if name.split(" ")[0] in UNIT_NAMES:
            raise RecipeError("variants-arg", VARIANTS_ARG_USAGE)

        tags: set[str] = set()
        negated: set[str] = set()
        for t in parsed_tags:
            if t[0] == "flag" and t[1] not in GOAL_KEYWORDS and is_flag_tag(t[1]):
                tags.add(t[1])
            elif t[0] == "negated":
                negated.add(t[1])
            else:
                raise RecipeError("variants-arg", VARIANTS_ARG_USAGE)
        if tags & negated:
            raise RecipeError("variants-arg", VARIANTS_ARG_USAGE)

        qty = Quantity(qty_val, unit) if qty_val is not None else None
        return qty, Resource(name, tags=tags, negated_tags=negated)


def _unwrap_visit_error(exc: VisitError) -> Exception:
    """Return the original exception raised inside a transformer callback.

    A ``RecipeError`` (a ``ValueError``) comes back unchanged, with its code and span.
    """
    return exc.orig_exc if isinstance(exc.orig_exc, ValueError) else exc


def _excision_spans(text: str, error: RecipeError) -> list[tuple[int, int]]:
    """What to cut out of ``text`` so that it gets past ``error`` (ADR-0011 D7).

    Unmatched braces are cut on their own, so a module's contents stay. Otherwise
    the statement around the error goes. If the error is a missing ``;`` (zero-width,
    before the end of the text), the statement ends at the error: the next one,
    where Lark noticed it, is kept.
    """
    from .analysis.excise import statement_bounds, unmatched_braces

    braces = unmatched_braces(text)
    if braces:
        return [(issue.start, issue.end) for issue in braces]
    offset = error.span.start
    start, end = statement_bounds(text, offset)
    if error.span.end == offset < len(text):
        end = offset
    return [(start, end)]


class _MacroExpander:
    """Replaces macro references with their resources, reporting what can't be expanded.

    An undefined macro expands to nothing, and so does every macro of a cycle; each
    cycle is reported once.
    """

    def __init__(self, macros: dict[str, MacroDef], report: Report) -> None:
        self.macros = macros
        self.report = report
        self._in_cycle: set[str] = set()
        self._reported_cycles: set[frozenset[str]] = set()

    def expand(self, mset: set, visited: tuple[str, ...] = ()) -> set:
        """Each expanded resource is a copy carrying the span of the reference at the
        use site, and ``macro_origin`` pointing at the referenced ``let`` name.
        """
        expanded = set()
        for item in mset:
            if not isinstance(item, MacroRef):
                expanded.add(item)
                continue
            ident = item.ident
            if ident not in self.macros:
                self.report(RecipeError(
                    "macro-undefined", f"Macro '{ident}' is used before declaration or not defined.", item.span
                ))
                continue
            if ident in visited:
                self._cycle([*visited, ident])
                continue
            if ident in self._in_cycle:
                continue
            macro = self.macros[ident]
            inner = self.expand(macro.multiset, (*visited, ident))
            if ident in self._in_cycle:  # found while expanding it
                continue
            for qty, res in inner:
                res = copy.copy(res)
                res.span = res.name_span = item.span
                res.macro_origin = macro.name_span
                expanded.add((qty, res))
        return expanded

    def _cycle(self, path: list[str]) -> None:
        members = frozenset(path[path.index(path[-1]):-1])
        self._in_cycle |= members
        if members not in self._reported_cycles:
            self._reported_cycles.add(members)
            self.report(self._cycle_error(path))

    def _cycle_error(self, path: list[str]) -> RecipeError:
        """A macro-cycle error on the cycle's first ``let`` in source order, related to the others.

        The span doesn't depend on which reference the expansion reached first.
        """
        def position(name: str) -> tuple[str, int]:
            span = self.macros[name].name_span
            return span.path, span.start

        cycle = path[path.index(path[-1]):-1]
        first = cycle.index(min(cycle, key=position))
        cycle = cycle[first:] + cycle[:first]
        related = tuple(
            (f"Macro '{name}' is part of the cycle", self.macros[name].name_span)
            for name in cycle[1:]
            if self.macros[name].name_span is not None
        )
        return RecipeError(
            "macro-cycle",
            f"Cyclic macro definition detected: {' -> '.join(path)}",
            self.macros[cycle[0]].name_span,
            related=related,
        )


def _compile_grammars(grammar: str) -> tuple[Lark, Lark]:
    """Compile the program grammar and the --variants argument grammar."""
    program = Lark(grammar, start="program", propagate_positions=True)
    # The --variants argument is not source code, so "--" is not a comment there.
    args_grammar = re.sub(r"^\s*%ignore /--.*$", "", grammar, flags=re.MULTILINE)
    variants = Lark(args_grammar, start="variants_arg", propagate_positions=True)
    return program, variants


# The default grammars, compiled once per process on first use.
_PROGRAM_LARK: Lark | None = None
_VARIANTS_LARK: Lark | None = None


def _default_grammars() -> tuple[Lark, Lark]:
    global _PROGRAM_LARK, _VARIANTS_LARK
    if _PROGRAM_LARK is None or _VARIANTS_LARK is None:
        grammar = (Path(__file__).parent / "lang.lark").read_text(encoding="utf-8")
        _PROGRAM_LARK, _VARIANTS_LARK = _compile_grammars(grammar)
    return _PROGRAM_LARK, _VARIANTS_LARK


class RecipeParser:
    """Parses a Resource Flow DSL file into domain models using Lark.

    Files are read through ``source`` (the disk by default), so an editor can supply unsaved text.
    """
    def __init__(self, source: FileSource | None = None, *, grammar_path: str | None = None) -> None:
        self.source = source if source is not None else DiskSource()
        if grammar_path is None:
            self.lark, self.variants_lark = _default_grammars()
        else:
            self.lark, self.variants_lark = _compile_grammars(Path(grammar_path).read_text(encoding="utf-8"))

    def parse_variants_arg(self, text: str) -> tuple[Quantity | None, Resource]:
        """Parse the --variants argument into an optional quantity and a product resource."""
        try:
            tree = self.variants_lark.parse(text.strip())
            return VariantsArgTransformer("<variants>").transform(tree)
        except UnexpectedInput:
            raise RecipeError("variants-arg", VARIANTS_ARG_USAGE) from None
        except VisitError as exc:
            raise _unwrap_visit_error(exc) from None

    @staticmethod
    def _should_import(p: Process, imp: Import, prefix: str | None = None) -> bool:
        if not imp.items:
            return True
        rest = p.fully_qualified_label
        if prefix and rest.startswith(f"{prefix}::"):
            rest = rest[len(f"{prefix}::"):]
        first_part = rest.split("::")[0]
        return first_part in imp.items

    @staticmethod
    def _resolve_tags(inherited: set[str], current: set[str], current_negated: set[str] = frozenset()) -> set[str]:
        result = set(inherited)
        for t in current_negated:
            result.discard(t)
        for t in current:
            if t.startswith("!"):
                result.discard(t[1:])
            else:
                result.add(t)
        return {t for t in result if not t.startswith("!")}

    @staticmethod
    def _merge_implicit_file_module(items: list, file_path: str) -> tuple[list, set, str | None]:
        file_stem = Path(file_path).stem
        explicit_modules = [item for item in items if isinstance(item, Module)]
        
        if len(explicit_modules) == 1 and explicit_modules[0].name == file_stem:
            mod = explicit_modules[0]
            inherited_tags = RecipeParser._resolve_tags(set(), set(mod.tags))
            inherited_supplier = mod.supplier
            new_items = []
            for item in items:
                if item is mod:
                    new_items.extend(mod.items)
                else:
                    new_items.append(item)
            return new_items, inherited_tags, inherited_supplier
        return items, set(), None

    def parse_file(self, file_path: str) -> ProgramContext:
        """Parse a DSL file and return the parsed program context. Raises the first error."""
        return self._parse_entry(
            lambda run: self._parse_file_internal(file_path, {}, is_entry=True, run=run), collect=False
        )

    def parse_string(self, content: str, file_path: str, *, collect: bool = False) -> ProgramContext:
        """Parse a DSL string with a given base file path and return the parsed program context.

        Without ``collect``, the first error is raised. With it, all semantic errors of
        the file and its imports are raised together as ``RecipeErrors``. A syntax error
        ends the parse either way: it is raised alone.
        """
        return self._parse_entry(
            lambda run: self._parse_string_internal(content, file_path, {}, is_entry=True, run=run), collect=collect
        )

    def analyse_string(self, content: str, file_path: str) -> ParseOutcome:
        """Parse ``content`` and its import closure for the editor. Never raises a recipe error.

        A syntax error is recorded and its statement cut out, so the rest of each file
        is still parsed and checked (ADR-0011 D7, D8).
        """
        run = _ParseRun(excise=True)
        program = None
        try:
            res = self._parse_string_internal(content, file_path, {}, is_entry=True, run=run)
            entry = run.per_file.get(file_key(file_path))
            if entry is not None and (entry.items or entry.syntax_error is None):
                program = self._build_context(res, run)
        except RecipeErrors as errors:
            for error in errors.errors:
                run.sink.report(error)
        except RecipeError as error:
            run.sink.report(error)
        return ParseOutcome(program, run.per_file, _sorted_errors(run.sink.errors))

    def _parse_entry(self, parse: Callable[[_ParseRun], ParseResult], collect: bool) -> ProgramContext:
        """Run ``parse`` collecting every error, then raise them as ``parse_string`` describes.

        Without ``collect``, the error raised is the first in collect order, so the CLI
        names the same error the editor lists first (spec invariant I4).
        """
        run = _ParseRun()
        try:
            ctx = self._build_context(parse(run), run)
        except RecipeError as error:  # a syntax error, which nothing can be checked past
            if collect:
                raise RecipeErrors([error]) from None
            raise
        if run.sink.errors:
            errors = RecipeErrors(run.sink.errors)
            if collect:
                raise errors
            raise errors.errors[0]
        return ctx

    @staticmethod
    def _build_context(res: ParseResult, run: _ParseRun) -> ProgramContext:
        """Assemble the program context and report its currency and static-check errors."""
        from .checks import static_checks  # imported here: checks imports this module

        ctx = ProgramContext(
            resources=res.resources,
            processes=res.global_processes,
            query=res.query,
            defs=res.defs + res.reexported_defs,
            converts=res.converts + res.reexported_converts,
            intersect_tags=res.intersect_tags,
            propagation=True if res.propagation is None else res.propagation,
        )
        for error in check_currencies(ctx):
            run.sink.report(error)
        for error in static_checks(ctx, run.per_file, run.entry_path, run.sink.errors):
            run.sink.report(error)
        return ctx

    def _parse_file_internal(
        self, file_path: str, _cache: dict[str, ParseResult], is_entry: bool = False, run: _ParseRun | None = None
    ) -> ParseResult:
        content = self.source.read(Path(file_path))
        return self._parse_string_internal(content, file_path, _cache, is_entry=is_entry, run=run)

    def _parse_import(self, target_path: Path, imp: Import, _cache: dict[str, ParseResult], run: _ParseRun) -> bool:
        """Parse an imported file into the cache. A missing file is reported as import-not-found."""
        try:
            content = self.source.read(target_path)
        except FileNotFoundError as exc:
            run.sink.report(RecipeError("import-not-found", str(exc), imp.name_span))
            return False
        self._parse_string_internal(content, str(target_path), _cache, run=run)
        return True

    def _parse_tree(self, text: str, file_path: str, excising: bool) -> tuple[Tree | None, RecipeError | None, tuple]:
        """Parse ``text`` into ``(tree, first syntax error, excised spans)``.

        Without ``excising``, a syntax error is raised. With it, the failing statement
        (or the unmatched braces) is cut out and the rest parsed again, up to
        ``MAX_EXCISIONS`` times. The tree is None if the text still doesn't parse.
        """
        # Imported here: the analysis package will import this module (ADR-0011 D2).
        from .analysis.excise import excise
        from .analysis.syntax_messages import from_lark

        try:
            return self.lark.parse(text), None, ()
        except UnexpectedInput as exc:
            first = from_lark(exc, text, file_path)
        if not excising:
            raise first
        error, current, excised = first, text, []
        for _ in range(MAX_EXCISIONS):
            cuts = _excision_spans(current, error)
            cut_text = current
            for start, end in cuts:
                cut_text = excise(cut_text, start, end)
            if cut_text == current:  # nothing left to cut
                break
            current = cut_text
            excised.extend(cuts)
            try:
                return self.lark.parse(current), first, tuple(excised)
            except UnexpectedInput as exc:
                error = from_lark(exc, current, file_path)
        return None, first, tuple(excised)

    def _transform(self, tree: Tree | None, file_path: str, report: Report) -> list:
        if tree is None:
            return []
        try:
            return RecipeTransformer(file_path, report=report).transform(tree)
        except VisitError as exc:
            error = _unwrap_visit_error(exc)
            if not isinstance(error, RecipeError):
                raise error from None
            # A check without its own recovery: the file contributes nothing.
            report(error)
            return []

    def _parse_string_internal(
        self,
        content: str,
        file_path: str,
        _cache: dict[str, ParseResult],
        is_entry: bool = False,
        run: _ParseRun | None = None,
    ) -> ParseResult:
        if run is None:
            run = _ParseRun()
        if is_entry:
            run.entry_path = file_path
        report = run.sink.report
        target_resolved = file_key(file_path)
        if target_resolved in _cache:
            cached = _cache[target_resolved]
            return ParseResult(
                query=Query(set()),
                owned_processes=cached.owned_processes,
                reexported_processes=cached.reexported_processes,
                intersect_tags=cached.intersect_tags,
            )

        # Add empty entry to break circular imports immediately
        _cache[target_resolved] = ParseResult()

        tree, syntax_error, excised = self._parse_tree(content, file_path, run.excise)
        if syntax_error is not None:
            report(syntax_error)
        items = self._transform(tree, file_path, report)
        run.per_file[target_resolved] = FileParse(file_path, content, list(items), syntax_error, excised, tree)

        items, file_inherited_tags, file_inherited_supplier = self._merge_implicit_file_module(items, file_path)

        all_owned_processes: list[Process] = []
        all_reexported_processes: list[Process] = []
        queries: list[Query] = []
        defs: list[Resource] = []
        converts: list[ConvertStatement] = []
        intersect_tags: set[str] = set()
        propagation_decl: PropagationDecl | None = None
        file_name = Path(file_path).name
        
        # Map module paths to their direct contents
        modules_map: dict[str, ModuleScope] = {}
        
        def walk(item_list, current_path: list[str], inherited_tags: set = None, inherited_supplier: str = None):
            nonlocal propagation_decl
            if inherited_tags is None: inherited_tags = set()
            mod_key = "::".join(current_path)
            if mod_key not in modules_map:
                modules_map[mod_key] = ModuleScope()
                
            for item in item_list:
                if isinstance(item, Process):
                    prefix = mod_key
                    if prefix:
                        item.fully_qualified_label = f"{prefix}::{item.original_label}"
                        item.name = item.fully_qualified_label
                    else:
                        item.fully_qualified_label = item.original_label
                        item.name = item.fully_qualified_label
                    
                    item.tags = frozenset(RecipeParser._resolve_tags(inherited_tags, item.tags))
                    
                    modules_map[mod_key].processes.append(item)
                    all_owned_processes.append(item)
                elif isinstance(item, Query):
                    queries.append(item)
                elif isinstance(item, Import):
                    modules_map[mod_key].imports.append(item)
                elif isinstance(item, Module):
                    new_tags = RecipeParser._resolve_tags(inherited_tags, set(item.tags))
                    new_supplier = item.supplier if item.supplier is not None else inherited_supplier
                    walk(item.items, current_path + [item.name], new_tags, new_supplier)
                elif isinstance(item, BasicResourceDef):
                    item.resource.tags = frozenset(RecipeParser._resolve_tags(
                        inherited_tags, set(item.resource.tags), item.resource.negated_tags
                    ))
                    if item.supplier is None:
                        item.supplier = inherited_supplier
                    defs.append(item)
                    modules_map[mod_key].defs.append(item)
                elif isinstance(item, MacroDef):
                    # A redefinition was reported by the transformer; the first one stays.
                    modules_map[mod_key].macros.setdefault(item.name, item)
                elif isinstance(item, IntersectDecl):
                    intersect_tags.update(item.tags)
                elif isinstance(item, PropagationDecl):
                    if current_path or not is_entry:
                        report(RecipeError(
                            "propagation-not-entry",
                            f"propagation may only be set in the entry file (found in {file_name})",
                            item.span,
                        ))
                    elif propagation_decl is not None:
                        report(RecipeError(
                            "propagation-duplicate",
                            f"propagation is already set (line {propagation_decl.line})",
                            item.span,
                        ))
                    else:
                        propagation_decl = item
                elif isinstance(item, ConvertStatement):
                    converts.append(item)
                    modules_map[mod_key].converts.append(item)
        walk(items, [], file_inherited_tags, file_inherited_supplier)
        
        exported_by_module: dict[str, ModuleExports] = {}
        
        def filter_list(items, allowed_names):
            if not allowed_names: return list(items)
            return [x for x in items if x.name in allowed_names]

        def filter_dict(items, allowed_names):
            if not allowed_names: return dict(items)
            return {k: v for k, v in items.items() if k in allowed_names}
            
        def get_exports(mod_key: str, visited: set) -> ModuleExports:
            if mod_key in exported_by_module:
                return exported_by_module[mod_key]
            
            if mod_key in visited:
                return ModuleExports()
            visited.add(mod_key)
            
            exports = ModuleExports()
            if mod_key in modules_map:
                exports.processes.update(modules_map[mod_key].processes)
                exports.defs.extend(modules_map[mod_key].defs)
                exports.macros.update(modules_map[mod_key].macros)
                exports.converts.extend(modules_map[mod_key].converts)
                
                for imp in modules_map[mod_key].imports:
                    # 1. Try local module first if it's not explicitly a file (string literal)
                    is_local_module = not imp.is_file and imp.module_name in modules_map
                    if is_local_module:
                        target_mod_key = imp.module_name
                        target_exports = get_exports(target_mod_key, visited)
                        
                        for p in target_exports.processes:
                            if self._should_import(p, imp, prefix=target_mod_key):
                                exports.processes.add(p)
                        exports.defs.extend(filter_list(target_exports.defs, imp.items))
                        exports.macros.update(filter_dict(target_exports.macros, imp.items))
                        exports.converts.extend(target_exports.converts)
                    else:
                        # 2. File import or fallback for bare module that wasn't local
                        target_path = Path(file_path).parent / imp.module_name
                        
                        # Implicit .rf resolution
                        if not self.source.exists(target_path) and not target_path.name.endswith(".rf"):
                            target_path_with_ext = target_path.with_suffix(".rf")
                            if self.source.exists(target_path_with_ext):
                                target_path = target_path_with_ext
                            elif imp.is_file:
                                target_path = target_path_with_ext

                        if not self.source.exists(target_path) and not imp.is_file:
                            target_path = target_path.with_suffix(".rf")

                        target_resolved_path = file_key(str(target_path))

                        if target_resolved_path not in _cache:
                            if not self._parse_import(target_path, imp, _cache, run):
                                continue  # reported as import-not-found; the other imports still resolve

                        target_res = _cache[target_resolved_path]
                        queries.append(target_res.query)
                        intersect_tags.update(target_res.intersect_tags)
                        
                        if imp.is_file:
                            prefix = Path(imp.module_name).stem
                        else:
                            prefix = imp.module_name
                        for p in target_res.owned_processes:
                            new_p = copy.copy(p)
                            new_p.fully_qualified_label = f"{prefix}::{new_p.fully_qualified_label}"
                            new_p.name = new_p.fully_qualified_label
                            
                            if self._should_import(p, imp):
                                exports.processes.add(new_p)
                                all_reexported_processes.append(new_p)
                            
                        for p in target_res.reexported_processes:
                            if self._should_import(p, imp):
                                exports.processes.add(p)
                                all_reexported_processes.append(p)
                                
                        exports.defs.extend(filter_list(target_res.defs + target_res.reexported_defs, imp.items))
                        exports.macros.update(filter_dict(target_res.macros, imp.items))
                        exports.macros.update(filter_dict(target_res.reexported_macros, imp.items))
                        exports.converts.extend(target_res.converts + target_res.reexported_converts)
                                    
            exported_by_module[mod_key] = exports
            visited.remove(mod_key)
            return exports

        global_exports = get_exports("", set())
        
        all_macros = {}
        if "" in modules_map:
            all_macros.update(modules_map[""].macros)
        all_macros.update(global_exports.macros)

        expander = _MacroExpander(all_macros, report)
        for p in all_owned_processes + all_reexported_processes:
            p.inp = expander.expand(p.inp)
            p.out = expander.expand(p.out)

        combined_query = Query(set())
        for q in queries:
            # Resources that came from a macro weren't checked yet.
            q.query = _checked_query_multiset(expander.expand(q.query), report)
            combined_query.add(q)
            
        resources: set[Resource] = set()
        for p in global_exports.processes:
            resources.update(r for _, r in p.inp)
            resources.update(r for _, r in p.out)
        for d in global_exports.defs:
            resources.add(d.resource)
        resources.update(r for _, r in combined_query.query)
            
        reexported_defs = list(set(global_exports.defs) - set(defs))
        local_macros = modules_map[""].macros if "" in modules_map else {}
        reexported_macros = {k: v for k, v in global_exports.macros.items() if k not in local_macros}
        
        local_converts = modules_map[""].converts if "" in modules_map else []
        reexported_converts = [c for c in global_exports.converts if c not in local_converts]
            
        res = ParseResult(
            resources=resources,
            global_processes=global_exports.processes,
            query=combined_query,
            owned_processes=all_owned_processes,
            reexported_processes=all_reexported_processes,
            defs=defs,
            reexported_defs=reexported_defs,
            macros=local_macros,
            reexported_macros=reexported_macros,
            converts=local_converts,
            reexported_converts=reexported_converts,
            intersect_tags=frozenset(intersect_tags),
            propagation=propagation_decl.enabled if propagation_decl else None,
        )
        _cache[target_resolved] = res
        return res
