from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS company (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    default_currency TEXT NOT NULL DEFAULT 'UZS',
    timezone TEXT NOT NULL DEFAULT 'Asia/Tashkent',
    reminder_time TEXT NOT NULL DEFAULT '10:00',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    telegram_id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL DEFAULT 1,
    full_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    username TEXT,
    phone TEXT,
    position TEXT,
    role TEXT NOT NULL CHECK (role IN ('owner', 'member')),
    is_active INTEGER NOT NULL DEFAULT 1,
    added_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'ru'
);

CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY,
    company_id INTEGER NOT NULL DEFAULT 1,
    full_name TEXT,
    phone TEXT,
    position TEXT,
    created_by INTEGER NOT NULL,
    used_by INTEGER,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL DEFAULT 1,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    company_name TEXT,
    phone TEXT,
    telegram_username TEXT,
    whatsapp_phone TEXT,
    notes TEXT,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL DEFAULT 1,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    title TEXT NOT NULL,
    total_amount TEXT NOT NULL,
    paid_amount TEXT NOT NULL DEFAULT '0.00',
    currency TEXT NOT NULL,
    due_date TEXT,
    status TEXT NOT NULL CHECK (status IN ('open', 'partial', 'paid', 'cancelled')),
    reported_by INTEGER NOT NULL REFERENCES members(telegram_id),
    notes TEXT,
    created_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL CHECK (kind IN ('income', 'expense')),
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    source TEXT NOT NULL,
    category TEXT NOT NULL,
    client_id INTEGER REFERENCES clients(id),
    deal_id INTEGER REFERENCES deals(id),
    comment TEXT,
    tx_date TEXT NOT NULL,
    month TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES members(telegram_id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL DEFAULT 1,
    month TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    user_name TEXT NOT NULL,
    event_type TEXT NOT NULL,
    raw_message TEXT NOT NULL,
    intent TEXT,
    action_summary TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder_log (
    deal_id INTEGER NOT NULL REFERENCES deals(id),
    sent_date TEXT NOT NULL,
    recipient_id INTEGER NOT NULL,
    PRIMARY KEY (deal_id, sent_date, recipient_id)
);

CREATE TABLE IF NOT EXISTS company_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requester_id INTEGER NOT NULL,
    requester_name TEXT NOT NULL,
    requester_username TEXT,
    company_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewed_by INTEGER,
    company_id INTEGER,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS company_permits (
    telegram_id INTEGER PRIMARY KEY,
    granted_by INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_members_norm_name ON members(normalized_name, is_active);
CREATE INDEX IF NOT EXISTS idx_clients_norm_name ON clients(normalized_name);
CREATE INDEX IF NOT EXISTS idx_deals_status_reporter ON deals(status, reported_by);
CREATE INDEX IF NOT EXISTS idx_tx_month_deleted ON transactions(month, is_deleted);
CREATE INDEX IF NOT EXISTS idx_tx_created_by ON transactions(created_by, is_deleted);
CREATE INDEX IF NOT EXISTS idx_tx_deal_id ON transactions(deal_id, is_deleted);
CREATE INDEX IF NOT EXISTS idx_audit_month ON audit_log(month);
CREATE INDEX IF NOT EXISTS idx_company_requests_status ON company_requests(status, requester_id);
"""

_TENANT_TABLES = ("members", "invites", "clients", "deals", "transactions", "audit_log")


def _migrate_single_company_constraint(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'company'"
    ).fetchone()
    if not row or not row["sql"]:
        return
    ddl = str(row["sql"]).upper()
    if "CHECK" not in ddl:
        return
    conn.execute("PRAGMA foreign_keys = OFF;")
    conn.executescript(
        """
        CREATE TABLE company_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            owner_id INTEGER NOT NULL,
            default_currency TEXT NOT NULL DEFAULT 'UZS',
            timezone TEXT NOT NULL DEFAULT 'Asia/Tashkent',
            reminder_time TEXT NOT NULL DEFAULT '10:00',
            created_at TEXT NOT NULL
        );
        INSERT INTO company_new (id, name, owner_id, default_currency, timezone, reminder_time, created_at)
        SELECT id, name, owner_id, default_currency, timezone, reminder_time, created_at FROM company;
        DROP TABLE company;
        ALTER TABLE company_new RENAME TO company;
        """
    )
    conn.execute("PRAGMA foreign_keys = ON;")


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.executescript(SCHEMA_SQL)

    _migrate_single_company_constraint(conn)

    # Ensure language column on legacy DBs
    m_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(members)").fetchall()}
    if "language" not in m_cols:
        conn.execute("ALTER TABLE members ADD COLUMN language TEXT NOT NULL DEFAULT 'ru'")

    # Ensure company_id column on all tenant-scoped tables for legacy DBs
    for tbl in _TENANT_TABLES:
        cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        if "company_id" not in cols:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN company_id INTEGER NOT NULL DEFAULT 1")

    # Add company-scoped indexes after columns are guaranteed to exist
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_members_company ON members(company_id, is_active);
        CREATE INDEX IF NOT EXISTS idx_clients_company ON clients(company_id, normalized_name);
        CREATE INDEX IF NOT EXISTS idx_deals_company ON deals(company_id, status);
        CREATE INDEX IF NOT EXISTS idx_tx_company_month ON transactions(company_id, month, is_deleted);
        CREATE INDEX IF NOT EXISTS idx_audit_company_month ON audit_log(company_id, month);
        """
    )
    conn.commit()
    return conn
