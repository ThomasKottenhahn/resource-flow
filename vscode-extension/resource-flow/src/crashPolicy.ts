export const MAX_CRASHES = 3;
export const CRASH_WINDOW_MS = 180_000;

export type CrashDecision = 'restart' | 'stop';

/**
 * Decides whether a crashed language server is restarted: after `maxCrashes`
 * crashes within `windowMs` it gives up until `reset()`.
 */
export class CrashPolicy {
    private crashes: number[] = [];
    private stopped = false;

    constructor(
        private readonly maxCrashes = MAX_CRASHES,
        private readonly windowMs = CRASH_WINDOW_MS,
        private readonly now: () => number = Date.now,
    ) { }

    recordCrash(): CrashDecision {
        if (!this.stopped) {
            const time = this.now();
            // The window edge is inclusive: a crash exactly windowMs old still counts.
            this.crashes = this.crashes.filter(crash => time - crash <= this.windowMs);
            this.crashes.push(time);
            this.stopped = this.crashes.length >= this.maxCrashes;
        }
        return this.stopped ? 'stop' : 'restart';
    }

    reset(): void {
        this.crashes = [];
        this.stopped = false;
    }
}
