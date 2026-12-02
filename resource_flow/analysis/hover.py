"""Hover: a short markdown summary of the symbol under the cursor."""

from ..models import BasicResourceDef, MacroDef, Module, Process
from ..parser import file_key
from .definition import file_lines, file_text, relative_path, sites_of
from .prepare import Prepared
from .symbols import Occurrence, Site, _source_text, _walk_items
from .types import Hover

MAX_ENTRIES = 10  # definition bullets plus producers shown for a resource

_DIMENSIONS = {
    **dict.fromkeys(("mg", "g", "kg"), "weight"),
    **dict.fromkeys(("ml", "l"), "volume"),
    **dict.fromkeys(("s", "min", "h"), "time"),
    **dict.fromkeys(("kWh", "kJ"), "energy"),
    "piece": "count",
}


def hover_at(prep: Prepared, offset: int) -> Hover | None:
    """The hover for the symbol at ``offset``; ``None`` for keywords, numbers and blanks."""
    occ = prep.index.at(offset)
    if occ is None:
        return None
    markdown = _markdown(prep, occ)
    if markdown is None:
        return None
    return Hover(prep.lines.range(occ.span), markdown)


def _markdown(prep: Prepared, occ: Occurrence) -> str | None:
    name = occ.name
    if occ.kind in ("resource", "basic_resource"):
        return _resource(prep, name)
    if occ.kind == "macro":
        return _statement(prep, occ, "macro")
    if occ.kind == "label":
        return _statement(prep, occ, "process")
    if occ.kind == "module":
        return _module(prep, name)
    if occ.kind == "supplier":
        count = len(prep.index.suppliers.get(name, ()))
        return f"**{name}** · supplier · {_count(count, 'def', 'defs')}"
    if occ.kind == "flag_tag":
        return f"**{name}** · {'intersect flag' if name in prep.index.intersect_tags else 'flag'}"
    if occ.kind == "metric_tag":
        return f"**{name}** · metric"
    if occ.kind == "unit":
        dimension = _DIMENSIONS.get(name)
        return f"**{name}** · unit" + (f" · {dimension}" if dimension else "")
    if occ.kind == "currency":
        return f"**{name}** · currency"
    return None  # goals, numbers, wildcards, tools


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _resource(prep: Prepared, name: str) -> str | None:
    sites = prep.index.resources.get(name)
    if not sites:
        return None
    defs = [s for s in sites if s.kind == "def"]
    # A name listed once counts once towards the cap, however many processes share it.
    producers = list(dict.fromkeys(_producer(s) for s in sites if s.kind == "producer"))
    shown_defs = defs[:MAX_ENTRIES]
    shown_producers = producers[:MAX_ENTRIES - len(shown_defs)]

    parts = [f"**{name}** · {'basic' if defs else 'produced'}"]
    if shown_defs:
        parts.append("\n".join(_bullet(prep, site) for site in shown_defs))
    if shown_producers:
        parts.append("Produced by: " + ", ".join(shown_producers))
    hidden = len(defs) + len(producers) - len(shown_defs) - len(shown_producers)
    if hidden:
        parts.append(f"+{hidden} more")
    return "\n\n".join(parts)


def _producer(site: Site) -> str:
    label = site.detail.removeprefix("produced by ")
    return label if label.startswith("an unlabelled") else f"`{label}`"


def _bullet(prep: Prepared, site: Site) -> str:
    text = site.detail.removeprefix("basic · ")
    if file_key(site.path) == file_key(prep.path):
        return f"- {text}"
    where = relative_path(site.path, prep.path)
    lines = file_lines(prep, site.path)
    if lines is not None:
        where += f":{lines.position(site.span.start).line + 1}"
    return f"- {text} (`{where}`)"


def _statement(prep: Prepared, occ: Occurrence, kind: str) -> str | None:
    """A macro or process: its name and its statement as written."""
    sites = sites_of(prep, occ)
    if not sites:
        return None
    text = file_text(prep, sites[0].path)
    if text is None:
        return None
    return f"**{occ.name}** · {kind}\n\n```\n{_source_text(text, sites[0].span)}\n```"


def _module(prep: Prepared, name: str) -> str | None:
    sites = prep.index.modules.get(name)
    if not sites:
        return None
    site = sites[0]
    parsed = prep.outcome.per_file.get(file_key(site.path))
    items = parsed.items if parsed is not None else []
    if site.kind == "mod":
        module = next((m for m in _walk_items(items) if isinstance(m, Module) and m.name_span == site.name_span), None)
        items = module.items if module is not None else []
    contents = list(_walk_items(items))
    counts = " · ".join(
        _count(sum(isinstance(item, model) for item in contents), one, many)
        for model, one, many in (
            (Process, "process", "processes"),
            (BasicResourceDef, "def", "defs"),
            (MacroDef, "macro", "macros"),
        )
    )
    return f"**{name}** · module\n\nfile: {relative_path(site.path, prep.path)}\n\n{counts}"
