"""Go to definition: where the symbol under the cursor comes from."""

import os
from pathlib import Path

from ..parser import file_key
from .prepare import Prepared
from .symbols import Occurrence, Site
from .text import LineIndex
from .types import Location, Range


def file_text(prep: Prepared, path: str) -> str | None:
    """The text that was parsed for the file at ``path``, if it is known."""
    parsed = prep.outcome.per_file.get(file_key(path))
    if parsed is not None:
        return parsed.text
    return prep.text if _in_entry(prep, path) else None


def file_lines(prep: Prepared, path: str) -> LineIndex | None:
    """The line table of the file at ``path``, built from the text that was parsed."""
    text = file_text(prep, path)
    return None if text is None else LineIndex(text)


def relative_path(path: str, base: str) -> str:
    """``path`` as a posix path relative to the directory of ``base``, if that is possible."""
    try:
        return Path(os.path.relpath(path, Path(base).parent)).as_posix()
    except ValueError:  # another drive on Windows
        return Path(path).as_posix()


def sites_of(prep: Prepared, occ: Occurrence) -> list[Site]:
    """The definition sites of the symbol ``occ`` names.

    Tags, units, goals, numbers and keywords have none.
    """
    index = prep.index
    if occ.kind in ("resource", "basic_resource"):
        return list(index.resources.get(occ.name, ()))
    if occ.kind == "macro":
        return _single_site(prep, occ, index.macros.get(occ.name, []))
    if occ.kind == "label":
        return _single_site(prep, occ, index.labels.get(occ.name, []))
    if occ.kind == "module":
        return list(index.modules.get(occ.name, ()))
    if occ.kind == "supplier":
        return list(index.suppliers.get(occ.name, ()))
    return []


def _single_site(prep: Prepared, occ: Occurrence, sites: list[Site]) -> list[Site]:
    """Narrow the sites of a macro or label name, which modules and files can reuse.

    A declaration is its own site. A reference prefers the sites in the entry
    file, and otherwise gets every match.
    """
    in_entry = [site for site in sites if _in_entry(prep, site.path)]
    if occ.declaration:
        own = [site for site in in_entry if site.name_span.start == occ.span.start]
        if own:
            return own
    return in_entry or list(sites)


def _in_entry(prep: Prepared, path: str) -> bool:
    return file_key(path) == file_key(prep.path)


def definition_at(prep: Prepared, offset: int) -> list[Location]:
    """Every definition site of the symbol at ``offset``, ``[]`` if it has none."""
    occ = prep.index.at(offset)
    if occ is None:
        return []
    tables: dict[str, LineIndex | None] = {}
    locations: list[Location] = []
    for site in sites_of(prep, occ):
        if site.path not in tables:
            tables[site.path] = file_lines(prep, site.path)
        lines = tables[site.path]  # ranges are converted with the target file's own text
        if lines is not None:
            span = site.name_span
            locations.append(Location(site.path, Range(lines.position(span.start), lines.position(span.end))))
    return locations
