"""End-to-end tests of ``rflow lsp`` over stdio with pytest-lsp (ticket 17, T-008 to T-022).

Most tests start ``tests/fixtures/lsp/server/launch.py``, the real server with test
hooks (a run log, a slow validate, an injected analysis fault). Each test works on
its own copy of the fixture tree, so writing to disk is safe.
"""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from lsprotocol import types as lsp
from pygls.protocol import default_converter
from pygls.uris import from_fs_path
from pytest_lsp import ClientServerConfig, LanguageClient, client_capabilities
from pytest_lsp.client import DEFAULT_CLIENT_FEATURES, register_lsp_features

from resource_flow.analysis import semantic_tokens
from resource_flow.analysis.tokens import LEGEND_MODIFIERS, LEGEND_TYPES, encode
from resource_flow.lsp.server import DEBOUNCE_SECONDS, __version__
from resource_flow.parser import file_key

FIXTURES = Path(__file__).parent / "fixtures" / "lsp" / "server"
LAUNCH = [sys.executable, str(FIXTURES / "launch.py")]
REPO = Path(__file__).resolve().parents[1]

VALID_LIDL = "def 1 kg carrots;\n"
LIDL_WITHOUT_CARROTS = "def 1 kg potatoes;\n"
LIDL_WITH_ERROR = "def 1 kg carrots [time: 2 min];\n"
TIME_ON_RESOURCE = "def 1 x;\np: 1 x -> 1 y [time: 2 min];\nmake 1 y;\n"
VALID = "def 1 x;\np: 1 x -> 1 y;\nmake 1 y;\n"


# Helpers


def _recording_client() -> LanguageClient:
    """A pytest-lsp client that also keeps every publishDiagnostics, with its arrival time."""
    client = LanguageClient(converter_factory=default_converter)
    client.published = []

    def publish(ls: LanguageClient, params: lsp.PublishDiagnosticsParams) -> None:
        ls.published.append((time.time(), params))
        ls.diagnostics[params.uri] = params.diagnostics

    register_lsp_features(client, {**DEFAULT_CLIENT_FEATURES, lsp.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS: publish})
    return client


@contextlib.asynccontextmanager
async def _session(command=LAUNCH, **env: str):
    config = ClientServerConfig(
        server_command=command, server_env={**os.environ, **env}, client_factory=_recording_client
    )
    client = await config.start()
    client.initialize_result = await client.initialize_session(
        lsp.InitializeParams(capabilities=client_capabilities("visual-studio-code"))
    )
    try:
        yield client
    finally:
        process = _server_process(client)
        if process is not None and process.returncode is None:
            await asyncio.wait_for(client.shutdown_session(), 10)
        await client.stop()


def _server_process(client: LanguageClient) -> asyncio.subprocess.Process | None:
    """The server's process. pytest-lsp has no public accessor, so this is the one place that reaches in."""
    return client._server


def _uri(path: Path) -> str:
    return from_fs_path(str(path.resolve()))


def _open(client: LanguageClient, path: Path, text: str | None = None, uri: str | None = None) -> str:
    uri = uri or _uri(path)
    text = path.read_text(encoding="utf-8") if text is None else text
    client.text_document_did_open(
        lsp.DidOpenTextDocumentParams(
            text_document=lsp.TextDocumentItem(uri=uri, language_id="resource-flow", version=1, text=text)
        )
    )
    return uri


def _change(client: LanguageClient, uri: str, text: str, version: int) -> None:
    client.text_document_did_change(
        lsp.DidChangeTextDocumentParams(
            text_document=lsp.VersionedTextDocumentIdentifier(uri=uri, version=version),
            content_changes=[lsp.TextDocumentContentChangeWholeDocument(text=text)],
        )
    )


def _close(client: LanguageClient, uri: str) -> None:
    client.text_document_did_close(
        lsp.DidCloseTextDocumentParams(text_document=lsp.TextDocumentIdentifier(uri=uri))
    )


def _publishes(client: LanguageClient, uri: str, since: float = 0.0) -> list[lsp.PublishDiagnosticsParams]:
    return [params for at, params in client.published if params.uri == uri and at >= since]


async def _wait_for(condition, timeout: float = 10.0):
    """Poll ``condition`` until it returns something truthy, and return that."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := condition():
            return result
        await asyncio.sleep(0.02)
    raise AssertionError("timed out waiting for the server")


async def _wait_for_publish(
    client: LanguageClient, uri: str, *, since: float = 0.0, version=None, codes=None, any_of=None
):
    """The first publish for ``uri`` after ``since`` that matches every filter given.

    ``version``: the document version. ``codes``: exactly these diagnostic codes.
    ``any_of``: at least one of these codes.
    """

    def matching():
        for params in _publishes(client, uri, since):
            found = [d.code for d in params.diagnostics]
            if version is not None and params.version != version:
                continue
            if codes is not None and sorted(found) != sorted(codes):
                continue
            if any_of is not None and not set(any_of) & set(found):
                continue
            return params
        return None

    return await _wait_for(matching)


def _runs(log: Path, path: Path) -> list[dict]:
    if not log.exists():
        return []
    runs = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [run for run in runs if file_key(run["path"]) == file_key(path)]


@pytest.fixture
def tree(tmp_path) -> dict[str, Path]:
    """A private copy of the fixture tree: soup.rf, which imports shops/lidl.rf."""
    shutil.copytree(FIXTURES, tmp_path / "tree", ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    root = tmp_path / "tree"
    return {"root": root, "soup": root / "soup.rf", "lidl": root / "shops" / "lidl.rf"}


# Startup and CLI


def _rflow_command(*args: str) -> list[str]:
    """``rflow`` as installed for the interpreter running the tests, not whichever is first on PATH."""
    scripts = Path(sys.executable).parent
    rflow = shutil.which("rflow", path=os.pathsep.join([str(scripts), str(scripts / "Scripts")]))
    return [rflow, *args] if rflow else [sys.executable, "-m", "resource_flow.cli", *args]


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [["lsp"], ["lsp", "--stdio"]], ids=["T-008", "T-008-extra-stdio"])
async def test_t008_rflow_lsp_starts_and_advertises_capabilities(args):
    async with _session(_rflow_command(*args)) as client:
        capabilities = client.initialize_result.capabilities

        sync = capabilities.text_document_sync
        assert getattr(sync, "change", sync) == lsp.TextDocumentSyncKind.Incremental
        assert list(capabilities.completion_provider.trigger_characters) == ["[", "?", ":", ","]
        assert capabilities.hover_provider
        assert capabilities.definition_provider
        assert capabilities.document_symbol_provider
        tokens = capabilities.semantic_tokens_provider
        assert list(tokens.legend.token_types) == list(LEGEND_TYPES)
        assert list(tokens.legend.token_modifiers) == list(LEGEND_MODIFIERS)
        assert tokens.full and not tokens.range
        assert capabilities.position_encoding in (None, lsp.PositionEncodingKind.Utf16)

        await _wait_for(lambda: client.log_messages)
        assert any(m.message == f"resource-flow-server {__version__}" for m in client.log_messages)


def test_t009_cli_without_lsp_argument_is_unaffected(tmp_path):
    tea = subprocess.run(
        _rflow_command(str(REPO / "examples" / "01_tea_brewing.rf")),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert tea.returncode == 0, tea.stderr
    assert "Solving Recipe" in tea.stdout

    (tmp_path / "lsp").write_text(VALID, encoding="utf-8")
    named_lsp = subprocess.run(
        _rflow_command("./lsp"), capture_output=True, text=True, encoding="utf-8", cwd=tmp_path, timeout=120
    )
    assert named_lsp.returncode == 0, named_lsp.stderr
    assert "Solving Recipe" in named_lsp.stdout

    extra = subprocess.run(
        _rflow_command("lsp", "extra"), capture_output=True, text=True, encoding="utf-8", timeout=120
    )
    assert extra.returncode == 2  # argparse, not the server: only `lsp` (and `lsp --stdio`) start it
    assert "unrecognized arguments: extra" in extra.stderr


# Diagnostics


@pytest.mark.asyncio
async def test_t010_did_open_publishes_diagnostics(tmp_path):
    path = tmp_path / "bad.rf"
    path.write_text(TIME_ON_RESOURCE, encoding="utf-8")
    async with _session() as client:
        uri = _open(client, path)

        params = await _wait_for_publish(client, uri)

        assert params.version == 1
        assert [(d.code, d.severity) for d in params.diagnostics] == [
            ("time-on-resource", lsp.DiagnosticSeverity.Error)
        ]
        assert params.diagnostics[0].range == lsp.Range(
            start=lsp.Position(line=1, character=15), end=lsp.Position(line=1, character=26)
        )
        assert params.diagnostics[0].source == "resource-flow"


@pytest.mark.asyncio
async def test_t011_did_change_to_valid_text_clears_diagnostics(tmp_path):
    path = tmp_path / "bad.rf"
    path.write_text(TIME_ON_RESOURCE, encoding="utf-8")
    async with _session() as client:
        uri = _open(client, path)
        await _wait_for_publish(client, uri, codes=["time-on-resource"])

        _change(client, uri, VALID, 2)

        params = await _wait_for_publish(client, uri, version=2)
        assert not params.diagnostics


@pytest.mark.asyncio
async def test_t012_fast_typing_starts_one_run_after_the_debounce(tree, tmp_path):
    log = tmp_path / "runs.jsonl"
    async with _session(RF_LSP_TEST_RUN_LOG=str(log)) as client:
        uri = _open(client, tree["soup"])
        await _wait_for_publish(client, uri, version=1)
        runs_before = len(_runs(log, tree["soup"]))

        text = tree["soup"].read_text(encoding="utf-8")
        first_change = time.time()
        for version in range(2, 12):
            if version > 2:
                await asyncio.sleep(0.005)  # about 15 ms on Windows
            _change(client, uri, text + "-- typing" + "." * version + "\n", version)
        last_change = time.time()
        assert last_change - first_change < 0.2  # 10 changes within 200 ms

        await _wait_for_publish(client, uri, version=11)
        await asyncio.sleep(0.5)  # a second run would have started by now
        runs = _runs(log, tree["soup"])[runs_before:]

        assert len(runs) == 1
        assert runs[0]["text"].endswith("." * 11 + "\n")
        assert DEBOUNCE_SECONDS - 0.05 <= runs[0]["start"] - last_change < DEBOUNCE_SECONDS + 0.25


@pytest.mark.asyncio
async def test_t013_result_of_a_superseded_run_is_dropped(tree, tmp_path):
    log = tmp_path / "runs.jsonl"
    async with _session(RF_LSP_TEST_RUN_LOG=str(log), RF_LSP_TEST_VALIDATE_DELAY="0.8") as client:
        soup = tree["soup"].read_text(encoding="utf-8")
        uri = _open(client, tree["soup"])
        await _wait_for_publish(client, uri, version=1)

        _change(client, uri, soup + "def 1 kg salt [time: 1 min];\n", 2)
        await _wait_for(lambda: any("salt" in run["text"] for run in _runs(log, tree["soup"])))  # v2 is running
        _change(client, uri, soup + "def 1 kg pepper;\n", 3)

        await _wait_for_publish(client, uri, version=3)
        await asyncio.sleep(1.2)  # v2's run has finished by now

        assert [p.version for p in _publishes(client, uri) if p.version != 1] == [3]


@pytest.mark.asyncio
async def test_t014_unsaved_change_in_import_revalidates_dependents(tree):
    async with _session() as client:
        soup_uri = _open(client, tree["soup"])
        lidl_uri = _open(client, tree["lidl"])
        await _wait_for_publish(client, soup_uri, codes=[])
        await _wait_for_publish(client, lidl_uri, codes=[])

        _change(client, lidl_uri, LIDL_WITHOUT_CARROTS, 2)  # not saved: the disk still has the def

        params = await _wait_for_publish(client, soup_uri, any_of=["import-has-errors", "resource-no-source"])
        assert params.version == 1  # soup itself did not change
        assert tree["lidl"].read_text(encoding="utf-8") == VALID_LIDL


@pytest.mark.asyncio
async def test_t005_closed_file_still_imported_is_revalidated_from_disk(tree):
    tree["lidl"].write_text(LIDL_WITH_ERROR, encoding="utf-8")
    async with _session() as client:
        soup_uri = _open(client, tree["soup"])
        lidl_uri = _open(client, tree["lidl"], text=VALID_LIDL)  # fixed, but not saved
        await _wait_for_publish(client, soup_uri, version=1)  # so the server knows soup imports lidl
        await _wait_for_publish(client, lidl_uri, version=1, codes=[])
        closed_at = time.time()

        _close(client, lidl_uri)

        params = await _wait_for_publish(client, lidl_uri, since=closed_at, codes=["time-on-resource"])
        assert params.version is None  # the disk's text, not the closed buffer's
        assert all(p.diagnostics for p in _publishes(client, lidl_uri, closed_at))  # never cleared


@pytest.mark.asyncio
async def test_t015_imported_files_get_their_own_diagnostics(tree):
    tree["lidl"].write_text(LIDL_WITH_ERROR, encoding="utf-8")
    async with _session() as client:
        soup_uri = _open(client, tree["soup"])

        lidl = await _wait_for_publish(client, _uri(tree["lidl"]), codes=["time-on-resource"])
        soup = await _wait_for_publish(client, soup_uri, codes=["import-has-errors"])

        assert lidl.version is None  # read from disk, not an open document
        related = soup.diagnostics[0].related_information
        assert [info.location.uri for info in related] == [_uri(tree["lidl"])]


@pytest.mark.asyncio
async def test_t016_closing_the_importer_clears_imported_diagnostics(tree):
    tree["lidl"].write_text(LIDL_WITH_ERROR, encoding="utf-8")
    async with _session() as client:
        soup_uri = _open(client, tree["soup"])
        lidl_uri = _uri(tree["lidl"])
        await _wait_for_publish(client, lidl_uri, codes=["time-on-resource"])
        closed_at = time.time()

        _close(client, soup_uri)

        await _wait_for_publish(client, lidl_uri, since=closed_at, codes=[])
        await _wait_for_publish(client, soup_uri, since=closed_at, codes=[])
        await asyncio.sleep(0.5)
        assert not client.diagnostics[lidl_uri]  # and nothing published it again


@pytest.mark.asyncio
async def test_t017_watched_file_change_revalidates_importers(tree):
    async with _session() as client:
        soup_uri = _open(client, tree["soup"])
        await _wait_for_publish(client, soup_uri, codes=[])
        changed_at = time.time()

        tree["lidl"].write_text(LIDL_WITHOUT_CARROTS, encoding="utf-8")  # e.g. a git checkout
        client.workspace_did_change_watched_files(
            lsp.DidChangeWatchedFilesParams(
                changes=[lsp.FileEvent(uri=_uri(tree["lidl"]), type=lsp.FileChangeType.Changed)]
            )
        )

        params = await _wait_for_publish(client, soup_uri, since=changed_at, any_of=["resource-no-source"])
        assert params.version == 1


# Requests


@pytest.mark.asyncio
async def test_t018_every_request_handler_round_trips(tree):
    async with _session() as client:
        soup = tree["soup"].read_text(encoding="utf-8")
        uri = _open(client, tree["soup"])
        document = lsp.TextDocumentIdentifier(uri=uri)
        carrots = lsp.Position(line=2, character=12)  # chop: 1 kg car|rots

        hover = await client.text_document_hover_async(lsp.HoverParams(text_document=document, position=carrots))
        assert hover.contents.kind == lsp.MarkupKind.Markdown
        assert "carrots" in hover.contents.value

        definition = await client.text_document_definition_async(
            lsp.DefinitionParams(text_document=document, position=carrots)
        )
        assert [location.uri for location in definition] == [_uri(tree["lidl"])]

        tokens = await client.text_document_semantic_tokens_full_async(
            lsp.SemanticTokensParams(text_document=document)
        )
        assert tokens.data and all(isinstance(value, int) for value in tokens.data)
        assert list(tokens.data) == encode(semantic_tokens(soup, str(tree["soup"])))  # delta-encoded, as `encode`

        symbols = await client.text_document_document_symbol_async(
            lsp.DocumentSymbolParams(text_document=document)
        )
        assert symbols and all(isinstance(symbol, lsp.DocumentSymbol) for symbol in symbols)
        assert {symbol.kind for symbol in symbols} >= {lsp.SymbolKind.Package, lsp.SymbolKind.Function}

        typed = soup + "def 1 a ["
        _change(client, uri, typed, 2)
        completion = await client.text_document_completion_async(
            lsp.CompletionParams(
                text_document=document, position=lsp.Position(line=typed.count("\n"), character=len("def 1 a ["))
            )
        )
        assert completion.items
        assert {item.kind for item in completion.items} == {lsp.CompletionItemKind.Property}  # tags
        assert all(isinstance(item.text_edit, lsp.TextEdit) for item in completion.items)


@pytest.mark.asyncio
async def test_t019_completion_does_not_wait_for_validation(tree, tmp_path):
    log = tmp_path / "runs.jsonl"
    async with _session(RF_LSP_TEST_RUN_LOG=str(log), RF_LSP_TEST_VALIDATE_DELAY="3") as client:
        uri = _open(client, tree["soup"])
        await _wait_for(lambda: _runs(log, tree["soup"]))  # validation is in flight

        asked = time.monotonic()
        completion = await client.text_document_completion_async(
            lsp.CompletionParams(
                text_document=lsp.TextDocumentIdentifier(uri=uri), position=lsp.Position(line=0, character=0)
            )
        )

        assert time.monotonic() - asked < 2.0
        assert completion.items
        assert _publishes(client, uri) == []  # the validation has not finished


@pytest.mark.asyncio
async def test_t020_internal_error_is_published_and_server_survives(tree, capfd):
    async with _session(RF_LSP_TEST_ANALYSIS_RAISES="1") as client:
        uri = _open(client, tree["soup"])

        params = await _wait_for_publish(client, uri, codes=["internal-error"])
        assert "RuntimeError" in params.diagnostics[0].message
        server_log = []  # the server's stderr, which pytest-lsp forwards to ours

        def logged_fault() -> bool:
            server_log.append(capfd.readouterr().err)
            return "RuntimeError: injected fault" in "".join(server_log)

        await _wait_for(logged_fault)
        assert "Traceback (most recent call last)" in "".join(server_log)

        document = lsp.TextDocumentIdentifier(uri=uri)
        position = lsp.Position(line=2, character=12)
        hover = await client.text_document_hover_async(lsp.HoverParams(text_document=document, position=position))
        assert hover is None
        completion = await client.text_document_completion_async(
            lsp.CompletionParams(text_document=document, position=position)
        )
        assert not completion.items
        _change(client, uri, "def 1 x;\n", 2)
        await _wait_for_publish(client, uri, version=2, codes=["internal-error"])


@pytest.mark.asyncio
async def test_t021_untitled_document_reports_relative_import(tmp_path):
    async with _session() as client:
        uri = _open(client, tmp_path / "unused", text="use ./x;\n", uri="untitled:Untitled-1")

        params = await _wait_for_publish(client, uri, codes=["import-not-found"])

        assert params.diagnostics[0].message.endswith("save the file to resolve relative imports)")


@pytest.mark.asyncio
async def test_t022_nothing_is_published_after_shutdown(tree, tmp_path):
    log = tmp_path / "runs.jsonl"
    async with _session(RF_LSP_TEST_RUN_LOG=str(log)) as client:
        opened = time.time()
        _open(client, tree["soup"])

        await client.shutdown_async(None)
        shut_down = time.time()
        assert shut_down - opened < DEBOUNCE_SECONDS  # so its validation was still pending
        await asyncio.sleep(0.6)

        assert [params for at, params in client.published if at >= shut_down] == []
        assert _runs(log, tree["soup"]) == []  # the pending run was cancelled, not just left unpublished
        client.exit(None)
        assert await asyncio.wait_for(_server_process(client).wait(), 10) == 0
