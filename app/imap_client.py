"""Lectura del buzón dedicado por IMAP. No marca nada como leído ni mueve correos.

Se recuerda el último UID procesado (y el UIDVALIDITY de la carpeta): si el contenedor estuvo apagado,
al volver lee todo lo que llegó entretanto. Los duplicados se descartan por Message-ID.
"""
from __future__ import annotations

import imaplib
import logging
import re

from . import db, ingest

log = logging.getLogger("prego.imap")

DEFAULTS = {"imap_host": "imap.gmail.com", "imap_port": "993", "imap_folder": "INBOX", "poll_minutes": "30"}


def setting(key: str) -> str:
    return db.get_setting(key, DEFAULTS.get(key, ""))


def configured() -> bool:
    return bool(setting("imap_host") and setting("imap_user") and setting("imap_password"))


def _connect() -> imaplib.IMAP4_SSL:
    conn = imaplib.IMAP4_SSL(setting("imap_host"), int(setting("imap_port") or 993), timeout=60)
    conn.login(setting("imap_user"), setting("imap_password"))
    return conn


def test_connection() -> str:
    conn = _connect()
    try:
        typ, data = conn.select(_quote(setting("imap_folder")), readonly=True)
        if typ != "OK":
            raise RuntimeError(f"No existeix la carpeta «{setting('imap_folder')}»")
        return f"Connexió correcta: {int(data[0])} correus en «{setting('imap_folder')}»"
    finally:
        _logout(conn)


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _logout(conn) -> None:
    try:
        conn.logout()
    except Exception:  # noqa: BLE001
        pass


def fetch_new() -> dict:
    """Procesa los correos nuevos. Devuelve un resumen para la web y los registros."""
    summary = {"leidos": 0, "boletines": 0, "duplicados": 0, "otros": 0, "errores": 0}
    if not configured():
        return summary
    conn = _connect()
    try:
        typ, _ = conn.select(_quote(setting("imap_folder")), readonly=True)
        if typ != "OK":
            raise RuntimeError(f"No existeix la carpeta «{setting('imap_folder')}»")
        uidvalidity = _uidvalidity(conn)
        last = 0
        if db.get_setting("imap_uidvalidity") == uidvalidity:
            last = int(db.get_setting("imap_last_uid", "0") or 0)
        else:
            db.set_setting("imap_uidvalidity", uidvalidity)
        typ, data = conn.uid("SEARCH", None, f"UID {last + 1}:*")
        uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > last)
        for uid in uids:
            typ, msg = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
            raw = next((part[1] for part in msg or [] if isinstance(part, tuple)), None)
            if typ != "OK" or raw is None:
                summary["errores"] += 1
                continue
            summary["leidos"] += 1
            res = ingest.ingest(raw, "imap", notify=True)
            key = {"ok": "boletines", "vacio": "boletines", "duplicado": "duplicados",
                   "no_boletin": "otros", "no_verificat": "otros"}.get(res.status, "errores")
            summary[key] += 1
            db.set_setting("imap_last_uid", str(uid))
    finally:
        _logout(conn)
    db.set_setting("imap_last_check", db.now())
    return summary


def _uidvalidity(conn) -> str:
    typ, data = conn.status(_quote(setting("imap_folder")), "(UIDVALIDITY)")
    m = re.search(rb"UIDVALIDITY (\d+)", data[0] if data and data[0] else b"")
    return m.group(1).decode() if m else ""
