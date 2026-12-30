import { ATTENTION_ID_PATTERN, type OutboxStatus, type ReceiverEvent } from './types';

const TIME_ZONE = 'America/New_York';

const clock = new Intl.DateTimeFormat('en-US', {
  timeZone: TIME_ZONE,
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
});

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const parts: Record<string, string> = {};
  for (const part of clock.formatToParts(date)) parts[part.type] = part.value;
  return `${parts.month} ${parts.day}, ${parts.hour}:${parts.minute}:${parts.second} ${parts.dayPeriod}`;
}

export const formatCount = (value: number) => new Intl.NumberFormat('en-US').format(value);

export type Tone = 'good' | 'bad' | 'warn' | 'info' | 'plain';

export function statusTone(status: string | null | undefined): Tone {
  switch (status?.toUpperCase()) {
    case 'DELIVERED':
    case 'READ':
      return 'good';
    case 'FAILED':
    case 'BLOCKED':
      return 'bad';
    case 'FILTERED':
    case 'SCHEDULED':
      return 'warn';
    case 'ROUTED':
    case 'SENT':
      return 'info';
    default:
      return 'plain';
  }
}

const STACKS: Record<string, string> = { express: 'Express', fastapi: 'FastAPI', gin: 'Gin' };
export const stackLabel = (stack: string) => STACKS[stack] ?? stack;

const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const join = (...parts: string[]) => parts.filter(Boolean).join(' \u00b7 ');

export function summarize(event: ReceiverEvent): string {
  const p = event.payload;
  switch (event.field) {
    case 'message':
      if (event.event === 'message.received') return join(text(p.inbound_number), text(p.text));
      return join(text(p.message_status).toUpperCase(), text(p.channel), text(p.reason_code));
    case 'templates':
      return join(text(p.template_name), text(p.status));
    case 'channel':
      return join(text(p.channel), text(p.status));
    case 'contact':
      return join(text(p.from), typeof p.opt_out === 'boolean' ? (p.opt_out ? 'opted out' : 'opted back in') : '');
    default:
      return '';
  }
}

export const eventLabel = (event: ReceiverEvent) => event.event ?? `${event.field} event`;

export function countLabel(count: number, noun: string, limit: number, plural = `${noun}s`): string {
  if (count >= limit) return `Latest ${formatCount(limit)} ${plural}`;
  return `${formatCount(count)} ${count === 1 ? noun : plural}`;
}

export function outboxLine(outbox: OutboxStatus): string {
  if (!outbox.enabled) return 'Alerts are off.';
  const counts = `Alerts are on with ${formatCount(outbox.pending)} pending, ${formatCount(outbox.sent)} sent and ${formatCount(outbox.failed)} failed.`;
  return outbox.lastError ? `${counts} The last error was ${outbox.lastError}.` : counts;
}

const REFUSED_CODES: Record<string, string> = {
  secret_not_configured: 'The receiver has no SENT_DM_WEBHOOK_SECRET, so it cannot check any delivery.',
  payload_too_large: 'The request body was larger than the receiver accepts.',
  missing_headers: 'The request did not carry the three webhook id, timestamp and signature headers.',
  invalid_timestamp: 'The timestamp header was not a whole number of seconds.',
  timestamp_out_of_range: 'The timestamp was more than 5 minutes away from the receiver clock.',
  signature_mismatch: 'The signature did not match, so the secret is wrong or the body was changed on the way.',
  invalid_payload: 'The signature was valid, but the body was not an event the receiver can store.',
  processing_failed: 'The receiver could not store the event, so Sent will send it again later.',
};

export const REFUSED_CODE_LIST = Object.keys(REFUSED_CODES);

export const refusedExplanation = (code: string) => REFUSED_CODES[code] ?? 'The receiver gave a code that this dashboard does not describe.';

export function formatBodyBytes(bytes: number | null): string {
  if (bytes === null) return 'Not read';
  return `${formatCount(bytes)} ${bytes === 1 ? 'byte' : 'bytes'}`;
}

function span(seconds: number): string {
  const unit = (value: number, name: string) => `${formatCount(value)} ${name}${value === 1 ? '' : 's'}`;
  if (seconds < 120) return unit(seconds, 'second');
  if (seconds < 7200) return unit(Math.floor(seconds / 60), 'minute');
  if (seconds < 172800) return unit(Math.floor(seconds / 3600), 'hour');
  return unit(Math.floor(seconds / 86400), 'day');
}

// Positive skew means the sender's timestamp is older than the receiver's clock.
export function formatSkew(seconds: number | null): string {
  if (seconds === null) return 'Not known';
  if (seconds === 0) return 'None';
  return `${span(Math.abs(seconds))} ${seconds > 0 ? 'in the past' : 'in the future'}`;
}

export function canMarkHandled(id: string): boolean {
  return ATTENTION_ID_PATTERN.test(id);
}
