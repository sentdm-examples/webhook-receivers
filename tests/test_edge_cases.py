import gzip
import json
import random
import re
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
import pytest

from conftest import (
    ADMIN,
    ROOT,
    admin,
    deliver,
    envelope,
    iso,
    message_event,
    now_ts,
    raw_request,
    sign,
    start_server,
)

ISO_MS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
MAX_BODY = 1_048_576


def mid() -> str:
    return str(uuid.uuid4())


def message(srv, message_id: str) -> dict:
    response = admin(srv, f"/api/messages/{quote(message_id, safe='')}")
    assert response.status_code == 200, response.text
    return response.json()["message"]


def events_of(srv, **params) -> list[dict]:
    return admin(srv, "/api/events", limit=200, **params).json()["events"]


def body_of(document: dict) -> bytes:
    return json.dumps(document).encode()


def post_raw(srv, body: bytes, *, wid: str | None = None, ts: str | None = None, signature: str | None = None, headers: dict | None = None, content_type: str | None = "application/json") -> httpx.Response:
    """Posts a body with a valid version 2 signature unless the arguments override it."""
    event_id = wid or mid()
    stamp = ts if ts is not None else str(now_ts())
    sent = {"webhook-id": event_id, "webhook-timestamp": stamp, "webhook-signature": signature or sign(event_id, stamp, body)}
    if content_type:
        sent["Content-Type"] = content_type
    sent.update(headers or {})
    return srv.client.post("/webhooks/sent", content=body, headers=sent)


def code_of(response: httpx.Response) -> str:
    body = response.json()
    return body.get("code") or body.get("result")


# ---------------------------------------------------------------------------
# Routing, methods and response headers
# ---------------------------------------------------------------------------

UNKNOWN_PATHS = ["/healthz/", "/HEALTHZ", "/Healthz", "/api/stats/", "/API/stats", "/api/", "/api", "/api//stats", "//healthz", "/webhooks/sent/", "/Webhooks/Sent", "/api/nope", "/webhooks", "/index.html", "/favicon.ico", "/.env", "/api/messages/a/b", "/docs", "/redoc", "/openapi.json", "/swagger", "/metrics"]


@pytest.mark.parametrize("path", UNKNOWN_PATHS)
def test_near_miss_paths_are_unknown_and_answer_404_with_or_without_a_token(srv, path):
    for headers in ({}, {"Authorization": f"Bearer {ADMIN}"}):
        status, _, body = raw_request(srv, "GET", path, headers)
        assert status == 404, path
        assert json.loads(body)["code"] == "not_found"


def test_head_requests_are_answered_like_get_without_a_body(srv):
    for path, token in (("/healthz", None), ("/", None), ("/api/stats", ADMIN), ("/api/events", ADMIN), ("/api/messages", ADMIN)):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = srv.client.head(path, headers=headers)
        assert response.status_code == 200, path
        assert response.content == b""
        assert response.headers["x-content-type-options"] == "nosniff"
    assert srv.client.head("/api/stats").status_code == 401
    assert srv.client.head("/nope").status_code == 404
    assert srv.client.head("/webhooks/sent").status_code == 405


WRITE_METHODS = ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


@pytest.mark.parametrize("method", WRITE_METHODS)
def test_wrong_methods_on_read_routes_answer_405_even_without_a_token(srv, method):
    for path in ("/healthz", "/", "/api/stats", "/api/events", "/api/messages", "/api/messages/x", "/api/replies", "/api/opt-outs"):
        response = srv.client.request(method, path)
        assert response.status_code == 405, (method, path)
        assert response.json()["code"] == "method_not_allowed"
    if srv.stack == "fastapi":
        pytest.skip("FastAPI does not send Allow yet")
    assert response.headers["allow"] == "GET, HEAD"


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_the_webhook_route_accepts_only_post(srv, method):
    response = srv.client.request(method, "/webhooks/sent")
    assert response.status_code == 405 and response.json()["code"] == "method_not_allowed"
    if srv.stack == "fastapi":
        pytest.skip("FastAPI does not send Allow yet")
    assert response.headers["allow"] == "POST"


def test_every_kind_of_response_carries_the_security_headers_and_json(srv):
    checks = [
        (srv.client.get("/healthz"), 200),
        (srv.client.get("/nope"), 404),
        (srv.client.post("/healthz"), 405),
        (srv.client.get("/api/stats"), 401),
        (admin(srv, "/api/events", limit=0), 400),
        (admin(srv, "/api/messages/missing"), 404),
        (deliver(srv, message_event(mid(), "QUEUED", 0), drop=("webhook-signature",)), 400),
        (deliver(srv, message_event(mid(), "QUEUED", 0), timestamp=now_ts() - 1000), 401),
        (post_raw(srv, b"x" * (MAX_BODY + 1)), 413),
        (post_raw(srv, b"not json"), 400),
    ]
    for response, status in checks:
        assert response.status_code == status, response.text
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-type"].startswith("application/json")
        if status >= 400:
            assert set(response.json()) == {"error", "code"}
            assert re.fullmatch(r"[a-z][a-z_]*", response.json()["code"])
            assert response.json()["error"].endswith(".")
    for path in ("/api/stats", "/api/events", "/api/zzz", "/api/"):
        assert srv.client.get(path).headers["cache-control"] == "no-store", path
        assert admin(srv, path).headers["cache-control"] == "no-store", path
    assert "cache-control" not in srv.client.get("/healthz").headers


def test_no_cors_headers_are_sent_and_preflight_is_refused(srv):
    origin = {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}
    for method, path in (("GET", "/healthz"), ("OPTIONS", "/api/stats"), ("OPTIONS", "/webhooks/sent"), ("GET", "/api/stats")):
        response = srv.client.request(method, path, headers={**origin, "Authorization": f"Bearer {ADMIN}"})
        assert not [name for name in response.headers if name.startswith("access-control-")], (method, path)
    assert srv.client.options("/api/stats", headers=origin).status_code == 405


def test_the_server_does_not_announce_its_framework(srv):
    for path in ("/healthz", "/nope"):
        headers = srv.client.get(path).headers
        assert "x-powered-by" not in headers
        assert "express" not in headers.get("server", "").lower()


@pytest.mark.parametrize("path", ["/api/messages/%E0%A4%A", "/api/messages/%ff", "/api/messages/%00", "/api/messages/%25", "/api/messages/%C3%A9", "/api/messages/a%20b", "/api/messages/a%2Fb", "/api/messages/..%2F..%2Fetc%2Fpasswd", "/api/messages/%2e%2e"])
def test_odd_ids_in_the_message_path_never_answer_500(srv, path):
    status, headers, body = raw_request(srv, "GET", path, {"Authorization": f"Bearer {ADMIN}"})
    assert status in (400, 404), (path, status, body)


def test_a_message_id_with_special_characters_round_trips_through_the_api(srv):
    for message_id in ["Maple Street #1", "o'brien; DROP TABLE messages;--", "100%_done", "caf\u00e9-\u2615", "a/b"]:
        deliver(srv, message_event(message_id, "QUEUED", 0))
        listed = events_of(srv, messageId=message_id)
        assert listed and all(event["messageId"] == message_id for event in listed)
        if "/" not in message_id:
            assert message(srv, message_id)["messageId"] == message_id


# ---------------------------------------------------------------------------
# Signature headers and timestamps
# ---------------------------------------------------------------------------


def test_header_names_are_case_insensitive(srv):
    document = message_event(mid(), "QUEUED", 0)
    body = body_of(document)
    ts = str(now_ts())
    event_id = mid()
    signature = sign(event_id, ts, body)
    for names in (("WEBHOOK-ID", "WEBHOOK-TIMESTAMP", "WEBHOOK-SIGNATURE"), ("Webhook-Id", "Webhook-Timestamp", "Webhook-Signature")):
        headers = dict(zip(names, (event_id, ts, signature), strict=True))
        status, _, _ = raw_request(srv, "POST", "/webhooks/sent", headers, body)
        assert status == 200, names
    config = "cfg-" + mid()
    version_one = {"X-WEBHOOK-ID": config, "X-WEBHOOK-EVENT-ID": mid(), "X-WEBHOOK-TIMESTAMP": ts, "X-WEBHOOK-SIGNATURE": sign(config, ts, body)}
    assert raw_request(srv, "POST", "/webhooks/sent", version_one, body)[0] == 200


def test_version_two_headers_take_precedence_and_an_empty_webhook_id_is_missing_headers(srv):
    document = message_event(mid(), "QUEUED", 0)
    both = deliver(srv, document, headers={"X-Webhook-ID": "cfg", "X-Webhook-Event-ID": "other", "X-Webhook-Timestamp": "1", "X-Webhook-Signature": "v1,nonsense"})
    assert both.status_code == 200 and both.json()["result"] == "processed"
    assert srv.sql("SELECT signature_version FROM events WHERE id = ?", (both.json()["eventId"],)) == [(2,)]
    empty = deliver(srv, document, headers={"webhook-id": "", "X-Webhook-ID": "cfg", "X-Webhook-Event-ID": mid()})
    assert empty.status_code == 400 and empty.json()["code"] == "missing_headers"


def test_empty_header_values_count_as_missing(srv):
    document = message_event(mid(), "QUEUED", 0)
    for name in ("webhook-timestamp", "webhook-signature"):
        response = deliver(srv, document, headers={name: ""})
        assert response.status_code == 400 and response.json()["code"] == "missing_headers", name
    for name in ("X-Webhook-ID", "X-Webhook-Event-ID", "X-Webhook-Timestamp", "X-Webhook-Signature"):
        response = deliver(srv, document, version=1, headers={name: ""})
        assert response.status_code == 400 and response.json()["code"] == "missing_headers", name


def signature_cases(good: str) -> list[tuple[str, str, int]]:
    return [
        ("single token", good, 200),
        ("old token first", f"v1,AAAA {good}", 200),
        ("old token last", f"{good} v1,AAAA", 200),
        ("several spaces", f"v1,AAAA     {good}", 200),
        ("tab separator", f"v1,AAAA\t{good}", 200),
        ("two identical tokens", f"{good} {good}", 200),
        ("two hundred wrong tokens then the right one", " ".join(["v1,AAAA"] * 200) + " " + good, 200),
        ("other versions are ignored", f"v2,AAAA {good}", 200),
        ("a comma is not a separator", f"v1,AAAA,{good}", 401),
        ("a semicolon is not a separator", f"v1,AAAA;{good}", 401),
        ("no version prefix", good[3:], 401),
        ("upper case version prefix", "V1," + good[3:], 401),
        ("equals sign instead of comma", good.replace("v1,", "v1=", 1), 401),
        ("only the prefix", "v1,", 401),
        ("only garbage", "!!", 401),
        ("truncated signature", good[:-4], 401),
        ("signature with an extra character", good + "A", 401),
        ("signature with a changed last character", good[:-2] + ("A" if good[-2] != "A" else "B") + good[-1], 401),
    ]


@pytest.mark.parametrize("index", range(len(signature_cases("v1,x"))), ids=[case[0] for case in signature_cases("v1,x")])
def test_signature_header_forms(srv, index):
    event_id = mid()
    body = body_of(message_event(mid(), "QUEUED", 0))
    ts = str(now_ts())
    label, header, status = signature_cases(sign(event_id, ts, body))[index]
    response = post_raw(srv, body, wid=event_id, ts=ts, signature=header)
    assert response.status_code == status, label
    assert (srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,))[0][0] == 1) is (status == 200)


def test_repeated_signature_header_lines_are_joined_before_matching(srv):
    body = body_of(message_event(mid(), "QUEUED", 0))
    wrong = "v1,AAAA"
    for good_first, good_second, status in ((False, True, 200), (True, False, 200), (False, False, 401)):
        event_id = mid()
        ts = str(now_ts())
        first = sign(event_id, ts, body) if good_first else wrong
        second = sign(event_id, ts, body) if good_second else wrong
        lines = [("webhook-id", event_id), ("webhook-timestamp", ts)]
        lines += [("webhook-signature", first), ("webhook-signature", second), ("Content-Type", "application/json")]
        response = srv.client.post("/webhooks/sent", content=body, headers=lines)
        assert response.status_code == status, (good_first, good_second)
        stored = srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,))[0][0]
        assert (stored == 1) is (status == 200)


def test_the_signed_id_and_timestamp_are_part_of_the_signature(srv):
    body = body_of(message_event(mid(), "QUEUED", 0))
    ts = str(now_ts())
    event_id = mid()
    assert post_raw(srv, body, wid=event_id, ts=ts, signature=sign(event_id + "x", ts, body)).status_code == 401
    assert post_raw(srv, body, wid=event_id, ts=ts, signature=sign(event_id, str(int(ts) + 1), body)).status_code == 401
    assert post_raw(srv, body, wid=event_id, ts=ts, signature=sign(event_id, ts, body.replace(b"QUEUED", b"READ"))).status_code == 401
    version_one = deliver(srv, message_event(mid(), "QUEUED", 0), version=1, headers={"X-Webhook-Event-ID": mid()}, signature=sign(event_id, ts, body))
    assert version_one.status_code == 401


def test_a_version_one_delivery_signs_the_config_id_and_not_the_event_id(srv):
    document = message_event(mid(), "QUEUED", 0)
    body = body_of(document)
    ts = str(now_ts())
    config_id, event_id = "cfg-" + mid(), mid()
    wrong = {"X-Webhook-ID": config_id, "X-Webhook-Event-ID": event_id, "X-Webhook-Timestamp": ts, "X-Webhook-Signature": sign(event_id, ts, body)}
    assert srv.client.post("/webhooks/sent", content=body, headers=wrong).status_code == 401
    right = {**wrong, "X-Webhook-Signature": sign(config_id, ts, body)}
    assert srv.client.post("/webhooks/sent", content=body, headers=right).json() == {"result": "processed", "eventId": event_id}


def timestamp_cases() -> list[tuple[str, int, str]]:
    return [
        ("plus sign", 400, "invalid_timestamp"),
        ("underscore", 400, "invalid_timestamp"),
        ("hex", 400, "invalid_timestamp"),
        ("exponent", 400, "invalid_timestamp"),
        ("float", 400, "invalid_timestamp"),
        ("float zero fraction", 400, "invalid_timestamp"),
        ("inner space", 400, "invalid_timestamp"),
        ("words", 400, "invalid_timestamp"),
        ("lone minus", 400, "invalid_timestamp"),
        ("iso time", 400, "invalid_timestamp"),
        ("leading zeros", 200, "processed"),
        ("negative", 401, "timestamp_out_of_range"),
        ("zero", 401, "timestamp_out_of_range"),
        ("negative zero", 401, "timestamp_out_of_range"),
        ("thirty digits", 401, "timestamp_out_of_range"),
        ("five thousand digits", 401, "timestamp_out_of_range"),
        ("milliseconds", 401, "timestamp_out_of_range"),
        ("future by 299", 200, "processed"),
        ("past by 299", 200, "processed"),
        ("future by 302", 401, "timestamp_out_of_range"),
        ("past by 302", 401, "timestamp_out_of_range"),
    ]


def timestamp_value(label: str) -> str:
    now = now_ts()
    return {
        "plus sign": f"+{now}",
        "underscore": "1_000",
        "hex": "0x10",
        "exponent": "1e3",
        "float": f"{now}.5",
        "float zero fraction": f"{now}.0",
        "inner space": "12 34",
        "words": "yesterday",
        "lone minus": "-",
        "iso time": iso(),
        "leading zeros": "000" + str(now),
        "negative": "-5",
        "zero": "0",
        "negative zero": "-0",
        "thirty digits": "9" * 30,
        "five thousand digits": "9" * 5000,
        "milliseconds": str(now * 1000),
        "future by 299": str(now + 299),
        "past by 299": str(now - 299),
        "future by 302": str(now + 302),
        "past by 302": str(now - 302),
    }[label]


@pytest.mark.parametrize("label,status,code", timestamp_cases())
def test_timestamp_header_forms(srv, label, status, code):
    body = body_of(message_event(mid(), "QUEUED", 0))
    stamp = timestamp_value(label)
    event_id = mid()
    response = post_raw(srv, body, wid=event_id, ts=stamp, signature=sign(event_id, stamp, body))
    assert response.status_code == status, response.text
    assert code_of(response) == code


def test_the_timestamp_check_runs_before_the_signature_check(srv):
    body = body_of(message_event(mid(), "QUEUED", 0))
    response = post_raw(srv, body, ts="12.5", signature="v1,AAAA")
    assert response.json()["code"] == "invalid_timestamp"
    response = post_raw(srv, body, ts=str(now_ts() - 1000), signature="v1,AAAA")
    assert response.json()["code"] == "timestamp_out_of_range"


@pytest.mark.parametrize("event_id", ["e" * 200, "e" * 3000, "msg_ 1.2.3", "id;with,punctuation=and/slashes", "x'); DROP TABLE events;--", "caf%C3%A9", "UPPER-and-lower"])
def test_unusual_event_ids_are_stored_and_deduplicated_exactly(srv, event_id):
    document = message_event(mid(), "QUEUED", 0)
    first = deliver(srv, document, event_id)
    assert first.status_code == 200 and first.json() == {"result": "processed", "eventId": event_id}
    assert deliver(srv, document, event_id).json()["result"] == "duplicate"
    assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(1,)]
    assert srv.sql("SELECT COUNT(*) FROM sqlite_master WHERE name = 'events'") == [(1,)]
    assert deliver(srv, document, event_id.swapcase() + "!").json()["result"] == "processed"


def test_event_ids_are_unique_per_version_one_event_id_and_not_per_config_id(srv):
    document = message_event(mid(), "SENT", 1)
    event_id = mid()
    assert deliver(srv, document, event_id, version=1).json()["result"] == "processed"
    assert deliver(srv, document, event_id, version=1).json()["result"] == "duplicate"
    assert deliver(srv, document, event_id, version=2).json()["result"] == "duplicate"
    assert deliver(srv, document, mid(), version=1).json()["result"] == "processed"


# ---------------------------------------------------------------------------
# Bodies
# ---------------------------------------------------------------------------


def exact_size_body(size: int) -> bytes:
    document = {"field": "link", "timestamp": iso(), "payload": {"record_id": "A1", "pad": ""}}
    pad = size - len(json.dumps(document))
    document["payload"]["pad"] = "x" * pad
    body = json.dumps(document).encode()
    assert len(body) == size
    return body


def test_a_body_of_exactly_one_mebibyte_is_accepted_and_one_byte_more_is_refused(srv):
    exact = post_raw(srv, exact_size_body(MAX_BODY))
    assert exact.status_code == 200 and exact.json()["result"] == "processed"
    assert srv.sql("SELECT length(body) FROM events WHERE id = ?", (exact.json()["eventId"],)) == [(MAX_BODY,)]
    over = post_raw(srv, exact_size_body(MAX_BODY + 1))
    assert over.status_code == 413 and over.json()["code"] == "payload_too_large"
    assert post_raw(srv, b" " * MAX_BODY).json()["code"] == "invalid_payload"
    assert post_raw(srv, b" " * (MAX_BODY + 1)).status_code == 413


def test_the_size_limit_is_checked_before_headers_and_signatures(srv):
    big = b"x" * (MAX_BODY + 1)
    assert srv.client.post("/webhooks/sent", content=big).status_code == 413
    assert post_raw(srv, big, signature="v1,AAAA", ts="not a number").status_code == 413


def test_a_chunked_body_over_the_limit_is_refused_while_it_is_read(srv):
    def chunks():
        for _ in range(17):
            yield b"x" * 65_536

    event_id = mid()
    ts = str(now_ts())
    headers = {"webhook-id": event_id, "webhook-timestamp": ts, "webhook-signature": "v1,AAAA"}
    response = srv.client.post("/webhooks/sent", content=chunks(), headers=headers)
    assert response.status_code == 413 and response.json()["code"] == "payload_too_large"


def test_a_chunked_body_is_verified_like_any_other(srv):
    body = body_of(message_event(mid(), "QUEUED", 0))

    def chunks():
        for start in range(0, len(body), 40):
            yield body[start : start + 40]

    event_id, ts = mid(), str(now_ts())
    headers = {"webhook-id": event_id, "webhook-timestamp": ts, "webhook-signature": sign(event_id, ts, body)}
    response = srv.client.post("/webhooks/sent", content=chunks(), headers=headers)
    assert response.status_code == 200 and response.json()["result"] == "processed"


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/json; charset=utf-16", "application/octet-stream", "multipart/form-data; boundary=x"])
def test_the_content_type_does_not_change_how_the_body_is_read(srv, content_type):
    response = post_raw(srv, body_of(message_event(mid(), "QUEUED", 0)), content_type=content_type)
    assert response.status_code == 200 and response.json()["result"] == "processed"


def test_the_body_is_never_decoded_even_when_a_content_encoding_is_declared(srv):
    plain = body_of(message_event(mid(), "QUEUED", 0))
    claimed = post_raw(srv, plain, headers={"Content-Encoding": "gzip"})
    assert claimed.status_code == 200, claimed.text
    compressed = gzip.compress(plain)
    real = post_raw(srv, compressed, headers={"Content-Encoding": "gzip"})
    assert real.status_code == 400 and real.json()["code"] == "invalid_payload"
    unknown = post_raw(srv, plain, headers={"Content-Encoding": "zstd"})
    assert unknown.status_code == 200


def test_the_stored_body_is_the_raw_text_exactly_as_received(srv):
    text = '{ "field" : "link",\r\n\t"event":"link.clicked", "timestamp": "' + iso() + '", "payload": {"record_id": "caf\u00e9 \u2615 \U0001f600", "n": 1.50, "big": 12345678901234567890} }  \n'
    event_id = mid()
    assert post_raw(srv, text.encode(), wid=event_id).status_code == 200
    stored = srv.sql("SELECT body FROM events WHERE id = ?", (event_id,))[0][0]
    assert stored == text
    payload = [e for e in events_of(srv, field="link") if e["id"] == event_id][0]["payload"]
    assert payload["record_id"] == "caf\u00e9 \u2615 \U0001f600" and payload["n"] == 1.5


INVALID_BODIES = {
    "empty": b"",
    "whitespace only": b"  \n ",
    "plain text": b"not json",
    "array": b"[]",
    "array of objects": b'[{"field": "message"}]',
    "string": b'"message"',
    "number": b"5",
    "true": b"true",
    "null": b"null",
    "empty object": b"{}",
    "field is null": b'{"field": null}',
    "field is a number": b'{"field": 7}',
    "field is an array": b'{"field": ["message"]}',
    "field is an object": b'{"field": {"name": "message"}}',
    "payload is null": b'{"field": "call", "payload": null}',
    "payload is an array": b'{"field": "call", "payload": []}',
    "payload is a string": b'{"field": "call", "payload": "text"}',
    "payload is a number": b'{"field": "call", "payload": 5}',
    "trailing text": b'{"field": "call"} x',
    "two objects": b'{"field": "call"}{"field": "call"}',
    "single quotes": b"{'field': 'call'}",
    "trailing comma": b'{"field": "call",}',
    "comment": b'{"field": "call"} // note',
    "NaN": b'{"field": "call", "payload": {"a": NaN}}',
    "Infinity": b'{"field": "call", "payload": {"a": Infinity}}',
    "negative Infinity": b'{"field": "call", "payload": {"a": -Infinity}}',
    "control character in a string": b'{"field": "call\x01"}',
    "raw newline in a string": b'{"field": "ca\nll"}',
    "byte order mark": b'\xef\xbb\xbf{"field": "call"}',
    "invalid utf-8 byte": b'{"field": "call", "payload": {"t": "\xff\xfe"}}',
    "overlong utf-8": b'{"field": "call", "payload": {"t": "\xc0\xaf"}}',
    "truncated utf-8": b'{"field": "call", "payload": {"t": "\xe2\x82"}}',
    "utf-16 text": '{"field": "call"}'.encode("utf-16"),
    "utf-16 without byte order mark": '{"field": "call"}'.encode("utf-16-le"),
    "nul byte": b'{"field": "call"}\x00',
    "five hundred thousand open brackets": b"[" * 500_000,
    "deeply nested objects": b'{"field": "call", "payload": ' + b'{"a": ' * 100_000 + b"1" + b"}" * 100_000 + b"}",
    "unterminated string": b'{"field": "call',
}


@pytest.mark.parametrize("label", list(INVALID_BODIES))
def test_a_body_that_is_not_an_object_with_a_string_field_is_refused_and_not_stored(srv, label):
    event_id = mid()
    response = post_raw(srv, INVALID_BODIES[label], wid=event_id)
    assert response.status_code == 400 and response.json()["code"] == "invalid_payload", response.text
    assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(0,)]
    assert deliver(srv, message_event(mid(), "QUEUED", 0), event_id).json()["result"] == "processed"


ACCEPTED_BODIES = {
    "empty field name": (b'{"field": ""}', "", None),
    "field only": (b'{"field": "call"}', "call", None),
    "event is an empty string": (b'{"field": "call", "event": ""}', "call", ""),
    "event is a number": (b'{"field": "call", "event": 5}', "call", None),
    "event is null": (b'{"field": "call", "event": null}', "call", None),
    "event is an object": (b'{"field": "call", "event": {}}', "call", None),
    "duplicate keys keep the last value": (b'{"field": 1, "field": "call"}', "call", None),
    "whitespace around the object": (b' \n\t{"field": "call"}\r\n ', "call", None),
    "unknown extra keys": (b'{"field": "call", "x": [1, 2, {"y": null}], "event": "call.x"}', "call", "call.x"),
    "escaped unicode": (b'{"field": "ca\\u006cl"}', "call", None),
    "an astral character as a surrogate pair": (b'{"field": "x\\ud83d\\ude00y"}', "x\U0001f600y", None),
    "a lone high surrogate": (b'{"field": "x\\ud800y"}', "x\ufffdy", None),
    "a lone low surrogate": (b'{"field": "x\\udc00y"}', "x\ufffdy", None),
    "a high surrogate before a normal escape": (b'{"field": "x\\ud800\\u0041"}', "x\ufffdA", None),
    "an escaped backslash before surrogate text": (b'{"field": "x\\\\ud800"}', "x\\ud800", None),
    "a very large number": (b'{"field": "call", "payload": {"n": 123456789012345678901234567890}}', "call", None),
}


@pytest.mark.parametrize("label", list(ACCEPTED_BODIES))
def test_unusual_but_valid_envelopes_are_stored(srv, label):
    body, field, event = ACCEPTED_BODIES[label]
    event_id = mid()
    response = post_raw(srv, body, wid=event_id)
    assert response.status_code == 200 and response.json()["result"] == "processed", response.text
    stored = [e for e in events_of(srv) if e["id"] == event_id]
    assert stored, "the event is listed"
    assert stored[0]["field"] == field and stored[0]["event"] == event
    assert srv.sql("SELECT body FROM events WHERE id = ?", (event_id,)) == [(body.decode(),)]


def nested(levels: int) -> dict:
    inner: object = 1
    for _ in range(levels):
        inner = [inner]
    return {"field": "call", "event": "call.nested", "timestamp": iso(), "payload": {"n": inner}}


def test_nesting_up_to_sixty_four_levels_is_accepted_and_deeper_is_refused(srv):
    accepted = mid()
    assert deliver(srv, nested(62), accepted).status_code == 200
    stored = [e for e in events_of(srv, field="call") if e["id"] == accepted][0]
    assert stored["payload"]["n"][0] is not None
    refused = deliver(srv, nested(63))
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_payload"


def test_a_wide_payload_is_accepted(srv):
    event_id = mid()
    wide = {"field": "call", "event": "call.wide", "timestamp": iso(), "payload": {"items": list(range(100_000)), "keys": {f"k{i}": i for i in range(2000)}}}
    assert deliver(srv, wide, event_id).status_code == 200
    stored = [e for e in events_of(srv, field="call") if e["id"] == event_id][0]
    assert len(stored["payload"]["items"]) == 100_000


def test_a_payload_is_returned_exactly_as_it_was_sent(srv):
    payload = {"record_id": "A1", "nested": {"list": [1, 2.5, None, True, "x"], "empty": {}, "text": "caf\u00e9 \u2615 \U0001f600 \"quoted\" \\ back"}, "zero": 0}
    event_id = mid()
    deliver(srv, envelope("link", "link.clicked", payload), event_id)
    assert [e for e in events_of(srv, field="link") if e["id"] == event_id][0]["payload"] == payload


# ---------------------------------------------------------------------------
# Envelope timestamps
# ---------------------------------------------------------------------------

VALID_TIMES = {
    "2026-11-30T15:00:00Z": "2026-11-30T15:00:00.000Z",
    "2026-11-30T15:00:00.1Z": "2026-11-30T15:00:00.100Z",
    "2026-11-30T15:00:00.123Z": "2026-11-30T15:00:00.123Z",
    "2026-11-30T15:00:00.123456789Z": "2026-11-30T15:00:00.123Z",
    "2026-11-30T15:00:00.9999Z": "2026-11-30T15:00:00.999Z",
    "2026-11-30T15:00:00.123456789012Z": "2026-11-30T15:00:00.123Z",
    "2026-11-30T10:00:00-05:00": "2026-11-30T15:00:00.000Z",
    "2026-11-30T20:30:00+05:30": "2026-11-30T15:00:00.000Z",
    "2026-11-30T15:00:00+00:00": "2026-11-30T15:00:00.000Z",
    "2026-11-30T15:00:00-00:00": "2026-11-30T15:00:00.000Z",
    "2026-11-30T15:00:00+23:59": "2026-11-29T15:01:00.000Z",
    "2026-11-30T23:59:59-23:59": "2026-12-01T23:58:59.000Z",
    "2028-02-29T12:00:00Z": "2028-02-29T12:00:00.000Z",
    "2026-12-31T23:59:59Z": "2026-12-31T23:59:59.000Z",
    "2026-01-01T00:00:00Z": "2026-01-01T00:00:00.000Z",
    "0001-01-01T00:00:00Z": "0001-01-01T00:00:00.000Z",
    "9999-12-31T23:59:59Z": "9999-12-31T23:59:59.000Z",
    "9999-12-31T23:59:59.999Z": "9999-12-31T23:59:59.999Z",
}

FALLBACK_TIMES = [
    "2026-11-30t15:00:00z",
    "2026-11-30T15:00:00z",
    "2026-11-30 15:00:00Z",
    "2026-11-30T15:00:00",
    "2026-11-30T15:00:00+05",
    "2026-11-30T15:00:00+0500",
    "2026-11-30T15:00:00.Z",
    "2026-11-30T15:00:00,5Z",
    "20261130T150000Z",
    "2026-11-30",
    "2026-11-30T15:00Z",
    "2026-02-30T00:00:00Z",
    "2026-02-29T00:00:00Z",
    "2026-13-01T00:00:00Z",
    "2026-00-10T00:00:00Z",
    "2026-11-00T00:00:00Z",
    "2026-11-31T00:00:00Z",
    "2026-11-30T24:00:00Z",
    "2026-11-30T23:60:00Z",
    "2026-12-31T23:59:60Z",
    "2026-11-30T15:00:00+24:00",
    "2026-11-30T15:00:00+00:60",
    "0000-01-01T00:00:00Z",
    "0001-01-01T00:00:00+05:00",
    "9999-12-31T23:59:59-05:00",
    "10000-01-01T00:00:00Z",
    "+010000-01-01T00:00:00Z",
    " 2026-11-30T15:00:00Z",
    "2026-11-30T15:00:00Z ",
    "2026-11-30T15:00:00 Z",
    "2026-11-30T15:00:00Z\n",
    "\uff12\uff10\uff12\uff16-11-30T15:00:00Z",
    "2026-W49-1T15:00:00Z",
    "Mon, 30 Nov 2026 15:00:00 GMT",
    "1780000000",
    "",
    "not a time",
]


def stored_event_time(srv, value) -> str:
    message_id = mid()
    document = {"field": "message", "event": "message.queued", "timestamp": value, "payload": {"message_id": message_id, "message_status": "QUEUED"}}
    response = deliver(srv, document)
    assert response.status_code == 200, (value, response.text)
    return events_of(srv, messageId=message_id)[0]["timestamp"]


@pytest.mark.parametrize("value", list(VALID_TIMES))
def test_envelope_times_are_normalized_to_utc_milliseconds(srv, value):
    assert stored_event_time(srv, value) == VALID_TIMES[value]


@pytest.mark.parametrize("value", FALLBACK_TIMES)
def test_envelope_times_that_are_not_strict_rfc_3339_fall_back_to_the_received_time(srv, value):
    stored = stored_event_time(srv, value)
    assert ISO_MS.match(stored)
    assert abs((datetime.now(UTC) - datetime.fromisoformat(stored.replace("Z", "+00:00"))).total_seconds()) < 60


@pytest.mark.parametrize("value", [5, 1.5, None, True, [], {}, ["2026-11-30T15:00:00Z"]])
def test_envelope_times_of_other_json_types_fall_back_to_the_received_time(srv, value):
    stored = stored_event_time(srv, value)
    assert abs((datetime.now(UTC) - datetime.fromisoformat(stored.replace("Z", "+00:00"))).total_seconds()) < 60


def test_a_missing_envelope_time_falls_back_to_the_received_time(srv):
    event_id = mid()
    deliver(srv, {"field": "call", "event": "call.initiated", "payload": {}}, event_id)
    stored = [e for e in events_of(srv, field="call") if e["id"] == event_id][0]
    assert stored["timestamp"] == stored["receivedAt"]


# ---------------------------------------------------------------------------
# Message projection
# ---------------------------------------------------------------------------

RANKS = {"QUEUED": 1, "SCHEDULED": 1, "ROUTED": 2, "SENT": 3, "FAILED": 4, "FILTERED": 4, "BLOCKED": 4, "CANCELLED": 4, "DELIVERED": 5, "READ": 6}
STATUSES = ["QUEUED", "SCHEDULED", "ROUTED", "SENT", "FAILED", "FILTERED", "BLOCKED", "CANCELLED", "DELIVERED", "READ", "WEIRD", "delivered", "Read"]


def rank(status: str) -> int:
    return RANKS.get(status, 1)


class Model:
    """The projection rules from the contract, written independently of the receivers."""

    def __init__(self) -> None:
        self.status: str | None = None
        self.at = 0

    def apply(self, raw: str, at: int) -> None:
        status = raw.upper()
        if self.status is None:
            self.status, self.at = status, at
            return
        if self.status in ("DELIVERED", "READ") and not (status == "READ" and rank(status) > rank(self.status)):
            return
        if at < self.at or (at == self.at and rank(status) < rank(self.status)):
            return
        self.status, self.at = status, at


def stamp(offset: int) -> str:
    return iso(offset).replace("Z", ".000Z")


@pytest.mark.parametrize("gap", [5, -5, 0])
def test_every_pair_of_statuses_follows_the_contract(srv, gap):
    failures = []
    for first in STATUSES:
        for second in STATUSES:
            message_id = mid()
            deliver(srv, message_event(message_id, first, 100))
            deliver(srv, message_event(message_id, second, 100 + gap))
            model = Model()
            model.apply(first, 100)
            model.apply(second, 100 + gap)
            row = message(srv, message_id)
            if (row["status"], row["lastEventAt"]) != (model.status, stamp(model.at)):
                failures.append((first, second, gap, row["status"], model.status))
    assert not failures, failures[:10]


def test_random_sequences_of_events_follow_the_contract(srv):
    generator = random.Random(20261202)
    failures = []
    for _ in range(60):
        message_id = mid()
        model = Model()
        steps = [(generator.choice(STATUSES), generator.randrange(0, 6)) for _ in range(7)]
        for status, at in steps:
            deliver(srv, message_event(message_id, status, at))
            model.apply(status, at)
        row = message(srv, message_id)
        if (row["status"], row["lastEventAt"]) != (model.status, stamp(model.at)):
            failures.append((steps, row["status"], model.status))
    assert not failures, failures[:3]


def test_status_names_are_upper_cased_and_unknown_names_rank_as_queued(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "delivered", 1))
    assert message(srv, message_id)["status"] == "DELIVERED"
    other = mid()
    deliver(srv, message_event(other, "mystery_status", 1))
    deliver(srv, message_event(other, "SENT", 2))
    deliver(srv, message_event(other, "queued", 2))
    assert message(srv, other)["status"] == "SENT"
    assert srv.sql("SELECT status FROM messages WHERE message_id = ?", (other,)) == [("SENT",)]
    blank = mid()
    deliver(srv, message_event(blank, "", 1))
    deliver(srv, message_event(blank, "QUEUED", 2))
    assert message(srv, blank)["status"] == "QUEUED"


def test_message_events_without_a_usable_id_or_status_only_store_the_event(srv):
    before = srv.sql("SELECT COUNT(*) FROM messages")[0][0]
    documents = [
        envelope("message", "message.sent", {"message_status": "SENT"}),
        envelope("message", "message.sent", {"message_id": 7, "message_status": "SENT"}),
        envelope("message", "message.sent", {"message_id": mid()}),
        envelope("message", "message.sent", {"message_id": mid(), "message_status": 5}),
        envelope("message", "message.sent", {"message_id": mid(), "message_status": None}),
        envelope("message", "message.sent", {}),
        {"field": "message", "event": "message.sent", "timestamp": iso()},
    ]
    for document in documents:
        assert deliver(srv, document).status_code == 200
    assert srv.sql("SELECT COUNT(*) FROM messages")[0][0] == before
    event_id = mid()
    deliver(srv, envelope("message", "message.sent", {"message_id": 7, "message_status": "SENT"}), event_id)
    assert [e for e in events_of(srv, field="message") if e["id"] == event_id][0]["messageId"] is None


def test_a_message_event_without_an_event_name_still_updates_the_message(srv):
    message_id = mid()
    document = {"field": "message", "timestamp": iso(1), "payload": {"message_id": message_id, "message_status": "SENT", "channel": "sms"}}
    assert deliver(srv, document).status_code == 200
    assert message(srv, message_id)["status"] == "SENT"


def test_channel_template_reason_and_schedule_fields_follow_the_contract(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "ROUTED", 1, "WhatsApp", template_name="order_shipped", scheduled_at="2026-12-01T14:00:00Z"))
    row = message(srv, message_id)
    assert row["channel"] == "WhatsApp" and row["templateName"] == "order_shipped" and row["scheduledAt"] == "2026-12-01T14:00:00Z"
    for pseudo in ("sent", "auto", "SENT", "Auto"):
        deliver(srv, message_event(message_id, "ROUTED", 2, pseudo, template_name=None, scheduled_at=None))
        row = message(srv, message_id)
        assert row["channel"] == "WhatsApp", pseudo
        assert row["templateName"] == "order_shipped" and row["scheduledAt"] == "2026-12-01T14:00:00Z"
    deliver(srv, message_event(message_id, "ROUTED", 3, 7, template_name=None))
    assert message(srv, message_id)["channel"] == "WhatsApp"
    deliver(srv, message_event(message_id, "FAILED", 4, "whatsapp", reason_code="DELIVERY_010", reason="Not reachable", template_name=5))
    row = message(srv, message_id)
    assert (row["reasonCode"], row["reason"], row["templateName"]) == ("DELIVERY_010", "Not reachable", "order_shipped")
    deliver(srv, message_event(message_id, "QUEUED", 5, "sent", template_name=None))
    row = message(srv, message_id)
    assert (row["status"], row["reasonCode"], row["reason"], row["channel"]) == ("QUEUED", None, None, "whatsapp")
    deliver(srv, message_event(message_id, "SENT", 6, "sms", template_name=None, reason_code=12, reason=["x"]))
    row = message(srv, message_id)
    assert (row["reasonCode"], row["reason"], row["channel"]) == (None, None, "sms")


def test_an_empty_string_channel_is_kept_like_any_other_value(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "QUEUED", 1, ""))
    assert message(srv, message_id)["channel"] == ""
    deliver(srv, message_event(message_id, "ROUTED", 2, "sms"))
    assert message(srv, message_id)["channel"] == "sms"
    deliver(srv, message_event(message_id, "SENT", 3, ""))
    assert message(srv, message_id)["channel"] == ""


def test_an_ignored_event_changes_nothing_in_the_row(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "DELIVERED", 10, "sms", reason_code=None))
    before = srv.sql("SELECT * FROM messages WHERE message_id = ?", (message_id,))
    time.sleep(0.01)
    deliver(srv, message_event(message_id, "FAILED", 20, "whatsapp", reason_code="X", reason="late"))
    deliver(srv, message_event(message_id, "QUEUED", 5, "rcs"))
    assert srv.sql("SELECT * FROM messages WHERE message_id = ?", (message_id,)) == before


REROUTES = {
    "events arrive in order": [("QUEUED", 0, "sent"), ("ROUTED", 1, "whatsapp"), ("FAILED", 2, "whatsapp"), ("QUEUED", 3, "sent"), ("ROUTED", 4, "sms"), ("SENT", 5, "sms"), ("DELIVERED", 6, "sms")],
    "the sms events arrive before the failure": [("QUEUED", 0, "sent"), ("ROUTED", 1, "whatsapp"), ("QUEUED", 3, "sent"), ("ROUTED", 4, "sms"), ("FAILED", 2, "whatsapp"), ("SENT", 5, "sms"), ("DELIVERED", 6, "sms")],
    "the delivery arrives first": [("DELIVERED", 6, "sms"), ("SENT", 5, "sms"), ("ROUTED", 4, "sms"), ("QUEUED", 3, "sent"), ("FAILED", 2, "whatsapp"), ("ROUTED", 1, "whatsapp"), ("QUEUED", 0, "sent")],
    "the whatsapp failure arrives after the delivery": [("QUEUED", 0, "sent"), ("ROUTED", 1, "whatsapp"), ("QUEUED", 3, "sent"), ("ROUTED", 4, "sms"), ("SENT", 5, "sms"), ("DELIVERED", 6, "sms"), ("FAILED", 2, "whatsapp")],
    "the reroute events share one second": [("ROUTED", 1, "whatsapp"), ("FAILED", 2, "whatsapp"), ("QUEUED", 2, "sent"), ("ROUTED", 2, "sms"), ("SENT", 3, "sms"), ("DELIVERED", 4, "sms")],
    "every event arrives twice": [("QUEUED", 0, "sent"), ("QUEUED", 0, "sent"), ("ROUTED", 1, "whatsapp"), ("FAILED", 2, "whatsapp"), ("FAILED", 2, "whatsapp"), ("QUEUED", 3, "sent"), ("ROUTED", 4, "sms"), ("SENT", 5, "sms"), ("DELIVERED", 6, "sms"), ("DELIVERED", 6, "sms")],
}


@pytest.mark.parametrize("label", list(REROUTES))
def test_a_reroute_ends_as_delivered_on_sms_with_no_reason(srv, label):
    message_id = mid()
    for status, at, channel in REROUTES[label]:
        extra = {"reason_code": "DELIVERY_010", "reason": "Not reachable on this channel"} if status == "FAILED" else {}
        assert deliver(srv, message_event(message_id, status, at, channel, **extra)).status_code == 200
    row = message(srv, message_id)
    assert (row["status"], row["channel"], row["reasonCode"], row["reason"]) == ("DELIVERED", "sms", None, None), label


def test_a_failure_with_no_later_route_keeps_its_reason(srv):
    message_id = mid()
    for status, at, channel, extra in [("QUEUED", 0, "sent", {}), ("ROUTED", 1, "whatsapp", {}), ("FAILED", 2, "whatsapp", {"reason_code": "DELIVERY_010", "reason": "Not reachable"})]:
        deliver(srv, message_event(message_id, status, at, channel, **extra))
    row = message(srv, message_id)
    assert (row["status"], row["channel"], row["reasonCode"], row["reason"]) == ("FAILED", "whatsapp", "DELIVERY_010", "Not reachable")


def test_the_message_list_is_newest_first_with_the_id_as_tie_break(srv):
    for _ in range(6):
        deliver(srv, message_event(mid(), "QUEUED", 0))
    rows = admin(srv, "/api/messages", limit=200).json()["messages"]
    expected = sorted(sorted(rows, key=lambda row: row["messageId"]), key=lambda row: row["updatedAt"], reverse=True)
    assert rows == expected


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------


def reply_payload(text, **extra) -> dict:
    payload = {"message_id": mid(), "updated_at": iso(), "account_id": "a", "inbound_number": "+12125550148", "outbound_number": "+14155550100", "text": text, "channel": "sms", "received_at": iso()}
    payload.update(extra)
    return payload


def post_reply(srv, text, **extra) -> dict:
    payload = reply_payload(text, **extra)
    assert deliver(srv, envelope("message", "message.received", payload)).status_code == 200
    return payload


def reply_row(srv, message_id: str) -> dict | None:
    rows = [r for r in admin(srv, "/api/replies", limit=200).json()["replies"] if r["messageId"] == message_id]
    return rows[0] if rows else None


KEYWORDS = ["stop", "cancel", "unsubscribe", "quit", "end", "start", "unstop", "subscribe", "help", "info"]
SPACES = ["", " ", "  ", "\t", "\n", "\r\n", " \t\r\n", "\u00a0", "\u2003"]


@pytest.mark.parametrize("keyword", KEYWORDS)
def test_each_compliance_keyword_is_flagged_in_any_case_with_surrounding_whitespace(srv, keyword):
    variants = {keyword, keyword.upper(), keyword.capitalize(), keyword.swapcase()}
    variants |= {pad + keyword + pad for pad in SPACES}
    variants |= {" " + keyword.upper(), keyword.title() + "\n"}
    for text in sorted(variants):
        payload = post_reply(srv, text)
        row = reply_row(srv, payload["message_id"])
        assert row["complianceKeyword"] is True and row["text"] == text, repr(text)


NOT_KEYWORDS = ["STOP.", "stop!", "Stop,", "stop?", "STOP please", "please stop", "s t o p", "st op", "stopall", "STOPALL", "stop stop", "stop\nhelp", "end of order", "1", "\u201cstop\u201d", "(help)", "help:", "HELP ME", "unsubscribe me", "cancel my order", "starting", "information", "quit.", "ok", "Yes", "", " ", "\u200bstop", "stop\u200b"]


@pytest.mark.parametrize("text", NOT_KEYWORDS)
def test_text_that_is_more_than_a_keyword_is_not_flagged(srv, text):
    payload = post_reply(srv, text)
    row = reply_row(srv, payload["message_id"])
    assert row["complianceKeyword"] is False and row["text"] == text


def test_replies_with_missing_or_odd_fields_are_stored_with_nulls(srv):
    payload = reply_payload(None)
    del payload["outbound_number"], payload["channel"]
    deliver(srv, envelope("message", "message.received", payload))
    row = reply_row(srv, payload["message_id"])
    assert (row["text"], row["to"], row["channel"], row["complianceKeyword"]) == (None, None, None, False)
    numeric = reply_payload(123, channel=5, outbound_number=7)
    deliver(srv, envelope("message", "message.received", numeric))
    row = reply_row(srv, numeric["message_id"])
    assert (row["text"], row["to"], row["channel"]) == (None, None, None)


def test_a_reply_without_an_id_or_a_sender_is_not_stored(srv):
    before = srv.sql("SELECT COUNT(*) FROM replies")[0][0]
    no_id = reply_payload("hello")
    del no_id["message_id"]
    no_sender = reply_payload("hello")
    del no_sender["inbound_number"]
    for payload in (no_id, no_sender, reply_payload("hello", message_id=None), reply_payload("hello", inbound_number=5)):
        assert deliver(srv, envelope("message", "message.received", payload)).status_code == 200
    assert srv.sql("SELECT COUNT(*) FROM replies")[0][0] == before


def test_the_same_inbound_message_in_two_events_keeps_the_first_reply(srv):
    message_id = mid()
    post_reply(srv, "First text", message_id=message_id)
    post_reply(srv, "Second text", message_id=message_id)
    rows = [r for r in admin(srv, "/api/replies", limit=200).json()["replies"] if r["messageId"] == message_id]
    assert [r["text"] for r in rows] == ["First text"]
    assert len(events_of(srv, messageId=message_id)) == 2


def test_a_reply_is_stamped_with_the_provider_time_or_the_event_time(srv):
    first = post_reply(srv, "hello", received_at="2026-11-30T10:00:00-05:00")
    assert reply_row(srv, first["message_id"])["receivedAt"] == "2026-11-30T15:00:00.000Z"
    second_id = mid()
    payload = reply_payload("hello", message_id=second_id)
    del payload["received_at"]
    deliver(srv, envelope("message", "message.received", payload, "2026-11-30T16:00:00Z"))
    assert reply_row(srv, second_id)["receivedAt"] == "2026-11-30T16:00:00.000Z"
    third = reply_payload("hello", received_at="yesterday")
    deliver(srv, envelope("message", "message.received", third, "2026-11-30T17:00:00Z"))
    assert reply_row(srv, third["message_id"])["receivedAt"] == "2026-11-30T17:00:00.000Z"


def test_replies_are_listed_newest_first(srv):
    stamps = ["2026-12-01T10:00:00Z", "2026-12-01T12:00:00Z", "2026-12-01T11:00:00Z"]
    ids = []
    for value in stamps:
        payload = post_reply(srv, "hello", received_at=value)
        ids.append(payload["message_id"])
    listed = [r for r in admin(srv, "/api/replies", limit=200).json()["replies"] if r["messageId"] in ids]
    assert [r["receivedAt"] for r in listed] == ["2026-12-01T12:00:00.000Z", "2026-12-01T11:00:00.000Z", "2026-12-01T10:00:00.000Z"]


def test_reply_text_round_trips_unicode_and_long_values(srv):
    texts = ["Caf\u00e9 \u2615 \U0001f600 \u2019quoted\u2019", "line one\nline two\ttabbed", "x" * 5000, "<script>alert(1)</script>", "'; DROP TABLE replies;--", "\u0645\u0631\u062d\u0628\u0627", "\u4f60\u597d"]
    for text in texts:
        payload = post_reply(srv, text)
        assert reply_row(srv, payload["message_id"])["text"] == text
    assert srv.sql("SELECT COUNT(*) FROM sqlite_master WHERE name = 'replies'") == [(1,)]


def test_a_reply_does_not_create_or_change_a_message(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "DELIVERED", 1))
    before = srv.sql("SELECT * FROM messages WHERE message_id = ?", (message_id,))
    post_reply(srv, "STOP", message_id=message_id)
    assert srv.sql("SELECT * FROM messages WHERE message_id = ?", (message_id,)) == before


# ---------------------------------------------------------------------------
# Opt outs
# ---------------------------------------------------------------------------


def opt_event(srv, phone, flag, offset, source="INBOUND_KEYWORD", field="contact", event="contact.opt_out", **extra):
    payload = {"account_id": "a", "contact_id": "c", "from": phone, "to": "+14155550100", "opt_out": flag, "source": source, "channel": "sms", "text": "STOP", "message_id": mid()}
    payload.update(extra)
    return deliver(srv, envelope(field, event, payload, iso(offset)))


def opt_row(srv, phone: str) -> dict | None:
    rows = {o["phone"]: o for o in admin(srv, "/api/opt-outs", limit=200).json()["optOuts"]}
    return rows.get(phone)


def fresh_phone() -> str:
    return "+1305" + str(uuid.uuid4().int % 10**10).zfill(10)


def test_the_newest_opt_out_event_wins_whatever_the_arrival_order(srv):
    for arrival in ([(True, 10), (False, 20)], [(False, 20), (True, 10)], [(True, 10), (False, 20), (True, 15)]):
        phone = fresh_phone()
        for flag, offset in arrival:
            opt_event(srv, phone, flag, offset)
        assert opt_row(srv, phone)["optedOut"] is False, arrival
        assert opt_row(srv, phone)["eventAt"] == "2026-11-30T15:00:20.000Z"


def test_two_opt_out_events_at_the_same_time_keep_the_later_arrival(srv):
    phone = fresh_phone()
    opt_event(srv, phone, True, 10, source="INBOUND_KEYWORD")
    opt_event(srv, phone, False, 10, source="API")
    row = opt_row(srv, phone)
    assert row["optedOut"] is False and row["source"] == "API"
    opt_event(srv, phone, True, 10, source="DASHBOARD")
    assert opt_row(srv, phone)["optedOut"] is True


def test_an_older_opt_out_event_does_not_change_the_source(srv):
    phone = fresh_phone()
    opt_event(srv, phone, True, 10, source="INBOUND_KEYWORD")
    opt_event(srv, phone, False, 5, source="API")
    row = opt_row(srv, phone)
    assert (row["optedOut"], row["source"], row["eventAt"]) == (True, "INBOUND_KEYWORD", "2026-11-30T15:00:10.000Z")


@pytest.mark.parametrize("flag", ["true", 1, 0, None, "false", [], {}])
def test_an_opt_out_flag_that_is_not_a_boolean_is_ignored(srv, flag):
    phone = fresh_phone()
    assert opt_event(srv, phone, flag, 1).status_code == 200
    assert opt_row(srv, phone) is None


@pytest.mark.parametrize("phone", [None, 5, ["+13055550100"], {"n": 1}])
def test_an_opt_out_without_a_string_phone_is_ignored(srv, phone):
    before = srv.sql("SELECT COUNT(*) FROM opt_outs")[0][0]
    assert opt_event(srv, phone, True, 1).status_code == 200
    assert srv.sql("SELECT COUNT(*) FROM opt_outs")[0][0] == before


def test_an_opt_out_source_that_is_not_text_is_stored_as_null(srv):
    phone = fresh_phone()
    opt_event(srv, phone, True, 1, source=5)
    assert opt_row(srv, phone)["source"] is None


@pytest.mark.parametrize("field", ["message", "templates", "call", "other"])
def test_a_contact_opt_out_event_name_under_another_field_does_not_touch_opt_outs(srv, field):
    phone = fresh_phone()
    assert opt_event(srv, phone, True, 1, field=field).status_code == 200
    assert opt_row(srv, phone) is None


def test_a_contact_opt_in_event_records_the_opt_back_in(srv):
    phone = fresh_phone()
    assert opt_event(srv, phone, True, 1).status_code == 200
    assert opt_row(srv, phone)["optedOut"] is True
    assert opt_event(srv, phone, False, 2, source="INBOUND_KEYWORD", event="contact.opt_in", text="START").status_code == 200
    row = opt_row(srv, phone)
    assert row["optedOut"] is False and row["source"] == "INBOUND_KEYWORD"


def test_a_contact_opt_in_event_follows_the_same_ordering_rules_as_an_opt_out(srv):
    phone = fresh_phone()
    opt_event(srv, phone, False, 5, event="contact.opt_in")
    opt_event(srv, phone, True, 3)
    assert opt_row(srv, phone)["optedOut"] is False
    opt_event(srv, phone, True, 9)
    assert opt_row(srv, phone)["optedOut"] is True


def test_a_contact_opt_in_event_under_another_field_does_not_touch_opt_outs(srv):
    phone = fresh_phone()
    assert opt_event(srv, phone, False, 1, field="message", event="contact.opt_in").status_code == 200
    assert opt_row(srv, phone) is None


def test_other_contact_events_are_only_stored(srv):
    phone = fresh_phone()
    payload = {"from": phone, "opt_out": True, "source": "API"}
    assert deliver(srv, envelope("contact", "contact.updated", payload)).status_code == 200
    assert deliver(srv, envelope("contact", None, payload)).status_code == 200
    assert opt_row(srv, phone) is None


def test_opt_outs_are_listed_newest_first(srv):
    phones = [fresh_phone() for _ in range(3)]
    for phone, offset in zip(phones, (30, 10, 20), strict=True):
        opt_event(srv, phone, True, offset)
    listed = [o["phone"] for o in admin(srv, "/api/opt-outs", limit=200).json()["optOuts"] if o["phone"] in phones]
    assert listed == [phones[0], phones[2], phones[1]]


def test_a_reply_and_an_opt_out_for_one_stop_text_are_stored_separately(srv):
    phone = fresh_phone()
    payload = post_reply(srv, "STOP", inbound_number=phone)
    opt_event(srv, phone, True, 5)
    assert reply_row(srv, payload["message_id"])["complianceKeyword"] is True
    assert opt_row(srv, phone)["optedOut"] is True


# ---------------------------------------------------------------------------
# Rollback, concurrency and shared databases
# ---------------------------------------------------------------------------


def test_a_failure_in_a_later_step_rolls_back_every_earlier_write(srv):
    message_id = mid()
    event_id = mid()
    srv.sql("CREATE TRIGGER IF NOT EXISTS boom_replies BEFORE INSERT ON replies BEGIN SELECT RAISE(ABORT, 'boom'); END")
    try:
        response = deliver(srv, envelope("message", "message.received", reply_payload("hi", message_id=message_id)), event_id)
        assert response.status_code == 500 and response.json()["code"] == "processing_failed"
        assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(0,)]
        assert srv.sql("SELECT COUNT(*) FROM events WHERE message_id = ?", (message_id,)) == [(0,)]
        assert srv.client.get("/healthz").status_code == 200
    finally:
        srv.sql("DROP TRIGGER IF EXISTS boom_replies")
    assert deliver(srv, envelope("message", "message.received", reply_payload("hi", message_id=message_id)), event_id).json()["result"] == "processed"


def test_a_failure_in_the_opt_out_step_rolls_back_and_the_retry_is_processed(srv):
    phone = fresh_phone()
    srv.sql("CREATE TRIGGER IF NOT EXISTS boom_opt BEFORE INSERT ON opt_outs BEGIN SELECT RAISE(ABORT, 'boom'); END")
    try:
        response = opt_event(srv, phone, True, 3)
        assert response.status_code == 500
    finally:
        srv.sql("DROP TRIGGER IF EXISTS boom_opt")
    assert opt_row(srv, phone) is None
    assert opt_event(srv, phone, True, 3).status_code == 200
    assert opt_row(srv, phone)["optedOut"] is True


def test_eight_parallel_deliveries_are_exact_over_twenty_runs(srv):
    statuses = ["QUEUED", "ROUTED", "SENT", "SENT", "SENT", "DELIVERED", "DELIVERED", "READ"]
    generator = random.Random(7)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for run in range(20):
            event_id = mid()
            same = message_event(mid(), "SENT", 3)
            results = list(pool.map(lambda _: deliver(srv, same, event_id), range(8)))
            assert [r.status_code for r in results] == [200] * 8, (run, [r.text for r in results])
            assert sorted(r.json()["result"] for r in results) == ["duplicate"] * 7 + ["processed"], run
            assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(1,)]
            assert srv.sql("SELECT COUNT(*) FROM messages WHERE message_id = ?", (same["payload"]["message_id"],)) == [(1,)]

            message_id = mid()
            order = list(range(8))
            generator.shuffle(order)
            ids = [mid() for _ in range(8)]
            results = list(pool.map(lambda index: deliver(srv, message_event(message_id, statuses[index], index), ids[index]), order))
            assert [r.status_code for r in results] == [200] * 8, (run, [r.text for r in results])
            assert all(r.json()["result"] == "processed" for r in results), run
            row = message(srv, message_id)
            assert (row["status"], row["lastEventAt"]) == ("READ", stamp(7)), (run, order)
            assert srv.sql("SELECT COUNT(*) FROM events WHERE message_id = ?", (message_id,)) == [(8,)]


def test_parallel_replies_and_opt_outs_for_one_phone_keep_one_row_each(srv):
    phone = fresh_phone()
    message_id = mid()

    def send(index: int):
        if index % 2:
            return deliver(srv, envelope("contact", "contact.opt_out", {"from": phone, "opt_out": index % 4 == 1, "source": "API"}, iso(index)))
        return deliver(srv, envelope("message", "message.received", reply_payload(f"text {index}", message_id=message_id)))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(send, range(16)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert srv.sql("SELECT COUNT(*) FROM replies WHERE message_id = ?", (message_id,)) == [(1,)]
    assert srv.sql("SELECT COUNT(*) FROM opt_outs WHERE phone = ?", (phone,)) == [(1,)]
    assert opt_row(srv, phone)["eventAt"] == "2026-11-30T15:00:15.000Z"
    assert opt_row(srv, phone)["optedOut"] is False


def test_reads_stay_consistent_while_writes_run(srv):
    stop = False
    errors: list[str] = []

    def reader():
        while not stop:
            stats = admin(srv, "/api/stats")
            if stats.status_code != 200:
                errors.append(stats.text)
                continue
            body = stats.json()
            if body["events"] != sum(body["byField"].values()):
                errors.append(f"stats disagree: {body}")
            page = admin(srv, "/api/events", limit=20)
            if page.status_code != 200:
                errors.append(page.text)

    with ThreadPoolExecutor(max_workers=4) as pool:
        watcher = pool.submit(reader)
        writes = list(pool.map(lambda _: deliver(srv, message_event(mid(), "QUEUED", 0)), range(40)))
        stop = True
        watcher.result()
    assert all(r.status_code == 200 for r in writes)
    assert not errors, errors[:3]


def test_a_second_process_on_the_same_database_processes_each_event_once(srv, make_server):
    first, second = srv, make_server(db=srv.db)
    document = message_event(mid(), "SENT", 3)
    event_id = mid()
    targets = [first, second] * 4
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda target: deliver(target, document, event_id), targets))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert sorted(r.json()["result"] for r in results).count("processed") == 1
    assert message(second, document["payload"]["message_id"])["status"] == "SENT"
    ids = [mid() for _ in range(16)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda index: deliver([first, second][index % 2], message_event(mid(), "QUEUED", 0), ids[index]), range(16)))
    assert all(r.json()["result"] == "processed" for r in results)


def test_a_stack_reads_and_deduplicates_a_database_written_by_another_stack(srv, workdir):
    for other in ("express", "fastapi", "gin"):
        if other == srv.stack or not (ROOT / other).is_dir():
            continue
        partner = start_server(other, workdir, srv.db)
        try:
            message_id, event_id = mid(), mid()
            assert deliver(partner, message_event(message_id, "DELIVERED", 5), event_id).json()["result"] == "processed"
            assert message(srv, message_id)["status"] == "DELIVERED"
            assert deliver(srv, message_event(message_id, "DELIVERED", 5), event_id).json()["result"] == "duplicate"
            deliver(srv, message_event(message_id, "READ", 9))
            assert message(partner, message_id)["status"] == "READ"
            assert partner.stack == other
        finally:
            partner.stop()


def test_the_database_connection_survives_many_requests_and_a_vacuum(srv):
    for _ in range(30):
        assert deliver(srv, message_event(mid(), "QUEUED", 0)).status_code == 200
    srv.sql("VACUUM")
    assert deliver(srv, message_event(mid(), "QUEUED", 0)).status_code == 200
    assert admin(srv, "/api/stats").status_code == 200


# ---------------------------------------------------------------------------
# Admin API
# ---------------------------------------------------------------------------


def test_the_admin_shapes_have_exactly_the_documented_keys_and_types(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "FAILED", 1, "sms", reason_code="X", reason="y"))
    post_reply(srv, "hello")
    opt_event(srv, fresh_phone(), True, 1)
    event = events_of(srv, messageId=message_id)[0]
    assert set(event) == {"seq", "id", "field", "event", "messageId", "timestamp", "receivedAt", "signatureVersion", "payload"}
    assert isinstance(event["seq"], int) and isinstance(event["signatureVersion"], int) and isinstance(event["payload"], dict)
    assert set(message(srv, message_id)) == {"messageId", "status", "channel", "templateName", "reasonCode", "reason", "scheduledAt", "lastEventAt", "updatedAt"}
    reply = admin(srv, "/api/replies", limit=1).json()["replies"][0]
    assert set(reply) == {"messageId", "from", "to", "text", "channel", "complianceKeyword", "receivedAt"}
    assert isinstance(reply["complianceKeyword"], bool)
    opt = admin(srv, "/api/opt-outs", limit=1).json()["optOuts"][0]
    assert set(opt) == {"phone", "optedOut", "source", "eventAt"} and isinstance(opt["optedOut"], bool)
    assert set(admin(srv, f"/api/messages/{message_id}").json()) == {"message", "events"}
    assert list(admin(srv, "/api/messages", limit=1).json()) == ["messages"]
    assert list(admin(srv, "/api/replies", limit=1).json()) == ["replies"]
    assert list(admin(srv, "/api/opt-outs", limit=1).json()) == ["optOuts"]
    assert set(admin(srv, "/api/events", limit=1).json()) == {"events", "nextBefore"}


def test_the_message_detail_lists_its_events_oldest_first_and_only_its_own(srv):
    message_id, other = mid(), mid()
    for index, status in enumerate(["QUEUED", "ROUTED", "SENT", "DELIVERED"]):
        deliver(srv, message_event(message_id, status, index))
        deliver(srv, message_event(other, status, index))
    detail = admin(srv, f"/api/messages/{message_id}").json()
    assert [e["event"] for e in detail["events"]] == ["message.queued", "message.routed", "message.sent", "message.delivered"]
    assert all(e["messageId"] == message_id for e in detail["events"])
    assert [e["seq"] for e in detail["events"]] == sorted(e["seq"] for e in detail["events"])


def test_a_message_detail_includes_events_that_did_not_change_the_row(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "DELIVERED", 9))
    deliver(srv, message_event(message_id, "FAILED", 1))
    detail = admin(srv, f"/api/messages/{message_id}").json()
    assert detail["message"]["status"] == "DELIVERED" and len(detail["events"]) == 2


@pytest.mark.parametrize("limit", ["1", "2", "7", "50", "200", "007"])
def test_paging_through_events_visits_each_event_once_in_descending_order(srv, limit):
    field_name = "page_" + uuid.uuid4().hex[:8]
    ids = []
    for index in range(23):
        event_id = mid()
        ids.append(event_id)
        deliver(srv, envelope(field_name, "page.event", {"n": index}), event_id)
    seen: list[dict] = []
    cursor = None
    pages = 0
    while True:
        page = admin(srv, "/api/events", limit=limit, field=field_name, before=cursor).json()
        pages += 1
        assert len(page["events"]) <= int(limit)
        seen += page["events"]
        if page["nextBefore"] is None:
            assert len(page["events"]) < int(limit)
            break
        assert page["nextBefore"] == page["events"][-1]["seq"]
        cursor = page["nextBefore"]
        assert pages < 100
    assert [e["id"] for e in seen] == list(reversed(ids))
    seqs = [e["seq"] for e in seen]
    assert seqs == sorted(seqs, reverse=True)


def test_a_page_that_is_exactly_full_still_offers_a_cursor_and_the_next_page_is_empty(srv):
    field_name = "full_" + uuid.uuid4().hex[:8]
    for index in range(3):
        deliver(srv, envelope(field_name, "full.event", {"n": index}))
    page = admin(srv, "/api/events", limit=3, field=field_name).json()
    assert len(page["events"]) == 3 and page["nextBefore"] == page["events"][-1]["seq"]
    last = admin(srv, "/api/events", limit=3, field=field_name, before=page["nextBefore"]).json()
    assert last == {"events": [], "nextBefore": None}


def test_the_before_cursor_is_exclusive_and_accepts_the_edges_of_the_range(srv):
    for _ in range(3):
        deliver(srv, message_event(mid(), "QUEUED", 0))
    newest, older = admin(srv, "/api/events", limit=2).json()["events"]
    assert admin(srv, "/api/events", limit=1, before=newest["seq"]).json()["events"][0]["seq"] == older["seq"]
    assert admin(srv, "/api/events", before=0).json() == {"events": [], "nextBefore": None}
    assert admin(srv, "/api/events", before=1).json()["events"] == []
    assert admin(srv, "/api/events", limit=1, before="9223372036854775807").json()["events"][0]["seq"] == newest["seq"]
    assert admin(srv, "/api/events", limit=1, before="0000000000000000000000").json()["events"] == []


def test_the_events_filters_combine_and_ignore_empty_values(srv):
    message_id = mid()
    deliver(srv, message_event(message_id, "QUEUED", 0))
    deliver(srv, envelope("link", "link.clicked", {"message_id": message_id, "record_id": "A1"}))
    both = events_of(srv, field="link", messageId=message_id)
    assert [e["field"] for e in both] == ["link"]
    assert {e["field"] for e in events_of(srv, messageId=message_id)} == {"message", "link"}
    assert events_of(srv, field="message", messageId="")
    assert admin(srv, "/api/events", field="", limit=5).json()["events"]
    assert events_of(srv, field="LINK", messageId=message_id) == []
    assert events_of(srv, field="link", messageId=message_id + "x") == []


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=-1", "limit=%2B5", "limit=+5", "limit=%205", "limit=5%20", "limit=%D9%A5", "limit=1_0", "limit=1e1", "limit=5.0", "limit=0x10", "limit=", "limit", "limit=abc", "limit=99999999999999999999999", "limit=5&limit=6", "limit=a&limit=5", "before=-1", "before=%2B1", "before=+1", "before=1.5", "before=", "before=abc", "before=%D9%A5", "before=9223372036854775808", "before=99999999999999999999", "before=1&before=2", "field=a&field=b", "messageId=a&messageId=b"])
def test_bad_query_values_answer_400_on_events(srv, query):
    response = srv.client.get(f"/api/events?{query}", headers={"Authorization": f"Bearer {ADMIN}"})
    assert response.status_code == 400 and response.json()["code"] == "invalid_query", query


@pytest.mark.parametrize("path", ["/api/messages", "/api/replies", "/api/opt-outs"])
@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=x", "limit=3&limit=4", "limit=+3", "limit="])
def test_bad_limits_answer_400_on_every_list(srv, path, query):
    response = srv.client.get(f"{path}?{query}", headers={"Authorization": f"Bearer {ADMIN}"})
    assert response.status_code == 400 and response.json()["code"] == "invalid_query"


@pytest.mark.parametrize("path", ["/api/messages", "/api/replies", "/api/opt-outs", "/api/events"])
def test_the_limit_bounds_are_inclusive_and_unknown_parameters_are_ignored(srv, path):
    for query in ("limit=1", "limit=200", "limit=050", "other=1", "LIMIT=0"):
        response = srv.client.get(f"{path}?{query}", headers={"Authorization": f"Bearer {ADMIN}"})
        assert response.status_code == 200, (path, query)
    assert len(next(iter(admin(srv, path, limit=1).json().values()))) <= 1


def test_the_stats_route_ignores_query_parameters(srv):
    assert admin(srv, "/api/stats", limit="x", before="y").status_code == 200


INJECTIONS = ["' OR '1'='1", "'; DROP TABLE events;--", '" OR ""="', "%", "_", "\\", "\x00", "a' UNION SELECT body FROM events--", "1; ATTACH DATABASE '/tmp/x' AS x;--"]


@pytest.mark.parametrize("text", INJECTIONS)
def test_filter_values_are_data_and_never_sql(srv, text):
    deliver(srv, message_event(mid(), "QUEUED", 0))
    assert events_of(srv, field=text) == []
    assert events_of(srv, messageId=text) == []
    response = raw_request(srv, "GET", f"/api/messages/{quote(text, safe='')}", {"Authorization": f"Bearer {ADMIN}"})
    assert response[0] in (400, 404)
    assert srv.sql("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('events', 'messages', 'replies', 'opt_outs')") == [(4,)]
    assert admin(srv, "/api/stats").json()["events"] > 0


def test_a_hostile_value_in_a_header_or_payload_is_stored_as_text(srv):
    nasty = "x'); DELETE FROM events;--"
    message_id = nasty + mid()
    assert deliver(srv, message_event(message_id, nasty, 0, nasty), nasty + mid()).status_code == 200
    assert deliver(srv, envelope("message", "message.received", reply_payload(nasty, message_id=nasty + mid(), inbound_number=nasty))).status_code == 200
    assert deliver(srv, envelope("contact", "contact.opt_out", {"from": nasty, "opt_out": True, "source": nasty}, iso(1))).status_code == 200
    assert message(srv, message_id)["status"] == nasty.upper()
    assert opt_row(srv, nasty)["source"] == nasty
    assert admin(srv, "/api/stats").json()["events"] > 3


def auth_cases() -> list[tuple[str, str, int]]:
    return [
        ("exact", f"Bearer {ADMIN}", 200),
        ("lower case scheme", f"bearer {ADMIN}", 200),
        ("upper case scheme", f"BEARER {ADMIN}", 200),
        ("two spaces", f"Bearer  {ADMIN}", 401),
        ("tab", f"Bearer\t{ADMIN}", 401),
        ("no space", f"Bearer{ADMIN}", 401),
        ("basic scheme", f"Basic {ADMIN}", 401),
        ("token scheme", f"Token {ADMIN}", 401),
        ("no scheme", ADMIN, 401),
        ("empty header", "", 401),
        ("scheme only", "Bearer", 401),
        ("scheme and space only", "Bearer ", 401),
        ("trailing character", f"Bearer {ADMIN}x", 401),
        ("missing last character", f"Bearer {ADMIN[:-1]}", 401),
        ("missing first character", f"Bearer {ADMIN[1:]}", 401),
        ("one character changed", f"Bearer {ADMIN[:-1]}X", 401),
        ("different case token", f"Bearer {ADMIN.upper()}", 401),
        ("doubled token", f"Bearer {ADMIN}{ADMIN}", 401),
        ("two tokens", f"Bearer {ADMIN} {ADMIN}", 401),
        ("quoted token", f'Bearer "{ADMIN}"', 401),
        ("a very long token", "Bearer " + "a" * 5000, 401),
        ("non ascii token", "Bearer caf\u00e9", 401),
    ]


def header_value(text: str) -> str | bytes:
    try:
        text.encode("latin-1")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8")


@pytest.mark.parametrize("index", range(len(auth_cases())), ids=[case[0] for case in auth_cases()])
def test_authorization_header_forms(srv, index):
    label, header, status = auth_cases()[index]
    sent_status, _, body = raw_request(srv, "GET", "/api/stats", {"Authorization": header_value(header)})
    assert sent_status == status, label
    if status == 401:
        assert json.loads(body)["code"] == "unauthorized"


def test_the_token_is_only_read_from_the_authorization_header(srv):
    assert srv.client.get(f"/api/stats?token={ADMIN}").status_code == 401
    assert srv.client.get("/api/stats", headers={"X-Admin-Token": ADMIN, "Cookie": f"token={ADMIN}"}).status_code == 401
    assert srv.client.get("/api/stats", headers={"Authorization": f"Bearer {ADMIN}", "Cookie": "a=b"}).status_code == 200


def test_the_disabled_admin_route_wins_over_every_header_form(make_server):
    server = make_server(ADMIN_TOKEN="")
    for header in (f"Bearer {ADMIN}", "Bearer ", "Bearer", "", "Bearer x"):
        status, _, body = raw_request(server, "GET", "/api/stats", {"Authorization": header})
        assert status == 403 and json.loads(body)["code"] == "admin_disabled", header
    assert server.client.get("/api/nope").status_code == 404
    assert server.client.get("/healthz").status_code == 200


def test_the_sources_compare_tokens_and_signatures_in_constant_time():
    expected = {
        "express/src/verify.ts": "timingSafeEqual",
        "fastapi/receiver/verify.py": "compare_digest",
        "fastapi/receiver/admin.py": "compare_digest",
        "gin/internal/verify/verify.go": "hmac.Equal",
        "gin/internal/admin/admin.go": "ConstantTimeCompare",
    }
    for relative, primitive in expected.items():
        path = ROOT / relative
        if path.exists():
            assert primitive in path.read_text(), relative


def test_stats_match_the_tables(srv):
    deliver(srv, message_event(mid(), "QUEUED", 0))
    post_reply(srv, "hi")
    opt_event(srv, fresh_phone(), True, 1)
    stats = admin(srv, "/api/stats").json()
    assert stats["events"] == srv.sql("SELECT COUNT(*) FROM events")[0][0]
    assert stats["messages"] == srv.sql("SELECT COUNT(*) FROM messages")[0][0]
    assert stats["replies"] == srv.sql("SELECT COUNT(*) FROM replies")[0][0]
    assert stats["optOuts"] == srv.sql("SELECT COUNT(*) FROM opt_outs")[0][0]
    assert stats["byField"] == dict(srv.sql("SELECT field, COUNT(*) FROM events GROUP BY field"))


def test_the_health_check_stays_open_and_fast_while_another_connection_holds_the_write_lock(srv):
    lock = sqlite3.connect(srv.db, timeout=10, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        assert srv.client.get("/healthz").status_code == 200
        assert srv.client.get("/").status_code == 200
        assert admin(srv, "/api/stats").status_code == 200
        assert time.monotonic() - started < 2
    finally:
        lock.execute("ROLLBACK")
        lock.close()


def test_a_url_with_an_encoded_query_is_read_the_same_way_by_every_stack(srv):
    message_id = "caf\u00e9 &x=1"
    deliver(srv, message_event(message_id, "QUEUED", 0))
    response = srv.client.get("/api/events", params={"messageId": message_id}, headers={"Authorization": f"Bearer {ADMIN}"})
    assert [e["messageId"] for e in response.json()["events"]] == [message_id]
