"""Database for the demo (SQLite file).

Production: Amazon RDS for PostgreSQL, encrypted with this app's own KMS key.
The tables stay the same; only the connection changes.

  accounts    one per person (User ID); they log in with it every year
  recipients  one row per person per tax year, from Karl's import file
  submissions the W-9s they submit (SSN/EIN encrypted)
  codes       6-digit email codes for registration, login and password reset
  audit_events, outbox (demo mailbox), campaigns (year + deadline)
"""
import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    year        INTEGER PRIMARY KEY,
    deadline    TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              TEXT NOT NULL UNIQUE,
    email                TEXT NOT NULL,
    password_hash        TEXT NOT NULL,
    failed_logins        INTEGER NOT NULL DEFAULT 0,
    locked_until         TEXT,
    edelivery_consent    INTEGER NOT NULL DEFAULT 0,
    consent_updated_at   TEXT,
    created_at           TEXT NOT NULL,
    last_login_at        TEXT
);

CREATE TABLE IF NOT EXISTS recipients (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    year              INTEGER NOT NULL REFERENCES campaigns(year),
    user_id           TEXT NOT NULL,
    name              TEXT NOT NULL,
    email             TEXT NOT NULL,
    payout_total      REAL NOT NULL DEFAULT 0,
    payout_count      INTEGER NOT NULL DEFAULT 1,
    rep_name          TEXT,
    rep_email         TEXT,
    status            TEXT NOT NULL DEFAULT 'Not started',
    status_note       TEXT,
    invited_at        TEXT,
    last_reminder_on  TEXT,
    escalated_on      TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (year, user_id)
);

CREATE TABLE IF NOT EXISTS submissions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient_id       INTEGER NOT NULL REFERENCES recipients(id),
    legal_name         TEXT NOT NULL,
    business_name      TEXT,
    tax_class          TEXT NOT NULL,
    llc_class          TEXT,
    other_class        TEXT,
    foreign_partners   INTEGER NOT NULL DEFAULT 0,
    exempt_payee_code  TEXT,
    fatca_code         TEXT,
    address            TEXT NOT NULL,
    city               TEXT NOT NULL,
    state              TEXT NOT NULL,
    zip                TEXT NOT NULL,
    tin_type           TEXT NOT NULL,
    tin_encrypted      TEXT NOT NULL,
    tin_last4          TEXT NOT NULL,
    backup_withholding INTEGER NOT NULL DEFAULT 0,
    signer_name        TEXT NOT NULL,
    signed_at          TEXT NOT NULL,
    signer_ip          TEXT,
    signer_user_agent  TEXT,
    pdf_file           TEXT NOT NULL,
    form_revision      TEXT NOT NULL,
    reviewed_by        TEXT,
    reviewed_at        TEXT
);

CREATE TABLE IF NOT EXISTS codes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    purpose     TEXT NOT NULL,
    subject     TEXT NOT NULL,
    code_hash   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    used_at     TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    actor         TEXT NOT NULL,
    action        TEXT NOT NULL,
    recipient_id  INTEGER,
    detail        TEXT,
    ip            TEXT
);

CREATE TABLE IF NOT EXISTS outbox (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    to_addr  TEXT NOT NULL,
    subject  TEXT NOT NULL,
    body     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_recipients_user ON recipients(user_id);
CREATE INDEX IF NOT EXISTS idx_subs_recipient ON submissions(recipient_id);
CREATE INDEX IF NOT EXISTS idx_codes_lookup ON codes(purpose, subject);
CREATE INDEX IF NOT EXISTS idx_audit_recipient ON audit_events(recipient_id);
"""

TABLES = ["submissions", "codes", "accounts", "recipients", "campaigns", "audit_events", "outbox"]


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"])
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(path: str):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def reset_db(path: str):
    conn = sqlite3.connect(path)
    conn.executescript("".join(f"DROP TABLE IF EXISTS {t};" for t in TABLES))
    conn.commit()
    conn.close()
    init_db(path)


def init_app(app):
    init_db(app.config["DATABASE"])
    app.teardown_appcontext(close_db)
