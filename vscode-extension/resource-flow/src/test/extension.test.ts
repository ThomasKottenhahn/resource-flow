import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as vscode from 'vscode';
import { State } from 'vscode-languageclient/node';
import type { ResourceFlowApi } from '../extension';

const MISSING_COMMAND = 'rflow-does-not-exist';
const OLD_RFLOW_ERROR = "Error: [Errno 2] No such file or directory: 'lsp'";

/**
 * A scripted language server, run as `node <script> <mode> <log>`. It logs each
 * spawn and each message it receives. Modes:
 * - `ok` behaves
 * - `crash` exits once a document is open
 * - `crash-then-fail` does that once, then exits during startup
 * - `init-error` rejects `initialize`
 * - `hang` never answers
 */
const FAKE_SERVER = String.raw`
const fs = require('fs');
const [mode, log] = process.argv.slice(2);
const note = line => fs.appendFileSync(log, line + '\n');
const restarted = fs.existsSync(log);
note('spawn ' + process.pid);
if (mode === 'crash-then-fail' && restarted) {
    process.stderr.write('broken after restart\n');
    process.exit(1);
}
const send = message => {
    const body = JSON.stringify({ jsonrpc: '2.0', ...message });
    process.stdout.write('Content-Length: ' + Buffer.byteLength(body) + '\r\n\r\n' + body);
};
let buffer = Buffer.alloc(0);
process.stdin.on('data', chunk => {
    buffer = Buffer.concat([buffer, chunk]);
    for (;;) {
        const header = buffer.indexOf('\r\n\r\n');
        if (header < 0) return;
        const length = Number(/Content-Length: (\d+)/.exec(buffer.subarray(0, header).toString())[1]);
        const end = header + 4 + length;
        if (buffer.length < end) return;
        const message = JSON.parse(buffer.subarray(header + 4, end).toString());
        buffer = buffer.subarray(end);
        handle(message);
    }
});
function handle({ id, method }) {
    note('recv ' + method);
    if (mode === 'hang') return;
    if (method === 'initialize') {
        if (mode === 'init-error') send({ id, error: { code: -32603, message: 'init exploded' } });
        else send({ id, result: { capabilities: { textDocumentSync: 1 } } });
    } else if (method === 'shutdown') {
        send({ id, result: null });
    } else if (method === 'exit') {
        process.exit(0);
    } else if (method === 'textDocument/didOpen' && mode.startsWith('crash')) {
        setTimeout(() => process.exit(1), 200);
    }
}
`;

interface Notification {
    message: string;
    actions: unknown[];
}

// These tests share one extension instance and build on each other in order.
suite('Extension', function () {
    this.timeout(30_000);

    const notifications: Notification[] = [];
    const logLines: { channel: string; line: string }[] = [];
    const shownChannels: string[] = [];
    const originalShowErrorMessage = vscode.window.showErrorMessage;
    const originalCreateOutputChannel = vscode.window.createOutputChannel;
    /** The button the stubbed notification "clicks". */
    let choice: string | undefined;
    let fakeServerRuns = 0;
    let tempDir: string;
    let extension: vscode.Extension<ResourceFlowApi>;
    let document: vscode.TextDocument;

    suiteSetup(async () => {
        const found = vscode.extensions.all.find(candidate => candidate.packageJSON.name === 'resource-flow');
        assert.ok(found, 'the resource-flow extension is installed');
        extension = found;
        assert.ok(!extension.isActive, 'the extension must not be active before its settings are prepared');

        tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'resource-flow-test-'));
        await setServerSetting('args', undefined);
        await setServerSetting('command', MISSING_COMMAND);

        const window = vscode.window as any;
        window.showErrorMessage = (message: string, ...actions: unknown[]) => {
            notifications.push({ message, actions });
            return Promise.resolve(choice);
        };
        window.createOutputChannel = (name: string, options: { log: true }) => {
            const channel = originalCreateOutputChannel(name, options);
            // The real channel is read-only, so the recording methods go on a child object.
            return Object.create(channel, {
                info: {
                    value: (line: string) => {
                        logLines.push({ channel: name, line });
                        channel.info(line);
                    },
                },
                show: { value: () => shownChannels.push(name) },
            });
        };
    });

    suiteTeardown(async () => {
        const window = vscode.window as any;
        window.showErrorMessage = originalShowErrorMessage;
        window.createOutputChannel = originalCreateOutputChannel;
        await setServerSetting('command', undefined);
        await setServerSetting('args', undefined);
        fs.rmSync(tempDir, { recursive: true, force: true });
    });

    test('T-007: the manifest declares the version and settings', () => {
        const manifest = JSON.parse(fs.readFileSync(path.join(extension.extensionPath, 'package.json'), 'utf8'));
        const properties = manifest.contributes.configuration.properties;

        assert.strictEqual(manifest.version, '0.1.0');
        assert.strictEqual(manifest.contributes.configuration.title, 'Resource Flow');
        assert.deepStrictEqual(Object.keys(properties).sort(), [
            'resourceFlow.server.args',
            'resourceFlow.server.command',
            'resourceFlow.trace.server',
        ]);
        const command = properties['resourceFlow.server.command'];
        assert.deepStrictEqual(
            [command.type, command.default, command.scope],
            ['string', 'rflow', 'machine-overridable']);
        const args = properties['resourceFlow.server.args'];
        assert.deepStrictEqual([args.type, args.items.type, args.default], ['array', 'string', ['lsp']]);
        const trace = properties['resourceFlow.trace.server'];
        assert.deepStrictEqual([trace.enum, trace.default], [['off', 'messages', 'verbose'], 'off']);
    });

    test('T-008: opening a .rf document activates the extension and logs its version', async () => {
        const file = path.join(tempDir, 'recipe.rf');
        fs.writeFileSync(file, '-- a recipe\nmake 1 bread;\n');

        document = await vscode.workspace.openTextDocument(file);

        await waitFor(() => extension.isActive, 'activation');
        await waitFor(() => logLines.length > 0, 'a log line');
        assert.deepStrictEqual(logLines[0], { channel: 'Resource Flow', line: 'resource-flow extension 0.1.0' });
    });

    test('T-009: a missing server shows one notification with both actions', async () => {
        await waitFor(() => notifications.length > 0, 'the notification');

        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        const [{ message, actions }] = notifications;
        assert.match(message, /^Resource Flow language server could not start: /);
        assert.ok(message.includes(MISSING_COMMAND), message);
        assert.ok(message.endsWith("Is 'rflow' installed?"), message);
        assert.deepStrictEqual(actions, ['Open settings', 'Show log']);
    });

    test('T-010: a start failure is not retried', async () => {
        await delay(2000);

        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        assert.strictEqual(extension.exports.clientState(), State.StartFailed);
    });

    test('T-011: highlighting does not depend on the server', async () => {
        assert.strictEqual(document.languageId, 'resource-flow');
        assert.ok((await vscode.languages.getLanguages()).includes('resource-flow'));
        const grammar = extension.packageJSON.contributes.grammars
            .find((candidate: { language: string }) => candidate.language === 'resource-flow');
        const content = JSON.parse(fs.readFileSync(path.join(extension.extensionPath, grammar.path), 'utf8'));
        assert.strictEqual(content.scopeName, grammar.scopeName);
    });

    test('T-012: changing the server setting starts it again', async () => {
        notifications.length = 0;

        await setServerSetting('command', 'rflow-still-missing');

        await waitFor(() => notifications.length > 0, 'a second notification');
        await delay(500);
        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        assert.ok(notifications[0].message.includes('rflow-still-missing'), notifications[0].message);
    });

    test('T-013: untitled documents match the document selector', async () => {
        const untitled = await vscode.workspace.openTextDocument({ language: 'resource-flow' });

        assert.strictEqual(untitled.uri.scheme, 'untitled');
        assert.ok(vscode.languages.match([...extension.exports.documentSelector], untitled) > 0);
    });

    test('T-014: an rflow without `lsp` is a start failure that shows its stderr', async () => {
        const script = path.join(tempDir, 'old-rflow.js');
        fs.writeFileSync(script,
            `process.stderr.write(${JSON.stringify(OLD_RFLOW_ERROR + '\nsecond line\n')});\nprocess.exit(1);\n`);
        // Each setting change restarts the client, so let the first one finish.
        notifications.length = 0;
        await setServerSetting('args', [script]);
        await waitFor(() => notifications.length > 0, 'the notification for the new args');
        notifications.length = 0;

        await setServerSetting('command', 'node');

        await waitFor(() => notifications.length > 0, 'the notification');
        await delay(2000);
        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        const { message } = notifications[0];
        assert.match(message, /^Resource Flow language server could not start: /);
        assert.ok(message.includes(OLD_RFLOW_ERROR), message);
        assert.ok(!message.includes('second line'), message);
        assert.strictEqual(extension.exports.clientState(), State.StartFailed);
    });

    // Beyond the test plan: the lifecycle of a server that gets further than startup.
    // These rely on `command` still being `node` after T-014.

    /** Restarts the client against the fake server and returns a reader of its log. */
    async function startFakeServer(mode: string): Promise<() => string[]> {
        const script = path.join(tempDir, 'fake-server.js');
        const log = path.join(tempDir, `fake-server-${++fakeServerRuns}.log`);
        fs.writeFileSync(script, FAKE_SERVER);
        // On start the client only sends `didOpen` for documents shown in a tab.
        await vscode.window.showTextDocument(document);
        notifications.length = 0;
        await setServerSetting('args', [script, mode, log]);
        return () => fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n') : [];
    }

    for (const run of ['a crashing server', 'a setting change resets the crash count, so it']) {
        test(`${run} is restarted twice, then given up with one notification`, async () => {
            const log = await startFakeServer('crash');

            await waitFor(() => notifications.length > 0, 'the crash notification');
            await delay(1000);

            assert.strictEqual(spawns(log()).length, 3, log().join('\n'));
            assert.strictEqual(count(log(), 'recv textDocument/didOpen') >= 3, true, 'documents are re-opened');
            assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
            assert.strictEqual(notifications[0].message,
                'Resource Flow language server crashed 3 times within 3 minutes and will not be restarted.');
            assert.deepStrictEqual(notifications[0].actions, ['Open settings', 'Show log']);
            assert.strictEqual(extension.exports.clientState(), State.Stopped);
        });
    }

    test('a restart that fails to start is one start failure', async () => {
        const log = await startFakeServer('crash-then-fail');

        await waitFor(() => notifications.length > 0, 'the notification');
        await delay(1000);

        assert.strictEqual(spawns(log()).length, 2, log().join('\n'));
        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        assert.match(notifications[0].message, /could not start: .*broken after restart/);
    });

    test('a rejected `initialize` is one start failure and ends the server', async () => {
        const log = await startFakeServer('init-error');

        await waitFor(() => notifications.length > 0, 'the notification');
        await waitFor(() => !isAlive(spawns(log())[0]), 'the server to be killed');

        assert.strictEqual(spawns(log()).length, 1, log().join('\n'));
        assert.strictEqual(notifications.length, 1, JSON.stringify(notifications));
        assert.match(notifications[0].message, /could not start: init exploded\./);
    });

    test('a hung server is killed silently when a setting changes', async () => {
        const hung = await startFakeServer('hang');
        await waitFor(() => hung().includes('recv initialize'), 'the hung server');

        const next = await startFakeServer('ok');

        await waitFor(() => next().includes('recv textDocument/didOpen'), 'the next server');
        await waitFor(() => !isAlive(spawns(hung())[0]), 'the hung server to die');
        assert.strictEqual(notifications.length, 0, JSON.stringify(notifications));
        assert.strictEqual(extension.exports.clientState(), State.Running);
    });

    test('a running server is shut down when a setting changes', async () => {
        const old = await startFakeServer('ok');
        await waitFor(() => old().includes('recv textDocument/didOpen'), 'the old server');

        const next = await startFakeServer('ok');

        await waitFor(() => next().includes('recv textDocument/didOpen'), 'the next server');
        assert.ok(old().includes('recv shutdown'), old().join('\n'));
        await waitFor(() => !isAlive(spawns(old())[0]), 'the old server to exit');
        assert.strictEqual(notifications.length, 0, JSON.stringify(notifications));
    });

    test('"Open settings" opens the server settings', async () => {
        const originalExecuteCommand = vscode.commands.executeCommand;
        const executed: unknown[][] = [];
        const commands = vscode.commands as any;
        commands.executeCommand = (...args: unknown[]) => {
            executed.push(args);
            return Promise.resolve(undefined);
        };
        try {
            choice = 'Open settings';
            await startFakeServer('init-error');

            await waitFor(() => executed.length > 0, 'the command');

            assert.deepStrictEqual(executed, [['workbench.action.openSettings', 'resourceFlow.server']]);
        } finally {
            choice = undefined;
            commands.executeCommand = originalExecuteCommand;
        }
    });

    test('"Show log" shows the output channel', async () => {
        try {
            shownChannels.length = 0;
            choice = 'Show log';
            await startFakeServer('init-error');

            await waitFor(() => shownChannels.length > 0, 'the channel');

            assert.deepStrictEqual(shownChannels, ['Resource Flow']);
        } finally {
            choice = undefined;
        }
    });
});

/** The process ids the fake server logged, one per spawn. */
function spawns(log: string[]): number[] {
    return log.filter(line => line.startsWith('spawn ')).map(line => Number(line.slice('spawn '.length)));
}

function count(log: string[], line: string): number {
    return log.filter(candidate => candidate === line).length;
}

function isAlive(pid: number): boolean {
    try {
        process.kill(pid, 0);
        return true;
    } catch {
        return false;
    }
}

function setServerSetting(key: 'command' | 'args', value: unknown): Thenable<void> {
    return vscode.workspace.getConfiguration('resourceFlow.server')
        .update(key, value, vscode.ConfigurationTarget.Global);
}

async function waitFor(condition: () => boolean, what: string, timeoutMs = 10_000): Promise<void> {
    const deadline = Date.now() + timeoutMs;
    while (!condition()) {
        assert.ok(Date.now() < deadline, `timed out waiting for ${what}`);
        await delay(25);
    }
}

function delay(ms: number): Promise<void> {
    return new Promise(resolve => setTimeout(resolve, ms));
}
