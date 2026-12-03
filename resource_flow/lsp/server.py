"""The pygls server: LSP in, ``resource_flow.analysis`` calls, LSP out (ADR-0011 D6, D8).

Validation is debounced per document and runs in a thread pool, off the event
loop. A result is published only if nothing changed for its file while it ran
(I1). Requests (completion, hover, ...) are not debounced and run in a pool of
their own, so they never wait behind a validation. Diagnostics are published
for every open document and every file it imports, transitively, and cleared
once no open document imports a file any more.
"""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, TypeVar

from lsprotocol import types as lsp
from pygls.lsp.server import LanguageServer
from pygls.protocol import LanguageServerProtocol, lsp_method
from pygls.uris import from_fs_path, to_fs_path

from .. import analysis
from ..analysis.outline import SYMBOL_KIND_LSP
from ..analysis.prepare import prepare
from ..analysis.tokens import LEGEND_MODIFIERS, LEGEND_TYPES, encode
from ..parser import file_key
from .workspace import UNTITLED_PREFIX, Workspace, path_key

try:
    __version__ = version("resource-flow")
except PackageNotFoundError:
    __version__ = "0+unknown"

_log = logging.getLogger("resource_flow.lsp")

DEBOUNCE_SECONDS = 0.25
TRIGGER_CHARACTERS = ["[", "?", ":", ","]

_SEVERITY = {
    "error": lsp.DiagnosticSeverity.Error,
    "warning": lsp.DiagnosticSeverity.Warning,
    "information": lsp.DiagnosticSeverity.Information,
    "hint": lsp.DiagnosticSeverity.Hint,
}
_DIAGNOSTIC_TAG = {"unnecessary": lsp.DiagnosticTag.Unnecessary}
_COMPLETION_KIND = {
    "resource": lsp.CompletionItemKind.Variable,
    "macro": lsp.CompletionItemKind.Constant,
    "module": lsp.CompletionItemKind.Module,
    "supplier": lsp.CompletionItemKind.Class,
    "tag": lsp.CompletionItemKind.Property,
    "unit": lsp.CompletionItemKind.Unit,
    "currency": lsp.CompletionItemKind.Unit,
    "keyword": lsp.CompletionItemKind.Keyword,
    "process": lsp.CompletionItemKind.Function,
}

T = TypeVar("T")


def _validate_with_closure(
    source: str, path: str, files: dict[str, str] | None
) -> tuple[list[analysis.Diagnostic], list[str]]:
    """The diagnostics of ``path``, and the other files its validation read (its import closure)."""
    diagnostics = analysis.validate(source, path, files)
    entry = file_key(path)
    closure = [
        str(Path(parsed.path).resolve())
        for key, parsed in prepare(source, path, files).outcome.per_file.items()
        if key != entry
    ]
    return diagnostics, sorted(closure)


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def _path_of(uri: str) -> str:
    """The path that analysis gets for ``uri``: the file's path, or the URI itself if it names no file."""
    return to_fs_path(uri) or uri


class _Protocol(LanguageServerProtocol):
    @lsp_method(lsp.INITIALIZE)
    def lsp_initialize(self, params: lsp.InitializeParams):
        # Analysis positions count UTF-16 code units, the LSP default. Don't let pygls pick another.
        if params.capabilities.general is not None:
            params.capabilities.general.position_encodings = None
        return (yield from super().lsp_initialize(params))


class _Session:
    """The scheduler around a ``Workspace``: debounce, runs, publishing and clearing."""

    def __init__(self, ls: LanguageServer) -> None:
        self.ls = ls
        self.workspace = Workspace()
        self.shut_down = False
        self._uris: dict[str, str] = {}  # path_key -> the client's URI of an open document
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task] = set()
        self._pools: dict[str, ThreadPoolExecutor] = {}  # created on first use, not on import

    # Document events

    def opened(self, uri: str) -> None:
        path = _path_of(uri)
        self._uris[path_key(path)] = uri
        document = self.ls.workspace.get_text_document(uri)
        self.workspace.open(path, document.source, document.version or 0)
        self._schedule_all(self.workspace.affected_by(path))

    def changed(self, uri: str) -> None:
        path = _path_of(uri)
        document = self.ls.workspace.get_text_document(uri)
        self.workspace.change(path, document.source, document.version or 0)
        self._schedule_all(self.workspace.affected_by(path))

    def closed_document(self, uri: str) -> None:
        path = _path_of(uri)
        self.workspace.close(path)
        self._cancel_timer(path)
        # Its dependents read the disk now, and so does the file itself if it is still imported.
        self._schedule_all(self.workspace.affected_by(path))
        self._clear_unimported()
        self._uris.pop(path_key(path), None)

    def files_changed(self, changes: list[lsp.FileEvent]) -> None:
        for change in changes:
            path = to_fs_path(change.uri)
            if path is None or self.workspace.is_open(path):
                continue  # the overlay wins over the disk
            if change.type == lsp.FileChangeType.Changed:
                self._schedule_all(self.workspace.affected_by(path))
            else:
                # A created or deleted file can change what any `use` resolves to.
                self._schedule_all(self.workspace.open_paths() | self.workspace.imported())

    def shutdown(self) -> None:
        self.shut_down = True
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()
        for task in self._tasks:
            task.cancel()
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)

    # Requests

    async def request(self, function: Callable[..., T], *args: Any) -> T:
        """Run an analysis function in the request pool, apart from validation runs."""
        return await asyncio.get_running_loop().run_in_executor(self._pool("request"), function, *args)

    def uri_for(self, path: str) -> str:
        key = path_key(path)
        if key in self._uris:
            return self._uris[key]
        if path.startswith(UNTITLED_PREFIX):
            return path
        return from_fs_path(str(Path(path).resolve())) or path

    def _pool(self, name: str) -> ThreadPoolExecutor:
        if name not in self._pools:
            self._pools[name] = ThreadPoolExecutor(max_workers=2, thread_name_prefix=f"rf-{name}")
        return self._pools[name]

    # Validation

    def _schedule_all(self, paths: set[str]) -> None:
        for path in sorted(paths):
            self.schedule(path)

    def schedule(self, path: str) -> None:
        """Validate ``path`` once no change came for it in ``DEBOUNCE_SECONDS``."""
        if self.shut_down:
            return
        self.workspace.touch(path)
        self._cancel_timer(path)
        loop = asyncio.get_running_loop()
        self._timers[path_key(path)] = loop.call_later(DEBOUNCE_SECONDS, self._start, path)

    def _cancel_timer(self, path: str) -> None:
        timer = self._timers.pop(path_key(path), None)
        if timer is not None:
            timer.cancel()

    def _start(self, path: str) -> None:
        self._timers.pop(path_key(path), None)
        task = asyncio.ensure_future(self._run(path))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, path: str) -> None:
        workspace = self.workspace
        run = workspace.start_run(path)
        source = workspace.text(path)
        if source is None and not workspace.is_imported(path):
            return  # closed, and no open document imports it
        overlay = workspace.overlay()
        try:
            diagnostics, closure = await asyncio.get_running_loop().run_in_executor(
                self._pool("validate"),
                lambda: _validate_with_closure(_read(path) if source is None else source, path, overlay),
            )
        except (OSError, UnicodeDecodeError):
            # Gone from disk, or unreadable: don't leave its old diagnostics standing.
            if not self.shut_down and workspace.is_current(run):
                self._clear(path)
            return
        except Exception:
            if not self.shut_down:
                _log.exception("validating %s failed", path)
            return
        if self.shut_down or not workspace.is_current(run):
            return  # a newer run is coming (I1)
        if run.version is None and not workspace.is_imported(path):
            return
        imported_before = workspace.imported()
        workspace.record_closure(path, closure)
        self._publish(path, diagnostics, run.version)
        for newly_imported in sorted(workspace.imported() - imported_before):
            self.schedule(newly_imported)
        self._clear_unimported()

    def _publish(self, path: str, diagnostics: list[analysis.Diagnostic], version: int | None) -> None:
        if self.shut_down:
            return
        self.ls.text_document_publish_diagnostics(
            lsp.PublishDiagnosticsParams(
                uri=self.uri_for(path),
                diagnostics=[self._diagnostic(diagnostic) for diagnostic in diagnostics],
                version=version,
            )
        )
        self.workspace.mark_published(path)

    def _clear(self, path: str) -> None:
        self._publish(path, [], None)
        self.workspace.mark_cleared(path)

    def _clear_unimported(self) -> None:
        for path in sorted(self.workspace.to_clear()):
            self._clear(path)

    def _diagnostic(self, diagnostic: analysis.Diagnostic) -> lsp.Diagnostic:
        return lsp.Diagnostic(
            range=_range(diagnostic.range),
            severity=_SEVERITY[diagnostic.severity],
            code=diagnostic.code,
            source=diagnostic.source,
            message=diagnostic.message,
            tags=[_DIAGNOSTIC_TAG[tag] for tag in diagnostic.tags] or None,
            related_information=[
                lsp.DiagnosticRelatedInformation(
                    location=lsp.Location(uri=self.uri_for(info.path), range=_range(info.range)),
                    message=info.message,
                )
                for info in diagnostic.related
            ]
            or None,
        )


def _position(position: analysis.Position) -> lsp.Position:
    return lsp.Position(line=position.line, character=position.character)


def _range(range_: analysis.Range) -> lsp.Range:
    return lsp.Range(start=_position(range_.start), end=_position(range_.end))


def _symbol(symbol: analysis.DocumentSymbol) -> lsp.DocumentSymbol:
    return lsp.DocumentSymbol(
        name=symbol.name,
        kind=lsp.SymbolKind(SYMBOL_KIND_LSP[symbol.kind]),
        detail=symbol.detail or None,
        range=_range(symbol.range),
        selection_range=_range(symbol.selection_range),
        children=[_symbol(child) for child in symbol.children],
    )


server = LanguageServer("resource-flow-server", __version__, protocol_cls=_Protocol)
session = _Session(server)


def _document(ls: LanguageServer, uri: str) -> tuple[str, str, dict[str, str]]:
    """The current text and analysis path of ``uri``, and the open documents as the overlay."""
    return ls.workspace.get_text_document(uri).source, _path_of(uri), session.workspace.overlay()


def _analysis_position(position: lsp.Position) -> analysis.Position:
    return analysis.Position(position.line, position.character)


@server.feature(lsp.INITIALIZE)
def _initialize(ls: LanguageServer, params: lsp.InitializeParams) -> None:
    message = f"resource-flow-server {__version__}"
    ls.window_log_message(lsp.LogMessageParams(type=lsp.MessageType.Info, message=message))


@server.feature(lsp.SHUTDOWN)
def _shutdown(ls: LanguageServer, params: None) -> None:
    session.shutdown()


@server.feature(lsp.TEXT_DOCUMENT_DID_OPEN)
def _did_open(ls: LanguageServer, params: lsp.DidOpenTextDocumentParams) -> None:
    session.opened(params.text_document.uri)


@server.feature(lsp.TEXT_DOCUMENT_DID_CHANGE)
def _did_change(ls: LanguageServer, params: lsp.DidChangeTextDocumentParams) -> None:
    session.changed(params.text_document.uri)


@server.feature(lsp.TEXT_DOCUMENT_DID_CLOSE)
def _did_close(ls: LanguageServer, params: lsp.DidCloseTextDocumentParams) -> None:
    session.closed_document(params.text_document.uri)


@server.feature(lsp.WORKSPACE_DID_CHANGE_WATCHED_FILES)
def _did_change_watched_files(ls: LanguageServer, params: lsp.DidChangeWatchedFilesParams) -> None:
    session.files_changed(params.changes)


@server.feature(lsp.TEXT_DOCUMENT_COMPLETION, lsp.CompletionOptions(trigger_characters=TRIGGER_CHARACTERS))
async def _completion(ls: LanguageServer, params: lsp.CompletionParams) -> lsp.CompletionList:
    source, path, overlay = _document(ls, params.text_document.uri)
    items = await session.request(analysis.complete, source, path, _analysis_position(params.position), overlay)
    return lsp.CompletionList(
        is_incomplete=False,
        items=[
            lsp.CompletionItem(
                label=item.label,
                kind=_COMPLETION_KIND[item.kind],
                detail=item.detail,
                sort_text=f"{index:05d}",  # keep analysis' order (kind, then label)
                text_edit=lsp.TextEdit(range=_range(item.replace_range), new_text=item.insert_text),
            )
            for index, item in enumerate(items)
        ],
    )


@server.feature(lsp.TEXT_DOCUMENT_HOVER)
async def _hover(ls: LanguageServer, params: lsp.HoverParams) -> lsp.Hover | None:
    source, path, overlay = _document(ls, params.text_document.uri)
    result = await session.request(analysis.hover, source, path, _analysis_position(params.position), overlay)
    if result is None:
        return None
    return lsp.Hover(
        contents=lsp.MarkupContent(kind=lsp.MarkupKind.Markdown, value=result.markdown),
        range=_range(result.range),
    )


@server.feature(lsp.TEXT_DOCUMENT_DEFINITION)
async def _definition(ls: LanguageServer, params: lsp.DefinitionParams) -> list[lsp.Location]:
    source, path, overlay = _document(ls, params.text_document.uri)
    locations = await session.request(
        analysis.definition, source, path, _analysis_position(params.position), overlay
    )
    return [lsp.Location(uri=session.uri_for(location.path), range=_range(location.range)) for location in locations]


@server.feature(
    lsp.TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
    lsp.SemanticTokensLegend(token_types=list(LEGEND_TYPES), token_modifiers=list(LEGEND_MODIFIERS)),
)
async def _semantic_tokens(ls: LanguageServer, params: lsp.SemanticTokensParams) -> lsp.SemanticTokens:
    source, path, overlay = _document(ls, params.text_document.uri)
    tokens = await session.request(analysis.semantic_tokens, source, path, overlay)
    return lsp.SemanticTokens(data=encode(tokens))


@server.feature(lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL)
async def _document_symbols(ls: LanguageServer, params: lsp.DocumentSymbolParams) -> list[lsp.DocumentSymbol]:
    source, path, overlay = _document(ls, params.text_document.uri)
    symbols = await session.request(analysis.document_symbols, source, path, overlay)
    return [_symbol(symbol) for symbol in symbols]


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    server.start_io()
