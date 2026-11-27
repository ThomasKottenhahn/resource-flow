import * as assert from 'assert';
import { CrashDecision, CrashPolicy } from '../crashPolicy';

type Step =
    | { at: number; expect: CrashDecision }
    | 'reset';

/** Three crashes in quick succession, which leaves the policy stopped. */
const untilStopped: Step[] = [
    { at: 0, expect: 'restart' },
    { at: 10_000, expect: 'restart' },
    { at: 20_000, expect: 'stop' },
];

const cases: { id: string; name: string; steps: Step[] }[] = [
    {
        id: 'T-001', name: '2 crashes restart',
        steps: [{ at: 0, expect: 'restart' }, { at: 10_000, expect: 'restart' }],
    },
    {
        id: 'T-002', name: 'the 3rd crash within the window stops',
        steps: untilStopped,
    },
    {
        id: 'T-003', name: 'a crash that left the window no longer counts',
        steps: [{ at: 0, expect: 'restart' }, { at: 100_000, expect: 'restart' }, { at: 190_000, expect: 'restart' }],
    },
    {
        id: 'T-004', name: 'the window edge is inclusive',
        steps: [{ at: 0, expect: 'restart' }, { at: 1_000, expect: 'restart' }, { at: 180_000, expect: 'stop' }],
    },
    {
        // Far outside the window, so only the stopped state can explain "stop".
        id: 'T-005', name: 'stop is sticky',
        steps: [...untilStopped, { at: 1_000_000, expect: 'stop' }],
    },
    {
        id: 'T-006', name: 'reset allows restarts again',
        steps: [...untilStopped, 'reset', { at: 30_000, expect: 'restart' }],
    },
];

suite('CrashPolicy', () => {
    for (const { id, name, steps } of cases) {
        test(`${id}: ${name}`, () => {
            let time = 0;
            // The default limit and window are the ones the extension runs with.
            const policy = new CrashPolicy(undefined, undefined, () => time);
            for (const step of steps) {
                if (step === 'reset') {
                    policy.reset();
                } else {
                    time = step.at;
                    assert.strictEqual(policy.recordCrash(), step.expect, `crash at ${step.at} ms`);
                }
            }
        });
    }
});
