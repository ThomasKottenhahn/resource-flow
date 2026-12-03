import { defineConfig } from '@vscode/test-cli';
import { rmSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';

// A reused profile reopens the last run's fixture, which activates the extension
// before the smoke test can record its popups.
const smokeProfile = join(tmpdir(), 'resource-flow-smoke-profile');
rmSync(smokeProfile, { recursive: true, force: true });

// Two runs, each in its own VS Code: both suites need to activate the extension themselves.
export default defineConfig([
	{
		label: 'extension',
		// Every test file but the smoke test, so that a new one isn't silently left out.
		files: 'out/test/**/!(smoke).test.js',
	},
	{
		label: 'smoke',
		files: 'out/test/smoke.test.js',
		// Not copied to `out`, as tsc only emits the compiled sources.
		workspaceFolder: 'src/test/fixtures',
		launchArgs: [`--user-data-dir=${smokeProfile}`],
	},
]);
