"""Vercel Python Serverless Function untuk seluruh endpoint /api/owner/*."""
import http.server
import json
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api._core import handle_owner_get, handle_owner_post, resolve_owner_action  # noqa: E402


class handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        try:
            super().log_message(format, *args)
        except OSError:
            pass

    def _send_json(self, code, payload, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self):
        action = resolve_owner_action(self.path)
        if action is None:
            self._send_json(404, {"error": "Endpoint tidak ditemukan"})
            return
        code, payload, extra_headers = handle_owner_get(action, self.headers)
        self._send_json(code, payload, extra_headers)

    def do_POST(self):
        action = resolve_owner_action(self.path)
        if action is None:
            self._send_json(404, {"error": "Endpoint tidak ditemukan"})
            return
        body = self._read_json_body()
        try:
            code, payload, extra_headers = handle_owner_post(action, self.headers, body)
        except Exception as exc:
            self._send_json(500, {"error": f"Kesalahan server: {exc}"})
            return
        self._send_json(code, payload, extra_headers)
