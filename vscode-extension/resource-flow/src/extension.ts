import * as readline from 'readline';
import type { Readable } from 'stream';
import * as vscode from 'vscode';
import {
    CloseAction,
    ErrorAction,
    LanguageClient,
    LanguageClientOptions,
    MessageTransports,
    ServerOptions,
    State
} from 'vscode-languageclient/node';
import { CRASH_WINDOW_MS, CrashDecision, CrashPolicy, MAX_CRASHES } from './crashPolicy';

/** What `activate` exports. */
export interface ResourceFlowApi {
    clientState(): State;
    readonly documentSelector: readonly { scheme: string; language: string }[];
}

const documentSelector = [
    { scheme: 'file', language: 'resource-flow' },
    { scheme: 'untitled', language: 'resource-flow' },
];

/** How long to wait for the stderr of a server that failed to start. */
const STDERR_TIMEOUT_MS = 1000;
/** How long to wait for a starting server, before and after killing it. */
const START_GRACE_MS = 2000;

interface ClientEvents {
    startFailed(reason: string): void;
    /** A running server closed its connection. Returns whether to restart it. */
    crashed(): CrashDecision;
}

/**
 * A language client that never shows notifications of its own, so that the
 * extension decides what the user sees. Every start, including the library's
 * restart after a crash, reports its failure once through `ClientEvents`.
 */
class ResourceFlowClient extends LanguageClient {
    private retired = false;
    private failureReported = false;
    /** The latest start, resolved once it has succeeded or its failure is reported. */
    private startAttempt: Promise<void> = Promise.resolve();
    private readonly stderr: StderrCapture;

    constructor(
        serverOptions: ServerOptions,
        clientOptions: LanguageClientOptions,
        private readonly events: ClientEvents,
    ) {
        const stderr = new StderrCapture();
        super('resourceFlow', 'Resource Flow Language Server', serverOptions, {
            ...clientOptions,
            stdioOptions: {
                stdout: (input, channel) => forEachLine(input, line => channel.info(line)),
                stderr: (input, channel) => stderr.read(input, line => channel.error(line)),
            },
            errorHandler: {
                error: () => ({ action: ErrorAction.Continue, handled: true }),
                closed: () => {
                    // A server that exits during startup is a start failure, not a crash,
                    // and a retired client must never come back.
                    const restart = !this.retired && this.state === State.Running
                        && this.events.crashed() === 'restart';
                    return { action: restart ? CloseAction.Restart : CloseAction.DoNotRestart, handled: true };
                },
            },
            // Without this the library shows its own popup when `initialize` fails.
            initializationFailedHandler: () => false,
        });
        this.stderr = stderr;
    }

    override error(message: string, data?: unknown): void {
        super.error(message, data, false);
    }

    override start(): Promise<void> {
        // vscode-languageclient 10.1.1: if the server exits during startup, the first
        // call resolves anyway. A second call, made while still starting, returns the
        // library's own start promise, which does reject.
        const attempt = Promise.all([super.start(), super.start()]).then(() => { });
        this.startAttempt = attempt.catch(error => this.reportStartFailure(error));
        return attempt;
    }

    override stop(timeout?: number): Promise<void> {
        // The library also calls this after a failed `initialize`, where it always rejects.
        return super.stop(timeout).catch(error => this.debug(`Stop failed: ${errorMessage(error)}`, undefined, false));
    }

    /** Stops the server for good, whatever state it is in, without notifying the user. */
    async retire(): Promise<void> {
        this.retired = true;
        if (this.state === State.Starting) {
            await this.awaitStart();
            if (this.state === State.Starting) {
                this.serverProcess?.kill('SIGKILL');
                await this.awaitStart();
                // If it is still pending, don't wait, but don't leave it running either.
                void this.startAttempt.then(() => this.stopIfRunning());
            }
        }
        await this.stopIfRunning();
    }

    private async awaitStart(): Promise<void> {
        await Promise.race([this.startAttempt, delay(START_GRACE_MS)]);
    }

    private async stopIfRunning(): Promise<void> {
        if (this.state === State.Running) {
            await this.stop();
        }
    }

    protected override createMessageTransports(encoding: string): Promise<MessageTransports> {
        this.stderr.clear();
        return super.createMessageTransports(encoding);
    }

    private async reportStartFailure(error: unknown): Promise<void> {
        const stderrLine = await this.stderr.firstLine(STDERR_TIMEOUT_MS);
        if (this.retired || this.failureReported) {
            return;
        }
        this.failureReported = true;
        const message = errorMessage(error).replace(/\.$/, '');
        this.events.startFailed(stderrLine === undefined ? message : `${message} (${stderrLine})`);
    }
}

/** Remembers the first stderr line of the current server process. */
class StderrCapture {
    private firstStderrLine: string | undefined;
    private closed: Promise<void> = Promise.resolve();

    clear(): void {
        this.firstStderrLine = undefined;
        this.closed = Promise.resolve();
    }

    read(input: Readable, log: (line: string) => void): void {
        const lines = forEachLine(input, line => {
            if (this.firstStderrLine === undefined && line.trim() !== '') {
                this.firstStderrLine = line.trim();
            }
            log(line);
        });
        this.closed = new Promise(resolve => lines.once('close', () => resolve()));
    }

    /** The process may fail before its stderr is read, so this waits for the stream to end. */
    async firstLine(timeoutMs: number): Promise<string | undefined> {
        await Promise.race([this.closed, delay(timeoutMs)]);
        return this.firstStderrLine;
    }
}

let client: ResourceFlowClient | undefined;
/** Serialises client replacement, so that quick setting changes don't overlap. */
let lifecycle: Promise<void> = Promise.resolve();

export function activate(context: vscode.ExtensionContext): ResourceFlowApi {
    const outputChannel = vscode.window.createOutputChannel('Resource Flow', { log: true });
    const fileEvents = vscode.workspace.createFileSystemWatcher('**/*.rf');
    const policy = new CrashPolicy();
    outputChannel.info(`resource-flow extension ${context.extension.packageJSON.version}`);

    const showServerError = async (message: string): Promise<void> => {
        const choice = await vscode.window.showErrorMessage(message, 'Open settings', 'Show log');
        if (choice === 'Open settings') {
            await vscode.commands.executeCommand('workbench.action.openSettings', 'resourceFlow.server');
        } else if (choice === 'Show log') {
            outputChannel.show();
        }
    };

    const startClient = (): void => {
        const config = vscode.workspace.getConfiguration('resourceFlow.server');
        // No `transport`: stdio is the default, and naming it appends `--stdio`,
        // which hides the real error of an `rflow` without the `lsp` subcommand.
        const serverOptions: ServerOptions = {
            command: config.get<string>('command', 'rflow'),
            args: config.get<string[]>('args', ['lsp']),
        };
        client = new ResourceFlowClient(
            serverOptions,
            { documentSelector, synchronize: { fileEvents }, outputChannel },
            {
                startFailed: reason => void showServerError(
                    `Resource Flow language server could not start: ${reason}. Is 'rflow' installed?`),
                crashed: () => {
                    const decision = policy.recordCrash();
                    if (decision === 'stop') {
                        void showServerError(`Resource Flow language server crashed ${MAX_CRASHES} times `
                            + `within ${CRASH_WINDOW_MS / 60_000} minutes and will not be restarted.`);
                    }
                    return decision;
                },
            },
        );
        // Not awaited: the client reports a failure itself.
        client.start().catch(() => { });
    };

    context.subscriptions.push(
        outputChannel,
        fileEvents,
        vscode.workspace.onDidChangeConfiguration(event => {
            if (event.affectsConfiguration('resourceFlow.server')) {
                lifecycle = lifecycle.then(async () => {
                    await client?.retire();
                    policy.reset();
                    startClient();
                }).catch(error => outputChannel.error(`Restarting the language server failed: ${errorMessage(error)}`));
            }
        }),
    );
    startClient();

    return {
        clientState: () => client?.state ?? State.Stopped,
        documentSelector,
    };
}

export function deactivate(): Promise<void> {
    return lifecycle.then(() => client?.retire());
}

function forEachLine(input: Readable, onLine: (line: string) => void): readline.Interface {
    return readline.createInterface({ input, crlfDelay: Infinity, terminal: false }).on('line', onLine);
}

function errorMessage(error: unknown): string {
    // The library rejects with a plain string when the process can't be spawned.
    return error instanceof Error ? error.message : String(error);
}

function delay(ms: number): Promise<void> {
    return new Promise(resolve => setTimeout(resolve, ms));
}
