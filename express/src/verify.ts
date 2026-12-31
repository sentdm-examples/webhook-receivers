import { createHash, createHmac, timingSafeEqual } from 'node:crypto';

export const TOLERANCE_SECONDS = 300;

function decodeSecret(secret: string): Buffer | null {
  const encoded = secret.startsWith('whsec_') ? secret.slice('whsec_'.length) : secret;
  if (encoded.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) return null;
  const key = Buffer.from(encoded, 'base64');
  return key.length > 0 ? key : null;
}

export function signatureMatches(
  secret: string,
  signedId: string,
  timestamp: string,
  rawBody: Buffer,
  header: string,
): boolean {
  const key = decodeSecret(secret);
  if (!key) return false;
  const mac = createHmac('sha256', key);
  mac.update(`${signedId}.${timestamp}.`);
  mac.update(rawBody);
  const expected = Buffer.from(`v1,${mac.digest('base64')}`);
  let matched = false;
  // Node joins repeated signature lines with ', ', so also split between a comma and whitespace.
  for (const token of header.split(/\s+|,\s+/)) {
    const candidate = Buffer.from(token);
    if (candidate.length === expected.length && timingSafeEqual(candidate, expected)) {
      matched = true;
    }
  }
  return matched;
}

const digest = (value: string) => createHash('sha256').update(value).digest();

export function safeEqual(a: string, b: string): boolean {
  return timingSafeEqual(digest(a), digest(b));
}
