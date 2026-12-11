"""Marcas de cada usuario sobre los procesos: candidato, siguiendo, ignorado."""
from __future__ import annotations

from . import db
from .i18n import N_

STATUSES = ("candidato", "siguiendo", "ignorado")
LABELS = {"candidato": N_("Candidat"), "siguiendo": N_("Seguint"), "ignorado": N_("Ignorat"), None: N_("Sense marcar")}


def get_status(user_id: int, process_id: int) -> str | None:
    row = db.one("SELECT status FROM user_process WHERE user_id = ? AND process_id = ?", (user_id, process_id))
    return row["status"] if row else None


def set_status(user_id: int, process_id: int, status: str | None) -> None:
    """status=None quita la marca (el proceso vuelve a poder salir como candidato)."""
    with db.tx() as c:
        if status is None:
            c.execute("DELETE FROM user_process WHERE user_id = ? AND process_id = ?", (user_id, process_id))
            return
        if status not in STATUSES:
            raise ValueError(status)
        c.execute(
            "INSERT INTO user_process(user_id, process_id, status, since) VALUES(?,?,?,?)"
            " ON CONFLICT(user_id, process_id) DO UPDATE SET status = excluded.status, since = excluded.since",
            (user_id, process_id, status, db.now()))
        if status == "ignorado":
            # lo que estuviera en cola de ese proceso ya no interesa
            c.execute("DELETE FROM notifications WHERE user_id = ? AND sent_at IS NULL AND entry_id IN"
                      " (SELECT id FROM entries WHERE process_id = ?)", (user_id, process_id))
