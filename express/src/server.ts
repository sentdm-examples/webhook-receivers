import { createApp } from './app.ts';
import { type Config, loadConfig } from './config.ts';
import { openDatabase } from './db.ts';
import { startOutbox } from './outbox.ts';
import { startRetention } from './retention.ts';

function exitWith(message: string): never {
  console.error(message);
  process.exit(1);
}

const reason = (error: unknown) => (error instanceof Error ? error.message : String(error));

let config: Config;
try {
  config = loadConfig();
} catch (error) {
  exitWith(reason(error));
}
if (config.webhookSecret === '') {
  console.warn(
    'SENT_DM_WEBHOOK_SECRET is not set. The webhook route answers 503 until you run the register command and restart.',
  );
}
if (config.adminToken === '') {
  console.warn('ADMIN_TOKEN is not set. The admin API and the dashboard stay switched off.');
}
let db: ReturnType<typeof openDatabase>;
try {
  db = openDatabase(config.databasePath);
} catch (error) {
  exitWith(`Cannot open the database at ${config.databasePath}: ${reason(error)}`);
}
const retention = startRetention(db, config.retentionDays);
const outbox = config.alertWebhookUrl === '' ? null : startOutbox(db, config);

const server = createApp(config, db).listen(config.port, () => {
  console.log(`Webhook receiver listening on port ${config.port}`);
});
server.on('error', (error: NodeJS.ErrnoException) => {
  exitWith(
    error.code === 'EADDRINUSE'
      ? `Port ${config.port} is already in use. Set PORT to a free port.`
      : reason(error),
  );
});

function shutdown() {
  setTimeout(() => process.exit(0), 5000).unref();
  retention?.stop();
  void (outbox?.stop() ?? Promise.resolve()).then(() => {
    server.close(() => {
      db.close();
      process.exit(0);
    });
  });
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
