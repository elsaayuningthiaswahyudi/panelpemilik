#!/usr/bin/env python3
"""
Server Privat Khusus Panel Pemilik — SAS SMP Anti-Curang.
Berjalan secara lokal (default port 9090, Jalankan_Panel_Pemilik.command memakai 9091)
dan berbagi logika API yang sama dengan Vercel Serverless Function di api/owner.py.
"""
import errno
import http.server
import json
import os
import socket
import sys
import threading
import urllib.parse
import webbrowser
from functools import partial

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from api._core import (  # noqa: E402
    BILLING_DB_PATH,
    DEFAULT_OWNER_PASSWORD,
    get_storage_mode,
    handle_owner_get,
    handle_owner_post,
    init_dbs,
    resolve_owner_action,
)

PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 9090


def safe_print(*args, **kwargs):
    """Print safely even when stdout/stderr is detached or closed."""
    try:
        print(*args, **kwargs)
    except OSError:
        pass


class OwnerHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        """Log handler exceptions safely even when stderr is closed."""
        try:
            super().handle_error(request, client_address)
        except OSError:
            pass


class OwnerHTTPServerV6(OwnerHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class OwnerHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        """Prevent BrokenPipeError/EIO from crashing the server when detached."""
        try:
            super().log_message(format, *args)
        except OSError:
            pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()

    def send_json(self, code, payload, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self):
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
        path = urllib.parse.urlparse(self.path).path
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path.startswith("/data/") or path.startswith("/api/"):
            if path.startswith("/api/owner"):
                action = resolve_owner_action(self.path)
                if action is None:
                    self.send_json(404, {"error": "Endpoint tidak ditemukan"})
                    return
                code, payload, extra_headers = handle_owner_get(action, self.headers)
                self.send_json(code, payload, extra_headers)
                return
            self.send_json(403, {"error": "Forbidden"})
            return

        return super().do_GET()

    def do_POST(self):
        action = resolve_owner_action(self.path)
        if action is None:
            self.send_json(404, {"error": "Endpoint tidak ditemukan"})
            return
        body = self.read_json_body()
        try:
            code, payload, extra_headers = handle_owner_post(action, self.headers, body)
        except Exception as exc:
            self.send_json(500, {"error": f"Kesalahan server: {exc}"})
            return
        self.send_json(code, payload, extra_headers)


def main():
    init_dbs()
    handler = partial(OwnerHandler, directory=BASE_DIR)
    url = f"http://localhost:{PORT}"
    try:
        httpd = OwnerHTTPServer(("127.0.0.1", PORT), handler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            safe_print(f"Port {PORT} sudah digunakan. Membuka {url} ...")
            if "--open" in sys.argv:
                webbrowser.open(url)
            return
        raise

    httpd_v6 = None
    try:
        httpd_v6 = OwnerHTTPServerV6(("::1", PORT), handler)
        t_v6 = threading.Thread(target=httpd_v6.serve_forever, daemon=True)
        t_v6.start()
    except OSError:
        httpd_v6 = None

    with httpd:
        safe_print(f"Panel Pemilik Privat berjalan di {url}")
        safe_print(f"Mode penyimpanan: {get_storage_mode()}")
        safe_print(f"Database langganan bersama: {BILLING_DB_PATH}")
        safe_print(f"Password default awal: {DEFAULT_OWNER_PASSWORD}")
        if "--open" in sys.argv:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            safe_print("\nServer Panel Pemilik dihentikan.")
        finally:
            if httpd_v6 is not None:
                httpd_v6.shutdown()
                httpd_v6.server_close()


if __name__ == "__main__":
    main()
