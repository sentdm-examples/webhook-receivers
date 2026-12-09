import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

const SCHEMA = `
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  field TEXT NOT NULL,
  event TEXT,
  message_id TEXT,
  event_timestamp TEXT NOT NULL,
  received_at TEXT NOT NULL,
  signature_version INTEGER NOT NULL,
  body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_received_at ON events (received_at);
CREATE INDEX IF NOT EXISTS events_message_id ON events (message_id);
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  channel TEXT,
  template_name TEXT,
  reason_code TEXT,
  reason TEXT,
  scheduled_at TEXT,
  last_event_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replies (
  message_id TEXT PRIMARY KEY,
  from_number TEXT NOT NULL,
  to_number TEXT,
  text TEXT,
  channel TEXT,
  compliance_keyword INTEGER NOT NULL,
  received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opt_outs (
  phone TEXT PRIMARY KEY,
  opted_out INTEGER NOT NULL,
  source TEXT,
  event_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  message_id TEXT,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT NOT NULL,
  sent_at TEXT,
  failed_at TEXT,
  last_error TEXT
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (sent_at, failed_at, next_attempt_at);
CREATE TABLE IF NOT EXISTS resolved (
  item_id TEXT PRIMARY KEY,
  resolved_at TEXT NOT NULL
);
`;

const BUSY_TIMEOUT_MS = 5000;
const BUSY_RETRY_MIN_MS = 10;
const BUSY_RETRY_MAX_MS = 50;

export function openDatabase(path: string): DatabaseSync {
  mkdirSync(dirname(path), { recursive: true });
  const db = new DatabaseSync(path);
  db.exec(`PRAGMA busy_timeout = ${BUSY_TIMEOUT_MS}`);
  db.exec('PRAGMA journal_mode = WAL');
  db.exec(SCHEMA);
  return db;
}

function isSqliteBusy(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const err = error as { code?: unknown; errcode?: unknown; message?: unknown };
  if (typeof err.errcode === 'number' && (err.errcode & 0xff) === 5) return true;
  if (err.code === 'SQLITE_BUSY') return true;
  return (
    err.code === 'ERR_SQLITE_ERROR' &&
    typeof err.message === 'string' &&
    err.message.includes('database is locked')
  );
}

function tryBeginImmediate(db: DatabaseSync): boolean {
  db.exec('PRAGMA busy_timeout = 0');
  try {
    db.exec('BEGIN IMMEDIATE');
    return true;
  } catch (error) {
    if (isSqliteBusy(error)) return false;
    throw error;
  } finally {
    db.exec(`PRAGMA busy_timeout = ${BUSY_TIMEOUT_MS}`);
  }
}

export async function inTransaction<T>(db: DatabaseSync, work: () => T): Promise<T> {
  const deadline = Date.now() + BUSY_TIMEOUT_MS;
  let delayMs = BUSY_RETRY_MIN_MS;
  while (!tryBeginImmediate(db)) {
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      db.exec('PRAGMA busy_timeout = 0');
      try {
        db.exec('BEGIN IMMEDIATE');
        break;
      } finally {
        db.exec(`PRAGMA busy_timeout = ${BUSY_TIMEOUT_MS}`);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, Math.min(delayMs, remaining)));
    delayMs = Math.min(delayMs * 2, BUSY_RETRY_MAX_MS);
  }
  try {
    const result = work();
    db.exec('COMMIT');
    return result;
  } catch (error) {
    db.exec('ROLLBACK');
    throw error;
  }
}

const RFC3339 =
  /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$/;

export function normalizeTime(value: unknown, fallback: string): string {
  if (typeof value !== 'string' || !RFC3339.test(value)) return fallback;
  const day = Number(value.slice(8, 10));
  if (
    new Date(
      Date.UTC(Number(value.slice(0, 4)), Number(value.slice(5, 7)) - 1, day),
    ).getUTCDate() !== day
  ) {
    return fallback;
  }
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) return fallback;
  const iso = new Date(ms).toISOString();
  return /^(?!0000)\d{4}-/.test(iso) ? iso : fallback;
}
