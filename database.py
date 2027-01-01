import html
import json
import logging
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone

from config import ADMIN_ID, ADMIN_IDS, DB_FILE, DEFAULT_WELCOME, LIFETIME_DAYS

logger = logging.getLogger(__name__)

MONGO_URI = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME = (
    os.getenv("CLONE_MONGO_DB", "").strip()
    or os.getenv("MONGO_DB", "").strip()
    or f"studybot_{ADMIN_ID}"
)

_MONGO_CLIENT = None

WELCOME_TEXT_DEFAULT = (
    "🎓 Welcome to Study & Course Store!\n\n"
    "👋 Hello {user}!\n\n"
    "📚 Premium Study Courses, Video Lectures & PDF Notes\n"
    "🚀 Instant Access • HD Videos & Organized PDFs\n"
    "🔒 Safe & Direct Delivery Inside Telegram\n\n"
    "👇 Choose a plan below to get started:"
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    registered_at TEXT NOT NULL,
    premium_until TEXT,
    status TEXT DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS plans(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    price REAL NOT NULL,
    validity_days INTEGER NOT NULL,
    premium_link TEXT,
    plan_message TEXT,
    pay_message TEXT,
    image_file_id TEXT,
    enabled INTEGER DEFAULT 1,
    button_color TEXT DEFAULT 'success'
);
CREATE TABLE IF NOT EXISTS demo_media(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT,
    file_id TEXT,
    sort_order INTEGER DEFAULT 0,
    plan_id INTEGER DEFAULT NULL
);
CREATE TABLE IF NOT EXISTS plan_materials(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    file_id TEXT NOT NULL,
    caption TEXT,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clones(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER,
    bot_username TEXT,
    bot_name TEXT,
    token TEXT NOT NULL UNIQUE,
    admin_id INTEGER NOT NULL,
    db_file TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    username TEXT,
    plan_id INTEGER NOT NULL,
    plan_name TEXT,
    amount REAL,
    validity INTEGER,
    screenshot_file_id TEXT,
    utr TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    rejection_reason TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT
);
CREATE TABLE IF NOT EXISTS broadcasts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_type TEXT,
    file_id TEXT,
    text TEXT,
    target TEXT,
    created_at TEXT,
    total INTEGER,
    success INTEGER,
    failed INTEGER
);
CREATE TABLE IF NOT EXISTS logs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT,
    details TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
CREATE INDEX IF NOT EXISTS idx_plan_materials_plan ON plan_materials(plan_id);
"""

DEFAULT_SETTINGS = {
    "welcome_text": WELCOME_TEXT_DEFAULT,
    "welcome_image": "",
    "welcome_videos": "",
    "extra_admins": "",
    "upi_id": "",
    "support_id": "",
    "howtobuy_msg": (
        "📖 How to Buy\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "1. Select a plan below\n"
        "2. Scan QR or pay via UPI\n"
        "3. Send payment screenshot + UTR\n"
        "4. Get instant access to Videos & PDFs!"
    ),
    "proof_channel": "",
    "premium_channel": "",
    "plan_photo": "",
    "protect_content": "1",
    "require_utr": "1",
    "auto_delete_msgs": "0",
    "auto_promo": "0",
    "fsub_channel": "",
    "fsub_invite": "",
    "fsub_mode": "strict",
    "fsub_discount_pct": "10",
    "bot_name": "",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def esc(v):
    return html.escape("" if v is None else str(v))


def using_mongo():
    return bool(MONGO_URI)


def db_backend_name():
    return f"MongoDB ({MONGO_DB_NAME})" if using_mongo() else f"SQLite ({os.path.basename(DB_FILE)})"


def _row_to_dict(r):
    if r is None:
        return None
    if isinstance(r, dict):
        d = dict(r)
        d.pop("_id", None)
        return d
    return dict(r)


def _rows_to_dicts(rows):
    return [_row_to_dict(r) for r in rows]


def _get_mongo_client():
    global _MONGO_CLIENT
    if _MONGO_CLIENT is None:
        from pymongo import MongoClient

        _MONGO_CLIENT = MongoClient(
            MONGO_URI,
            serverSelectionTimeoutMS=15000,
            connectTimeoutMS=15000,
            socketTimeoutMS=30000,
        )
    return _MONGO_CLIENT


def _mdb(db_name=None):
    return _get_mongo_client()[db_name or MONGO_DB_NAME]


def _next_seq(mdb, name):
    from pymongo import ReturnDocument

    doc = mdb._counters.find_one_and_update(
        {"_id": name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc["seq"])


def _set_seq_min(mdb, name, min_val):
    mdb._counters.update_one(
        {"_id": name},
        {"$max": {"seq": int(min_val)}},
        upsert=True,
    )


def db():
    con = sqlite3.connect(
        DB_FILE, timeout=60, check_same_thread=False, isolation_level=None
    )
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA cache_size=-64000")
    con.execute("PRAGMA temp_store=MEMORY")
    return con


def _init_sqlite():
    db_dir = os.path.dirname(os.path.abspath(DB_FILE))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    con = db()
    try:
        con.executescript(SCHEMA_SQL)
        for k, v in DEFAULT_SETTINGS.items():
            con.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v)
            )

        cur = con.execute(
            "SELECT value FROM settings WHERE key='welcome_text'"
        ).fetchone()
        if cur and cur["value"] == DEFAULT_WELCOME:
            con.execute(
                "UPDATE settings SET value=? WHERE key='welcome_text'",
                (WELCOME_TEXT_DEFAULT,),
            )

        ucols = {
            r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()
        }
        if "premium_until" not in ucols:
            con.execute("ALTER TABLE users ADD COLUMN premium_until TEXT")
        if "status" not in ucols:
            con.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")

        pcols = {
            r["name"] for r in con.execute("PRAGMA table_info(plans)").fetchall()
        }
        for c in ("premium_link", "plan_message", "pay_message", "image_file_id"):
            if c not in pcols:
                con.execute(f"ALTER TABLE plans ADD COLUMN {c} TEXT")
        if "enabled" not in pcols:
            con.execute("ALTER TABLE plans ADD COLUMN enabled INTEGER DEFAULT 1")
        if "button_color" not in pcols:
            con.execute(
                "ALTER TABLE plans ADD COLUMN button_color TEXT DEFAULT 'success'"
            )

        dcols = {
            r["name"]
            for r in con.execute("PRAGMA table_info(demo_media)").fetchall()
        }
        if "plan_id" not in dcols:
            con.execute(
                "ALTER TABLE demo_media ADD COLUMN plan_id INTEGER DEFAULT NULL"
            )

        paycols = {
            r["name"]
            for r in con.execute("PRAGMA table_info(payments)").fetchall()
        }
        for c in ("rejection_reason", "approved_at"):
            if c not in paycols:
                con.execute(f"ALTER TABLE payments ADD COLUMN {c} TEXT")

        plan_count = con.execute("SELECT COUNT(*) c FROM plans").fetchone()["c"]
        if plan_count == 0:
            seed_plans = [
                (
                    "📚 Starter Notes Pack — ₹49",
                    49.0,
                    LIFETIME_DAYS,
                    "",
                    "",
                    "",
                    1,
                    "success",
                ),
                (
                    "🎓 Complete Video + PDF Course — ₹99",
                    99.0,
                    LIFETIME_DAYS,
                    "",
                    "",
                    "",
                    1,
                    "primary",
                ),
            ]
            for row in seed_plans:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, "
                    "plan_message, pay_message, enabled, button_color) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
    finally:
        con.close()


def _init_mongo():
    mdb = _mdb()
    mdb.users.create_index("id", unique=True)
    mdb.users.create_index("status")
    mdb.users.create_index("username")
    mdb.plans.create_index("id", unique=True)
    mdb.plans.create_index("enabled")
    mdb.demo_media.create_index("id", unique=True)
    mdb.demo_media.create_index("plan_id")
    mdb.plan_materials.create_index("id", unique=True)
    mdb.plan_materials.create_index("plan_id")
    mdb.clones.create_index("id", unique=True)
    mdb.clones.create_index("token", unique=True)
    mdb.payments.create_index("id", unique=True)
    mdb.payments.create_index("user_id")
    mdb.payments.create_index("status")
    mdb.payments.create_index([("user_id", 1), ("plan_id", 1), ("status", 1)])

    for k, v in DEFAULT_SETTINGS.items():
        mdb.settings.update_one(
            {"_id": k},
            {"$setOnInsert": {"_id": k, "key": k, "value": v}},
            upsert=True,
        )

    cur = mdb.settings.find_one({"_id": "welcome_text"})
    if cur and cur.get("value") == DEFAULT_WELCOME:
        mdb.settings.update_one(
            {"_id": "welcome_text"}, {"$set": {"value": WELCOME_TEXT_DEFAULT}}
        )

    if mdb.plans.count_documents({}) == 0:
        create_plan(
            "📚 Starter Notes Pack — ₹49",
            49.0,
            LIFETIME_DAYS,
            enabled=1,
            button_color="success",
        )
        create_plan(
            "🎓 Complete Video + PDF Course — ₹99",
            99.0,
            LIFETIME_DAYS,
            enabled=1,
            button_color="primary",
        )


def init_db():
    if using_mongo():
        _init_mongo()
    else:
        _init_sqlite()


# ==================== SETTINGS ====================

def get_setting(key, default=None):
    if using_mongo():
        doc = _mdb().settings.find_one({"_id": key})
        if doc is None or doc.get("value") is None:
            return default
        return doc["value"]
    con = db()
    try:
        r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if r is None or r["value"] is None:
            return default
        return r["value"]
    finally:
        con.close()


def set_setting(key, value):
    if using_mongo():
        _mdb().settings.update_one(
            {"_id": key},
            {"$set": {"key": key, "value": str(value) if value is not None else ""}},
            upsert=True,
        )
        return
    con = db()
    try:
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    finally:
        con.close()


def get_all_settings():
    if using_mongo():
        return {
            d["key"]: d.get("value", "")
            for d in _mdb().settings.find({})
            if d.get("key")
        }
    con = db()
    try:
        return {
            r["key"]: r["value"]
            for r in con.execute("SELECT key, value FROM settings").fetchall()
        }
    finally:
        con.close()


# ==================== LOGGING ====================

def log_event(event, details=""):
    try:
        if using_mongo():
            mdb = _mdb()
            lid = _next_seq(mdb, "logs")
            mdb.logs.insert_one({
                "_id": lid,
                "id": lid,
                "event": event,
                "details": details,
                "created_at": now_iso(),
            })
            return
        con = db()
        try:
            con.execute(
                "INSERT INTO logs(event, details, created_at) VALUES(?, ?, ?)",
                (event, details, now_iso()),
            )
        finally:
            con.close()
    except Exception as e:
        logger.warning(f"log_event failed: {e}")


# ==================== USERS & ADMINS ====================

def register_user(user):
    uname = user.username or ""
    fname = user.first_name or ""
    lname = user.last_name or ""
    if using_mongo():
        mdb = _mdb()
        res = mdb.users.update_one(
            {"_id": user.id},
            {
                "$set": {
                    "id": user.id,
                    "username": uname,
                    "first_name": fname,
                    "last_name": lname,
                },
                "$setOnInsert": {
                    "registered_at": now_iso(),
                    "premium_until": None,
                    "status": "active",
                },
            },
            upsert=True,
        )
        return res.upserted_id is not None
    con = db()
    try:
        existing = con.execute(
            "SELECT id FROM users WHERE id=?", (user.id,)
        ).fetchone()
        con.execute(
            "INSERT INTO users(id, username, first_name, last_name, registered_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "username=excluded.username, first_name=excluded.first_name, "
            "last_name=excluded.last_name",
            (user.id, uname, fname, lname, now_iso()),
        )
        return existing is None
    finally:
        con.close()


def is_user_blocked(uid):
    if using_mongo():
        r = _mdb().users.find_one({"_id": uid}, {"status": 1})
        if not r:
            return False
        return (r.get("status") or "active") == "blocked"
    con = db()
    try:
        r = con.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
        if r is None:
            return False
        return (r["status"] or "active") == "blocked"
    finally:
        con.close()


def get_user(uid):
    if using_mongo():
        return _row_to_dict(_mdb().users.find_one({"_id": uid}))
    con = db()
    try:
        return _row_to_dict(
            con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        )
    finally:
        con.close()


def search_users(query, limit=10):
    q = query.lstrip("@").strip()
    if using_mongo():
        mdb = _mdb()
        if q.isdigit():
            return _rows_to_dicts(mdb.users.find({"_id": int(q)}))
        import re as _re

        pat = _re.escape(q)
        return _rows_to_dicts(
            mdb.users.find({
                "$or": [
                    {"username": {"$regex": pat, "$options": "i"}},
                    {"first_name": {"$regex": pat, "$options": "i"}},
                ]
            }).limit(limit)
        )
    con = db()
    try:
        if q.isdigit():
            rows = con.execute(
                "SELECT * FROM users WHERE id=?", (int(q),)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM users WHERE username LIKE ? OR first_name LIKE ? LIMIT ?",
                (f"%{q}%", f"%{q}%", limit),
            ).fetchall()
        return _rows_to_dicts(rows)
    finally:
        con.close()


def add_user_premium_days(uid, days):
    u = get_user(uid)
    if u is None:
        return None
    base = datetime.now(timezone.utc)
    if u.get("premium_until"):
        try:
            pu = datetime.fromisoformat(u["premium_until"])
            if pu > base:
                base = pu
        except Exception:
            pass
    new_until = (base + timedelta(days=int(days))).isoformat()
    if using_mongo():
        _mdb().users.update_one({"_id": uid}, {"$set": {"premium_until": new_until}})
    else:
        con = db()
        try:
            con.execute(
                "UPDATE users SET premium_until=? WHERE id=?", (new_until, uid)
            )
        finally:
            con.close()
    return new_until


def remove_user_premium(uid):
    if using_mongo():
        _mdb().users.update_one({"_id": uid}, {"$set": {"premium_until": None}})
        return
    con = db()
    try:
        con.execute("UPDATE users SET premium_until=NULL WHERE id=?", (uid,))
    finally:
        con.close()


def toggle_user_block(uid):
    u = get_user(uid)
    cur = (u.get("status") if u else "active") or "active"
    new_status = "blocked" if cur == "active" else "active"
    if using_mongo():
        _mdb().users.update_one({"_id": uid}, {"$set": {"status": new_status}})
    else:
        con = db()
        try:
            con.execute(
                "UPDATE users SET status=? WHERE id=?", (new_status, uid)
            )
        finally:
            con.close()
    return new_status


def get_active_user_ids(target="all"):
    now = now_iso()
    if using_mongo():
        mdb = _mdb()
        if target == "premium":
            filt = {"status": "active", "premium_until": {"$gt": now}}
        elif target == "free":
            filt = {
                "status": "active",
                "$or": [
                    {"premium_until": None},
                    {"premium_until": {"$lte": now}},
                ],
            }
        else:
            filt = {"status": "active"}
        return [d["id"] for d in mdb.users.find(filt, {"_id": 0, "id": 1})]
    con = db()
    try:
        if target == "premium":
            rows = con.execute(
                "SELECT id FROM users WHERE status='active' AND premium_until IS NOT NULL AND premium_until > ?",
                (now,),
            ).fetchall()
        elif target == "free":
            rows = con.execute(
                "SELECT id FROM users WHERE status='active' AND (premium_until IS NULL OR premium_until <= ?)",
                (now,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id FROM users WHERE status='active'"
            ).fetchall()
        return [r["id"] for r in rows]
    finally:
        con.close()


def current_admin_ids():
    ids = set(ADMIN_IDS)
    extra = get_setting("extra_admins", "") or ""
    for x in extra.split(","):
        x = x.strip()
        if x:
            try:
                ids.add(int(x))
            except ValueError:
                continue
    return ids


def admin_only(obj):
    user = None
    if hasattr(obj, "effective_user") and obj.effective_user is not None:
        user = obj.effective_user
    elif hasattr(obj, "from_user") and obj.from_user is not None:
        user = obj.from_user
    if user is None:
        return False
    return user.id in current_admin_ids()


def safe_name(user):
    if user.username:
        return "@" + user.username
    name = (user.first_name or "") + (
        (" " + user.last_name) if user.last_name else ""
    )
    return name.strip() or str(user.id)


# ==================== PLANS & MATERIALS ====================

def fetch_enabled_plans():
    if using_mongo():
        return _rows_to_dicts(
            _mdb().plans.find({"enabled": 1}).sort("id", 1)
        )
    con = db()
    try:
        return _rows_to_dicts(
            con.execute("SELECT * FROM plans WHERE enabled=1 ORDER BY id ASC").fetchall()
        )
    finally:
        con.close()


def fetch_all_plans():
    if using_mongo():
        return _rows_to_dicts(_mdb().plans.find({}).sort("id", 1))
    con = db()
    try:
        return _rows_to_dicts(
            con.execute("SELECT * FROM plans ORDER BY id ASC").fetchall()
        )
    finally:
        con.close()


def fetch_plan(pid):
    if using_mongo():
        return _row_to_dict(_mdb().plans.find_one({"id": int(pid)}))
    con = db()
    try:
        return _row_to_dict(
            con.execute("SELECT * FROM plans WHERE id=?", (int(pid),)).fetchone()
        )
    finally:
        con.close()


def create_plan(
    name,
    price,
    validity_days=LIFETIME_DAYS,
    premium_link="",
    plan_message="",
    pay_message="",
    enabled=1,
    button_color="success",
):
    if using_mongo():
        mdb = _mdb()
        pid = _next_seq(mdb, "plans")
        mdb.plans.insert_one({
            "_id": pid,
            "id": pid,
            "name": name,
            "price": float(price),
            "validity_days": int(validity_days),
            "premium_link": premium_link,
            "plan_message": plan_message,
            "pay_message": pay_message,
            "image_file_id": None,
            "enabled": int(enabled),
            "button_color": button_color,
        })
        return pid
    con = db()
    try:
        con.execute(
            "INSERT INTO plans(name, price, validity_days, premium_link, "
            "plan_message, pay_message, enabled, button_color) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                name,
                float(price),
                int(validity_days),
                premium_link,
                plan_message,
                pay_message,
                int(enabled),
                button_color,
            ),
        )
        return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()


def update_plan_fields(pid, **fields):
    allowed = {
        "name",
        "price",
        "validity_days",
        "premium_link",
        "plan_message",
        "pay_message",
        "image_file_id",
        "enabled",
        "button_color",
    }
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return
    if using_mongo():
        _mdb().plans.update_one({"id": int(pid)}, {"$set": clean})
        return
    con = db()
    try:
        sets = ", ".join(f"{k}=?" for k in clean.keys())
        vals = list(clean.values()) + [int(pid)]
        con.execute(f"UPDATE plans SET {sets} WHERE id=?", vals)
    finally:
        con.close()


def delete_plan(pid):
    pid = int(pid)
    if using_mongo():
        mdb = _mdb()
        mdb.plan_materials.delete_many({"plan_id": pid})
        mdb.plans.delete_one({"id": pid})
    else:
        con = db()
        try:
            con.execute("DELETE FROM plan_materials WHERE plan_id=?", (pid,))
            con.execute("DELETE FROM plans WHERE id=?", (pid,))
        finally:
            con.close()
    set_setting(f"plan_icon_{pid}", "")


def fetch_plan_materials(pid):
    pid = int(pid)
    if using_mongo():
        return _rows_to_dicts(
            _mdb().plan_materials.find({"plan_id": pid}).sort(
                [("sort_order", 1), ("id", 1)]
            )
        )
    con = db()
    try:
        return _rows_to_dicts(
            con.execute(
                "SELECT * FROM plan_materials WHERE plan_id=? ORDER BY sort_order ASC, id ASC",
                (pid,),
            ).fetchall()
        )
    finally:
        con.close()


def add_plan_material(pid, media_type, file_id, caption="", sort_order=0):
    if using_mongo():
        mdb = _mdb()
        mid = _next_seq(mdb, "plan_materials")
        mdb.plan_materials.insert_one({
            "_id": mid,
            "id": mid,
            "plan_id": int(pid),
            "media_type": media_type,
            "file_id": file_id,
            "caption": caption,
            "sort_order": int(sort_order),
            "created_at": now_iso(),
        })
        return mid
    con = db()
    try:
        con.execute(
            "INSERT INTO plan_materials(plan_id, media_type, file_id, caption, sort_order, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (int(pid), media_type, file_id, caption, int(sort_order), now_iso()),
        )
        return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()


def clear_plan_materials(pid):
    pid = int(pid)
    if using_mongo():
        _mdb().plan_materials.delete_many({"plan_id": pid})
        return
    con = db()
    try:
        con.execute("DELETE FROM plan_materials WHERE plan_id=?", (pid,))
    finally:
        con.close()


# ==================== DEMO MEDIA ====================

def fetch_demos_for_plan(pid):
    pid = int(pid)
    if using_mongo():
        return _rows_to_dicts(
            _mdb().demo_media.find(
                {"$or": [{"plan_id": None}, {"plan_id": pid}]}
            ).sort([("sort_order", 1), ("id", 1)])
        )
    con = db()
    try:
        return _rows_to_dicts(
            con.execute(
                "SELECT * FROM demo_media WHERE plan_id IS NULL OR plan_id=? "
                "ORDER BY sort_order ASC, id ASC",
                (pid,),
            ).fetchall()
        )
    finally:
        con.close()


def fetch_demos_by_scope(pid_or_zero):
    if using_mongo():
        filt = {"plan_id": int(pid_or_zero)} if pid_or_zero else {"plan_id": None}
        return _rows_to_dicts(
            _mdb().demo_media.find(filt).sort([("sort_order", 1), ("id", 1)])
        )
    con = db()
    try:
        if pid_or_zero:
            rows = con.execute(
                "SELECT * FROM demo_media WHERE plan_id=? ORDER BY sort_order ASC, id ASC",
                (int(pid_or_zero),),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM demo_media WHERE plan_id IS NULL ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        return _rows_to_dicts(rows)
    finally:
        con.close()


def fetch_all_demos():
    if using_mongo():
        return _rows_to_dicts(
            _mdb().demo_media.find({}).sort([("sort_order", 1), ("id", 1)])
        )
    con = db()
    try:
        return _rows_to_dicts(
            con.execute(
                "SELECT * FROM demo_media ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        )
    finally:
        con.close()


def add_demo_media(media_type, file_id, sort_order=0, plan_id=None):
    pid = int(plan_id) if plan_id else None
    if using_mongo():
        mdb = _mdb()
        did = _next_seq(mdb, "demo_media")
        mdb.demo_media.insert_one({
            "_id": did,
            "id": did,
            "media_type": media_type,
            "file_id": file_id,
            "sort_order": int(sort_order),
            "plan_id": pid,
        })
        return did
    con = db()
    try:
        con.execute(
            "INSERT INTO demo_media(media_type, file_id, sort_order, plan_id) VALUES(?, ?, ?, ?)",
            (media_type, file_id, int(sort_order), pid),
        )
        return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()


def clear_demo_media(pid_or_zero=0, clear_all=False):
    if using_mongo():
        mdb = _mdb()
        if clear_all:
            mdb.demo_media.delete_many({})
        elif pid_or_zero:
            mdb.demo_media.delete_many({"plan_id": int(pid_or_zero)})
        else:
            mdb.demo_media.delete_many({"plan_id": None})
        return
    con = db()
    try:
        if clear_all:
            con.execute("DELETE FROM demo_media")
        elif pid_or_zero:
            con.execute(
                "DELETE FROM demo_media WHERE plan_id=?", (int(pid_or_zero),)
            )
        else:
            con.execute("DELETE FROM demo_media WHERE plan_id IS NULL")
    finally:
        con.close()


# ==================== PAYMENTS ====================

def fetch_payment(pid):
    if using_mongo():
        return _row_to_dict(_mdb().payments.find_one({"id": int(pid)}))
    con = db()
    try:
        return _row_to_dict(
            con.execute("SELECT * FROM payments WHERE id=?", (int(pid),)).fetchone()
        )
    finally:
        con.close()


def fetch_recent_payments(limit=30):
    if using_mongo():
        return _rows_to_dicts(
            _mdb().payments.find({}).sort("id", -1).limit(int(limit))
        )
    con = db()
    try:
        return _rows_to_dicts(
            con.execute(
                "SELECT * FROM payments ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        )
    finally:
        con.close()


def has_pending_payment(uid, pid):
    if using_mongo():
        return _row_to_dict(
            _mdb().payments.find_one(
                {"user_id": int(uid), "plan_id": int(pid), "status": "pending"}
            )
        )
    con = db()
    try:
        return _row_to_dict(
            con.execute(
                "SELECT id FROM payments WHERE user_id=? AND plan_id=? AND status='pending'",
                (int(uid), int(pid)),
            ).fetchone()
        )
    finally:
        con.close()


def has_approved_payment(uid, pid):
    if using_mongo():
        r = _mdb().payments.find_one(
            {"user_id": int(uid), "plan_id": int(pid), "status": "approved"},
            {"_id": 1},
        )
        return r is not None
    con = db()
    try:
        r = con.execute(
            "SELECT id FROM payments WHERE user_id=? AND plan_id=? AND status='approved' LIMIT 1",
            (int(uid), int(pid)),
        ).fetchone()
        return r is not None
    finally:
        con.close()


def fetch_user_approved_plans(uid):
    if using_mongo():
        rows = _mdb().payments.find(
            {"user_id": int(uid), "status": "approved"},
            {"_id": 0, "plan_id": 1, "plan_name": 1, "id": 1},
        ).sort("id", -1)
        seen = set()
        out = []
        for r in rows:
            p = r.get("plan_id")
            if p not in seen:
                seen.add(p)
                out.append({"plan_id": p, "plan_name": r.get("plan_name", "")})
        return out
    con = db()
    try:
        return _rows_to_dicts(
            con.execute(
                "SELECT DISTINCT plan_id, plan_name FROM payments "
                "WHERE user_id=? AND status='approved' ORDER BY id DESC",
                (int(uid),),
            ).fetchall()
        )
    finally:
        con.close()


def create_payment(
    user_id,
    username,
    plan_id,
    plan_name,
    amount,
    validity,
    screenshot_file_id,
    utr,
):
    if using_mongo():
        mdb = _mdb()
        pay_id = _next_seq(mdb, "payments")
        mdb.payments.insert_one({
            "_id": pay_id,
            "id": pay_id,
            "user_id": int(user_id),
            "username": username or "",
            "plan_id": int(plan_id),
            "plan_name": plan_name,
            "amount": float(amount),
            "validity": int(validity),
            "screenshot_file_id": screenshot_file_id,
            "utr": utr,
            "status": "pending",
            "rejection_reason": None,
            "created_at": now_iso(),
            "approved_at": None,
        })
        return pay_id
    con = db()
    try:
        con.execute(
            "INSERT INTO payments(user_id, username, plan_id, plan_name, amount, validity, "
            "screenshot_file_id, utr, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (
                int(user_id),
                username or "",
                int(plan_id),
                plan_name,
                float(amount),
                int(validity),
                screenshot_file_id,
                utr,
                now_iso(),
            ),
        )
        return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()


def approve_payment_db(pid):
    payment = fetch_payment(pid)
    if payment is None or payment["status"] != "pending":
        return payment
    uid = payment["user_id"]
    validity = int(payment["validity"] or 30)
    add_user_premium_days(uid, validity)
    approved_ts = now_iso()
    if using_mongo():
        _mdb().payments.update_one(
            {"id": int(pid)},
            {"$set": {"status": "approved", "approved_at": approved_ts}},
        )
    else:
        con = db()
        try:
            con.execute(
                "UPDATE payments SET status='approved', approved_at=? WHERE id=?",
                (approved_ts, int(pid)),
            )
        finally:
            con.close()
    return fetch_payment(pid)


def reject_payment_db(pid, reason):
    if using_mongo():
        _mdb().payments.update_one(
            {"id": int(pid)},
            {"$set": {"status": "rejected", "rejection_reason": reason}},
        )
        return
    con = db()
    try:
        con.execute(
            "UPDATE payments SET status='rejected', rejection_reason=? WHERE id=?",
            (reason, int(pid)),
        )
    finally:
        con.close()


# ==================== DASHBOARD STATS ====================

def get_dashboard_stats():
    now = now_iso()
    today = datetime.now(timezone.utc).date().isoformat()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    month_ago = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()

    if using_mongo():
        mdb = _mdb()
        users = mdb.users.count_documents({})
        new_today = mdb.users.count_documents(
            {"registered_at": {"$regex": f"^{today}"}}
        )
        premium = mdb.users.count_documents({"premium_until": {"$gt": now}})
        pending = mdb.payments.count_documents({"status": "pending"})
        approved = mdb.payments.count_documents({"status": "approved"})
        rejected = mdb.payments.count_documents({"status": "rejected"})

        def _sum_since(prefix=None, gte_val=None):
            match = {"status": "approved"}
            if prefix:
                match["approved_at"] = {"$regex": f"^{prefix}"}
            elif gte_val:
                match["approved_at"] = {"$gte": gte_val}
            res = list(
                mdb.payments.aggregate([
                    {"$match": match},
                    {"$group": {"_id": None, "s": {"$sum": "$amount"}}},
                ])
            )
            return float(res[0]["s"]) if res else 0.0

        best_res = list(
            mdb.payments.aggregate([
                {"$match": {"status": "approved"}},
                {"$group": {"_id": "$plan_name", "c": {"$sum": 1}}},
                {"$sort": {"c": -1}},
                {"$limit": 1},
            ])
        )
        best = (
            {"plan_name": best_res[0]["_id"], "c": best_res[0]["c"]}
            if best_res
            else None
        )
        return {
            "users": users,
            "free": users - premium,
            "premium": premium,
            "new_today": new_today,
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "revenue": _sum_since(),
            "today_rev": _sum_since(prefix=today),
            "week_rev": _sum_since(gte_val=week_ago + "T00:00:00"),
            "month_rev": _sum_since(gte_val=month_ago + "T00:00:00"),
            "best": best,
        }

    con = db()
    try:
        users = con.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
        new_today = con.execute(
            "SELECT COUNT(*) c FROM users WHERE registered_at LIKE ?",
            (today + "%",),
        ).fetchone()["c"]
        premium = con.execute(
            "SELECT COUNT(*) c FROM users WHERE premium_until IS NOT NULL AND premium_until > ?",
            (now,),
        ).fetchone()["c"]
        pending = con.execute(
            "SELECT COUNT(*) c FROM payments WHERE status='pending'"
        ).fetchone()["c"]
        approved = con.execute(
            "SELECT COUNT(*) c FROM payments WHERE status='approved'"
        ).fetchone()["c"]
        rejected = con.execute(
            "SELECT COUNT(*) c FROM payments WHERE status='rejected'"
        ).fetchone()["c"]
        revenue = con.execute(
            "SELECT COALESCE(SUM(amount),0) s FROM payments WHERE status='approved'"
        ).fetchone()["s"]
        today_rev = con.execute(
            "SELECT COALESCE(SUM(amount),0) s FROM payments "
            "WHERE status='approved' AND approved_at LIKE ?",
            (today + "%",),
        ).fetchone()["s"]
        week_rev = con.execute(
            "SELECT COALESCE(SUM(amount),0) s FROM payments "
            "WHERE status='approved' AND approved_at >= ?",
            (week_ago + "T00:00:00",),
        ).fetchone()["s"]
        month_rev = con.execute(
            "SELECT COALESCE(SUM(amount),0) s FROM payments "
            "WHERE status='approved' AND approved_at >= ?",
            (month_ago + "T00:00:00",),
        ).fetchone()["s"]
        best_r = con.execute(
            "SELECT plan_name, COUNT(*) c FROM payments "
            "WHERE status='approved' GROUP BY plan_name ORDER BY c DESC LIMIT 1"
        ).fetchone()
        return {
            "users": users,
            "free": users - premium,
            "premium": premium,
            "new_today": new_today,
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "revenue": float(revenue),
            "today_rev": float(today_rev),
            "week_rev": float(week_rev),
            "month_rev": float(month_rev),
            "best": _row_to_dict(best_r),
        }
    finally:
        con.close()


# ==================== CLONE HELPERS ====================

def is_clone_instance():
    return os.getenv("IS_CLONE_BOT", "0") == "1"


def clones_dir():
    base = os.path.dirname(os.path.abspath(DB_FILE)) or "."
    d = os.path.join(base, "clones_data")
    os.makedirs(d, exist_ok=True)
    return d


def fetch_clones(active_only=False):
    if using_mongo():
        filt = {"status": "active"} if active_only else {}
        sort_dir = 1 if active_only else -1
        return _rows_to_dicts(_mdb().clones.find(filt).sort("id", sort_dir))
    con = db()
    try:
        if active_only:
            rows = con.execute(
                "SELECT * FROM clones WHERE status='active' ORDER BY id ASC"
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM clones ORDER BY id DESC"
            ).fetchall()
        return _rows_to_dicts(rows)
    finally:
        con.close()


def fetch_clone(cid):
    if using_mongo():
        return _row_to_dict(_mdb().clones.find_one({"id": int(cid)}))
    con = db()
    try:
        return _row_to_dict(
            con.execute("SELECT * FROM clones WHERE id=?", (int(cid),)).fetchone()
        )
    finally:
        con.close()


def upsert_clone(bot_id, bot_username, bot_name, token, admin_id, db_file):
    if using_mongo():
        mdb = _mdb()
        existing = mdb.clones.find_one({"token": token})
        if existing:
            cid = existing["id"]
            mdb.clones.update_one(
                {"id": cid},
                {
                    "$set": {
                        "bot_id": int(bot_id),
                        "bot_username": bot_username,
                        "bot_name": bot_name,
                        "admin_id": int(admin_id),
                        "db_file": db_file,
                        "status": "active",
                    }
                },
            )
        else:
            cid = _next_seq(mdb, "clones")
            mdb.clones.insert_one({
                "_id": cid,
                "id": cid,
                "bot_id": int(bot_id),
                "bot_username": bot_username,
                "bot_name": bot_name,
                "token": token,
                "admin_id": int(admin_id),
                "db_file": db_file,
                "status": "active",
                "created_at": now_iso(),
            })
        return fetch_clone(cid)

    con = db()
    try:
        existing = con.execute(
            "SELECT id FROM clones WHERE token=?", (token,)
        ).fetchone()
        if existing:
            cid = existing["id"]
            con.execute(
                "UPDATE clones SET bot_id=?, bot_username=?, bot_name=?, admin_id=?, "
                "db_file=?, status='active' WHERE id=?",
                (int(bot_id), bot_username, bot_name, int(admin_id), db_file, cid),
            )
        else:
            con.execute(
                "INSERT INTO clones(bot_id, bot_username, bot_name, token, admin_id, db_file, status, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, 'active', ?)",
                (
                    int(bot_id),
                    bot_username,
                    bot_name,
                    token,
                    int(admin_id),
                    db_file,
                    now_iso(),
                ),
            )
            cid = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        return fetch_clone(cid)
    finally:
        con.close()


def update_clone_status(cid, status):
    if using_mongo():
        _mdb().clones.update_one({"id": int(cid)}, {"$set": {"status": status}})
        return
    con = db()
    try:
        con.execute(
            "UPDATE clones SET status=? WHERE id=?", (status, int(cid))
        )
    finally:
        con.close()


def delete_clone(cid):
    row = fetch_clone(cid)
    if using_mongo():
        _mdb().clones.delete_one({"id": int(cid)})
    else:
        con = db()
        try:
            con.execute("DELETE FROM clones WHERE id=?", (int(cid),))
        finally:
            con.close()
    return row


def seed_clone_db(dest_db, clone_mongo_db=None):
    safe_keys = (
        "welcome_text",
        "upi_id",
        "support_id",
        "howtobuy_msg",
        "proof_channel",
        "premium_channel",
        "protect_content",
        "require_utr",
        "auto_delete_msgs",
        "auto_promo",
        "fsub_channel",
        "fsub_invite",
        "fsub_mode",
        "fsub_discount_pct",
    )
    blank_keys = (
        "welcome_image",
        "welcome_videos",
        "plan_photo",
        "extra_admins",
        "bot_name",
    )
    src_settings = get_all_settings()
    src_plans = fetch_all_plans()

    if using_mongo() and clone_mongo_db:
        cmdb = _mdb(clone_mongo_db)
        if cmdb.plans.count_documents({}) > 0:
            return
        for k in safe_keys:
            if k in src_settings:
                cmdb.settings.update_one(
                    {"_id": k},
                    {"$set": {"key": k, "value": src_settings[k]}},
                    upsert=True,
                )
        for k in blank_keys:
            cmdb.settings.update_one(
                {"_id": k},
                {"$setOnInsert": {"_id": k, "key": k, "value": ""}},
                upsert=True,
            )
        for p in src_plans:
            pid = _next_seq(cmdb, "plans")
            cmdb.plans.insert_one({
                "_id": pid,
                "id": pid,
                "name": p["name"],
                "price": float(p["price"]),
                "validity_days": int(p["validity_days"]),
                "premium_link": p.get("premium_link") or "",
                "plan_message": p.get("plan_message") or "",
                "pay_message": p.get("pay_message") or "",
                "image_file_id": None,
                "enabled": int(p.get("enabled", 1)),
                "button_color": p.get("button_color") or "success",
            })
        return

    if os.path.exists(dest_db):
        return
    os.makedirs(os.path.dirname(os.path.abspath(dest_db)), exist_ok=True)
    dst = sqlite3.connect(dest_db, timeout=30)
    try:
        dst.executescript(SCHEMA_SQL)
        for k in safe_keys:
            if k in src_settings:
                dst.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                    (k, src_settings[k]),
                )
        for k in blank_keys:
            dst.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, '')",
                (k,),
            )
        for p in src_plans:
            dst.execute(
                "INSERT INTO plans(name, price, validity_days, premium_link, "
                "plan_message, pay_message, enabled, button_color) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    p["name"],
                    p["price"],
                    p["validity_days"],
                    p.get("premium_link") or "",
                    p.get("plan_message") or "",
                    p.get("pay_message") or "",
                    p.get("enabled", 1),
                    p.get("button_color") or "success",
                ),
            )
        dst.commit()
    finally:
        dst.close()


# ==================== EXPORT / IMPORT / MIGRATION ====================

def export_to_sqlite_file(dest_path):
    if not using_mongo():
        src = db()
        out = sqlite3.connect(dest_path)
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
        return

    mdb = _mdb()
    if os.path.exists(dest_path):
        os.remove(dest_path)
    out = sqlite3.connect(dest_path)
    try:
        out.executescript(SCHEMA_SQL)
        for d in mdb.users.find({}):
            out.execute(
                "INSERT OR REPLACE INTO users(id, username, first_name, last_name, "
                "registered_at, premium_until, status) VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d.get("username", ""),
                    d.get("first_name", ""),
                    d.get("last_name", ""),
                    d.get("registered_at", now_iso()),
                    d.get("premium_until"),
                    d.get("status", "active"),
                ),
            )
        for d in mdb.settings.find({}):
            out.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                (d["key"], d.get("value", "")),
            )
        for d in mdb.plans.find({}):
            out.execute(
                "INSERT OR REPLACE INTO plans(id, name, price, validity_days, premium_link, "
                "plan_message, pay_message, image_file_id, enabled, button_color) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d["name"],
                    d["price"],
                    d["validity_days"],
                    d.get("premium_link"),
                    d.get("plan_message"),
                    d.get("pay_message"),
                    d.get("image_file_id"),
                    d.get("enabled", 1),
                    d.get("button_color", "success"),
                ),
            )
        for d in mdb.demo_media.find({}):
            out.execute(
                "INSERT OR REPLACE INTO demo_media(id, media_type, file_id, sort_order, plan_id) "
                "VALUES(?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d.get("media_type"),
                    d.get("file_id"),
                    d.get("sort_order", 0),
                    d.get("plan_id"),
                ),
            )
        for d in mdb.plan_materials.find({}):
            out.execute(
                "INSERT OR REPLACE INTO plan_materials(id, plan_id, media_type, file_id, "
                "caption, sort_order, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d["plan_id"],
                    d["media_type"],
                    d["file_id"],
                    d.get("caption", ""),
                    d.get("sort_order", 0),
                    d.get("created_at", now_iso()),
                ),
            )
        for d in mdb.clones.find({}):
            out.execute(
                "INSERT OR REPLACE INTO clones(id, bot_id, bot_username, bot_name, token, "
                "admin_id, db_file, status, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d.get("bot_id"),
                    d.get("bot_username"),
                    d.get("bot_name"),
                    d["token"],
                    d["admin_id"],
                    d["db_file"],
                    d.get("status", "active"),
                    d.get("created_at", now_iso()),
                ),
            )
        for d in mdb.payments.find({}):
            out.execute(
                "INSERT OR REPLACE INTO payments(id, user_id, username, plan_id, plan_name, "
                "amount, validity, screenshot_file_id, utr, status, rejection_reason, "
                "created_at, approved_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    d["id"],
                    d["user_id"],
                    d.get("username", ""),
                    d["plan_id"],
                    d.get("plan_name", ""),
                    d.get("amount", 0),
                    d.get("validity", 30),
                    d.get("screenshot_file_id"),
                    d.get("utr", ""),
                    d.get("status", "pending"),
                    d.get("rejection_reason"),
                    d.get("created_at", now_iso()),
                    d.get("approved_at"),
                ),
            )
        out.commit()
    finally:
        out.close()


def validate_sqlite_file(path):
    con = sqlite3.connect(path)
    try:
        check = con.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            return False, "DB integrity check failed"
        tables = {
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        required = {"users", "plans", "payments", "settings"}
        if not required.issubset(tables):
            return False, f"Missing tables: {required - tables}"
        return True, "ok"
    finally:
        con.close()


def import_from_sqlite_file(src_sqlite_path):
    if not using_mongo():
        backup = DB_FILE + ".before_import"
        if os.path.exists(DB_FILE):
            shutil.copy2(DB_FILE, backup)
        try:
            shutil.copy2(src_sqlite_path, DB_FILE)
            init_db()
            if os.path.exists(backup):
                os.remove(backup)
        except Exception:
            if os.path.exists(backup):
                shutil.copy2(backup, DB_FILE)
                init_db()
            raise
        return

    from pymongo import UpdateOne

    mdb = _mdb()
    con = sqlite3.connect(src_sqlite_path)
    con.row_factory = sqlite3.Row
    try:
        tables = {
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        # Users (chunked bulk write for 25,000+ members)
        u_rows = con.execute("SELECT * FROM users").fetchall()
        for i in range(0, len(u_rows), 1000):
            ops = []
            for r in u_rows[i : i + 1000]:
                d = dict(r)
                d["_id"] = d["id"]
                ops.append(UpdateOne({"_id": d["id"]}, {"$set": d}, upsert=True))
            if ops:
                mdb.users.bulk_write(ops, ordered=False)

        # Settings
        s_ops = []
        for r in con.execute("SELECT key, value FROM settings").fetchall():
            k = r["key"]
            s_ops.append(
                UpdateOne({"_id": k}, {"$set": {"key": k, "value": r["value"]}}, upsert=True)
            )
        if s_ops:
            mdb.settings.bulk_write(s_ops, ordered=False)

        def _bulk_import_col(table_name, col):
            if table_name not in tables:
                return
            rows = con.execute(f"SELECT * FROM {table_name}").fetchall()
            max_id = 0
            for j in range(0, len(rows), 1000):
                ops = []
                for r in rows[j : j + 1000]:
                    d = dict(r)
                    rid = int(d["id"])
                    if rid > max_id:
                        max_id = rid
                    d["_id"] = rid
                    ops.append(UpdateOne({"_id": rid}, {"$set": d}, upsert=True))
                if ops:
                    col.bulk_write(ops, ordered=False)
            if max_id > 0:
                _set_seq_min(mdb, table_name, max_id)

        _bulk_import_col("plans", mdb.plans)
        _bulk_import_col("demo_media", mdb.demo_media)
        _bulk_import_col("plan_materials", mdb.plan_materials)
        _bulk_import_col("clones", mdb.clones)
        _bulk_import_col("payments", mdb.payments)
    finally:
        con.close()
    init_db()


def collect_media_refs():
    refs = []
    if using_mongo():
        mdb = _mdb()
        for r in mdb.demo_media.find({}):
            if r.get("file_id"):
                refs.append(("demo", r["id"], r["file_id"], r.get("media_type") or "document"))
        for r in mdb.plan_materials.find({}):
            if r.get("file_id"):
                refs.append(("material", r["id"], r["file_id"], r.get("media_type") or "document"))
        for r in mdb.payments.find({"screenshot_file_id": {"$ne": None}}):
            if r.get("screenshot_file_id"):
                refs.append(("payment", r["id"], r["screenshot_file_id"], "photo"))
        for r in mdb.plans.find({"image_file_id": {"$ne": None}}):
            if r.get("image_file_id"):
                refs.append(("plan", r["id"], r["image_file_id"], "photo"))
        wi = get_setting("welcome_image", "")
        if wi:
            refs.append(("setting", "welcome_image", wi, "photo"))
        wv = get_setting("welcome_videos", "")
        if wv:
            try:
                arr = json.loads(wv)
            except Exception:
                arr = []
            for idx, fid in enumerate(arr):
                if fid:
                    refs.append(("setting", f"welcome_videos:{idx}", fid, "video"))
        return refs

    con = db()
    try:
        for r in con.execute("SELECT id, media_type, file_id FROM demo_media"):
            if r["file_id"]:
                refs.append(("demo", r["id"], r["file_id"], r["media_type"] or "document"))
        for r in con.execute("SELECT id, media_type, file_id FROM plan_materials"):
            if r["file_id"]:
                refs.append(("material", r["id"], r["file_id"], r["media_type"] or "document"))
        for r in con.execute(
            "SELECT id, screenshot_file_id FROM payments WHERE screenshot_file_id IS NOT NULL"
        ):
            refs.append(("payment", r["id"], r["screenshot_file_id"], "photo"))
        for r in con.execute(
            "SELECT id, image_file_id FROM plans WHERE image_file_id IS NOT NULL"
        ):
            refs.append(("plan", r["id"], r["image_file_id"], "photo"))
        wi = con.execute(
            "SELECT value FROM settings WHERE key='welcome_image'"
        ).fetchone()
        if wi and wi["value"]:
            refs.append(("setting", "welcome_image", wi["value"], "photo"))
        wv = con.execute(
            "SELECT value FROM settings WHERE key='welcome_videos'"
        ).fetchone()
        if wv and wv["value"]:
            try:
                arr = json.loads(wv["value"])
            except Exception:
                arr = []
            for idx, fid in enumerate(arr):
                if fid:
                    refs.append(("setting", f"welcome_videos:{idx}", fid, "video"))
        return refs
    finally:
        con.close()


def update_media_file_id_everywhere(old_fid, new_fid):
    if using_mongo():
        mdb = _mdb()
        mdb.demo_media.update_many({"file_id": old_fid}, {"$set": {"file_id": new_fid}})
        mdb.plan_materials.update_many({"file_id": old_fid}, {"$set": {"file_id": new_fid}})
        mdb.payments.update_many(
            {"screenshot_file_id": old_fid}, {"$set": {"screenshot_file_id": new_fid}}
        )
        mdb.plans.update_many({"image_file_id": old_fid}, {"$set": {"image_file_id": new_fid}})
        mdb.settings.update_many({"value": old_fid}, {"$set": {"value": new_fid}})
    else:
        con = db()
        try:
            con.execute(
                "UPDATE demo_media SET file_id=? WHERE file_id=?", (new_fid, old_fid)
            )
            con.execute(
                "UPDATE plan_materials SET file_id=? WHERE file_id=?", (new_fid, old_fid)
            )
            con.execute(
                "UPDATE payments SET screenshot_file_id=? WHERE screenshot_file_id=?",
                (new_fid, old_fid),
            )
            con.execute(
                "UPDATE plans SET image_file_id=? WHERE image_file_id=?", (new_fid, old_fid)
            )
            con.execute(
                "UPDATE settings SET value=? WHERE value=?", (new_fid, old_fid)
            )
        finally:
            con.close()

    wv = get_setting("welcome_videos", "")
    if wv:
        try:
            arr = json.loads(wv)
            changed = False
            for i, v in enumerate(arr):
                if v == old_fid:
                    arr[i] = new_fid
                    changed = True
            if changed:
                set_setting("welcome_videos", json.dumps(arr))
        except Exception:
            pass