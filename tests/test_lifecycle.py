import base64
import json
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from conftest import (
    ADMIN,
    SECRET,
    admin,
    deliver,
    message_event,
    now_ts,
    run_until_exit,
    sign,
    start_server,
)

TRACE_MARKERS = ("Traceback", "\n    at ", "goroutine ", "node:internal", "panic:")


def mid() -> str:
    return str(uuid.uuid4())


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def plain(output: str) -> None:
    for marker in TRACE_MARKERS:
        assert marker not in output, output


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BAD_NUMBERS = {
    "PORT": (["abc", "0", "65536", "-1", "80.5", "8000x", "1e3", "0x50", "+80", "99999999999999999999"], "PORT must be a whole number from 1 to 65535."),
    "RETENTION_DAYS": (["abc", "-1", "1.5", "36501", "30d", "1e2", "+5", "99999999999999999999"], "RETENTION_DAYS must be a whole number from 0 to 36500."),
}


@pytest.mark.parametrize("name", list(BAD_NUMBERS))
def test_a_bad_number_in_the_environment_stops_the_server_with_one_plain_sentence(srv, workdir, name):
    values, sentence = BAD_NUMBERS[name]
    for value in values:
        code, output = run_until_exit(srv.stack, workdir, module=True, **{name: value})
        assert code == 1, (value, output)
        assert output.strip().splitlines()[-1].strip() == sentence, (value, output)
        plain(output)


@pytest.mark.parametrize("value", ["abc", "-1", "36501"])
def test_a_bad_retention_value_also_stops_a_server_started_the_usual_way(srv, workdir, value):
    code, output = run_until_exit(srv.stack, workdir, RETENTION_DAYS=value)
    assert code == 1 and "RETENTION_DAYS must be a whole number from 0 to 36500." in output
    plain(output)


@pytest.mark.parametrize("value", ["", "   ", " 7 ", "0", "36500", "007"])
def test_retention_values_that_are_empty_padded_or_at_the_edges_are_accepted(make_server, value):
    server = make_server(RETENTION_DAYS=value)
    assert server.client.get("/healthz").status_code == 200


def test_an_empty_database_path_falls_back_to_the_default_file(srv, workdir, tmp_path):
    server = start_server(srv.stack, workdir, cwd=tmp_path, DATABASE_PATH="")
    try:
        assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 200
    finally:
        server.stop()
    assert (tmp_path / "data" / "events.db").is_file()


def test_missing_folders_in_the_database_path_are_created(make_server, tmp_path):
    path = tmp_path / "one" / "two" / "three" / "events.db"
    server = make_server(db=path)
    assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 200
    assert path.is_file()


def test_a_database_path_that_cannot_be_used_stops_the_server_with_a_plain_message(srv, workdir, tmp_path):
    blocker = tmp_path / "plain-file"
    blocker.write_text("not a folder")
    for path in (blocker / "events.db", tmp_path):
        code, output = run_until_exit(srv.stack, workdir, DATABASE_PATH=str(path))
        assert code == 1, (path, output)
        assert f"Cannot open the database at {path}" in output
        plain(output)


def test_a_port_that_is_taken_stops_the_server_with_a_plain_message(srv, workdir):
    if srv.stack == "fastapi":
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
    else:
        try:
            holder = socket.socket(socket.AF_INET6)
            holder.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            holder.bind(("::", 0))
        except OSError:
            holder = socket.socket()
            holder.bind(("0.0.0.0", 0))
    holder.listen()
    try:
        code, output = run_until_exit(srv.stack, workdir, module=True, PORT=str(holder.getsockname()[1]))
    finally:
        holder.close()
    assert code != 0, output
    assert "already in use" in output, output
    plain(output)


def write_env(folder: Path, text: str) -> None:
    (folder / ".env").write_bytes(text.encode())


def test_the_env_file_is_read_with_quotes_comments_export_and_crlf(srv, workdir, tmp_path):
    secret = "whsec_" + base64.b64encode(b"k" * 32).decode()
    assert secret.endswith("=")
    lines = [
        "# a comment line",
        "",
        "   ",
        f"export SENT_DM_WEBHOOK_SECRET={secret}   # inline comment",
        'ADMIN_TOKEN="token with # a hash"',
        "RETENTION_DAYS='7'",
        "NOT A VALID LINE",
        "=no key",
        "UNRELATED = something",
    ]
    for newline in ("\n", "\r\n"):
        write_env(tmp_path, newline.join(lines) + newline)
        server = start_server(srv.stack, workdir, cwd=tmp_path, SENT_DM_WEBHOOK_SECRET=None, ADMIN_TOKEN=None, RETENTION_DAYS=None)
        try:
            assert deliver(server, message_event(mid(), "QUEUED", 0), secret=secret).status_code == 200, newline
            assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 401
            assert admin(server, "/api/stats", token="token with # a hash").status_code == 200
            assert admin(server, "/api/stats").status_code == 401
        finally:
            server.stop()


def test_a_value_in_the_process_environment_wins_over_the_env_file_even_when_empty(srv, workdir, tmp_path):
    write_env(tmp_path, "ADMIN_TOKEN=from-the-file\nSENT_DM_WEBHOOK_SECRET=whsec_AAAA\n")
    server = start_server(srv.stack, workdir, cwd=tmp_path, ADMIN_TOKEN="")
    try:
        response = admin(server, "/api/stats", token="from-the-file")
        assert response.status_code == 403 and response.json()["code"] == "admin_disabled"
        assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 200
    finally:
        server.stop()
    other = start_server(srv.stack, workdir, cwd=tmp_path, ADMIN_TOKEN="from-the-environment")
    try:
        assert admin(other, "/api/stats", token="from-the-environment").status_code == 200
        assert admin(other, "/api/stats", token="from-the-file").status_code == 401
    finally:
        other.stop()


def test_an_env_file_that_is_missing_or_empty_changes_nothing(srv, workdir, tmp_path):
    write_env(tmp_path, "")
    server = start_server(srv.stack, workdir, cwd=tmp_path)
    try:
        assert admin(server, "/api/stats").status_code == 200
    finally:
        server.stop()


def test_a_missing_secret_and_token_are_reported_at_startup_and_never_logged(make_server):
    server = make_server(SENT_DM_WEBHOOK_SECRET="", ADMIN_TOKEN="")
    assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 503
    assert admin(server, "/api/stats").status_code == 403
    server.stop()
    output = server.output()
    assert "SENT_DM_WEBHOOK_SECRET is not set." in output
    assert "ADMIN_TOKEN is not set." in output
    assert "register command" in output


def test_secrets_and_tokens_never_appear_in_the_log(srv, make_server):
    server = make_server()
    for _ in range(3):
        deliver(server, message_event(mid(), "QUEUED", 0))
    deliver(server, message_event(mid(), "QUEUED", 0), signature="v1,AAAA")
    admin(server, "/api/stats")
    admin(server, "/api/stats", token="wrong-token-value")
    server.stop()
    output = server.output()
    assert SECRET not in output and ADMIN not in output and "wrong-token-value" not in output
    assert SECRET.removeprefix("whsec_") not in output


# ---------------------------------------------------------------------------
# Shutdown and locks
# ---------------------------------------------------------------------------


def exit_is_clean(server, sig: int) -> bool:
    code = server.proc.returncode
    return code == 0 or (server.stack == "fastapi" and code == -sig)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_ends_the_process_cleanly_and_keeps_the_data(make_server, sig):
    server = make_server()
    message_id = mid()
    assert deliver(server, message_event(message_id, "DELIVERED", 1)).status_code == 200
    started = time.monotonic()
    server.stop(sig)
    assert time.monotonic() - started < 12
    assert exit_is_clean(server, sig), server.proc.returncode
    con = sqlite3.connect(server.db)
    try:
        assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert con.execute("SELECT status FROM messages WHERE message_id = ?", (message_id,)).fetchall() == [("DELIVERED",)]
    finally:
        con.close()
    assert not [line for line in server.output().splitlines() if "Traceback" in line or "panic" in line]


def hold_write_lock(db: Path, seconds: float) -> threading.Thread:
    ready = threading.Event()

    def hold() -> None:
        con = sqlite3.connect(db, timeout=10, isolation_level=None)
        con.execute("BEGIN IMMEDIATE")
        ready.set()
        time.sleep(seconds)
        con.execute("ROLLBACK")
        con.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert ready.wait(10)
    return thread


def test_a_delivery_waits_for_a_short_write_lock_and_then_succeeds(srv):
    thread = hold_write_lock(srv.db, 1.5)
    started = time.monotonic()
    message_id = mid()
    response = deliver(srv, message_event(message_id, "QUEUED", 0))
    elapsed = time.monotonic() - started
    thread.join()
    assert response.status_code == 200 and response.json()["result"] == "processed"
    assert 1.0 < elapsed < 5.0


def test_a_health_check_answers_while_a_delivery_waits_for_the_write_lock(srv):
    thread = hold_write_lock(srv.db, 3)
    message_id = mid()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(deliver, srv, message_event(message_id, "QUEUED", 0))
            time.sleep(0.25)
            assert not pending.done()
            with httpx.Client(base_url=srv.url, timeout=0.5) as client:
                started = time.monotonic()
                response = client.get("/healthz")
                elapsed = time.monotonic() - started
            assert response.status_code == 200 and elapsed < 0.5, elapsed
            delivery = pending.result(timeout=20)
        assert delivery.status_code == 200 and delivery.json()["result"] == "processed"
    finally:
        thread.join()


def test_a_delivery_that_cannot_get_the_write_lock_answers_500_stores_nothing_and_can_be_retried(srv):
    thread = hold_write_lock(srv.db, 7.5)
    event_id = mid()
    document = message_event(mid(), "QUEUED", 0)
    started = time.monotonic()
    response = deliver(srv, document, event_id)
    elapsed = time.monotonic() - started
    assert response.status_code == 500 and response.json()["code"] == "processing_failed"
    assert 4.0 < elapsed < 7.0, elapsed
    thread.join()
    assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(0,)]
    assert deliver(srv, document, event_id).json()["result"] == "processed"


def test_an_in_flight_delivery_finishes_when_the_stop_signal_arrives(make_server):
    server = make_server()
    message_id = mid()
    thread = hold_write_lock(server.db, 1.5)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(deliver, server, message_event(message_id, "QUEUED", 0))
        time.sleep(0.5)
        server.proc.send_signal(signal.SIGTERM)
        response = pending.result(timeout=20)
    thread.join()
    assert response.status_code == 200 and response.json()["result"] == "processed"
    server.proc.wait(timeout=15)
    assert exit_is_clean(server, signal.SIGTERM)
    assert server.sql("SELECT COUNT(*) FROM messages WHERE message_id = ?", (message_id,)) == [(1,)]


def test_garbage_on_the_socket_does_not_stop_the_server(srv):
    host, port = srv.url.removeprefix("http://").split(":")
    for payload in (b"\x00\x01\x02garbage\r\n\r\n", b"GET / HTTP/9.9\r\n\r\n", b"POST /webhooks/sent HTTP/1.1\r\nContent-Length: abc\r\n\r\n", b"X" * 70_000, b"GET /healthz HTTP/1.1\r\nHost: x\r\n" + b"A: b\r\n" * 5000 + b"\r\n"):
        with socket.create_connection((host, int(port)), timeout=5) as sock:
            sock.settimeout(5)
            try:
                sock.sendall(payload)
                sock.recv(4096)
            except OSError:
                pass
    assert srv.client.get("/healthz").status_code == 200


def test_a_request_cut_off_in_the_middle_of_the_body_stores_nothing(srv):
    host, port = srv.url.removeprefix("http://").split(":")
    event_id = mid()
    body = json.dumps(message_event(mid(), "QUEUED", 0)).encode()
    ts = str(now_ts())
    head = f"POST /webhooks/sent HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\nwebhook-id: {event_id}\r\nwebhook-timestamp: {ts}\r\nwebhook-signature: {sign(event_id, ts, body)}\r\n\r\n".encode()
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(head + body[: len(body) // 2])
    time.sleep(0.5)
    assert srv.sql("SELECT COUNT(*) FROM events WHERE id = ?", (event_id,)) == [(0,)]
    assert srv.client.get("/healthz").status_code == 200
    assert deliver(srv, json.loads(body), event_id).json()["result"] == "processed"


# ---------------------------------------------------------------------------
# Retention and schema
# ---------------------------------------------------------------------------


def insert_event(db: Path, event_id: str, received_at: str, event_timestamp: str | None = None) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute("INSERT INTO events (id, field, event, message_id, event_timestamp, received_at, signature_version, body) VALUES (?, 'call', 'call.initiated', NULL, ?, ?, 2, '{}')", (event_id, event_timestamp or received_at, received_at))
        con.commit()
    finally:
        con.close()


def test_retention_cuts_at_the_received_time_and_leaves_the_other_tables_alone(make_server, tmp_path):
    db = tmp_path / "retention.db"
    make_server(db=db).stop()
    now = datetime.now(UTC)
    old_enough = stamp(now - timedelta(days=1, minutes=5))
    young_enough = stamp(now - timedelta(days=1) + timedelta(minutes=5))
    insert_event(db, "too-old", old_enough)
    insert_event(db, "just-young", young_enough)
    insert_event(db, "old-event-time-new-receipt", stamp(now - timedelta(minutes=1)), event_timestamp="2000-01-01T00:00:00.000Z")
    insert_event(db, "new-event-time-old-receipt", old_enough, event_timestamp=stamp(now))
    con = sqlite3.connect(db)
    con.execute("INSERT INTO messages (message_id, status, last_event_at, updated_at) VALUES ('m-old', 'SENT', '2000-01-01T00:00:00.000Z', '2000-01-01T00:00:00.000Z')")
    con.execute("INSERT INTO replies (message_id, from_number, compliance_keyword, received_at) VALUES ('r-old', '+12125550148', 0, '2000-01-01T00:00:00.000Z')")
    con.execute("INSERT INTO opt_outs (phone, opted_out, event_at) VALUES ('+13055550100', 1, '2000-01-01T00:00:00.000Z')")
    con.commit()
    con.close()
    keep = make_server(db=db, RETENTION_DAYS="0")
    assert keep.sql("SELECT COUNT(*) FROM events WHERE id IN ('too-old', 'just-young')") == [(2,)]
    keep.stop()
    pruned = make_server(db=db, RETENTION_DAYS="1")
    remaining = {row[0] for row in pruned.sql("SELECT id FROM events")}
    assert remaining == {"just-young", "old-event-time-new-receipt"}
    assert pruned.sql("SELECT COUNT(*) FROM messages WHERE message_id = 'm-old'") == [(1,)]
    assert pruned.sql("SELECT COUNT(*) FROM replies WHERE message_id = 'r-old'") == [(1,)]
    assert pruned.sql("SELECT COUNT(*) FROM opt_outs WHERE phone = '+13055550100'") == [(1,)]


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "Pacific/Auckland"])
def test_stored_times_and_retention_are_utc_whatever_the_process_time_zone(make_server, tmp_path, zone):
    db = tmp_path / "zone.db"
    server = make_server(db=db, TZ=zone)
    message_id = mid()
    assert deliver(server, message_event(message_id, "QUEUED", 0)).status_code == 200
    row = admin(server, f"/api/messages/{message_id}").json()["message"]
    received = datetime.fromisoformat(row["updatedAt"].replace("Z", "+00:00"))
    assert abs((datetime.now(UTC) - received).total_seconds()) < 60
    server.stop()
    now = datetime.now(UTC)
    insert_event(db, "zone-old", stamp(now - timedelta(hours=25)))
    insert_event(db, "zone-young", stamp(now - timedelta(hours=23)))
    pruned = make_server(db=db, TZ=zone, RETENTION_DAYS="1")
    assert {row[0] for row in pruned.sql("SELECT id FROM events WHERE id LIKE 'zone-%'")} == {"zone-young"}


def test_the_largest_retention_keeps_every_event(make_server, tmp_path):
    db = tmp_path / "forever.db"
    make_server(db=db).stop()
    insert_event(db, "ancient", "2001-01-01T00:00:00.000Z")
    server = make_server(db=db, RETENTION_DAYS="36500")
    assert server.sql("SELECT COUNT(*) FROM events WHERE id = 'ancient'") == [(1,)]


def test_a_pruned_event_id_can_be_delivered_again(make_server, tmp_path):
    db = tmp_path / "again.db"
    make_server(db=db).stop()
    insert_event(db, "expired-id", stamp(datetime.now(UTC) - timedelta(days=3)))
    server = make_server(db=db, RETENTION_DAYS="1")
    assert deliver(server, message_event(mid(), "QUEUED", 0), "expired-id").json()["result"] == "processed"


def test_a_large_retention_backlog_is_pruned_while_the_server_answers(make_server, tmp_path):
    db = tmp_path / "backlog.db"
    make_server(db=db).stop()
    now = datetime.now(UTC)
    old = stamp(now - timedelta(days=3))
    body = json.dumps({"padding": "x" * 370})
    con = sqlite3.connect(db)
    con.executemany(
        "INSERT INTO events (id, field, event, message_id, event_timestamp, received_at, signature_version, body) VALUES (?, 'call', 'call.initiated', NULL, ?, ?, 2, ?)",
        ((f"expired-{n}", old, old, body) for n in range(200_000)),
    )
    con.commit()
    con.close()
    insert_event(db, "recent", stamp(now - timedelta(hours=1)))

    started = time.monotonic()
    server = make_server(db=db, RETENTION_DAYS="1")
    assert time.monotonic() - started < 2
    assert server.sql("SELECT COUNT(*) FROM events WHERE id LIKE 'expired-%'")[0][0] > 0
    assert deliver(server, message_event(mid(), "QUEUED", 0)).status_code == 200
    slowest = 0.0
    deadline = time.monotonic() + 60
    while server.sql("SELECT COUNT(*) FROM events WHERE id LIKE 'expired-%'") != [(0,)]:
        assert time.monotonic() < deadline
        asked = time.monotonic()
        assert server.client.get("/healthz").status_code == 200
        slowest = max(slowest, time.monotonic() - asked)
    assert slowest < 0.5
    assert server.sql("SELECT COUNT(*) FROM events WHERE id = 'recent'") == [(1,)]


def test_the_tables_have_exactly_the_documented_columns_indexes_and_constraints(srv):
    expected = {
        "events": [("seq", "INTEGER", 0, 1), ("id", "TEXT", 1, 0), ("field", "TEXT", 1, 0), ("event", "TEXT", 0, 0), ("message_id", "TEXT", 0, 0), ("event_timestamp", "TEXT", 1, 0), ("received_at", "TEXT", 1, 0), ("signature_version", "INTEGER", 1, 0), ("body", "TEXT", 1, 0)],
        "messages": [("message_id", "TEXT", 0, 1), ("status", "TEXT", 1, 0), ("channel", "TEXT", 0, 0), ("template_name", "TEXT", 0, 0), ("reason_code", "TEXT", 0, 0), ("reason", "TEXT", 0, 0), ("scheduled_at", "TEXT", 0, 0), ("last_event_at", "TEXT", 1, 0), ("updated_at", "TEXT", 1, 0)],
        "replies": [("message_id", "TEXT", 0, 1), ("from_number", "TEXT", 1, 0), ("to_number", "TEXT", 0, 0), ("text", "TEXT", 0, 0), ("channel", "TEXT", 0, 0), ("compliance_keyword", "INTEGER", 1, 0), ("received_at", "TEXT", 1, 0)],
        "opt_outs": [("phone", "TEXT", 0, 1), ("opted_out", "INTEGER", 1, 0), ("source", "TEXT", 0, 0), ("event_at", "TEXT", 1, 0)],
    }
    for table, columns in expected.items():
        actual = [(row[1], row[2], row[3], row[5]) for row in srv.sql(f"PRAGMA table_info({table})")]
        assert actual == columns, table
    indexes = {row[1] for row in srv.sql("PRAGMA index_list(events)")}
    assert {"events_received_at", "events_message_id"} <= indexes
    assert any(row[2] for row in srv.sql("PRAGMA index_list(events)")), "a unique index guards the event id"
    assert "AUTOINCREMENT" in srv.sql("SELECT sql FROM sqlite_master WHERE name = 'events'")[0][0].upper()


def test_the_database_enforces_unique_event_ids_on_its_own(srv):
    event_id = mid()
    insert_event(srv.db, event_id, stamp(datetime.now(UTC)))
    with pytest.raises(sqlite3.IntegrityError):
        insert_event(srv.db, event_id, stamp(datetime.now(UTC)))
    assert deliver(srv, message_event(mid(), "QUEUED", 0), event_id).json()["result"] == "duplicate"


def test_a_database_created_by_one_run_is_reused_by_the_next_without_losing_rows(make_server, tmp_path):
    db = tmp_path / "reuse.db"
    ids = []
    for _ in range(3):
        server = make_server(db=db)
        ids.append(mid())
        assert deliver(server, message_event(mid(), "QUEUED", 0), ids[-1]).json()["result"] == "processed"
        server.stop()
    last = make_server(db=db)
    assert admin(last, "/api/stats").json()["events"] == 3
    assert deliver(last, message_event(mid(), "QUEUED", 0), ids[0]).json()["result"] == "duplicate"
