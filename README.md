<p align="center">
  <img src="docs/banner.svg" alt="Webhook receivers for the Sent API in Express, FastAPI and Gin, with a Next.js dashboard" width="100%">
</p>

# Webhook Receivers for the Sent API

This repository holds three small webhook receivers for the [Sent](https://sent.dm) messaging API, one each in Express, FastAPI and Gin, plus a Next.js dashboard that shows what any of them has stored. Every receiver verifies the signature over the raw body, stores each event once, keeps the latest status of every message, tells you when a person has to step in and answers in the way that lets Sent retry safely. Copy the one that matches your stack, or run all three and compare them.

<p>
  <a href="https://github.com/sentdm-examples/webhook-receivers/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/sentdm-examples/webhook-receivers/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Express 5" src="https://img.shields.io/badge/Express-5-000000?logo=express&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Gin" src="https://img.shields.io/badge/Gin-00ADD8?logo=go&logoColor=white">
  <img alt="Next.js 16" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white">
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-green.svg">
</p>

**Key Sent integration files**

- [`express/src/verify.ts`](express/src/verify.ts), [`fastapi/receiver/verify.py`](fastapi/receiver/verify.py) and [`gin/internal/verify/verify.go`](gin/internal/verify/verify.go) check the webhook signature.
- [`express/src/handlers.ts`](express/src/handlers.ts), [`fastapi/receiver/handlers.py`](fastapi/receiver/handlers.py) and [`gin/internal/handlers/process.go`](gin/internal/handlers/process.go) apply each event.
- [`express/src/outbox.ts`](express/src/outbox.ts), [`fastapi/receiver/outbox.py`](fastapi/receiver/outbox.py) and [`gin/internal/outbox/outbox.go`](gin/internal/outbox/outbox.go) queue and send the alerts.
- [`express/src/cli.ts`](express/src/cli.ts), [`fastapi/receiver/cli.py`](fastapi/receiver/cli.py) and [`gin/cmd/cli/main.go`](gin/cmd/cli/main.go) register the webhook and ask Sent for a test delivery through the official SDKs.

## The problem

Sent's docs explain how webhooks are signed, retried and ordered, and they say the SDKs do not verify incoming webhooks for you. Every team that wants delivery status or replies therefore writes the same code by hand, and four things go wrong in practice.

- Signature checks fail on requests that are valid. A framework parses the JSON before you verify it, a serverless platform hands you the body base64 encoded, or a proxy changes a header, and every real delivery is refused while your own test passes.
- Slow work makes Sent retry. If the handler calls another service before it answers, a slow answer becomes a timeout, Sent delivers the event again and the work runs twice.
- Nobody learns that a person is needed. A message fails or a patient asks a question, the event is stored, and no one looks at the table.
- Testing needs a tunnel and a real phone. Without both, you cannot see a failure, a reroute or a STOP happen.

This repository is a tested reference for that code, in the language you already use, so that you can copy it instead of writing it from the docs.

## The Maple Street Dental scenario

The examples in this repository use Maple Street Dental, a fictional dental clinic that texts appointment reminders through Sent. A patient gets a confirmation and a reminder, replies C to confirm or R to reschedule, and sometimes sends STOP. When a reminder fails, the front desk has to call the patient.

The receiver covers the listening half of that story. It does not send texts. It stores every event, keeps the latest status of each reminder, lists the failed reminders and the free text replies on a `Needs attention` list, and posts a short alert to a Slack incoming webhook when you set `ALERT_WEBHOOK_URL`. The recipes in [docs/use-cases.md](docs/use-cases.md) show where to add your own code for each step. When deliveries are refused or events do not show up, [docs/troubleshooting.md](docs/troubleshooting.md) explains how to find the cause.

**Use it when** you want to know whether a text arrived, show customers where their message went, tell your staff when a message fails or a patient writes back, handle STOP requests, or learn what a correct receiver looks like before you write your own.

**You can skip it when** you only send messages and never read their status, or when your platform already verifies Sent's signatures for you.

What you get that a code snippet does not: three receivers that behave the same way and pass the same black-box suite, a message status that stays correct when events arrive late or twice, an alert outbox that never slows the webhook answer, a dashboard that shows what actually happened to each message, simulation scripts that need no tunnel, and commands that register the webhook and ask Sent for a test delivery.

The suite in `tests/` starts each receiver as a subprocess and runs 828 cases against it, 2414 in total. The cases cover signature edge cases, timestamps, malformed bodies, the message projection, replies and opt outs, the alert outbox, the attention list, the refused deliveries, the admin API, the commands against a local fake Sent API, the simulation scripts, shutdown, busy databases and eight parallel deliveries. The dashboard has 223 more tests under `npm test`. CI runs both.

## What this repo solves

| Problem | How the receivers handle it |
| --- | --- |
| Forged events | The signature is an HMAC-SHA256 over `id.timestamp.body`, computed on the raw bytes and compared in constant time. |
| Replayed requests | A timestamp more than 300 seconds from now, in either direction, is refused. |
| Retries after a slow answer | The event id is stored in the same transaction as its effects, so a duplicate answers 200 and changes nothing. |
| A crash halfway through | The transaction rolls back and the receiver answers 500, so the event is not stored and Sent delivers it again. |
| Events arriving out of order | The message status follows event time, a delivered message never moves back and a reroute ends on the channel that delivered. |
| Two signatures after a secret rotation | Any matching token in the signature header is accepted. |
| Old and new webhook versions | Version 2 headers (`webhook-*`) and version 1 headers (`X-Webhook-*`) are both understood. |
| Replies that are only STOP | Compliance keywords are stored and flagged, and the receiver leaves them to Sent. |
| Slow work after the event | An alert is written to an outbox table inside the delivery transaction and sent by a background worker, so a slow or broken chat tool never changes the answer to Sent. |
| Knowing when a person is needed | Failed, blocked and filtered messages and free text replies appear on a `Needs attention` list until someone marks them handled. |
| Finding out why a delivery was refused | The last 50 refusals are kept with the check that failed, the header names, the body size and the clock skew, and the dashboard shows them. |
| Testing without a tunnel or a real text | `scripts/simulate.py` posts signed events for the clinic scenarios to a local receiver. |
| Knowing what arrived | A Next.js dashboard lists events, messages, replies and opt outs with a timeline for each message. |

**Contents:** [The problem](#the-problem) · [The Maple Street Dental scenario](#the-maple-street-dental-scenario) · [Demo](#demo) · [How it works](#how-it-works) · [The three receivers](#the-three-receivers) · [Quick start](#quick-start) · [Simulating Sent](#simulating-sent) · [Screenshots](#screenshots) · [What each event does](#what-each-event-does) · [Needs attention and alerts](#needs-attention-and-alerts) · [Key integration points](#key-integration-points) · [Failure behavior](#failure-behavior) · [Security design](#security-design) · [Configuration](#configuration) · [API](#api) · [Project layout](#project-layout) · [Deploying](#deploying) · [FAQ](#faq)

## Demo

<p align="center">
  <img src="docs/demo.gif" alt="A scroll through the Next.js dashboard for a dental clinic: the overview with receiver status and totals, the message list, the timeline of a reminder that failed on WhatsApp and was delivered by SMS, the Needs attention list, the Refused deliveries table and the replies with a flagged STOP" width="100%">
</p>

The recording was captured from the running dashboard. The events are sample data for a fictional dental clinic, posted to a real receiver in the same signed format Sent uses, because the Sent account behind the live tests has no WhatsApp channel. The live checks below used real deliveries.

## How it works

Every receiver exposes the same HTTP contract and the same SQLite schema, so the dashboard and the tests do not care which one runs.

<p align="center">
  <img src="docs/flow.svg" alt="Sequence of one webhook: Sent posts a signed request, the receiver checks the headers, time and signature, opens a transaction, inserts the event id, updates the message, reply and opt out tables and writes an alert row, commits and answers 200, while an error rolls back and answers 500 so Sent retries. A background worker posts the alert row to a chat webhook and records the outcome. A refused delivery is added to the refused list. The dashboard reads events, attention items and refused deliveries through the admin API." width="100%">
</p>

1. Sent posts the event to `/webhooks/sent` with the `webhook-id`, `webhook-timestamp` and `webhook-signature` headers.
2. The receiver refuses the request when the secret is missing, the body is over 1 MiB, a header is missing, the timestamp is outside the window or no signature matches. It keeps a note of each refusal in memory for `GET /api/refused`.
3. It opens one SQLite transaction with `BEGIN IMMEDIATE` and inserts the event. A duplicate id rolls back and answers `{"result": "duplicate"}`.
4. It updates the message projection, the replies table or the opt outs table, depending on the event. When `ALERT_WEBHOOK_URL` is set and the event needs a person, it also inserts a row into the `outbox` table.
5. It commits and answers `{"result": "processed"}`. Any exception, including a failed outbox insert, rolls the whole transaction back and answers 500.
6. After the answer, a background worker posts each outbox row to the alert address. The worker never runs on the webhook request.
7. The dashboard reads the stored data through the admin API with a bearer token that never reaches the browser.

## The three receivers

| | Express | FastAPI | Gin |
| --- | --- | --- | --- |
| Language | TypeScript on Node 22.13 or later | Python 3.12 or later | Go 1.26 or later |
| SQLite | `node:sqlite` | standard library `sqlite3` | `modernc.org/sqlite`, no cgo |
| Official SDK, used by the CLI | `@sentdm/sentdm` | `sentdm` | `sent-dm-go` |
| Alert requests | built in `fetch` | `httpx` | `net/http` |
| Default port | 3000 | 8000 | 8080 |
| Checks | `tsc` and Biome | Ruff and mypy in strict mode | `go vet` and `gofmt` |
| Where your logic goes | `handleDelivery` in `src/handlers.ts` | `apply_event` in `receiver/handlers.py` | `Process` in `internal/handlers/process.go` |

Each folder is a complete app with its own README, `.env.example` and `Dockerfile`. Nothing is shared between them at run time.

## Prerequisites

You need a [Sent](https://app.sent.dm) account with an API key, and one of: Node 22.13 or later, Python 3.12 or later, or Go 1.26 or later. The receiver needs a public HTTPS address to receive real events. For local work, use a tunnel such as ngrok.

## Quick start

Pick a stack. FastAPI is shown first, and the other two follow the same steps.

```bash
git clone https://github.com/sentdm-examples/webhook-receivers.git
cd webhook-receivers/fastapi
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp .env.example .env
```

Open `.env` and set `SENT_DM_API_KEY` and `ADMIN_TOKEN`. Then start the receiver, expose it and register it with Sent:

```bash
.venv/bin/python -m receiver
ngrok http 8000
.venv/bin/python -m receiver.cli register https://YOUR-TUNNEL.ngrok-free.dev
```

`register` creates the webhook at `/webhooks/sent` and writes the signing secret into `.env`. Restart the receiver so that it reads the secret, then ask Sent for a test delivery:

```bash
.venv/bin/python -m receiver.cli test
```

For Express, run `npm install`, then `npm run dev`, `npm run register -- https://YOUR-TUNNEL.ngrok-free.dev` and `npm run test:delivery`. For Gin, run `go run ./cmd/receiver`, `go run ./cmd/cli register https://YOUR-TUNNEL.ngrok-free.dev` and `go run ./cmd/cli test`.

To see the data, start the dashboard in a second terminal:

```bash
cd ../dashboard
cp .env.example .env
npm install
npm run dev
```

Set `RECEIVER_URL`, the same `ADMIN_TOKEN` and a `DASHBOARD_PASSWORD` in its `.env`, then open <http://localhost:3000>. Besides the events, messages, replies and opt outs, the dashboard has a `Needs attention` page for failed messages and replies that need a person, and a `Refused deliveries` page that shows why a delivery was turned away.

### What you will see in the terminal

Starting a receiver before it has a secret or a token prints two plain warnings, and the receiver still runs:

```text
SENT_DM_WEBHOOK_SECRET is not set. The webhook route answers 503 until you run the register command and restart.
ADMIN_TOKEN is not set. The admin API and the dashboard stay switched off.
```

Registering and testing the FastAPI receiver:

```text
$ .venv/bin/python -m receiver.cli register https://YOUR-TUNNEL.ngrok-free.dev
Webhook registered: https://YOUR-TUNNEL.ngrok-free.dev/webhooks/sent
The signing secret was saved to .env as SENT_DM_WEBHOOK_SECRET.
$ .venv/bin/python -m receiver.cli test
Test delivery sent to https://YOUR-TUNNEL.ngrok-free.dev/webhooks/sent. Test event queued for delivery
```

Without a secret the receiver answers every webhook with 503 `secret_not_configured`, so a missing setting is visible instead of silently accepting events.

## Simulating Sent

You can see the receiver handle a failed reminder, a reply or a STOP without a tunnel and without sending a real text. The scripts in `scripts/` use only the Python standard library. They sign events with your receiver's secret and post them to its webhook address.

Start a receiver that has a signing secret, then replace `whsec_YOUR_SECRET` below with the value of `SENT_DM_WEBHOOK_SECRET`. The commands use the FastAPI port. Use 3000 for Express and 8080 for Gin.

List the scenarios, then run one:

```bash
python scripts/simulate.py --list
python scripts/simulate.py --url http://localhost:8000/webhooks/sent --secret whsec_YOUR_SECRET --scenario reroute
```

The scenarios for a delivered reminder, a failure and the patient's replies are `delivered`, `reroute`, `failed`, `blocked`, `filtered`, `reply-confirm`, `reply-reschedule`, `reply-question`, `stop` and `dental-reminder`. The scenarios that the receiver must refuse or deduplicate are `bad-signature`, `old-timestamp`, `duplicate`, `missing-headers` and `wrong-secret`. The command exits with 0 when every answer is the one the scenario expects, so a refusal scenario passes when the receiver refuses it. Options are `--legacy` to sign with the version 1 headers, `--phone` to set the patient's number (the default is `+14155550100`) and `--delay` to wait that many seconds between events.

Fill the dashboard with a day of sample data:

```bash
python scripts/seed_demo.py --url http://localhost:8000/webhooks/sent --secret whsec_YOUR_SECRET
```

Post one stored event again with a fresh timestamp. The default answers `duplicate`, and `--new-id` processes it as a new delivery. Use an id from the `events` table of the database that the receiver uses:

```bash
python scripts/replay.py --db fastapi/data/events.db --event-id EVENT_ID --url http://localhost:8000/webhooks/sent --secret whsec_YOUR_SECRET
python scripts/replay.py --db fastapi/data/events.db --event-id EVENT_ID --url http://localhost:8000/webhooks/sent --secret whsec_YOUR_SECRET --new-id
```

After a refusal scenario, read `GET /api/refused` to see the entry, as [docs/troubleshooting.md](docs/troubleshooting.md) shows.

## Live checks

All three receivers were registered with a real Sent account through their own `register` commands, one after the other behind the same tunnel. Each one answered the `test` command, then received a real text sent to a verified number and stored `message.queued`, `message.routed`, `message.sent` and `message.delivered` as version 2 deliveries, ending with the message as `DELIVERED`. The webhooks were deleted afterwards. The account has no WhatsApp channel, so a real WhatsApp to SMS reroute was not run. The reroute is covered by tests that post the same sequence of signed events.

## Screenshots

The screenshots come from the running dashboard with sample data for a fictional dental clinic.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/overview.png" alt="Dashboard overview with the receiver status, the totals and the events table"></td>
    <td width="50%"><img src="docs/screenshots/messages.png" alt="Message list with a status for each message and the reason code for failed ones"></td>
  </tr>
  <tr>
    <td align="center">The overview shows the receiver status and every stored event.</td>
    <td align="center">The message list shows the latest status of each reminder.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/attention.png" alt="The Needs attention page with failed and blocked reminders, a patient reply and the alert outbox counts"></td>
    <td width="50%"><img src="docs/screenshots/refused.png" alt="The Refused deliveries page with the check, the header names, the body size and the clock skew of each refused delivery"></td>
  </tr>
  <tr>
    <td align="center">The Needs attention page lists the reminders and replies that a person has to handle.</td>
    <td align="center">The Refused deliveries page shows which check turned each delivery away.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/route-timeline.png" alt="Timeline of a message that failed on WhatsApp and was delivered by SMS"></td>
    <td width="50%"><img src="docs/screenshots/failed-message.png" alt="A failed message with the reason code DELIVERY_003 and its reason"></td>
  </tr>
  <tr>
    <td align="center">A reroute shows the failed WhatsApp route and the SMS route that delivered.</td>
    <td align="center">A failed message keeps its reason code and reason.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/replies.png" alt="Inbound replies with STOP and HELP flagged as compliance keywords"></td>
    <td width="50%"><img src="docs/screenshots/payload.png" alt="Dialog with the parsed payload of a message.failed event"></td>
  </tr>
  <tr>
    <td align="center">Replies flag the keywords that Sent handles itself.</td>
    <td align="center">Any event opens its parsed payload.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/sign-in.png" alt="Dashboard sign in page"></td>
    <td width="50%" align="center"><img src="docs/screenshots/mobile.png" alt="The dashboard overview on a phone" width="260"></td>
  </tr>
  <tr>
    <td align="center">The dashboard sits behind a password because it shows phone numbers.</td>
    <td align="center">The pages stack into cards on a phone.</td>
  </tr>
</table>

## What each event does

| Event | What the receiver does |
| --- | --- |
| `message.queued`, `routed`, `sent`, `delivered`, `read`, `failed`, `filtered`, `blocked`, `scheduled`, `cancelled` | Stores the event and updates the message row. Failed, filtered and blocked events keep `reason_code` and `reason`, and they queue an alert when the update changed the message. |
| `message.received` | Stores the event and adds a row to `replies`, with `compliance_keyword` set for stop, cancel, unsubscribe, quit, end, start, unstop, subscribe, help and info. A reply that is not one of those words queues an alert. |
| `contact.opt_out`, `contact.opt_in` | Stores the event and records the contact's latest choice in `opt_outs`. An older event never overwrites a newer one. A change queues an alert. |
| `templates.*`, `channel.*`, `link.*`, `call.*` and anything new | Stores the event only. |

Message statuses follow event time. A later event replaces an earlier one, a `DELIVERED` message can become `READ` and never goes back, and a `QUEUED` event after a `FAILED` one, which is how a reroute starts, replaces the failure.

The replies C and R from the clinic's reminders are not compliance keywords, so they are stored as ordinary replies. The receiver stores and alerts, and your code decides what C and R mean. [docs/use-cases.md](docs/use-cases.md) shows how.

## Needs attention and alerts

Two things tell the clinic's front desk that a person is needed. Both exist in all three receivers and in the dashboard.

The attention list holds the messages whose current status is `FAILED`, `BLOCKED` or `FILTERED` and the replies that are not compliance keywords. Read it with `GET /api/attention` or on the `Needs attention` page. An item leaves the list when someone resolves it with `POST /api/attention/{id}/resolve` or with the `Mark handled` button. The list shows only the current state. A message that failed on WhatsApp and was rerouted leaves the list when its next event arrives, and a new failure of a resolved message puts it back. A resolved reply stays resolved.

Alerts are optional. Set `ALERT_WEBHOOK_URL` to a Slack incoming webhook address and each of these events queues one alert:

- A message fails, is blocked or is filtered, and the event changed the stored message.
- A new reply arrives that is not a compliance keyword.
- A contact opts out or opts back in, and the event changed the stored choice.

A duplicate delivery queues nothing, and a late or older event queues nothing. Phone numbers are masked in the text, and reply text is sent as the patient typed it:

```text
Message failed (8ba7b830-9dad-11d1-80b4-00c04fd430c8) to +1******0100 on sms. DELIVERY_003: No sender number is active.
Reply from +1******0148: Can I move my cleaning to Friday?
Contact +1******0100 opted out (source INBOUND_KEYWORD).
```

The alert row is written in the same transaction as the event. A background worker posts `{"text": "..."}` to the address, one row at a time, and never follows a redirect. A status outside 200 to 299, a timeout or a network error is a failure. The worker retries with a wait that starts at `ALERT_BACKOFF_MS` and doubles up to one hour, until `ALERT_RETRY_ATTEMPTS` is used up, and then it marks the row as failed. The webhook route never waits for the worker, so a slow or unreachable alert address does not change any answer to Sent. `GET /api/attention` returns the outbox counts and the last error. Pending rows survive a restart, and a row that was in flight when the process stopped is sent again, so an alert can arrive twice.

The receiver does not send texts. Your own code does that through the Sent API.

## Key integration points

The signature scheme is the same in every language. The secret is base64, not text, and the signed content is the id, the timestamp and the exact body bytes, joined by dots ([`express/src/verify.ts`](express/src/verify.ts), [`fastapi/receiver/verify.py`](fastapi/receiver/verify.py), [`gin/internal/verify/verify.go`](gin/internal/verify/verify.go)):

```ts
const key = Buffer.from(secret.slice('whsec_'.length), 'base64');
const mac = createHmac('sha256', key);
mac.update(`${signedId}.${timestamp}.`);
mac.update(rawBody);
const expected = Buffer.from(`v1,${mac.digest('base64')}`);
```

```python
key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
signed = f"{delivery.signed_id}.{delivery.timestamp}.".encode() + body
digest = hmac.new(key, signed, hashlib.sha256).digest()
```

```go
mac := hmac.New(sha256.New, key)
mac.Write([]byte(id + "." + timestamp + "."))
mac.Write(body)
expected := []byte("v1," + base64.StdEncoding.EncodeToString(mac.Sum(nil)))
```

The event and everything it changes live in one transaction, which is what makes retries safe. This is the FastAPI version, shortened from [`fastapi/receiver/main.py`](fastapi/receiver/main.py):

```python
con.execute("BEGIN IMMEDIATE")
cursor = con.execute(
    "INSERT INTO events (id, field, event, message_id, event_timestamp, received_at,"
    " signature_version, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
    (event_id, field, event_name, message_id, event_at, received_at, version, body),
)
if cursor.rowcount == 0:
    con.execute("ROLLBACK")
    return "duplicate"
apply_event(con, event_id, field, event_name, payload, event_at, received_at, alerts)
con.execute("COMMIT")
return "processed"
```

## Failure behavior

| What goes wrong | What the receiver does |
| --- | --- |
| `SENT_DM_WEBHOOK_SECRET` is empty | Answers 503 `secret_not_configured` before reading the body. |
| A header is missing | Answers 400 `missing_headers`. |
| The timestamp is not an integer | Answers 400 `invalid_timestamp`. |
| The timestamp is more than 300 seconds off | Answers 401 `timestamp_out_of_range`. |
| No signature matches, including a body changed by one byte | Answers 401 `signature_mismatch` and stores nothing. |
| The body is not a JSON object with a string `field` | Answers 400 `invalid_payload` after the signature check and stores nothing. |
| The body is over 1 MiB | Answers 413 `payload_too_large`. |
| The JSON is not valid UTF-8 or holds `NaN` | Answers 400 `invalid_payload` after the signature check and stores nothing. Answering 500 would make Sent retry it forever. |
| The JSON is nested deeper than 64 levels | Answers 400 `invalid_payload` after the signature check and stores nothing. |
| A query parameter is malformed or repeated | Answers 400 `invalid_query`. |
| Any refusal above | Keeps a note in memory, readable with `GET /api/refused`, without the body, a signature or a header value. |
| The same event arrives again, even 16 times at once | Processes it once and answers `duplicate` for the rest. |
| Your handler throws | Rolls back, stores nothing and answers 500 `processing_failed`. The retry is processed normally. |
| The alert row cannot be inserted | Rolls the whole event back and answers 500 `processing_failed`, so Sent delivers the event again. |
| The alert endpoint is down, slow or answers an error | The webhook answer is not affected. The worker retries with doubling waits up to `ALERT_RETRY_ATTEMPTS`, then marks the alert as failed. The counts and the last error show in `GET /api/attention`. |
| `ALERT_WEBHOOK_URL` is not an `https://` address, or an `http://` address on localhost | The receiver stops at startup with a message that names the variable. |
| Events arrive out of order | The message keeps the newest state, and a delivered message never moves back. |
| The secret was just rotated | Accepts a header with two signatures when either one matches. |
| Old events pile up | Events older than `RETENTION_DAYS` are deleted at startup and every hour, 1000 at a time, while the receiver keeps answering. A large backlog after an outage or a lower `RETENTION_DAYS` no longer delays startup. Alerts and resolved items are kept. |
| The database is locked by another request | Waits up to 5 seconds before failing the request. |

Sent retries a version 2 webhook after 5 seconds, 5 minutes, 30 minutes and 2 hours, and it turns the webhook off after ten events in a row fail. Answer 2xx whenever the event is stored, and answer a non 2xx status only when it is not.

## Security design

The webhook route only trusts the signature. It checks the secret and the size before it reads the body, and it verifies the signature before it parses the JSON. Token and signature comparisons are constant time.

The admin API needs `Authorization: Bearer <ADMIN_TOKEN>`, and it stays switched off with 403 `admin_disabled` while the token is empty. The dashboard keeps that token on its server, signs users in with a password and an `HttpOnly` session cookie, and rate limits wrong passwords.

The alert address is never written to a log, an API response or an error, and phone numbers in alert texts are masked. The list of refused deliveries holds header names and sizes but never a body, a signature, a secret or a header value.

Stored events contain phone numbers and message text. Serve the receiver over HTTPS, keep the tokens private and lower `RETENTION_DAYS` when you do not need history. `.env` and the database files are in `.gitignore`, and [SECURITY.md](SECURITY.md) explains how to report a vulnerability.

## Configuration

All settings are environment variables, usually kept in `.env`. A variable that is already set in the environment, even with an empty value, wins over `.env`. Each folder has its own `.env.example`.

| Variable | Default | Where | Description |
| --- | --- | --- | --- |
| `SENT_DM_WEBHOOK_SECRET` | empty | receivers | Signing secret, written by `register`. Empty means 503 on the webhook route. |
| `SENT_DM_API_KEY` | empty | receivers | API key for the `register` and `test` commands only. |
| `ADMIN_TOKEN` | empty | receivers, dashboard | Bearer token for `/api/*`. The dashboard needs the same value. |
| `DATABASE_PATH` | `./data/events.db` | receivers | SQLite file. The folder is created when missing. |
| `RETENTION_DAYS` | `30` | receivers | Days to keep events, from 0 to 36500. `0` keeps everything. |
| `PORT` | 3000, 8000 or 8080 | receivers, dashboard | HTTP port, from 1 to 65535. |
| `ALERT_WEBHOOK_URL` | empty | receivers | Slack incoming webhook compatible address for alerts. Empty switches alerts off. It must start with `https://`, or with `http://` when the host is `localhost`, `127.0.0.1` or `[::1]`. Any other value stops the receiver at startup. |
| `ALERT_RETRY_ATTEMPTS` | `5` | receivers | Tries per alert before it is marked as failed, from 1 to 20. |
| `ALERT_BACKOFF_MS` | `5000` | receivers | Wait after the first failed try, in milliseconds. It doubles on each further try and stops at one hour. From 0 to 3600000. |
| `ALERT_TIMEOUT_MS` | `10000` | receivers | Time limit for one request to the alert address, in milliseconds, from 100 to 60000. |
| `RECEIVER_URL` | `http://localhost:8000` | dashboard | Address of the receiver to show. |
| `DASHBOARD_PASSWORD` | empty | dashboard | Password for the dashboard. Empty shows a setup message only. |

## API

The webhook and health routes are open. Everything under `/api` needs the bearer token. Every `GET` route also answers `HEAD`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/healthz` | Liveness check. |
| `GET` | `/` | Names the service and the stack. |
| `POST` | `/webhooks/sent` | Receives Sent webhooks. |
| `GET` | `/api/events` | Stored events, newest first. Filter with `field` or `messageId`, page with `limit` and `before`. |
| `GET` | `/api/messages` | The latest status of every message. |
| `GET` | `/api/messages/:id` | One message and its events, oldest first. |
| `GET` | `/api/replies` | Inbound texts with the compliance keyword flag. |
| `GET` | `/api/opt-outs` | The latest opt out choice of each contact. |
| `GET` | `/api/stats` | Totals and a count per event family. |
| `GET` | `/api/attention` | Failed, blocked and filtered messages and replies that need a person, newest first, with the alert outbox counts. Page size with `limit`, from 1 to 200. |
| `POST` | `/api/attention/{id}/resolve` | Marks an item handled. The id is `message:` or `reply:` followed by the message id. Answers 404 `not_found` for any other id. |
| `GET` | `/api/refused` | The last 50 refused webhook deliveries, newest first, kept in memory. |

```bash
curl -H "Authorization: Bearer $ADMIN_TOKEN" "http://localhost:8000/api/events?limit=5&field=message"
curl -H "Authorization: Bearer $ADMIN_TOKEN" http://localhost:8000/api/attention
curl -X POST -H "Authorization: Bearer $ADMIN_TOKEN" "http://localhost:8000/api/attention/message:MESSAGE_ID/resolve"
```

Every error has the same shape, `{"error": "A plain sentence.", "code": "snake_case"}`, in all three receivers.

## Project layout

```text
webhook-receivers/
├── express/
│   └── src/
│       ├── verify.ts       Signature check
│       ├── handlers.ts     Event handlers, where your logic goes
│       ├── app.ts          Routes, size limit and the webhook transaction
│       ├── admin.ts        Admin API
│       ├── outbox.ts       Alert texts, the outbox insert and the background worker
│       ├── refused.ts      The last 50 refused deliveries, in memory
│       ├── cli.ts          register and test commands
│       ├── config.ts       Environment and .env loading
│       ├── db.ts           SQLite schema and connection
│       └── retention.ts    Hourly pruning of old events
├── fastapi/
│   └── receiver/
│       ├── verify.py       Signature check
│       ├── handlers.py     Event handlers, where your logic goes
│       ├── main.py         Routes, size limit and the webhook transaction
│       ├── admin.py        Admin API
│       ├── outbox.py       Alert texts, the outbox insert and the background worker
│       ├── refused.py      The last 50 refused deliveries, in memory
│       ├── cli.py          register and test commands
│       ├── config.py       Environment and .env loading
│       ├── db.py           SQLite schema and connection
│       └── retention.py    Hourly pruning of old events
├── gin/
│   ├── cmd/
│   │   ├── receiver/       The server
│   │   └── cli/            register and test commands
│   └── internal/
│       ├── verify/         Signature check
│       ├── handlers/       Webhook route and event handlers, where your logic goes
│       ├── outbox/         Alert texts, the outbox insert and the background worker
│       ├── refused/        The last 50 refused deliveries, in memory
│       ├── admin/          Admin API
│       ├── config/         Environment and .env loading
│       ├── db/             SQLite schema and connection
│       └── retention/      Hourly pruning of old events
├── dashboard/              Next.js dashboard for any of the three
├── tests/                  Black-box suite that starts each receiver as a subprocess
├── scripts/
│   ├── simulate.py         Posts signed scenario events to a receiver
│   ├── replay.py           Posts a stored event again with a fresh signature
│   ├── seed_demo.py        Fills a receiver with a day of sample data
│   ├── sentsim.py          Shared signing and scenario code for the three scripts above
│   └── lint_prose.py       Prose check used by CI
├── docs/
│   ├── troubleshooting.md  Why a delivery is refused or missing, and the fix
│   ├── use-cases.md        Recipes for Maple Street Dental
│   ├── banner.svg          The banner
│   ├── flow.svg            The diagram of one webhook
│   ├── demo.gif            The demo recording
│   └── screenshots/        Dashboard screenshots
└── render.yaml             Render blueprint for the FastAPI receiver and the dashboard
```

Each receiver keeps its verifier, its handlers, its alert outbox, its admin routes and its retention job in separate files, so you can copy only the part you need. The folder READMEs list them.

## Deploying

### One click on Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/sentdm-examples/webhook-receivers)

The button reads `render.yaml` and creates two services: the FastAPI receiver and the dashboard. The receiver runs on the Starter plan with a 1 GB disk, because SQLite needs a disk that survives restarts, and the free plan has neither a disk nor an always-on process. The dashboard runs on the free plan, so its first page load after a quiet period is slow.

1. Click the button. Render asks for `SENT_DM_API_KEY`, `DASHBOARD_PASSWORD` and `ALERT_WEBHOOK_URL`. Leave `SENT_DM_WEBHOOK_SECRET` empty for now, and leave `ALERT_WEBHOOK_URL` empty to keep alerts off.
2. After the first deploy, copy the address of `webhook-receiver`, for example `https://webhook-receiver-abcd.onrender.com`.
3. On your own machine, follow Quick start with the same API key and run `register` with that address. It prints the webhook it created and writes the signing secret into your local `.env`.
4. Copy `SENT_DM_WEBHOOK_SECRET` from that `.env` into the `webhook-receiver` environment on Render. Render redeploys and the webhook route starts verifying signatures.
5. Open the `webhook-dashboard` address and sign in with `DASHBOARD_PASSWORD`. The dashboard already knows the receiver address and the admin token, because the blueprint connects them.

The blueprint needs a Render account. The receiver runs on the Starter plan because it needs a disk, and the Express and Gin receivers are not part of the button. Use their Dockerfiles for those.

### Anywhere else

Each folder builds with its own `Dockerfile`. Run one receiver and the dashboard side by side, give the receiver a persistent volume for `DATABASE_PATH`, put both behind HTTPS and make your proxy set `X-Forwarded-For` so that the dashboard rate limits the real client address. Register the public address of the receiver with the `register` command.

Each image builds and starts, and each receiver answered a signed delivery and showed the stored message through the admin API. The Dockerfiles run the server as the main process, so `docker stop` reaches it and lets in-flight requests finish.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for the checks to run before a pull request and [SECURITY.md](SECURITY.md) for reporting a vulnerability. The project is under the [MIT License](LICENSE).

## FAQ

**Why does each receiver have its own folder instead of a shared library?**

These are starters that people copy into their own projects. A shared library would make you copy two things and learn a third.

**Why SQLite?**

It keeps the starter to one file and gives real transactions. Switching to Postgres means changing `db` in your copy, and the transaction shape stays the same.

**Why answer after the work instead of acknowledging first?**

The work is a few indexed writes, so it finishes in milliseconds. Doing it before answering means a failure becomes a 500 and Sent retries, instead of an event being lost after a 200. Slow work, such as posting an alert to chat, goes into the outbox and runs after the answer.

**Why does a refused delivery not show up in the events table?**

The events table holds only deliveries that passed every check and were stored. A refused delivery is turned away before anything is written, and Sent retries it. Read `GET /api/refused` or open the `Refused deliveries` page to see why, and follow [docs/troubleshooting.md](docs/troubleshooting.md).

**Why does the receiver not send texts?**

The receiver listens to what Sent reports. Sending is a separate job that your own code does through the Sent API, and keeping the two apart means a failure in your sending code cannot stop events from being stored.

**Can I use Slack or another chat tool?**

The alert worker posts `{"text": "..."}`, the body of a Slack incoming webhook, so Slack works as it is. Another tool works when it accepts that body at an `https://` address, or you can write your own sender in the handler file and a worker.

**What if my alert endpoint is down?**

The webhook answer does not change, because the worker runs after the answer. It retries with doubling waits up to `ALERT_RETRY_ATTEMPTS` times and then marks the alert as failed. `GET /api/attention` shows the counts and the last error, and the item stays on the `Needs attention` list either way.

**Can I run the receiver without the dashboard?**

Yes. The dashboard only reads the admin API, and the receiver works on its own.

**Do I need WhatsApp or RCS to use this?**

No. The receivers handle events from every channel, and they work with only SMS connected.

**How do I add my own logic?**

Edit the handler file named in the table above. Your code runs inside the transaction that stores the event, so a failure there rolls the event back and Sent retries it. Keep it to quick database writes and put slow work in a worker.
