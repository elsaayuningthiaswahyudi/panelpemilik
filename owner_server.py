#!/usr/bin/env python3
"""
Server Privat Khusus Panel Pemilik — SAS SMP Anti-Curang.
Berjalan di folder terpisah (default port 9090) agar pembeli aplikasi utama
tidak dapat melihat atau mengakses Panel Pemilik sama sekali.
"""
import datetime
import http.cookies
import http.server
import json
import os
import secrets
import socketserver
import sqlite3
import sys
import urllib.parse
import webbrowser
from functools import partial

PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 9090
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Database auth pemilik disimpan terpisah di folder Panel Pemilik
OWNER_DATA_DIR = os.path.join(BASE_DIR, "data")
OWNER_AUTH_DB = os.path.join(OWNER_DATA_DIR, "owner_auth.db")

# Database langganan bersama menunjuk ke folder "aplikasi anti curang" (bisa dioverride via env SAS_BILLING_DB)
DEFAULT_BILLING_DB = os.path.abspath(
    os.path.join(BASE_DIR, "..", "aplikasi anti curang", "data", "sas_billing.db")
)
BILLING_DB_PATH = os.environ.get("SAS_BILLING_DB", DEFAULT_BILLING_DB)

DEFAULT_PRICE_IDR = 100000
DEFAULT_DURATION_DAYS = 30
DEFAULT_OWNER_PASSWORD = os.environ.get("SAS_OWNER_PASSWORD", "OWNER2026")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def utc_iso(dt=None):
    if dt is None:
        dt = utc_now()
    return dt.replace(microsecond=0).isoformat()


def parse_iso(val):
    if not val:
        return None
    try:
        dt = datetime.datetime.fromisoformat(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except Exception:
        return None


def generate_license_key():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "SAS-" + "-".join(parts)


def generate_invoice_id():
    stamp = utc_now().strftime("%Y%m%d")
    suffix = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(5))
    return f"INV-{stamp}-{suffix}"


def get_auth_db():
    os.makedirs(OWNER_DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(OWNER_AUTH_DB, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def get_billing_db():
    os.makedirs(os.path.dirname(BILLING_DB_PATH), exist_ok=True)
    conn = sqlite3.connect(BILLING_DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_dbs():
    auth_conn = get_auth_db()
    auth_conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS owner_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS owner_sessions (
            token TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        """
    )
    auth_conn.execute(
        "INSERT OR IGNORE INTO owner_config (key, value) VALUES ('owner_password', ?)",
        (DEFAULT_OWNER_PASSWORD,),
    )
    auth_conn.commit()
    auth_conn.close()

    bill_conn = get_billing_db()
    bill_conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT DEFAULT '',
            license_key TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL,
            price_idr INTEGER NOT NULL DEFAULT 100000,
            starts_at TEXT,
            expires_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id TEXT PRIMARY KEY,
            subscription_id INTEGER NOT NULL,
            amount_idr INTEGER NOT NULL,
            payment_method TEXT NOT NULL,
            proof_note TEXT DEFAULT '',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            verified_at TEXT,
            FOREIGN KEY (subscription_id) REFERENCES subscriptions(id)
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            subscription_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (subscription_id) REFERENCES subscriptions(id)
        );
        """
    )
    defaults = {
        "price_idr": str(DEFAULT_PRICE_IDR),
        "duration_days": str(DEFAULT_DURATION_DAYS),
        "bank_info": "Bank BCA 1234-567-890 a.n. Pengelola SAS SMP",
        "ewallet_info": "QRIS / DANA / GoPay / OVO: 0812-0000-0000",
        "whatsapp_admin": "6281200000000",
    }
    for k, v in defaults.items():
        bill_conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    bill_conn.commit()
    bill_conn.close()


def get_settings(conn):
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def refresh_expiration(conn, sub_row):
    if not sub_row:
        return None
    sub = dict(sub_row)
    if sub["status"] == "active" and sub["expires_at"]:
        exp = parse_iso(sub["expires_at"])
        if exp and exp <= utc_now():
            conn.execute("UPDATE subscriptions SET status = 'expired' WHERE id = ?", (sub["id"],))
            conn.commit()
            sub["status"] = "expired"
    return sub


def format_sub_public(sub):
    if not sub:
        return None
    days_left = 0
    if sub["expires_at"]:
        exp = parse_iso(sub["expires_at"])
        if exp:
            diff = exp - utc_now()
            days_left = max(0, int((diff.total_seconds() + 86399) // 86400))
    return {
        "id": sub["id"],
        "customerName": sub["customer_name"],
        "email": sub["email"],
        "phone": sub["phone"],
        "licenseKey": sub["license_key"],
        "status": sub["status"],
        "priceIdr": sub["price_idr"],
        "startsAt": sub["starts_at"],
        "expiresAt": sub["expires_at"],
        "daysLeft": days_left,
    }


class OwnerHandler(http.server.SimpleHTTPRequestHandler):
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
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def get_cookie(self, name):
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        c = http.cookies.SimpleCookie()
        try:
            c.load(raw_cookie)
        except Exception:
            return None
        return c[name].value if name in c else None

    def is_owner_authenticated(self):
        token = self.get_cookie("sas_owner_session")
        if not token:
            return False
        conn = get_auth_db()
        row = conn.execute("SELECT token FROM owner_sessions WHERE token = ?", (token,)).fetchone()
        conn.close()
        return row is not None

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/data/"):
            self.send_json(403, {"error": "Forbidden"})
            return

        if path == "/api/owner/dashboard":
            if not self.is_owner_authenticated():
                self.send_json(401, {"error": "Harus login sebagai pemilik aplikasi"})
                return

            conn = get_billing_db()
            settings = get_settings(conn)
            all_subs = conn.execute("SELECT * FROM subscriptions ORDER BY id DESC").fetchall()
            subs_list = [format_sub_public(refresh_expiration(conn, s)) for s in all_subs]

            invoices = conn.execute(
                """
                SELECT i.*, s.customer_name, s.email, s.phone, s.license_key
                FROM invoices i
                JOIN subscriptions s ON s.id = i.subscription_id
                ORDER BY i.created_at DESC
                """
            ).fetchall()
            inv_list = [dict(r) for r in invoices]
            conn.close()

            active_count = sum(1 for s in subs_list if s["status"] == "active")
            expired_count = sum(1 for s in subs_list if s["status"] == "expired")
            pending_count = sum(1 for i in inv_list if i["status"] in ("waiting_payment", "waiting_verification"))
            paid_total = sum(i["amount_idr"] for i in inv_list if i["status"] == "paid")

            self.send_json(
                200,
                {
                    "settings": {
                        "priceIdr": int(settings.get("price_idr", DEFAULT_PRICE_IDR)),
                        "durationDays": int(settings.get("duration_days", DEFAULT_DURATION_DAYS)),
                        "bankInfo": settings.get("bank_info", ""),
                        "ewalletInfo": settings.get("ewallet_info", ""),
                        "whatsappAdmin": settings.get("whatsapp_admin", ""),
                    },
                    "stats": {
                        "activeCount": active_count,
                        "expiredCount": expired_count,
                        "pendingInvoicesCount": pending_count,
                        "totalRevenueIdr": paid_total,
                    },
                    "invoices": inv_list,
                    "subscriptions": subs_list,
                },
            )
            return

        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        body = self.read_json_body()

        if path == "/api/owner/login":
            password = (body.get("password") or "").strip()
            auth_conn = get_auth_db()
            row = auth_conn.execute("SELECT value FROM owner_config WHERE key = 'owner_password'").fetchone()
            expected = row["value"] if row else DEFAULT_OWNER_PASSWORD
            if password != expected:
                auth_conn.close()
                self.send_json(401, {"error": "Password pemilik salah."})
                return
            token = secrets.token_urlsafe(32)
            auth_conn.execute("INSERT INTO owner_sessions (token, created_at) VALUES (?, ?)", (token, utc_iso()))
            auth_conn.commit()
            auth_conn.close()
            self.send_json(
                200,
                {"ok": True},
                extra_headers=[("Set-Cookie", f"sas_owner_session={token}; HttpOnly; Path=/; SameSite=Lax")],
            )
            return

        if path == "/api/owner/logout":
            token = self.get_cookie("sas_owner_session")
            if token:
                auth_conn = get_auth_db()
                auth_conn.execute("DELETE FROM owner_sessions WHERE token = ?", (token,))
                auth_conn.commit()
                auth_conn.close()
            self.send_json(
                200,
                {"ok": True},
                extra_headers=[("Set-Cookie", "sas_owner_session=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax")],
            )
            return

        if not self.is_owner_authenticated():
            self.send_json(401, {"error": "Unauthorized"})
            return

        if path == "/api/owner/verify-invoice":
            invoice_id = (body.get("invoiceId") or "").strip()
            action = (body.get("action") or "approve").strip()
            conn = get_billing_db()
            inv = conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
            if not inv:
                conn.close()
                self.send_json(404, {"error": "Invoice tidak ditemukan"})
                return
            settings = get_settings(conn)
            duration_days = int(settings.get("duration_days", DEFAULT_DURATION_DAYS))
            now = utc_now()
            if action == "approve":
                expires = now + datetime.timedelta(days=duration_days)
                conn.execute(
                    "UPDATE invoices SET status = 'paid', verified_at = ? WHERE invoice_id = ?",
                    (utc_iso(now), invoice_id),
                )
                conn.execute(
                    "UPDATE subscriptions SET status = 'active', starts_at = ?, expires_at = ? WHERE id = ?",
                    (utc_iso(now), utc_iso(expires), inv["subscription_id"]),
                )
                conn.commit()
                sub = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (inv["subscription_id"],)).fetchone()
                conn.close()
                self.send_json(200, {"ok": True, "licenseKey": sub["license_key"], "expiresAt": sub["expires_at"]})
            else:
                conn.execute(
                    "UPDATE invoices SET status = 'rejected', verified_at = ? WHERE invoice_id = ?",
                    (utc_iso(now), invoice_id),
                )
                conn.commit()
                conn.close()
                self.send_json(200, {"ok": True})
            return

        if path == "/api/owner/create-license":
            name = (body.get("customerName") or "").strip()
            email = (body.get("email") or "").strip().lower()
            phone = (body.get("phone") or "").strip()
            if len(name) < 2 or "@" not in email:
                self.send_json(400, {"error": "Nama dan email valid wajib diisi."})
                return
            conn = get_billing_db()
            settings = get_settings(conn)
            price = int(settings.get("price_idr", DEFAULT_PRICE_IDR))
            days = int(body.get("days") or settings.get("duration_days", DEFAULT_DURATION_DAYS))
            now = utc_now()
            expires = now + datetime.timedelta(days=days)
            license_key = generate_license_key()
            invoice_id = generate_invoice_id()

            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO subscriptions (customer_name, email, phone, license_key, status, price_idr, starts_at, expires_at, created_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)
                """,
                (name, email, phone, license_key, price, utc_iso(now), utc_iso(expires), utc_iso(now)),
            )
            sub_id = cur.lastrowid
            cur.execute(
                """
                INSERT INTO invoices (invoice_id, subscription_id, amount_idr, payment_method, proof_note, status, created_at, verified_at)
                VALUES (?, ?, ?, 'Aktivasi Langsung Owner', 'Dibuat langsung oleh Pemilik', 'paid', ?, ?)
                """,
                (invoice_id, sub_id, price, utc_iso(now), utc_iso(now)),
            )
            conn.commit()
            conn.close()
            self.send_json(200, {"ok": True, "licenseKey": license_key, "expiresAt": utc_iso(expires)})
            return

        if path == "/api/owner/subscription-action":
            sub_id = int(body.get("subscriptionId") or 0)
            action = (body.get("action") or "").strip()
            conn = get_billing_db()
            sub = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
            if not sub:
                conn.close()
                self.send_json(404, {"error": "Pelanggan tidak ditemukan"})
                return
            settings = get_settings(conn)
            price = int(settings.get("price_idr", DEFAULT_PRICE_IDR))
            days = int(settings.get("duration_days", DEFAULT_DURATION_DAYS))
            now = utc_now()
            if action == "extend_30":
                base = parse_iso(sub["expires_at"])
                if not base or base < now:
                    base = now
                new_exp = base + datetime.timedelta(days=days)
                conn.execute(
                    "UPDATE subscriptions SET status = 'active', starts_at = COALESCE(starts_at, ?), expires_at = ? WHERE id = ?",
                    (utc_iso(now), utc_iso(new_exp), sub_id),
                )
                conn.execute(
                    """
                    INSERT INTO invoices (invoice_id, subscription_id, amount_idr, payment_method, proof_note, status, created_at, verified_at)
                    VALUES (?, ?, ?, 'Perpanjangan Bulanan', 'Perpanjangan +30 hari oleh Owner', 'paid', ?, ?)
                    """,
                    (generate_invoice_id(), sub_id, price, utc_iso(now), utc_iso(now)),
                )
            elif action == "suspend":
                conn.execute("UPDATE subscriptions SET status = 'suspended' WHERE id = ?", (sub_id,))
            elif action == "activate":
                exp = parse_iso(sub["expires_at"])
                if not exp or exp <= now:
                    exp = now + datetime.timedelta(days=days)
                conn.execute(
                    "UPDATE subscriptions SET status = 'active', expires_at = ? WHERE id = ?",
                    (utc_iso(exp), sub_id),
                )
            conn.commit()
            conn.close()
            self.send_json(200, {"ok": True})
            return

        if path == "/api/owner/settings":
            conn = get_billing_db()
            updates = {
                "price_idr": str(max(1000, int(body.get("priceIdr") or DEFAULT_PRICE_IDR))),
                "bank_info": (body.get("bankInfo") or "").strip(),
                "ewallet_info": (body.get("ewalletInfo") or "").strip(),
                "whatsapp_admin": (body.get("whatsappAdmin") or "").strip(),
            }
            for k, v in updates.items():
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v))
            conn.commit()
            conn.close()

            new_pass = (body.get("newOwnerPassword") or "").strip()
            if len(new_pass) >= 4:
                auth_conn = get_auth_db()
                auth_conn.execute(
                    "INSERT OR REPLACE INTO owner_config (key, value) VALUES ('owner_password', ?)",
                    (new_pass,),
                )
                auth_conn.commit()
                auth_conn.close()
            self.send_json(200, {"ok": True})
            return

        self.send_json(404, {"error": "Endpoint tidak ditemukan"})


def main():
    init_dbs()
    handler = partial(OwnerHandler, directory=BASE_DIR)
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", PORT), handler) as httpd:
        url = f"http://localhost:{PORT}"
        print(f"Panel Pemilik Privat berjalan di {url}")
        print(f"Database langganan bersama: {BILLING_DB_PATH}")
        print(f"Password default awal: {DEFAULT_OWNER_PASSWORD}")
        if "--open" in sys.argv:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServer Panel Pemilik dihentikan.")


if __name__ == "__main__":
    main()
