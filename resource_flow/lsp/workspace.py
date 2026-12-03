"""The language server's state, without pygls, so that it can be unit-tested (ADR-0011 D8).

Paths are compared as files (``parser.file_key``: resolved, case-insensitive on
Windows) and handed back as first given. An untitled document's path is its URI
(``untitled:Untitled-1``), which is compared as is.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from ..parser import file_key

UNTITLED_PREFIX = "untitled:"


def path_key(path: str) -> str:
    """The identity of a document or file path."""
    return path if path.startswith(UNTITLED_PREFIX) else file_key(path)


@dataclass
class _Document:
    path: str
    text: str
    version: int


@dataclass(frozen=True)
class Run:
    """What a validation run started from; see ``Workspace.is_current``."""

    path: str
    version: int | None  # None for a file that is not open (it is read from disk)
    generation: int


class Workspace:
    """Open documents, the import closure of each validated file, and what has been published.

    The closure of a file is every other file its validation read, transitively
    (``ParseOutcome.per_file``). Closures are recorded for open documents and for
    the files they import, which the server also validates (D8).
    """

    def __init__(self) -> None:
        self._documents: dict[str, _Document] = {}
        self._closures: dict[str, frozenset[str]] = {}
        self._paths: dict[str, str] = {}
        self._published: set[str] = set()
        self._generations: dict[str, int] = {}

    # Documents

    def open(self, path: str, text: str, version: int) -> None:
        key = self._remember(path)
        self._paths[key] = path  # the client's spelling wins over one reached through an import
        self._documents[key] = _Document(path, text, version)
        self.touch(path)

    def change(self, path: str, text: str, version: int) -> None:
        self.open(path, text, version)

    def close(self, path: str) -> None:
        self._documents.pop(path_key(path), None)
        self.touch(path)

    def is_open(self, path: str) -> bool:
        return path_key(path) in self._documents

    def text(self, path: str) -> str | None:
        document = self._documents.get(path_key(path))
        return None if document is None else document.text

    def version(self, path: str) -> int | None:
        document = self._documents.get(path_key(path))
        return None if document is None else document.version

    def open_paths(self) -> set[str]:
        return {document.path for document in self._documents.values()}

    def overlay(self) -> dict[str, str]:
        """The text of every open document, by path."""
        return {document.path: document.text for document in self._documents.values()}

    # Import graph

    def record_closure(self, path: str, per_file_paths: Iterable[str]) -> None:
        """Replace the closure of ``path`` with the files its latest validation read."""
        key = self._remember(path)
        self._closures[key] = frozenset(self._remember(other) for other in per_file_paths) - {key}

    def dependents(self, path: str, *, imported: bool = False) -> set[str]:
        """The open documents whose closure contains ``path``, transitively, without ``path`` itself.

        With ``imported``, the imported files (see ``imported``) whose closure
        contains it count too: their diagnostics depend on ``path`` as well.
        """
        target = path_key(path)
        holders = set(self._documents)
        if imported:
            holders |= self._imported_keys()
        holders.discard(target)
        found: set[str] = set()
        frontier = {target}
        while frontier:  # terminates: ``found`` only grows, and is bounded by ``holders``
            frontier = {key for key in holders - found if self._closures.get(key, frozenset()) & frontier}
            found |= frontier
        return {self._paths[key] for key in found}

    def affected_by(self, path: str) -> set[str]:
        """The files to validate again when ``path`` changes.

        That is its dependents, open or imported, and ``path`` itself if it is open
        or imported.
        """
        affected = self.dependents(path, imported=True)
        if self.is_open(path) or self.is_imported(path):
            affected.add(self._paths[path_key(path)])
        return affected

    def imported(self) -> set[str]:
        """The files that are not open but are in the closure of an open document."""
        return {self._paths[key] for key in self._imported_keys()}

    def is_imported(self, path: str) -> bool:
        return path_key(path) in self._imported_keys()

    def _imported_keys(self) -> set[str]:
        keys: set[str] = set()
        for key in self._documents:
            keys |= self._closures.get(key, frozenset())
        return keys - set(self._documents)

    # Publishing

    def mark_published(self, path: str) -> None:
        self._published.add(self._remember(path))

    def mark_cleared(self, path: str) -> None:
        """Forget that ``path`` was published; a file that is neither open nor imported loses its closure."""
        key = path_key(path)
        self._published.discard(key)
        if key not in self._documents and key not in self._imported_keys():
            self._closures.pop(key, None)

    def published(self) -> set[str]:
        return {self._paths[key] for key in self._published}

    def to_clear(self) -> set[str]:
        """The published files that are neither open nor imported by an open document any more."""
        keep = set(self._documents) | self._imported_keys()
        return {self._paths[key] for key in self._published - keep}

    # Runs (I1)

    def touch(self, path: str) -> None:
        """Note that a newer validation of ``path`` is coming, which makes running ones stale."""
        key = self._remember(path)
        self._generations[key] = self._generations.get(key, 0) + 1

    def start_run(self, path: str) -> Run:
        return Run(path, self.version(path), self._generations.get(self._remember(path), 0))

    def is_current(self, run: Run) -> bool:
        """Tell whether nothing has changed for ``run.path`` since the run started."""
        key = path_key(run.path)
        return self._generations.get(key, 0) == run.generation and self.version(run.path) == run.version

    def _remember(self, path: str) -> str:
        key = path_key(path)
        self._paths.setdefault(key, path)
        return key
