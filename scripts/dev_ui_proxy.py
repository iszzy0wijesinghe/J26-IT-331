"""Local developer UI proxy: static repo files + /api/* forwarded to uvicorn.

Run INSTEAD of `python -m http.server` when you want the UI on :5500 with
working API calls:

    python -m uvicorn apps.api.bootstrap:app --host 127.0.0.1 --port 8000
    # in another shell:
    set GEONEX_UI_API_TARGET=http://127.0.0.1:8000   (optional; this is default)
    python scripts/dev_ui_proxy.py

Then open http://localhost:5500/web/admin/ — the page is served from the repo
and every /api/v1/* request is proxied to the bootstrap API on :8000.

Dev-only: no authentication, loopback intended. Not for production.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = os.getenv("GEONEX_UI_API_TARGET", "http://127.0.0.1:8000").rstrip("/")
PORT = int(os.getenv("GEONEX_UI_PROXY_PORT", "5500"))

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
    "content-encoding",
}


class ProxyHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def _proxy(self) -> None:
        url = TARGET + self.path
        body = None
        if self.command in ("POST", "PUT", "PATCH"):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
        req = urllib.request.Request(url, data=body, method=self.command)
        for key, value in self.headers.items():
            if key.lower() not in HOP_BY_HOP and key.lower() != "host":
                req.add_header(key, value)
        req.add_header("Host", urllib.request.urlparse(TARGET).netloc)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = resp.read()
                self.send_response(resp.status)
                for key, value in resp.headers.items():
                    if key.lower() not in HOP_BY_HOP:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (urllib.error.URLError, OSError):
            payload = b'{"detail":"API backend unavailable on ' + TARGET.encode() + b'"}'
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if self.path.startswith("/api/"):
            return self._proxy()
        return super().do_GET()

    def do_POST(self):  # noqa: N802
        if self.path.startswith("/api/"):
            return self._proxy()
        self.send_error(404)

    def log_message(self, fmt, *args):  # quieter than default
        if "/api/" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)


if __name__ == "__main__":
    print(f"GeoNex dev UI proxy on http://localhost:{PORT}/  (API -> {TARGET})")
    print(f"Open http://localhost:{PORT}/web/admin/")
    ThreadingHTTPServer(("127.0.0.1", PORT), ProxyHandler).serve_forever()
