"""
Logika bersama Panel Pemilik — mendukung Vercel Serverless (Postgres/Stateless)
dan server lokal (SQLite).
"""
import base64
import datetime
import hashlib
import hmac
import http.cookies
import json
import os
import secrets
import sqlite3
import urllib.parse

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER_DATA_DIR = os.path.join(BASE_DIR, "data")
OWNER_AUTH_DB = os.path.join(OWNER_DATA_DIR, "owner_auth.db")

DEFAULT_BILLING_DB = os.path.abspath(
    os.path.join(BASE_DIR, "..", "aplikasi anti curang", "data", "sas_billing.db")
)
BILLING_DB_PATH = os.environ.get("SAS_BILLING_DB", DEFAULT_BILLING_DB)

DEFAULT_PRICE_IDR = 300000
DEFAULT_DURATION_DAYS = 30
DEFAULT_OWNER_PASSWORD = (
    os.environ.get("OWNER_PASSWORD")
    or os.environ.get("SAS_OWNER_PASSWORD")
    or "OWNER2026"
).strip()

SESSION_COOKIE_NAME = "sas_owner_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600

DEFAULT_SUBSCRIPTION_PLANS = [
    {
        "id": "1_month",
        "label": "1 Bulan",
        "periodSuffix": "/bulan",
        "durationDays": 30,
        "priceIdr": 300000,
        "badge": "",
        "enabled": True,
    },
    {
        "id": "6_months",
        "label": "6 Bulan",
        "periodSuffix": "/6 bulan",
        "durationDays": 180,
        "priceIdr": 1350000,
        "badge": "Hemat 1,5 bulan / 25%",
        "enabled": True,
    },
    {
        "id": "1_year",
        "label": "1 Tahun",
        "periodSuffix": "/tahun",
        "durationDays": 365,
        "priceIdr": 2500000,
        "badge": "Hemat >3,5 bulan / ~30%",
        "enabled": True,
    },
]

DEFAULT_SETTINGS = {
    "price_idr": str(DEFAULT_PRICE_IDR),
    "duration_days": str(DEFAULT_DURATION_DAYS),
    "subscription_plans": json.dumps(DEFAULT_SUBSCRIPTION_PLANS, ensure_ascii=False),
    "bank_info": "Bank BCA 1234-567-890 a.n. Pengelola SAS SMP",
    "bank_accounts": json.dumps(
        [{"bankName": "Bank BCA", "accountNumber": "1234-567-890", "accountHolder": "Pengelola SAS SMP"}],
        ensure_ascii=False,
    ),
    "ewallet_info": "QRIS / DANA / GoPay / OVO: 0812-0000-0000",
    "qris_image": "",
    "whatsapp_admin": "6281200000000",
}

MAX_QRIS_IMAGE_LEN = 700000


def parse_bank_accounts(raw_val):
    if not raw_val:
        return []
    try:
        items = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    cleaned = []
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        bank_name = str(item.get("bankName") or "").strip()[:80]
        acc_num = str(item.get("accountNumber") or "").strip()[:60]
        acc_holder = str(item.get("accountHolder") or "").strip()[:100]
        if bank_name or acc_num:
            cleaned.append(
                {
                    "bankName": bank_name,
                    "accountNumber": acc_num,
                    "accountHolder": acc_holder,
                }
            )
    return cleaned


def format_bank_accounts_summary(accounts):
    parts = []
    for acc in accounts:
        seg = " ".join(x for x in (acc.get("bankName", ""), acc.get("accountNumber", "")) if x).strip()
        if acc.get("accountHolder"):
            seg = f"{seg} a.n. {acc['accountHolder']}".strip()
        if seg:
            parts.append(seg)
    return " | ".join(parts)


def sanitize_qris_image(val):
    s = str(val or "").strip()
    if not s:
        return ""
    if s.startswith(("https://", "http://")) and len(s) <= 2048:
        return s
    lower = s[:64].lower()
    allowed_prefixes = (
        "data:image/png;base64,",
        "data:image/jpeg;base64,",
        "data:image/jpg;base64,",
        "data:image/webp;base64,",
        "data:image/gif;base64,",
        "data:image/svg+xml;base64,",
    )
    if lower.startswith(allowed_prefixes):
        if len(s) > MAX_QRIS_IMAGE_LEN:
            raise ValueError("Ukuran gambar QR QRIS terlalu besar. Gunakan gambar di bawah 500 KB.")
        return s
    raise ValueError("Format gambar QR QRIS tidak valid. Gunakan file gambar (PNG/JPG/WebP) atau URL http/https.")


def parse_subscription_plans(raw_val):
    if not raw_val:
        return [dict(p) for p in DEFAULT_SUBSCRIPTION_PLANS]
    try:
        items = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
    except Exception:
        return [dict(p) for p in DEFAULT_SUBSCRIPTION_PLANS]
    if not isinstance(items, list) or not items:
        return [dict(p) for p in DEFAULT_SUBSCRIPTION_PLANS]
    cleaned = []
    for idx, item in enumerate(items[:10]):
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or f"plan_{idx + 1}").strip()[:40]
        label = str(item.get("label") or f"Paket {idx + 1}").strip()[:60]
        suffix = str(item.get("periodSuffix") or "").strip()[:30]
        try:
            days = max(1, int(item.get("durationDays") or 30))
        except (TypeError, ValueError):
            days = 30
        try:
            price = max(1000, int(item.get("priceIdr") or DEFAULT_PRICE_IDR))
        except (TypeError, ValueError):
            price = DEFAULT_PRICE_IDR
        badge = str(item.get("badge") or "").strip()[:80]
        enabled = bool(item.get("enabled", True))
        cleaned.append(
            {
                "id": pid,
                "label": label,
                "periodSuffix": suffix,
                "durationDays": days,
                "priceIdr": price,
                "badge": badge,
                "enabled": enabled,
            }
        )
    return cleaned or [dict(p) for p in DEFAULT_SUBSCRIPTION_PLANS]


def resolve_plan_duration(inv_row, settings):
    try:
        inv_days = int(inv_row.get("duration_days") or 0) if isinstance(inv_row, dict) else int(inv_row["duration_days"] or 0)
    except Exception:
        inv_days = 0
    if inv_days > 0:
        return inv_days
    plans = parse_subscription_plans(settings.get("subscription_plans", ""))
    try:
        amt = int(inv_row["amount_idr"] or 0)
    except Exception:
        amt = 0
    for p in plans:
        if p["priceIdr"] == amt:
            return p["durationDays"]
    return int(settings.get("duration_days", DEFAULT_DURATION_DAYS))

_PG_INITIALIZED = False


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def utc_iso(dt=None):
    if dt is None:
        dt = utc_now()
    return dt.replace(microsecond=0).isoformat()


def parse_iso(val):
    if not val:
        return None
    if isinstance(val, datetime.datetime):
        return val if val.tzinfo else val.replace(tzinfo=datetime.timezone.utc)
    try:
        dt = datetime.datetime.fromisoformat(str(val))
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


def get_postgres_dsn():
    for key in (
        "DATABASE_URL",
        "POSTGRES_URL_POOLED",
        "POSTGRES_URL",
        "POSTGRES_PRISMA_URL",
        "SUPABASE_DB_URL",
    ):
        val = (os.environ.get(key) or "").strip()
        if val:
            if val.startswith("postgres://"):
                val = "postgresql://" + val[len("postgres://"):]
            return val
    return ""


def get_storage_mode():
    if get_postgres_dsn():
        return "postgres"
    if os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"):
        return "ephemeral"
    return "sqlite"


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


def get_pg_conn():
    import psycopg
    from psycopg.rows import dict_row

    dsn = get_postgres_dsn()
    return psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5)


def init_sqlite_dbs():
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
    auth_conn.execute(
        "INSERT OR IGNORE INTO owner_config (key, value) VALUES ('session_secret', ?)",
        (secrets.token_urlsafe(32),),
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
            price_idr INTEGER NOT NULL DEFAULT 300000,
            duration_days INTEGER NOT NULL DEFAULT 30,
            plan_label TEXT DEFAULT '',
            starts_at TEXT,
            expires_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id TEXT PRIMARY KEY,
            subscription_id INTEGER NOT NULL,
            amount_idr INTEGER NOT NULL,
            duration_days INTEGER NOT NULL DEFAULT 30,
            plan_label TEXT DEFAULT '',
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
    for tbl, col, ddl in (
        ("subscriptions", "duration_days", "INTEGER NOT NULL DEFAULT 30"),
        ("subscriptions", "plan_label", "TEXT DEFAULT ''"),
        ("invoices", "duration_days", "INTEGER NOT NULL DEFAULT 30"),
        ("invoices", "plan_label", "TEXT DEFAULT ''"),
    ):
        cols = {r[1] for r in bill_conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        if col not in cols:
            bill_conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {ddl}")
    for k, v in DEFAULT_SETTINGS.items():
        bill_conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    bill_conn.commit()
    bill_conn.close()


def init_pg_db():
    global _PG_INITIALIZED
    if _PG_INITIALIZED:
        return
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS owner_config (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id SERIAL PRIMARY KEY,
                    customer_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    phone TEXT DEFAULT '',
                    license_key TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL,
                    price_idr INTEGER NOT NULL DEFAULT 300000,
                    duration_days INTEGER NOT NULL DEFAULT 30,
                    plan_label TEXT DEFAULT '',
                    starts_at TEXT,
                    expires_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invoices (
                    invoice_id TEXT PRIMARY KEY,
                    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
                    amount_idr INTEGER NOT NULL,
                    duration_days INTEGER NOT NULL DEFAULT 30,
                    plan_label TEXT DEFAULT '',
                    payment_method TEXT NOT NULL,
                    proof_note TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    verified_at TEXT
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
                    created_at TEXT NOT NULL
                );
                ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS duration_days INTEGER NOT NULL DEFAULT 30;
                ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS plan_label TEXT DEFAULT '';
                ALTER TABLE invoices ADD COLUMN IF NOT EXISTS duration_days INTEGER NOT NULL DEFAULT 30;
                ALTER TABLE invoices ADD COLUMN IF NOT EXISTS plan_label TEXT DEFAULT '';
                """
            )
            cur.execute(
                "INSERT INTO owner_config (key, value) VALUES ('owner_password', %s) ON CONFLICT (key) DO NOTHING",
                (DEFAULT_OWNER_PASSWORD,),
            )
            cur.execute(
                "INSERT INTO owner_config (key, value) VALUES ('session_secret', %s) ON CONFLICT (key) DO NOTHING",
                (secrets.token_urlsafe(32),),
            )
            for k, v in DEFAULT_SETTINGS.items():
                cur.execute(
                    "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
        conn.commit()
    _PG_INITIALIZED = True


def init_dbs():
    mode = get_storage_mode()
    if mode == "sqlite":
        init_sqlite_dbs()
    elif mode == "postgres":
        init_pg_db()


def get_expected_password_and_secret():
    env_secret = (os.environ.get("OWNER_SESSION_SECRET") or os.environ.get("SESSION_SECRET") or "").strip()
    mode = get_storage_mode()
    if mode == "postgres":
        init_pg_db()
        with get_pg_conn() as conn:
            rows = conn.execute(
                "SELECT key, value FROM owner_config WHERE key IN ('owner_password', 'session_secret')"
            ).fetchall()
        cfg = {r["key"]: r["value"] for r in rows}
        password = cfg.get("owner_password") or DEFAULT_OWNER_PASSWORD
        secret = env_secret or cfg.get("session_secret")
        if not secret:
            secret = hashlib.sha256(f"sas-owner:{password}".encode("utf-8")).hexdigest()
        return password, secret

    if mode == "sqlite":
        init_sqlite_dbs()
        auth_conn = get_auth_db()
        rows = auth_conn.execute(
            "SELECT key, value FROM owner_config WHERE key IN ('owner_password', 'session_secret')"
        ).fetchall()
        auth_conn.close()
        cfg = {r["key"]: r["value"] for r in rows}
        password = cfg.get("owner_password") or DEFAULT_OWNER_PASSWORD
        secret = env_secret or cfg.get("session_secret") or hashlib.sha256(f"sas-owner:{password}".encode("utf-8")).hexdigest()
        return password, secret

    password = DEFAULT_OWNER_PASSWORD
    project_salt = os.environ.get("VERCEL_PROJECT_ID") or os.environ.get("VERCEL_URL") or "sas-panel-pemilik"
    secret = env_secret or hashlib.sha256(f"sas-owner:{project_salt}:{password}".encode("utf-8")).hexdigest()
    return password, secret


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _pw_digest(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()[:16]


def create_session_token(password: str, secret: str) -> str:
    now_ts = int(utc_now().timestamp())
    payload = {
        "iat": now_ts,
        "exp": now_ts + SESSION_TTL_SECONDS,
        "pw": _pw_digest(password),
    }
    payload_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64u_encode(sig)}"


def verify_session_token(token: str, password: str, secret: str) -> bool:
    if not token or "." not in token:
        return False
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64u_encode(expected_sig), sig_b64):
            return False
        payload = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) <= int(utc_now().timestamp()):
            return False
        return hmac.compare_digest(str(payload.get("pw", "")), _pw_digest(password))
    except Exception:
        return False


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
        "durationDays": sub.get("duration_days") if isinstance(sub, dict) else (sub["duration_days"] if "duration_days" in sub.keys() else 30),
        "planLabel": sub.get("plan_label", "") if isinstance(sub, dict) else (sub["plan_label"] if "plan_label" in sub.keys() else ""),
        "startsAt": sub["starts_at"],
        "expiresAt": sub["expires_at"],
        "daysLeft": days_left,
    }


def _get_settings_dict(rows):
    return {r["key"]: r["value"] for r in rows}


def _refresh_expiration_sqlite(conn, sub_row):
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


def _refresh_expiration_pg(conn, sub_row):
    if not sub_row:
        return None
    sub = dict(sub_row)
    if sub["status"] == "active" and sub["expires_at"]:
        exp = parse_iso(sub["expires_at"])
        if exp and exp <= utc_now():
            conn.execute("UPDATE subscriptions SET status = 'expired' WHERE id = %s", (sub["id"],))
            conn.commit()
            sub["status"] = "expired"
    return sub


def get_cookie_from_headers(headers, name):
    raw_cookie = headers.get("Cookie", "")
    if not raw_cookie:
        return None
    c = http.cookies.SimpleCookie()
    try:
        c.load(raw_cookie)
    except Exception:
        return None
    return c[name].value if name in c else None


def is_https_request(headers) -> bool:
    proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return proto == "https" or bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))


def build_cookie_header(value: str, max_age: int, secure: bool) -> str:
    parts = [
        f"{SESSION_COOKIE_NAME}={value}",
        "HttpOnly",
        "Path=/",
        "SameSite=Lax",
        f"Max-Age={max_age}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def is_owner_authenticated(headers) -> bool:
    token = get_cookie_from_headers(headers, SESSION_COOKIE_NAME)
    if not token:
        return False
    password, secret = get_expected_password_and_secret()
    if verify_session_token(token, password, secret):
        return True
    if get_storage_mode() == "sqlite":
        init_sqlite_dbs()
        conn = get_auth_db()
        row = conn.execute("SELECT token FROM owner_sessions WHERE token = ?", (token,)).fetchone()
        conn.close()
        return row is not None
    return False


def resolve_owner_action(raw_path: str):
    parsed = urllib.parse.urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    qs = urllib.parse.parse_qs(parsed.query)
    if "action" in qs and qs["action"]:
        return qs["action"][0].strip("/")
    prefix = "/api/owner/"
    if path.startswith(prefix):
        return path[len(prefix):]
    if path == "/api/owner":
        return ""
    return None


def _storage_info(mode: str) -> dict:
    if mode == "ephemeral":
        return {
            "mode": "ephemeral",
            "persistent": False,
            "message": (
                "Mode Vercel tanpa database cloud: Anda sudah bisa login, namun data pelanggan, "
                "tagihan, dan perubahan password belum tersimpan permanen. Hubungkan database Postgres "
                "(Neon atau Supabase) dan tambahkan environment variable DATABASE_URL di Project Settings Vercel."
            ),
        }
    return {"mode": mode, "persistent": True, "message": ""}


def _dashboard_payload():
    mode = get_storage_mode()
    if mode == "ephemeral":
        return {
            "storage": _storage_info(mode),
            "settings": {
                "priceIdr": int(DEFAULT_SETTINGS["price_idr"]),
                "durationDays": int(DEFAULT_SETTINGS["duration_days"]),
                "subscriptionPlans": parse_subscription_plans(DEFAULT_SETTINGS["subscription_plans"]),
                "bankInfo": DEFAULT_SETTINGS["bank_info"],
                "bankAccounts": parse_bank_accounts(DEFAULT_SETTINGS["bank_accounts"]),
                "ewalletInfo": DEFAULT_SETTINGS["ewallet_info"],
                "qrisImage": DEFAULT_SETTINGS["qris_image"],
                "whatsappAdmin": DEFAULT_SETTINGS["whatsapp_admin"],
            },
            "stats": {
                "activeCount": 0,
                "expiredCount": 0,
                "pendingInvoicesCount": 0,
                "totalRevenueIdr": 0,
            },
            "invoices": [],
            "subscriptions": [],
        }

    if mode == "postgres":
        init_pg_db()
        with get_pg_conn() as conn:
            settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
            all_subs = conn.execute("SELECT * FROM subscriptions ORDER BY id DESC").fetchall()
            subs_list = [format_sub_public(_refresh_expiration_pg(conn, s)) for s in all_subs]
            invoices = conn.execute(
                """
                SELECT i.*, s.customer_name, s.email, s.phone, s.license_key
                FROM invoices i
                JOIN subscriptions s ON s.id = i.subscription_id
                ORDER BY i.created_at DESC
                """
            ).fetchall()
            inv_list = [dict(r) for r in invoices]
    else:
        init_sqlite_dbs()
        conn = get_billing_db()
        settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
        all_subs = conn.execute("SELECT * FROM subscriptions ORDER BY id DESC").fetchall()
        subs_list = [format_sub_public(_refresh_expiration_sqlite(conn, s)) for s in all_subs]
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

    plans = parse_subscription_plans(settings.get("subscription_plans", ""))
    return {
        "storage": _storage_info(mode),
        "settings": {
            "priceIdr": int(plans[0]["priceIdr"]) if plans else int(settings.get("price_idr", DEFAULT_PRICE_IDR)),
            "durationDays": int(plans[0]["durationDays"]) if plans else int(settings.get("duration_days", DEFAULT_DURATION_DAYS)),
            "subscriptionPlans": plans,
            "bankInfo": settings.get("bank_info", ""),
            "bankAccounts": parse_bank_accounts(settings.get("bank_accounts", "")),
            "ewalletInfo": settings.get("ewallet_info", ""),
            "qrisImage": settings.get("qris_image", ""),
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
    }


def _require_persistent_db_error():
    return (
        400,
        {
            "error": (
                "Database cloud (Postgres) belum dihubungkan di Vercel. "
                "Tambahkan DATABASE_URL (mis. dari Neon atau Supabase) di Settings -> Environment Variables Vercel, lalu Redeploy."
            )
        },
        None,
    )


def handle_owner_get(action: str, headers):
    if action == "health":
        return 200, {"ok": True, "storageMode": get_storage_mode()}, None
    if action != "dashboard":
        return 404, {"error": "Endpoint tidak ditemukan"}, None
    if not is_owner_authenticated(headers):
        return 401, {"error": "Harus login sebagai pemilik aplikasi"}, None
    try:
        return 200, _dashboard_payload(), None
    except Exception as exc:
        return 500, {"error": f"Gagal membaca database: {exc}"}, None


def handle_owner_post(action: str, headers, body: dict):
    secure = is_https_request(headers)

    if action == "login":
        password = (body.get("password") or "").strip()
        expected, secret = get_expected_password_and_secret()
        if not hmac.compare_digest(password, expected):
            return 401, {"error": "Password pemilik salah."}, None
        token = create_session_token(expected, secret)
        cookie = build_cookie_header(token, SESSION_TTL_SECONDS, secure)
        return 200, {"ok": True}, [("Set-Cookie", cookie)]

    if action == "logout":
        cookie = build_cookie_header("", 0, secure)
        return 200, {"ok": True}, [("Set-Cookie", cookie)]

    if not is_owner_authenticated(headers):
        return 401, {"error": "Unauthorized"}, None

    mode = get_storage_mode()
    if mode == "ephemeral":
        return _require_persistent_db_error()

    if action == "verify-invoice":
        invoice_id = (body.get("invoiceId") or "").strip()
        inv_action = (body.get("action") or "approve").strip()
        now = utc_now()

        if mode == "postgres":
            init_pg_db()
            with get_pg_conn() as conn:
                inv = conn.execute("SELECT * FROM invoices WHERE invoice_id = %s", (invoice_id,)).fetchone()
                if not inv:
                    return 404, {"error": "Invoice tidak ditemukan"}, None
                settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
                duration_days = resolve_plan_duration(inv, settings)
                if inv_action == "approve":
                    expires = now + datetime.timedelta(days=duration_days)
                    conn.execute(
                        "UPDATE invoices SET status = 'paid', verified_at = %s WHERE invoice_id = %s",
                        (utc_iso(now), invoice_id),
                    )
                    conn.execute(
                        "UPDATE subscriptions SET status = 'active', starts_at = %s, expires_at = %s WHERE id = %s",
                        (utc_iso(now), utc_iso(expires), inv["subscription_id"]),
                    )
                    conn.commit()
                    sub = conn.execute("SELECT * FROM subscriptions WHERE id = %s", (inv["subscription_id"],)).fetchone()
                    return 200, {"ok": True, "licenseKey": sub["license_key"], "expiresAt": sub["expires_at"]}, None
                conn.execute(
                    "UPDATE invoices SET status = 'rejected', verified_at = %s WHERE invoice_id = %s",
                    (utc_iso(now), invoice_id),
                )
                conn.commit()
                return 200, {"ok": True}, None

        init_sqlite_dbs()
        conn = get_billing_db()
        inv = conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
        if not inv:
            conn.close()
            return 404, {"error": "Invoice tidak ditemukan"}, None
        settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
        duration_days = resolve_plan_duration(inv, settings)
        if inv_action == "approve":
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
            return 200, {"ok": True, "licenseKey": sub["license_key"], "expiresAt": sub["expires_at"]}, None
        conn.execute(
            "UPDATE invoices SET status = 'rejected', verified_at = ? WHERE invoice_id = ?",
            (utc_iso(now), invoice_id),
        )
        conn.commit()
        conn.close()
        return 200, {"ok": True}, None

    if action == "delete-invoice":
        invoice_id = (body.get("invoiceId") or "").strip()
        if not invoice_id:
            return 400, {"error": "invoiceId wajib diisi."}, None
        if mode == "postgres":
            init_pg_db()
            with get_pg_conn() as conn:
                cur = conn.execute("DELETE FROM invoices WHERE invoice_id = %s", (invoice_id,))
                if cur.rowcount == 0:
                    return 404, {"error": "Tagihan tidak ditemukan."}, None
                conn.commit()
                return 200, {"ok": True}, None
        init_sqlite_dbs()
        conn = get_billing_db()
        cur = conn.execute("DELETE FROM invoices WHERE invoice_id = ?", (invoice_id,))
        if cur.rowcount == 0:
            conn.close()
            return 404, {"error": "Tagihan tidak ditemukan."}, None
        conn.commit()
        conn.close()
        return 200, {"ok": True}, None

    if action == "create-license":
        name = (body.get("customerName") or "").strip()
        email = (body.get("email") or "").strip().lower()
        phone = (body.get("phone") or "").strip()
        plan_id = (body.get("planId") or "").strip()
        if len(name) < 2 or "@" not in email:
            return 400, {"error": "Nama dan email valid wajib diisi."}, None
        now = utc_now()
        license_key = generate_license_key()
        invoice_id = generate_invoice_id()

        def _pick_plan(settings_dict):
            plans = parse_subscription_plans(settings_dict.get("subscription_plans", ""))
            chosen = next((p for p in plans if p["id"] == plan_id), None) if plan_id else None
            if not chosen:
                chosen = plans[0]
            price_val = int(chosen["priceIdr"])
            days_val = int(body.get("days") or chosen["durationDays"])
            label_val = chosen["label"]
            return price_val, days_val, label_val

        if mode == "postgres":
            init_pg_db()
            with get_pg_conn() as conn:
                settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
                price, days, plan_label = _pick_plan(settings)
                expires = now + datetime.timedelta(days=days)
                row = conn.execute(
                    """
                    INSERT INTO subscriptions (customer_name, email, phone, license_key, status, price_idr, duration_days, plan_label, starts_at, expires_at, created_at)
                    VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (name, email, phone, license_key, price, days, plan_label, utc_iso(now), utc_iso(expires), utc_iso(now)),
                ).fetchone()
                sub_id = row["id"]
                conn.execute(
                    """
                    INSERT INTO invoices (invoice_id, subscription_id, amount_idr, duration_days, plan_label, payment_method, proof_note, status, created_at, verified_at)
                    VALUES (%s, %s, %s, %s, %s, 'Aktivasi Langsung Owner', 'Dibuat langsung oleh Pemilik', 'paid', %s, %s)
                    """,
                    (invoice_id, sub_id, price, days, plan_label, utc_iso(now), utc_iso(now)),
                )
                conn.commit()
                return 200, {"ok": True, "licenseKey": license_key, "expiresAt": utc_iso(expires)}, None

        init_sqlite_dbs()
        conn = get_billing_db()
        settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
        price, days, plan_label = _pick_plan(settings)
        expires = now + datetime.timedelta(days=days)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO subscriptions (customer_name, email, phone, license_key, status, price_idr, duration_days, plan_label, starts_at, expires_at, created_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            """,
            (name, email, phone, license_key, price, days, plan_label, utc_iso(now), utc_iso(expires), utc_iso(now)),
        )
        sub_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO invoices (invoice_id, subscription_id, amount_idr, duration_days, plan_label, payment_method, proof_note, status, created_at, verified_at)
            VALUES (?, ?, ?, ?, ?, 'Aktivasi Langsung Owner', 'Dibuat langsung oleh Pemilik', 'paid', ?, ?)
            """,
            (invoice_id, sub_id, price, days, plan_label, utc_iso(now), utc_iso(now)),
        )
        conn.commit()
        conn.close()
        return 200, {"ok": True, "licenseKey": license_key, "expiresAt": utc_iso(expires)}, None

    if action == "subscription-action":
        sub_id = int(body.get("subscriptionId") or 0)
        sub_action = (body.get("action") or "").strip()
        now = utc_now()

        if mode == "postgres":
            init_pg_db()
            with get_pg_conn() as conn:
                sub = conn.execute("SELECT * FROM subscriptions WHERE id = %s", (sub_id,)).fetchone()
                if not sub:
                    return 404, {"error": "Pelanggan tidak ditemukan"}, None
                settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
                price = int(settings.get("price_idr", DEFAULT_PRICE_IDR))
                days = int(settings.get("duration_days", DEFAULT_DURATION_DAYS))
                if sub_action == "extend_30":
                    base = parse_iso(sub["expires_at"])
                    if not base or base < now:
                        base = now
                    new_exp = base + datetime.timedelta(days=days)
                    conn.execute(
                        "UPDATE subscriptions SET status = 'active', starts_at = COALESCE(starts_at, %s), expires_at = %s WHERE id = %s",
                        (utc_iso(now), utc_iso(new_exp), sub_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO invoices (invoice_id, subscription_id, amount_idr, payment_method, proof_note, status, created_at, verified_at)
                        VALUES (%s, %s, %s, 'Perpanjangan Bulanan', 'Perpanjangan +30 hari oleh Owner', 'paid', %s, %s)
                        """,
                        (generate_invoice_id(), sub_id, price, utc_iso(now), utc_iso(now)),
                    )
                elif sub_action == "suspend":
                    conn.execute("UPDATE subscriptions SET status = 'suspended' WHERE id = %s", (sub_id,))
                elif sub_action == "activate":
                    exp = parse_iso(sub["expires_at"])
                    if not exp or exp <= now:
                        exp = now + datetime.timedelta(days=days)
                    conn.execute(
                        "UPDATE subscriptions SET status = 'active', expires_at = %s WHERE id = %s",
                        (utc_iso(exp), sub_id),
                    )
                elif sub_action == "delete":
                    conn.execute("DELETE FROM sessions WHERE subscription_id = %s", (sub_id,))
                    conn.execute("DELETE FROM invoices WHERE subscription_id = %s", (sub_id,))
                    conn.execute("DELETE FROM subscriptions WHERE id = %s", (sub_id,))
                else:
                    return 400, {"error": "Aksi tidak dikenal."}, None
                conn.commit()
                return 200, {"ok": True}, None

        init_sqlite_dbs()
        conn = get_billing_db()
        sub = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if not sub:
            conn.close()
            return 404, {"error": "Pelanggan tidak ditemukan"}, None
        settings = _get_settings_dict(conn.execute("SELECT key, value FROM settings").fetchall())
        price = int(settings.get("price_idr", DEFAULT_PRICE_IDR))
        days = int(settings.get("duration_days", DEFAULT_DURATION_DAYS))
        if sub_action == "extend_30":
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
        elif sub_action == "suspend":
            conn.execute("UPDATE subscriptions SET status = 'suspended' WHERE id = ?", (sub_id,))
        elif sub_action == "activate":
            exp = parse_iso(sub["expires_at"])
            if not exp or exp <= now:
                exp = now + datetime.timedelta(days=days)
            conn.execute(
                "UPDATE subscriptions SET status = 'active', expires_at = ? WHERE id = ?",
                (utc_iso(exp), sub_id),
            )
        elif sub_action == "delete":
            conn.execute("DELETE FROM sessions WHERE subscription_id = ?", (sub_id,))
            conn.execute("DELETE FROM invoices WHERE subscription_id = ?", (sub_id,))
            conn.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
        else:
            conn.close()
            return 400, {"error": "Aksi tidak dikenal."}, None
        conn.commit()
        conn.close()
        return 200, {"ok": True}, None

    if action == "settings":
        bank_accounts = parse_bank_accounts(body.get("bankAccounts"))
        bank_info_raw = (body.get("bankInfo") or "").strip()
        bank_info_final = format_bank_accounts_summary(bank_accounts) if bank_accounts else bank_info_raw
        try:
            qris_image = sanitize_qris_image(body.get("qrisImage"))
        except ValueError as exc:
            return 400, {"error": str(exc)}, None

        plans = parse_subscription_plans(body.get("subscriptionPlans"))
        primary_price = plans[0]["priceIdr"] if plans else max(1000, int(body.get("priceIdr") or DEFAULT_PRICE_IDR))
        primary_days = plans[0]["durationDays"] if plans else DEFAULT_DURATION_DAYS

        updates = {
            "price_idr": str(primary_price),
            "duration_days": str(primary_days),
            "subscription_plans": json.dumps(plans, ensure_ascii=False),
            "bank_info": bank_info_final,
            "bank_accounts": json.dumps(bank_accounts, ensure_ascii=False),
            "ewallet_info": (body.get("ewalletInfo") or "").strip(),
            "qris_image": qris_image,
            "whatsapp_admin": (body.get("whatsappAdmin") or "").strip(),
        }
        new_pass = (body.get("newOwnerPassword") or "").strip()
        extra_headers = None

        if mode == "postgres":
            init_pg_db()
            with get_pg_conn() as conn:
                for k, v in updates.items():
                    conn.execute(
                        "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                        (k, v),
                    )
                if len(new_pass) >= 4:
                    conn.execute(
                        "INSERT INTO owner_config (key, value) VALUES ('owner_password', %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                        (new_pass,),
                    )
                conn.commit()
        else:
            init_sqlite_dbs()
            conn = get_billing_db()
            for k, v in updates.items():
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v))
            conn.commit()
            conn.close()
            if len(new_pass) >= 4:
                auth_conn = get_auth_db()
                auth_conn.execute(
                    "INSERT OR REPLACE INTO owner_config (key, value) VALUES ('owner_password', ?)",
                    (new_pass,),
                )
                auth_conn.commit()
                auth_conn.close()

        if len(new_pass) >= 4:
            _, secret = get_expected_password_and_secret()
            new_token = create_session_token(new_pass, secret)
            extra_headers = [("Set-Cookie", build_cookie_header(new_token, SESSION_TTL_SECONDS, secure))]

        return 200, {"ok": True}, extra_headers

    return 404, {"error": "Endpoint tidak ditemukan"}, None
