"""HTTP server: JSON in, persistence out, stdlib only.

State is persisted to a JSON snapshot atomically (write + fsync + rename)
before every response that could change it, so every response the service has
sent stays true across a restart, including one that gives the process no time
to shut down.
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qsl

from .core import ApiError, Service
from .dashboard import DASHBOARD_HTML

MAX_BODY_BYTES = 4 * 1024 * 1024


class StateStore:
    """JSON snapshot on disk; the service mutates in memory then persists."""

    def __init__(self, path: str):
        self.path = path

    def load(self):
        try:
            with open(self.path, "rb") as f:
                return json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError):
            return None

    def persist(self, service: Service):
        snap = service.snapshot()
        tmp = self.path + ".tmp"
        encoded = json.dumps(snap, sort_keys=True).encode("utf-8")
        with open(tmp, "wb") as f:
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        try:
            dir_fd = os.open(os.path.dirname(self.path), os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Exposure/1.0"
    # A malformed request line must never wedge the server; BaseHTTPRequestHandler
    # already answers 400 with a body.

    def log_message(self, *args):  # silence
        pass

    # ---- helpers ──────────────────────────────────────────────────────────

    def _service(self) -> Service:
        return self.server._service

    def _headers(self) -> dict:
        return {k.lower(): v for k, v in self.headers.items()}

    def _send_json(self, status: int, body):
        if body is None or status == 204:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            return
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _persist_and_reply(self, status: int, body, *, mutated: bool):
        service = self._service()
        if mutated:
            self.server._store.persist(service)
        self._send_json(status, body)

    def _send_html(self, status: int, html: str):
        encoded = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- request processing ───────────────────────────────────────────────

    def _handle(self):
        method = self.command
        url = urlsplit(self.path)
        path = url.path or "/"
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"error": {"code": "validation_failed",
                                            "message": "body too large"}})
            return
        raw = self.rfile.read(length) if length else b""
        headers = self._headers()
        service = self._service()
        body = None
        mutated = method in ("POST", "PATCH", "PUT", "DELETE")
        if mutated and length:
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(422, {"error": {"code": "validation_failed",
                                                 "message": "body is not valid JSON"}})
                return

        # the dashboard is served without auth; the ops token is read from the page
        if method == "GET" and (path == "/dashboard" or path == "/dashboard/"):
            self._send_html(200, DASHBOARD_HTML)
            return

        try:
            with service.lock:
                status, response = service.handle(method, path, query, body, headers)
        except ApiError as exc:
            status, response = exc.status, exc.body()
        except Exception:  # never leak a stack trace to the caller
            status, response = 500, {"error": {"code": "internal_error",
                                                "message": "internal error"}}

        self._persist_and_reply(status, response, mutated=mutated)

    # ---- http plumbing ────────────────────────────────────────────────────

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_PATCH(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def do_HEAD(self):
        self._handle()

    def do_OPTIONS(self):
        self._handle()

    def send_error_404(self):
        self._send_json(404, {"error": {"code": "not_found",
                                        "message": "no such route"}})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, host, port, service, store):
        super().__init__((host, port), Handler)
        self._service = service
        self._store = store


def _build_service(store: StateStore) -> Service:
    snap = store.load()
    service = Service()
    if snap is not None:
        service.replace(snap)
    return service


def main():
    host = "0.0.0.0"
    port = int(os.environ.get("PORT") or "8080")
    data_dir = os.environ.get("DATA_DIR") or "/data"
    os.makedirs(data_dir, exist_ok=True)
    store = StateStore(os.path.join(data_dir, "state.json"))
    service = _build_service(store)
    server = Server(host, port, service, store)
    print(f"exposure service listening on 0.0.0.0:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


