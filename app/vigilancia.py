"""Vigilància: que una rareza la detecte Pregó i no qui el fa servir.

- Ping a Uptime Kuma (monitor «push»): després de cada lectura de la bústia s'envia «up» amb la data de
  l'últim butlletí del PROP, o «down» si la bústia falla o fa més de 50 hores que no n'arriba cap (el PROP
  envia també en cap de setmana). Si Pregó cau del tot, Kuma ho veu perquè deixen d'arribar pings.
- Butlletí anòmal: el 15/12/2026 el PROP va enviar un «butlletí del 31/12» amb 611 fases, 545 ja
  publicades. Quan un butlletí porta més de la meitat de fases repetides, o més del triple de l'habitual,
  s'avisa els administradors.
"""
from __future__ import annotations

import logging
import statistics
from datetime import datetime, timedelta
from urllib.parse import urlparse, urlunparse

import httpx

from . import db, notify
from .i18n import N_

log = logging.getLogger("prego.vigilancia")

SETTING = "kuma_push_url"
MAX_SILENCE = timedelta(hours=50)


# ------------------------------------------------------------------ Uptime Kuma

def valid_push_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc) and "/api/push/" in p.path


def _base(url: str) -> str:
    """Kuma dona l'URL amb «?status=up&msg=OK&ping=»: es guarda sense la consulta."""
    p = urlparse(url.strip())
    return urlunparse(p._replace(query="", fragment=""))


def configured_host() -> str:
    """Només el servidor, per a mostrar-lo: l'URL completa porta el token del monitor."""
    url = db.get_setting(SETTING)
    return urlparse(url).netloc if url else ""


def save_push_url(url: str) -> None:
    db.set_setting(SETTING, _base(url) if url else "")


def last_prop_bulletin() -> datetime | None:
    row = db.one("SELECT MAX(received_at) AS d FROM emails WHERE kind = 'prop'")
    return datetime.fromisoformat(row["d"]) if row and row["d"] else None


def status(mail_error: str = "", now: datetime | None = None) -> tuple[bool, str]:
    """(tot bé?, missatge per a Kuma). Els missatges van en valencià: els llig l'administrador en Kuma."""
    if mail_error:
        return False, f"La bústia falla: {mail_error}"[:200]
    last = last_prop_bulletin()
    if last is None:
        return True, "Encara no ha arribat cap butlletí del PROP"
    now = now or datetime.now(last.tzinfo)
    hours = (now - last).total_seconds() / 3600
    label = f"últim butlletí del PROP: {last:%d/%m %H:%M}"
    if now - last > MAX_SILENCE:
        return False, f"Fa {hours:.0f} h que no arriba cap butlletí del PROP ({label})"
    return True, label


async def ping(mail_error: str = "") -> str:
    """Envia l'estat a Kuma si està configurat. Torna «» si ha anat bé o el motiu de l'error."""
    url = db.get_setting(SETTING)
    if not url:
        return ""
    ok, msg = status(mail_error)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, params={"status": "up" if ok else "down", "msg": msg, "ping": ""})
            r.raise_for_status()
            if r.headers.get("content-type", "").startswith("application/json") and not r.json().get("ok", True):
                raise ValueError(r.json().get("msg") or "Kuma no accepta el ping")
        error = ""
    except Exception as e:  # noqa: BLE001 - Kuma caigut no ha de tombar Pregó
        error = str(e) or e.__class__.__name__
        log.warning("No s'ha pogut avisar Uptime Kuma: %s", error)
    db.set_setting("kuma_last", f"{db.now()}|{'up' if ok else 'down'}|{msg}|{error}")
    return error


def last_ping() -> dict | None:
    raw = db.get_setting("kuma_last")
    if not raw:
        return None
    at, state, msg, error = (raw.split("|", 3) + ["", "", ""])[:4]
    return {"at": at, "state": state, "msg": msg, "error": error}


# ------------------------------------------------------------------ butlletins anòmals

ANOMALY_MSG = N_("El butlletí «%(assumpte)s» és estrany: %(total)s fases, %(repetides)s ja publicades abans "
                 "(normalment en porta unes %(mitjana)s). Les repetides no s'han guardat. Revisa'l: %(enllac)s")


def is_anomalous(total: int, repeated: int, usual: float | None) -> bool:
    if total >= 20 and repeated * 2 > total:
        return True
    return bool(usual) and total > 100 and total > 3 * usual


def usual_size(exclude_id: int) -> float | None:
    """Mediana de fases guardades en els últims 20 butlletins del PROP."""
    rows = db.all("SELECT n_items FROM emails WHERE kind = 'prop' AND status = 'ok' AND id != ?"
                  " ORDER BY id DESC LIMIT 20", (exclude_id,))
    return statistics.median(r["n_items"] for r in rows) if len(rows) >= 5 else None


def check_bulletin(email_id: int, subject: str, total: int, repeated: int, alert: bool = True) -> bool:
    usual = usual_size(email_id)
    if not is_anomalous(total, repeated, usual):
        return False
    values = {"assumpte": subject, "total": total, "repetides": repeated,
              "mitjana": round(usual) if usual else "?", "enllac": f"{notify.public_url()}/correos/{email_id}"}
    db.event("aviso", ANOMALY_MSG % values)
    if alert:
        notify.alert_admins(ANOMALY_MSG, **values)
    return True
