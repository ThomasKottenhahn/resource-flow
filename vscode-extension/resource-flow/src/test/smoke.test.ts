import * as assert from 'assert';
import { spawnSync } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as vscode from 'vscode';
import { State } from 'vscode-languageclient/node';
import type { ResourceFlowApi } from '../extension';

/** The default of `resourceFlow.server.command`, which these tests leave in place. */
const SERVER_COMMAND = 'rflow';
const TIMEOUT_MS = 10_000;

type SmokeMode = 'run' | 'skip' | 'fail';

/**
 * Whether the smoke tests can run here. Without `rflow` on PATH they are skipped,
 * so that `npm test` works without Python, unless `RFLOW_REQUIRED=1` (CI).
 */
function smokeMode(env: NodeJS.ProcessEnv): SmokeMode {
    const { error } = spawnSync(SERVER_COMMAND, ['--help'], { env, stdio: 'ignore', timeout: TIMEOUT_MS });
    // Only a missing command counts. An `rflow` that is there but broken must fail the tests.
    if ((error as NodeJS.ErrnoException | undefined)?.code !== 'ENOENT') {
        return 'run';
    }
    return env.RFLOW_REQUIRED === '1' ? 'fail' : 'skip';
}

const NOT_FOUND_MESSAGE = `'${SERVER_COMMAND}' is not on PATH. Install it with \`pip install -e .\` from the repository root.`;

suite('Smoke availability', function () {
    this.timeout(30_000);

    let emptyDir: string;

    suiteSetup(() => {
        emptyDir = fs.mkdtempSync(path.join(os.tmpdir(), 'resource-flow-no-rflow-'));
    });

    suiteTeardown(() => fs.rmSync(emptyDir, { recursive: true, force: true }));

    const cases: { name: string; required: string | undefined; expected: SmokeMode }[] = [
        { name: 'without RFLOW_REQUIRED it skips', required: undefined, expected: 'skip' },
        { name: 'with RFLOW_REQUIRED=1 it fails', required: '1', expected: 'fail' },
    ];
    for (const { name, required, expected } of cases) {
        test(`T-006: without rflow on PATH, ${name}`, () => {
            assert.strictEqual(smokeMode(envWithPath(emptyDir, required)), expected);
        });
    }
});

// The real extension against the real `rflow lsp`. The tests build on each other in order.
suite('Smoke', function () {
    this.timeout(30_000);

    const errorMessages: string[] = [];
    const originalShowErrorMessage = vscode.window.showErrorMessage;
    let extension: vscode.Extension<ResourceFlowApi>;
    let document: vscode.TextDocument;

    suiteSetup(async function () {
        const mode = smokeMode(process.env);
        if (mode === 'skip') {
            console.log(`Skipping the smoke tests: ${NOT_FOUND_MESSAGE} Set RFLOW_REQUIRED=1 to fail instead.`);
            this.skip();
        }
        assert.strictEqual(mode, 'run', `RFLOW_REQUIRED=1, but ${NOT_FOUND_MESSAGE}`);

        const found = vscode.extensions.all.find(candidate => candidate.packageJSON.name === 'resource-flow');
        assert.ok(found, 'the resource-flow extension is installed');
        extension = found;
        assert.ok(!extension.isActive, 'the extension must not be active before its popups are recorded');

        (vscode.window as any).showErrorMessage = (message: string) => {
            errorMessages.push(message);
            return Promise.resolve(undefined);
        };

        const folder = vscode.workspace.workspaceFolders?.[0];
        assert.ok(folder, 'the fixtures folder is open');
        document = await vscode.workspace.openTextDocument(vscode.Uri.joinPath(folder.uri, 'smoke.rf'));
        await vscode.window.showTextDocument(document);
    });

    suiteTeardown(() => {
        (vscode.window as any).showErrorMessage = originalShowErrorMessage;
    });

    test('T-001: the server publishes time-on-resource at the tag', async () => {
        const diagnostic = await waitFor(
            () => vscode.languages.getDiagnostics(document.uri).find(d => d.code === 'time-on-resource'),
            () => `a time-on-resource diagnostic; popups: ${JSON.stringify(errorMessages)}`);

        assert.deepStrictEqual(plainRange(diagnostic.range), plainRange(rangeOf('time: 2 min')));
    });

    test('T-002: the server provides semantic tokens', async () => {
        const tokens = await vscode.commands.executeCommand<vscode.SemanticTokens>(
            'vscode.provideDocumentSemanticTokens', document.uri);

        assert.ok(tokens && tokens.data.length > 0, 'semantic token data');
    });

    test('T-003: completion inside a tag list offers cost:', async () => {
        const insideBracket = rangeOf('[').end;

        const list = await vscode.commands.executeCommand<vscode.CompletionList>(
            'vscode.executeCompletionItemProvider', document.uri, insideBracket);

        const labels = list.items.map(item => typeof item.label === 'string' ? item.label : item.label.label);
        assert.ok(labels.includes('cost:'), JSON.stringify(labels));
    });

    test('T-004: the outline contains the process label', async () => {
        const symbols = await vscode.commands.executeCommand<vscode.DocumentSymbol[]>(
            'vscode.executeDocumentSymbolProvider', document.uri);

        const names = symbols.map(symbol => symbol.name);
        assert.ok(names.includes('mix'), JSON.stringify(names));
    });

    test('T-005: none of this showed an error popup', () => {
        assert.deepStrictEqual(errorMessages, []);
        assert.strictEqual(extension.exports.clientState(), State.Running);
    });

    /** The range of the first occurrence of `text` in the fixture. */
    function rangeOf(text: string): vscode.Range {
        const start = document.getText().indexOf(text);
        assert.ok(start >= 0, `${text} is in the fixture`);
        return new vscode.Range(document.positionAt(start), document.positionAt(start + text.length));
    }
});

/** This process's environment, with `directory` as its whole PATH. */
function envWithPath(directory: string, required: string | undefined): NodeJS.ProcessEnv {
    // Windows spells it `Path`, and a copy of `process.env` is case-sensitive.
    const entries = Object.entries(process.env)
        .filter(([key]) => key.toUpperCase() !== 'PATH' && key !== 'RFLOW_REQUIRED');
    return { ...Object.fromEntries(entries), PATH: directory, RFLOW_REQUIRED: required };
}

function plainRange({ start, end }: vscode.Range): number[] {
    return [start.line, start.character, end.line, end.character];
}

async function waitFor<T>(probe: () => T | undefined, what: () => string): Promise<T> {
    const deadline = Date.now() + TIMEOUT_MS;
    for (;;) {
        const result = probe();
        if (result !== undefined) {
            return result;
        }
        assert.ok(Date.now() < deadline, `timed out waiting for ${what()}`);
        await new Promise(resolve => setTimeout(resolve, 25));
    }
}
