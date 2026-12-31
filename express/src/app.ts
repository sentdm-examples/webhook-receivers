import type { DatabaseSync } from 'node:sqlite';
import express, {
  type ErrorRequestHandler,
  type NextFunction,
  type Request,
  type RequestHandler,
  type Response,
} from 'express';
import { adminRouter, HttpError } from './admin.ts';
import type { Config } from './config.ts';
import { inTransaction, normalizeTime } from './db.ts';
import { handleDelivery, type JsonObject } from './handlers.ts';
import { recordRefusal } from './refused.ts';
import { signatureMatches, TOLERANCE_SECONDS } from './verify.ts';

const MAX_BODY_BYTES = 1048576;
const MAX_NESTING = 64;
const UTF8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

const methodNotAllowed =
  (allow: string): RequestHandler =>
  (_req, _res, next) => {
    next(
      new HttpError(405, 'method_not_allowed', 'This method is not allowed on this path.', {
        allow,
      }),
    );
  };

function nesting(value: unknown): number {
  if (typeof value !== 'object' || value === null) return 0;
  return 1 + Object.values(value).reduce((deepest, child) => Math.max(deepest, nesting(child)), 0);
}

function parseEnvelope(raw: Buffer): JsonObject {
  const invalid = () =>
    new HttpError(400, 'invalid_payload', 'The body must be a JSON object with a string field.');
  let parsed: unknown;
  try {
    parsed = JSON.parse(UTF8.decode(raw));
    if (nesting(parsed) > MAX_NESTING) throw new Error('nested too deeply');
  } catch {
    throw invalid();
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw invalid();
  const envelope = parsed as JsonObject;
  const inner = envelope.payload;
  const innerOk =
    inner === undefined || (!!inner && typeof inner === 'object' && !Array.isArray(inner));
  if (typeof envelope.field !== 'string' || !innerOk) throw invalid();
  return envelope;
}

function webhookRoute(config: Config, db: DatabaseSync): RequestHandler {
  return async (req: Request, res: Response) => {
    const header = (name: string) => req.get(name) || undefined;
    const version2 = req.get('webhook-id') !== undefined;
    const signedId = header(version2 ? 'webhook-id' : 'x-webhook-id');
    const eventId = version2 ? signedId : header('x-webhook-event-id');
    const timestamp = header(version2 ? 'webhook-timestamp' : 'x-webhook-timestamp');
    const signature = header(version2 ? 'webhook-signature' : 'x-webhook-signature');
    if (!signedId || !eventId || !timestamp || !signature) {
      throw new HttpError(400, 'missing_headers', 'Required webhook headers are missing.');
    }
    if (!/^-?\d+$/.test(timestamp)) {
      throw new HttpError(400, 'invalid_timestamp', 'The webhook timestamp is not an integer.');
    }
    if (Math.abs(Date.now() / 1000 - Number(timestamp)) > TOLERANCE_SECONDS) {
      throw new HttpError(
        401,
        'timestamp_out_of_range',
        'The webhook timestamp is too old or new.',
      );
    }
    const raw: Buffer = Buffer.isBuffer(req.body) ? req.body : Buffer.alloc(0);
    if (!signatureMatches(config.webhookSecret, signedId, timestamp, raw, signature)) {
      throw new HttpError(401, 'signature_mismatch', 'The webhook signature does not match.');
    }
    const envelope = parseEnvelope(raw);
    const payload = (envelope.payload ?? {}) as JsonObject;
    const rawText = raw.toString('utf8');
    const receivedAt = new Date().toISOString();
    const eventTime = normalizeTime(envelope.timestamp, receivedAt);
    try {
      const duplicate = await inTransaction(db, () => {
        const inserted = db
          .prepare(
            `INSERT INTO events (id, field, event, message_id, event_timestamp,
               received_at, signature_version, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
             ON CONFLICT(id) DO NOTHING`,
          )
          .run(
            eventId,
            envelope.field as string,
            typeof envelope.event === 'string' ? envelope.event : null,
            typeof payload.message_id === 'string' ? payload.message_id : null,
            eventTime,
            receivedAt,
            version2 ? 2 : 1,
            rawText,
          );
        if (inserted.changes === 0) return true;
        handleDelivery(
          db,
          { eventId, envelope, payload, eventTime, receivedAt },
          config.alertWebhookUrl !== '',
        );
        return false;
      });
      res.json({ result: duplicate ? 'duplicate' : 'processed', eventId });
    } catch (error) {
      console.error('Processing failed:', error);
      throw new HttpError(500, 'processing_failed', 'The event could not be processed.');
    }
  };
}

const isWebhookPost = (req: Request) => req.method === 'POST' && req.path === '/webhooks/sent';

const errorHandler: ErrorRequestHandler = (err, req, res, _next) => {
  if (res.headersSent) return;
  if (err instanceof HttpError) {
    if (isWebhookPost(req)) recordRefusal(req, err.status, err.code);
    if (err.headers) res.set(err.headers);
    res.status(err.status).json({ error: err.message, code: err.code });
    return;
  }
  if (err?.type === 'entity.too.large') {
    if (isWebhookPost(req)) recordRefusal(req, 413, 'payload_too_large');
    res.status(413).json({ error: 'The body is larger than 1 MiB.', code: 'payload_too_large' });
    return;
  }
  if (typeof err?.status === 'number' && err.status >= 400 && err.status < 500) {
    res.status(err.status).json({ error: 'The request could not be read.', code: 'bad_request' });
    return;
  }
  console.error(err);
  res.status(500).json({ error: 'An unexpected error occurred.', code: 'internal_error' });
};

export function createApp(config: Config, db: DatabaseSync) {
  const app = express();
  app.disable('x-powered-by');
  app.set('strict routing', true);
  app.set('case sensitive routing', true);
  app.use((req: Request, res: Response, next: NextFunction) => {
    res.set('X-Content-Type-Options', 'nosniff');
    if (req.path.startsWith('/api/')) res.set('Cache-Control', 'no-store');
    next();
  });

  app
    .route('/healthz')
    .get((_req, res) => res.json({ ok: true }))
    .all(methodNotAllowed('GET, HEAD'));
  app
    .route('/')
    .get((_req, res) => res.json({ service: 'webhook-receiver', stack: 'express' }))
    .all(methodNotAllowed('GET, HEAD'));

  const requireSecret: RequestHandler = (_req, _res, next) => {
    if (config.webhookSecret === '') {
      throw new HttpError(503, 'secret_not_configured', 'SENT_DM_WEBHOOK_SECRET is not set.');
    }
    next();
  };
  // The signature covers the bytes exactly as sent, so the body must never be decoded.
  const keepEncoded: RequestHandler = (req, _res, next) => {
    delete req.headers['content-encoding'];
    next();
  };
  app
    .route('/webhooks/sent')
    .post(
      requireSecret,
      keepEncoded,
      express.raw({ type: () => true, limit: MAX_BODY_BYTES }),
      webhookRoute(config, db),
    )
    .all(methodNotAllowed('POST'));

  app.use('/api', adminRouter(config, db));

  app.use(() => {
    throw new HttpError(404, 'not_found', 'No such path.');
  });
  app.use(errorHandler);
  return app;
}
