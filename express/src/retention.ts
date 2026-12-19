import type { DatabaseSync } from 'node:sqlite';

const HOUR_MS = 60 * 60 * 1000;
const BATCH_SIZE = 1000;

function cutoffFor(days: number): string {
  return new Date(Date.now() - days * 24 * HOUR_MS).toISOString();
}

function nextTurn(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}

export function pruneBatch(db: DatabaseSync, cutoff: string): number {
  const result = db
    .prepare(
      'DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE received_at < ? ORDER BY received_at LIMIT ?)',
    )
    .run(cutoff, BATCH_SIZE);
  return Number(result.changes);
}

export async function pruneEvents(
  db: DatabaseSync,
  days: number,
  stopped: () => boolean = () => false,
): Promise<void> {
  const cutoff = cutoffFor(days);
  while (!stopped() && pruneBatch(db, cutoff) === BATCH_SIZE) {
    await nextTurn();
  }
}

export interface Retention {
  stop(): void;
}

export function startRetention(db: DatabaseSync, days: number): Retention | null {
  if (days <= 0) return null;
  let stopped = false;
  const run = () => {
    pruneEvents(db, days, () => stopped).catch((error: unknown) => {
      console.error('Retention failed:', error);
    });
  };
  run();
  const timer = setInterval(run, HOUR_MS).unref();
  return {
    stop() {
      stopped = true;
      clearInterval(timer);
    },
  };
}
