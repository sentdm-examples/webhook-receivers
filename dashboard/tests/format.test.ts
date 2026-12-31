import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { canMarkHandled, countLabel, eventLabel, formatBodyBytes, formatCount, formatSkew, formatTime, outboxLine, REFUSED_CODE_LIST, refusedExplanation, stackLabel, statusTone, summarize } from '@/lib/format';
import type { ReceiverEvent } from '@/lib/types';

const event = (field: string, name: string | null, payload: Record<string, unknown>): ReceiverEvent => ({
  seq: 1,
  id: 'evt-1',
  field,
  event: name,
  messageId: null,
  timestamp: '2026-01-15T17:30:05Z',
  receivedAt: '2026-01-15T17:30:06Z',
  signatureVersion: 1,
  payload,
});

describe('formatTime', () => {
  test('converts a winter UTC time to Eastern standard time', () => {
    assert.equal(formatTime('2026-01-15T17:30:05Z'), 'Jan 15, 12:30:05 PM');
  });

  test('converts a summer UTC time to Eastern daylight time', () => {
    assert.equal(formatTime('2026-07-15T17:30:05Z'), 'Jul 15, 1:30:05 PM');
  });

  test('uses the Eastern calendar day when UTC has already rolled over', () => {
    assert.equal(formatTime('2026-03-01T03:15:00Z'), 'Feb 28, 10:15:00 PM');
  });

  test('returns an invalid date string unchanged', () => {
    assert.equal(formatTime('not a date'), 'not a date');
  });

  test('returns an empty string for null', () => {
    assert.equal(formatTime(null), '');
  });

  test('returns an empty string for undefined', () => {
    assert.equal(formatTime(undefined), '');
  });

  test('returns an empty string for an empty string', () => {
    assert.equal(formatTime(''), '');
  });
});

describe('formatCount', () => {
  test('adds thousands separators', () => {
    assert.equal(formatCount(1234567), '1,234,567');
  });

  test('leaves small numbers alone', () => {
    assert.equal(formatCount(42), '42');
  });

  test('formats zero', () => {
    assert.equal(formatCount(0), '0');
  });
});

describe('statusTone', () => {
  const expected: Record<string, string> = {
    DELIVERED: 'good',
    READ: 'good',
    FAILED: 'bad',
    BLOCKED: 'bad',
    FILTERED: 'warn',
    SCHEDULED: 'warn',
    ROUTED: 'info',
    SENT: 'info',
  };
  for (const [status, tone] of Object.entries(expected)) {
    test(`maps ${status} to ${tone}`, () => {
      assert.equal(statusTone(status), tone);
    });
  }

  test('ignores the case of the status', () => {
    assert.equal(statusTone('delivered'), 'good');
    assert.equal(statusTone('Failed'), 'bad');
  });

  test('maps an unknown status to plain', () => {
    assert.equal(statusTone('QUEUED'), 'plain');
  });

  test('maps null to plain', () => {
    assert.equal(statusTone(null), 'plain');
  });

  test('maps undefined to plain', () => {
    assert.equal(statusTone(undefined), 'plain');
  });
});

describe('stackLabel', () => {
  test('names the three known stacks', () => {
    assert.equal(stackLabel('express'), 'Express');
    assert.equal(stackLabel('fastapi'), 'FastAPI');
    assert.equal(stackLabel('gin'), 'Gin');
  });

  test('returns an unknown stack as given', () => {
    assert.equal(stackLabel('rails'), 'rails');
  });
});

describe('summarize', () => {
  test('shows the sender and text of an inbound message', () => {
    const e = event('message', 'message.received', { inbound_number: '+14155550100', text: 'STOP' });
    assert.equal(summarize(e), '+14155550100 \u00b7 STOP');
  });

  test('shows status, channel and reason code of a message status event', () => {
    const e = event('message', 'message.status', { message_status: 'failed', channel: 'sms', reason_code: 'carrier_rejected' });
    assert.equal(summarize(e), 'FAILED \u00b7 sms \u00b7 carrier_rejected');
  });

  test('skips empty parts of a message status event', () => {
    const e = event('message', 'message.status', { message_status: 'sent', channel: 'sms' });
    assert.equal(summarize(e), 'SENT \u00b7 sms');
  });

  test('shows template name and status for a templates event', () => {
    const e = event('templates', 'template.status', { template_name: 'order_update', status: 'APPROVED' });
    assert.equal(summarize(e), 'order_update \u00b7 APPROVED');
  });

  test('shows channel and status for a channel event', () => {
    const e = event('channel', null, { channel: 'whatsapp', status: 'connected' });
    assert.equal(summarize(e), 'whatsapp \u00b7 connected');
  });

  test('says opted out for a contact event with opt_out true', () => {
    const e = event('contact', null, { from: '+14155550100', opt_out: true });
    assert.equal(summarize(e), '+14155550100 \u00b7 opted out');
  });

  test('says opted back in for a contact event with opt_out false', () => {
    const e = event('contact', null, { from: '+14155550100', opt_out: false });
    assert.equal(summarize(e), '+14155550100 \u00b7 opted back in');
  });

  test('omits the opt state of a contact event when opt_out is not a boolean', () => {
    const e = event('contact', null, { from: '+14155550100', opt_out: 'yes' });
    assert.equal(summarize(e), '+14155550100');
  });

  test('returns an empty string for link events', () => {
    assert.equal(summarize(event('link', null, { url: 'https://example.com' })), '');
  });

  test('returns an empty string for call events', () => {
    assert.equal(summarize(event('call', null, { from: '+14155550100' })), '');
  });

  test('returns an empty string for an unknown event family', () => {
    assert.equal(summarize(event('mystery', null, { text: 'hello' })), '');
  });

  test('ignores non string fields in a message payload', () => {
    const e = event('message', 'message.received', { inbound_number: 14155550100, text: { nested: true } });
    assert.equal(summarize(e), '');
  });

  test('ignores non string fields in a message status payload', () => {
    const e = event('message', 'message.status', { message_status: 5, channel: null, reason_code: ['x'] });
    assert.equal(summarize(e), '');
  });

  test('ignores non string fields in templates, channel and contact payloads', () => {
    assert.equal(summarize(event('templates', null, { template_name: 1, status: false })), '');
    assert.equal(summarize(event('channel', null, { channel: {}, status: [] })), '');
    assert.equal(summarize(event('contact', null, { from: 7 })), '');
  });
});

describe('eventLabel', () => {
  test('uses the event name when there is one', () => {
    assert.equal(eventLabel(event('message', 'message.received', {})), 'message.received');
  });

  test('falls back to the field name when the event name is null', () => {
    assert.equal(eventLabel(event('contact', null, {})), 'contact event');
  });
});

describe('countLabel', () => {
  test('uses the singular noun for one', () => {
    assert.equal(countLabel(1, 'message', 100), '1 message');
  });

  test('uses the plural noun for several', () => {
    assert.equal(countLabel(2, 'message', 100), '2 messages');
  });

  test('uses the plural noun for zero', () => {
    assert.equal(countLabel(0, 'message', 100), '0 messages');
  });

  test('says latest once the count reaches the limit', () => {
    assert.equal(countLabel(100, 'message', 100), 'Latest 100 messages');
  });

  test('stays below the limit label at one under the limit', () => {
    assert.equal(countLabel(99, 'message', 100), '99 messages');
  });

  test('uses an explicit plural for a noun that does not end in s', () => {
    assert.equal(countLabel(1, 'reply', 100, 'replies'), '1 reply');
    assert.equal(countLabel(3, 'reply', 100, 'replies'), '3 replies');
    assert.equal(countLabel(100, 'reply', 100, 'replies'), 'Latest 100 replies');
  });

  test('formats a large limit with separators', () => {
    assert.equal(countLabel(1500, 'event', 1000), 'Latest 1,000 events');
  });
});

describe('outboxLine', () => {
  const outbox = { enabled: true, pending: 0, sent: 2, failed: 1, lastError: null };

  test('says alerts are off when the outbox is disabled, whatever the counts are', () => {
    assert.equal(outboxLine({ ...outbox, enabled: false }), 'Alerts are off.');
  });

  test('gives the three counts when alerts are on', () => {
    assert.equal(outboxLine(outbox), 'Alerts are on with 0 pending, 2 sent and 1 failed.');
  });

  test('adds the last error when there is one', () => {
    assert.equal(outboxLine({ ...outbox, lastError: 'HTTP 500' }), 'Alerts are on with 0 pending, 2 sent and 1 failed. The last error was HTTP 500.');
  });

  test('groups large counts', () => {
    assert.match(outboxLine({ ...outbox, sent: 12345 }), /12,345 sent/);
  });
});

describe('refusedExplanation', () => {
  test('describes every code the receivers record with a sentence', () => {
    assert.deepEqual(REFUSED_CODE_LIST, [
      'secret_not_configured',
      'payload_too_large',
      'missing_headers',
      'invalid_timestamp',
      'timestamp_out_of_range',
      'signature_mismatch',
      'invalid_payload',
      'processing_failed',
    ]);
    for (const code of REFUSED_CODE_LIST) assert.match(refusedExplanation(code), /^[A-Z].*\.$/);
  });

  test('has no dash characters in any explanation', () => {
    for (const code of [...REFUSED_CODE_LIST, 'other']) assert.doesNotMatch(refusedExplanation(code), /[\u2013\u2014]/);
  });

  test('gives a generic sentence for an unknown code', () => {
    assert.equal(refusedExplanation('made_up'), 'The receiver gave a code that this dashboard does not describe.');
  });
});

describe('formatBodyBytes', () => {
  test('says the body was not read for null', () => {
    assert.equal(formatBodyBytes(null), 'Not read');
  });

  test('uses the singular for one byte and groups thousands', () => {
    assert.deepEqual([formatBodyBytes(0), formatBodyBytes(1), formatBodyBytes(1048576)], ['0 bytes', '1 byte', '1,048,576 bytes']);
  });
});

describe('formatSkew', () => {
  test('says not known for null', () => {
    assert.equal(formatSkew(null), 'Not known');
  });

  test('says none for zero', () => {
    assert.equal(formatSkew(0), 'None');
  });

  test('treats a positive skew as a timestamp in the past', () => {
    assert.equal(formatSkew(1), '1 second in the past');
    assert.equal(formatSkew(45), '45 seconds in the past');
  });

  test('treats a negative skew as a timestamp in the future', () => {
    assert.equal(formatSkew(-90), '90 seconds in the future');
  });

  test('switches units at 2 minutes, 2 hours and 2 days', () => {
    assert.equal(formatSkew(119), '119 seconds in the past');
    assert.equal(formatSkew(120), '2 minutes in the past');
    assert.equal(formatSkew(7199), '119 minutes in the past');
    assert.equal(formatSkew(-7200), '2 hours in the future');
    assert.equal(formatSkew(172799), '47 hours in the past');
    assert.equal(formatSkew(172800), '2 days in the past');
  });
});

describe('canMarkHandled', () => {
  test('accepts a message id and a reply id', () => {
    assert.equal(canMarkHandled('message:msg-1'), true);
    assert.equal(canMarkHandled('reply:6ba7b810-9dad'), true);
  });

  test('accepts colons and digits after the prefix', () => {
    assert.equal(canMarkHandled('message:a:b:1'), true);
  });

  test('rejects an id with an underscore', () => {
    assert.equal(canMarkHandled('message:msg_01'), false);
  });

  test('rejects an id without a prefix', () => {
    assert.equal(canMarkHandled('msg-1'), false);
  });

  test('rejects an empty id after the prefix', () => {
    assert.equal(canMarkHandled('message:'), false);
  });

  test('accepts an id of exactly 100 characters and rejects 101', () => {
    assert.equal(canMarkHandled(`message:${'a'.repeat(92)}`), true);
    assert.equal(canMarkHandled(`message:${'a'.repeat(93)}`), false);
  });
});
