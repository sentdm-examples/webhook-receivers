import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from . import admin, refused
from .config import MAX_BODY_BYTES, MAX_NESTING, load_config
from .db import connect, init_db, now_iso, parse_time
from .handlers import apply_event
from .outbox import run_worker
from .retention import prune_first_batch, prune_in_background
from .verify import HeaderError, check_timestamp, read_headers, signature_matches

logger = logging.getLogger("uvicorn.error")


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code}, status_code=status)


class PayloadTooLarge(Exception):
    pass


SURROGATE_ESCAPE = re.compile(
    r"\\\\|(\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2})|\\u[dD][89a-fA-F][0-9a-fA-F]{2}"
)


def reject_constant(name: str) -> None:
    raise ValueError(name)


def nesting(value: Any) -> int:
    if isinstance(value, dict):
        children: Any = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return 0
    return 1 + max(map(nesting, children), default=0)


def parse_envelope(text: str) -> Any:
    # sqlite3 cannot bind a lone surrogate, which a truncated emoji in an SMS can produce as a JSON escape.
    # Node and Go turn it into U+FFFD, so do the same.
    safe = SURROGATE_ESCAPE.sub(lambda m: m.group(0) if m.group(1) or m.group(0) == "\\\\" else "\\ufffd", text)
    return json.loads(safe, parse_constant=reject_constant)


async def read_limited_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise PayloadTooLarge
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise PayloadTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def store_delivery(
    path: str,
    event_id: str,
    version: int,
    body: str,
    envelope: dict[str, Any],
    payload: dict[str, Any],
    alerts: bool,
) -> str:
    received_at = now_iso()
    event = envelope.get("event")
    event_name = event if isinstance(event, str) else None
    message_id = payload.get("message_id")
    event_at = parse_time(envelope.get("timestamp")) or received_at
    con = connect(path)
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            cursor = con.execute(
                "INSERT INTO events (id, field, event, message_id, event_timestamp, received_at,"
                " signature_version, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (
                    event_id,
                    envelope["field"],
                    event_name,
                    message_id if isinstance(message_id, str) else None,
                    event_at,
                    received_at,
                    version,
                    body,
                ),
            )
            if cursor.rowcount == 0:
                con.execute("ROLLBACK")
                return "duplicate"
            apply_event(con, event_id, envelope["field"], event_name, payload, event_at, received_at, alerts)
            con.execute("COMMIT")
            return "processed"
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def create_app() -> FastAPI:
    config = load_config()
    if not config.webhook_secret:
        logger.warning(
            "SENT_DM_WEBHOOK_SECRET is not set. "
            "The webhook route answers 503 until you run the register command and restart."
        )
    if not config.admin_token:
        logger.warning("ADMIN_TOKEN is not set. The admin API and the dashboard stay switched off.")
    try:
        init_db(config.database_path)
    except (OSError, sqlite3.Error) as exc:
        raise SystemExit(f"Cannot open the database at {config.database_path}: {exc}") from None
    prune_first_batch(config.database_path, config.retention_days)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        tasks: list[asyncio.Task[None]] = []
        if config.retention_days > 0:
            tasks.append(asyncio.create_task(prune_in_background(config.database_path, config.retention_days)))
        if config.alert_webhook_url:
            tasks.append(asyncio.create_task(run_worker(config)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            # Wait so a cancelled alert request is closed before the server stops.
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.state.config = config
    app.include_router(admin.router)

    @app.middleware("http")
    async def common_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        try:
            response = await call_next(request)
        except Exception:
            response = error_response(500, "internal_error", "The server hit an unexpected error.")
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return error_response(404, "not_found", "The requested resource was not found.")
        if exc.status_code == 405:
            return error_response(405, "method_not_allowed", "This method is not allowed on this path.")
        return error_response(exc.status_code, "http_error", "The request could not be handled.")

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return error_response(400, "invalid_request", "The request is not valid.")

    @app.exception_handler(admin.ApiError)
    async def api_error(_: Request, exc: admin.ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, __: Exception) -> JSONResponse:
        return error_response(500, "internal_error", "The server hit an unexpected error.")

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.api_route("/", methods=["GET", "HEAD"])
    async def root() -> dict[str, str]:
        return {"service": "webhook-receiver", "stack": "fastapi"}

    @app.post("/webhooks/sent")
    async def receive(request: Request) -> JSONResponse:
        def refuse(status: int, code: str, message: str, body_bytes: int | None) -> JSONResponse:
            refused.record(request.headers, status, code, body_bytes)
            return error_response(status, code, message)

        if not config.webhook_secret:
            return refuse(503, "secret_not_configured", "SENT_DM_WEBHOOK_SECRET is not set.", None)
        try:
            body = await read_limited_body(request)
        except PayloadTooLarge:
            return refuse(413, "payload_too_large", "The request body is larger than 1 MiB.", None)
        try:
            delivery = read_headers(request.headers)
            check_timestamp(delivery.timestamp, time.time())
        except HeaderError as exc:
            return refuse(exc.status, exc.code, exc.message, len(body))
        if not signature_matches(config.webhook_secret, delivery, body):
            return refuse(401, "signature_mismatch", "The signature does not match.", len(body))
        text = ""
        try:
            text = body.decode("utf-8")
            envelope = parse_envelope(text)
            if nesting(envelope) > MAX_NESTING:
                envelope = None
        except (ValueError, RecursionError):
            envelope = None
        payload = envelope.get("payload", {}) if isinstance(envelope, dict) else None
        if (
            not isinstance(envelope, dict)
            or not isinstance(envelope.get("field"), str)
            or not isinstance(payload, dict)
        ):
            return refuse(400, "invalid_payload", "The body must be a JSON object with a string field.", len(body))
        try:
            result = await run_in_threadpool(
                store_delivery,
                config.database_path,
                delivery.event_id,
                delivery.version,
                text,
                envelope,
                payload,
                bool(config.alert_webhook_url),
            )
        except Exception:
            return refuse(500, "processing_failed", "The event could not be processed. Retry later.", len(body))
        return JSONResponse({"result": result, "eventId": delivery.event_id})

    return app


app = create_app()
