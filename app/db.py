"""SQLite: esquema y utilidades. Una conexión por operación (la app es pequeña y SQLite va en WAL)."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from .config import DB_PATH, TZ

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    session_salt TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    notify_email INTEGER NOT NULL DEFAULT 0,
    notify_telegram INTEGER NOT NULL DEFAULT 0,
    tg_chat_id TEXT,
    tg_name TEXT,
    tg_link_code TEXT,
    digest_time TEXT NOT NULL DEFAULT '08:00',
    last_digest_date TEXT,
    theme TEXT NOT NULL DEFAULT 'auto',
    lang TEXT NOT NULL DEFAULT 'va'
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE,
    subject TEXT NOT NULL,
    bulletin_date TEXT,
    sent_at TEXT,
    received_at TEXT NOT NULL,
    source TEXT NOT NULL,              -- imap | subida
    raw_file TEXT NOT NULL,
    n_items INTEGER NOT NULL DEFAULT 0,
    unknown_links INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,              -- ok | vacio | error
    error TEXT,
    kind TEXT NOT NULL DEFAULT 'prop', -- prop (Butlletí PROP) | dogv (alerta del Portal del DOGV)
    number TEXT NOT NULL DEFAULT ''    -- número del DOGV
);

CREATE TABLE IF NOT EXISTS processes (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                -- emp | proc | dogv (disposició sense procés del PROP)
    ext_id TEXT NOT NULL,
    title TEXT NOT NULL,
    bloque TEXT NOT NULL DEFAULT '',
    ambito TEXT NOT NULL DEFAULT '',
    tipo TEXT NOT NULL DEFAULT '',
    provincia TEXT NOT NULL DEFAULT '',
    organo TEXT NOT NULL DEFAULT '',
    first_date TEXT,
    last_date TEXT,
    last_fase TEXT NOT NULL DEFAULT '',
    last_url TEXT NOT NULL DEFAULT '',
    UNIQUE (kind, ext_id)
);

CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    process_id INTEGER NOT NULL REFERENCES processes(id) ON DELETE CASCADE,
    email_id INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    bulletin_date TEXT,
    etapa TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    fase TEXT NOT NULL DEFAULT '',
    fase_detalle TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'prop', -- prop | dogv (disposició del DOGV, encara que siga d'un procés del PROP)
    UNIQUE (email_id, position)
);
CREATE INDEX IF NOT EXISTS entries_process ON entries(process_id);

CREATE TABLE IF NOT EXISTS filters (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    rule TEXT NOT NULL,                -- JSON, ver filters.py
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_process (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    process_id INTEGER NOT NULL REFERENCES processes(id) ON DELETE CASCADE,
    status TEXT NOT NULL,              -- candidato | siguiendo | ignorado
    since TEXT NOT NULL,
    filter_id INTEGER,
    PRIMARY KEY (user_id, process_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,              -- candidato | seguimiento
    filter_id INTEGER,
    late INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (user_id, entry_id)
);

-- Valors vistos d'àmbit, tipus i província: només creix (per a les llistes dels filtres)
CREATE TABLE IF NOT EXISTS catalog (
    field TEXT NOT NULL,               -- ambito | tipo | provincia
    value TEXT NOT NULL,
    first_seen TEXT,                   -- data del primer butlletí on va eixir
    PRIMARY KEY (field, value)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    level TEXT NOT NULL,               -- info | aviso | error
    message TEXT NOT NULL
);
"""

CATALOG_FIELDS = ("ambito", "tipo", "provincia")
_lock = threading.Lock()
_initialized = False


def now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def today() -> str:
    return datetime.now(TZ).date().isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


MIGRATIONS = {  # columnes afegides després de la primera versió
    "emails": {"kind": "TEXT NOT NULL DEFAULT 'prop'", "number": "TEXT NOT NULL DEFAULT ''"},
    "entries": {"source": "TEXT NOT NULL DEFAULT 'prop'"},
    "users": {"theme": "TEXT NOT NULL DEFAULT 'auto'", "lang": "TEXT NOT NULL DEFAULT 'va'"},
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue  # taula nova: la crea l'esquema
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def init() -> None:
    global _initialized
    with _lock:
        if _initialized:
            return
        conn = _connect()
        conn.execute("PRAGMA journal_mode = WAL")
        _migrate(conn)
        conn.executescript(SCHEMA)
        # Omple el catàleg amb el que ja hi haja (bases de dades d'abans del catàleg)
        for field in CATALOG_FIELDS:
            conn.execute(
                f"INSERT INTO catalog(field, value, first_seen) SELECT ?, {field}, MIN(first_date) FROM processes"
                f" WHERE {field} != '' GROUP BY {field} ON CONFLICT(field, value) DO UPDATE SET"
                " first_seen = MIN(COALESCE(first_seen, excluded.first_seen), COALESCE(excluded.first_seen, first_seen))",
                (field,))
        conn.commit()
        conn.close()
        _initialized = True


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """Transacción: commit al salir, rollback si hay excepción."""
    init()
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def all(sql: str, params: Any = ()) -> list[sqlite3.Row]:  # noqa: A001 - nombre corto a propósito
    with tx() as c:
        return c.execute(sql, params).fetchall()


def one(sql: str, params: Any = ()) -> sqlite3.Row | None:
    with tx() as c:
        return c.execute(sql, params).fetchone()


def run(sql: str, params: Any = ()) -> int:
    with tx() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid or cur.rowcount


# ------------------------------------------------------------------ ajustes globales

def get_setting(key: str, default: str = "") -> str:
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row and row["value"] is not None else default


def set_setting(key: str, value: str) -> None:
    run("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value))


def get_json(key: str, default: Any) -> Any:
    raw = get_setting(key)
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def event(level: str, message: str) -> None:
    run("INSERT INTO events(at, level, message) VALUES(?, ?, ?)", (now(), level, message))
    run("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 1000)")
