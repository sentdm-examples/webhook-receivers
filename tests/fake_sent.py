import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from fake_secret import fake_whsec


class FakeSent:
    """A local stand-in for the Sent API that serves only the webhook routes the commands use."""

    def __init__(self, page_size: int = 2) -> None:
        self.page_size = page_size
        self.requests: list[dict] = []
        self.webhooks: list[dict] = []
        self.create_status = 200
        self.create_body: dict | None = None
        self.list_status = 200
        self.test_status = 200
        self.test_body: dict | None = None
        self.error_body: dict = {"success": False, "error": {"code": "VALIDATION_001", "message": "endpoint_url is not valid"}}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def respond(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                record = {
                    "method": self.command,
                    "path": parts.path,
                    "query": {k: v[0] for k, v in parse_qs(parts.query).items()},
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(raw) if raw else None,
                }
                outer.requests.append(record)
                outer.route(self, record)

            do_GET = do_POST = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def start(self) -> "FakeSent":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def add_webhook(self, webhook_id: str, created_at: str, url: str = "https://maple-street-goods.example/webhooks/sent") -> None:
        self.webhooks.append({"id": webhook_id, "created_at": created_at, "endpoint_url": url, "is_active": True})

    def route(self, handler, record: dict) -> None:
        path, method = record["path"], record["method"]
        if method == "POST" and path == "/v3/webhooks":
            if self.create_status != 200:
                return handler.respond(self.create_status, self.error_body)
            body = self.create_body or {
                "success": True,
                "data": {"id": "wh_new", "endpoint_url": record["body"].get("endpoint_url"), "signing_secret": fake_whsec("test-secret-from-sent-dm")},
            }
            return handler.respond(200, body)
        if method == "GET" and path == "/v3/webhooks":
            if self.list_status != 200:
                return handler.respond(self.list_status, self.error_body)
            page = int(record["query"].get("page", "1"))
            start = (page - 1) * self.page_size
            chunk = self.webhooks[start : start + self.page_size]
            pages = max(1, -(-len(self.webhooks) // self.page_size))
            pagination = {"page": page, "page_size": self.page_size, "total_count": len(self.webhooks), "total_pages": pages, "has_more": page < pages}
            return handler.respond(200, {"success": True, "data": {"webhooks": chunk, "pagination": pagination}})
        if method == "POST" and re.fullmatch(r"/v3/webhooks/[^/]+/test", path):
            if self.test_status != 200:
                return handler.respond(self.test_status, self.error_body)
            return handler.respond(200, self.test_body or {"success": True, "data": {"success": True, "message": "Test event queued for delivery"}})
        handler.respond(404, {"success": False, "error": {"code": "NOT_FOUND", "message": "unknown route"}})
