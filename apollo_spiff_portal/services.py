"""Shared helpers used by the public, recipient and Finance pages."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from flask import current_app, request, session

import db as dbm
import mail
import security

NOT_STARTED = "Not started"
SUBMITTED = "Submitted / Under review"
APPROVED = "Approved"
ACTION = "Action required"
STATUSES = [NOT_STARTED, SUBMITTED, APPROVED, ACTION]
OUTSTANDING = (NOT_STARTED, ACTION)  # still owe us a W-9

RECIPIENT_KEYS = ("account_id", "account_seen", "pending_register", "pending_register_ok",
                  "pending_login", "pending_reset", "pending_reset_ok")
ADMIN_KEYS = ("admin", "admin_seen", "pending_admin")


# ---------------------------------------------------------------- basics

def conn():
    return dbm.get_db()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def cfg(key):
    return current_app.config[key]


def cipher() -> security.FieldCipher:
    return current_app.extensions["cipher"]


def limiter() -> security.RateLimiter:
    return current_app.extensions["limiter"]


def client_ip() -> str:
    return request.remote_addr or "unknown"


def audit(actor: str, action: str, recipient_id=None, detail: str = ""):
    conn().execute("INSERT INTO audit_events (ts, actor, action, recipient_id, detail, ip) VALUES (?,?,?,?,?,?)",
                   (iso(utcnow()), actor, action, recipient_id, detail, client_ip()))


def clear(keys):
    for k in keys:
        session.pop(k, None)


# ---------------------------------------------------------------- campaigns / records

def latest_year() -> int | None:
    row = conn().execute("SELECT MAX(year) y FROM campaigns").fetchone()
    return row["y"] if row else None


def deadline_for(year) -> str:
    row = conn().execute("SELECT deadline FROM campaigns WHERE year=?", (year,)).fetchone()
    return row["deadline"] if row else "—"


def days_left(year) -> int | None:
    d = deadline_for(year)
    return None if d == "—" else (date.fromisoformat(d) - date.today()).days


def current_record(user_id: str):
    """This person's record for the most recent tax year they appear in."""
    return conn().execute("SELECT * FROM recipients WHERE user_id=? ORDER BY year DESC LIMIT 1",
                          (user_id,)).fetchone()


def latest_submission(recipient_id):
    return conn().execute("SELECT * FROM submissions WHERE recipient_id=? ORDER BY id DESC LIMIT 1",
                          (recipient_id,)).fetchone()


def set_status(recipient_id, status, note=None):
    conn().execute("UPDATE recipients SET status=?, status_note=?, updated_at=? WHERE id=?",
                   (status, note, iso(utcnow()), recipient_id))


# ---------------------------------------------------------------- email codes (MFA etc.)

def issue_code(purpose: str, subject: str, email: str, name: str) -> str:
    """Email a new 6-digit code. Returns 'sent', 'cooldown' or 'limit'."""
    now = utcnow()
    recent = conn().execute(
        "SELECT created_at FROM codes WHERE purpose=? AND subject=? AND created_at>? ORDER BY id DESC",
        (purpose, subject, iso(now - timedelta(hours=1)))).fetchall()
    if len(recent) >= cfg("CODE_MAX_PER_HOUR"):
        return "limit"
    if recent and (now - parse(recent[0]["created_at"])).total_seconds() < cfg("CODE_RESEND_COOLDOWN_SECONDS"):
        return "cooldown"
    conn().execute("UPDATE codes SET used_at=? WHERE purpose=? AND subject=? AND used_at IS NULL",
                   (iso(now), purpose, subject))
    value = security.new_code()
    conn().execute(
        "INSERT INTO codes (purpose, subject, code_hash, created_at, expires_at) VALUES (?,?,?,?,?)",
        (purpose, subject, security.hash_code(current_app.secret_key, f"{purpose}:{subject}", value),
         iso(now), iso(now + timedelta(minutes=cfg("CODE_TTL_MINUTES")))))
    mail.code(conn(), email, name, value, purpose)
    if cfg("DEMO_MODE"):
        session["demo_code"] = {"purpose": purpose, "code": value}  # demo only, never in production
    return "sent"


def check_code(purpose: str, subject: str, value: str) -> str:
    """Returns 'ok', 'bad', 'expired', 'locked' or 'none'."""
    row = conn().execute(
        "SELECT * FROM codes WHERE purpose=? AND subject=? AND used_at IS NULL ORDER BY id DESC LIMIT 1",
        (purpose, subject)).fetchone()
    if not row:
        return "none"
    if row["attempts"] >= cfg("CODE_MAX_ATTEMPTS"):
        return "locked"
    if parse(row["expires_at"]) < utcnow():
        return "expired"
    expected = security.hash_code(current_app.secret_key, f"{purpose}:{subject}", "".join(filter(str.isdigit, value or "")))
    if not security.same(expected, row["code_hash"]):
        conn().execute("UPDATE codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
        return "bad"
    conn().execute("UPDATE codes SET used_at=? WHERE id=?", (iso(utcnow()), row["id"]))
    return "ok"


CODE_MESSAGES = {
    "bad": "That code isn't right. Check the latest email and try again.",
    "expired": "That code has expired. Send a new one below.",
    "locked": "Too many incorrect tries. Send a new code below.",
    "none": "That code isn't valid. Send a new one below.",
}

SEND_MESSAGES = {
    "sent": ("We've emailed you a new code.", "info"),
    "cooldown": ("Please wait a minute before asking for another code.", "error"),
    "limit": ("Too many codes requested. Please try again in an hour.", "error"),
}


# ---------------------------------------------------------------- signed-in people

def _fresh(seen_key) -> bool:
    seen = session.get(seen_key)
    if not seen or utcnow() - parse(seen) > timedelta(minutes=cfg("IDLE_TIMEOUT_MINUTES")):
        return False
    session[seen_key] = iso(utcnow())
    return True


def current_account():
    aid = session.get("account_id")
    if not aid:
        return None
    if not _fresh("account_seen"):
        clear(RECIPIENT_KEYS)
        return None
    return conn().execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()


def sign_in_account(account_id):
    clear(RECIPIENT_KEYS)
    session["account_id"] = account_id
    session["account_seen"] = iso(utcnow())
    conn().execute("UPDATE accounts SET last_login_at=?, failed_logins=0, locked_until=NULL WHERE id=?",
                   (iso(utcnow()), account_id))


def current_admin():
    from config import ADMIN_USERS
    name = session.get("admin")
    if name not in ADMIN_USERS:
        return None, None
    if not _fresh("admin_seen"):
        clear(ADMIN_KEYS)
        return None, None
    return name, ADMIN_USERS[name]
