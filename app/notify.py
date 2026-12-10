"""Avisos: resumen diario por Telegram y por correo, y alertas inmediatas a los administradores."""
from __future__ import annotations

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

from . import db

log = logging.getLogger("prego.notify")
TG_LIMIT = 3900          # Telegram corta en 4096 caracteres
MAX_CANDIDATE_MSGS = 10  # a partir de aquí, los candidatos van en un único mensaje

SMTP_DEFAULTS = {"smtp_host": "smtp.gmail.com", "smtp_port": "465"}


# ------------------------------------------------------------------ utilidades

def public_url() -> str:
    return db.get_setting("public_url").rstrip("/")


def process_link(pid: int) -> str:
    base = public_url()
    return f"{base}/procesos/{pid}" if base else ""


def fmt_date(iso: str | None) -> str:
    if not iso:
        return "—"
    y, m, d = iso[:10].split("-")
    return f"{d}/{m}/{y}"


def smtp_setting(key: str) -> str:
    value = db.get_setting(key, SMTP_DEFAULTS.get(key, ""))
    if not value and key in ("smtp_user", "smtp_password"):
        value = db.get_setting(key.replace("smtp", "imap"))  # por defecto, la misma cuenta del buzón
    return value


# ------------------------------------------------------------------ canales

def telegram_api(method: str, payload: dict, token: str | None = None) -> dict:
    token = token or db.get_setting("telegram_token")
    if not token:
        raise RuntimeError("No hay token de Telegram configurado")
    r = httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram: {data.get('description', r.status_code)}")
    return data.get("result") or {}


def send_telegram(chat_id: str, text: str, buttons: list[list[dict]] | None = None) -> None:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    telegram_api("sendMessage", payload)


def smtp_configured() -> bool:
    return bool(smtp_setting("smtp_host") and smtp_setting("smtp_user") and smtp_setting("smtp_password"))


def send_email(to: str, subject: str, text: str, html_body: str) -> None:
    if not smtp_configured():
        raise RuntimeError("El correo saliente (SMTP) no está configurado")
    sender = smtp_setting("smtp_user")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Pregó", sender))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    host, port = smtp_setting("smtp_host"), int(smtp_setting("smtp_port") or 465)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=60) as s:
            s.login(sender, smtp_setting("smtp_password"))
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=60) as s:
            s.starttls(context=ctx)
            s.login(sender, smtp_setting("smtp_password"))
            s.send_message(msg)


def chunks(blocks: list[str], limit: int = TG_LIMIT) -> list[str]:
    out, cur = [], ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > limit:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ resumen diario

def pending(user_id: int) -> list:
    return db.all(
        "SELECT n.id AS nid, n.reason, n.late, n.filter_id, e.title, e.fase, e.fase_detalle, e.url,"
        " e.bulletin_date, p.id AS pid, p.kind, p.organo, p.provincia, p.tipo, p.ambito,"
        " up.status, f.name AS filter_name"
        " FROM notifications n JOIN entries e ON e.id = n.entry_id JOIN processes p ON p.id = e.process_id"
        " LEFT JOIN user_process up ON up.user_id = n.user_id AND up.process_id = p.id"
        " LEFT JOIN filters f ON f.id = n.filter_id"
        " WHERE n.user_id = ? AND n.sent_at IS NULL ORDER BY e.bulletin_date, e.email_id, e.position",
        (user_id,))


def _where(r) -> str:
    return " · ".join(x for x in (r["organo"], r["provincia"]) if x)


def _tg_entry(r) -> str:
    late = f" <i>(boletín del {fmt_date(r['bulletin_date'])})</i>" if r["late"] else ""
    lines = [f"<b>{html.escape(r['title'])}</b>{late}"]
    if _where(r):
        lines.append(html.escape(_where(r)))
    lines.append(f"➡️ {html.escape(r['fase'] or 'Novedad')}")
    links = [f'<a href="{html.escape(r["url"])}">Sede</a>']
    if process_link(r["pid"]):
        links.append(f'<a href="{html.escape(process_link(r["pid"]))}">Pregó</a>')
    lines.append(" · ".join(links))
    return "\n".join(lines)


def candidate_buttons(pid: int) -> list[list[dict]]:
    row = [{"text": "⭐ Seguir", "callback_data": f"s:{pid}"}, {"text": "🙈 Ignorar", "callback_data": f"i:{pid}"}]
    return [row]


def _group(rows: list) -> tuple[list, dict[int, list]]:
    updates = [r for r in rows if r["reason"] == "seguimiento"]
    cands: dict[int, list] = {}
    for r in rows:
        if r["reason"] == "candidato" and r["status"] != "ignorado":
            cands.setdefault(r["pid"], []).append(r)
    return updates, cands


def send_digest_telegram(user, rows: list) -> None:
    updates, cands = _group(rows)
    chat = user["tg_chat_id"]
    if updates:
        blocks = [f"📌 <b>Novedades de procesos que sigues</b> ({len(updates)})"] + [_tg_entry(r) for r in updates]
        for text in chunks(blocks):
            send_telegram(chat, text)
    if not cands:
        return
    if len(cands) > MAX_CANDIDATE_MSGS:
        blocks = [f"🔎 <b>{len(cands)} procesos nuevos encajan con tus filtros</b>"]
        blocks += [_tg_entry(rs[-1]) for rs in cands.values()]
        if public_url():
            blocks.append(f'Elige cuáles seguir en <a href="{public_url()}/procesos?estado=candidato">Pregó</a>.')
        for text in chunks(blocks):
            send_telegram(chat, text)
        return
    n = len(cands)
    s = "s" if n > 1 else ""
    send_telegram(chat, f"🔎 <b>{n} proceso{s} nuevo{s} encaja{'n' if n > 1 else ''} con tus filtros</b>")
    for pid, rs in cands.items():
        text = "\n\n".join(_tg_entry(r) for r in rs)
        if rs[0]["filter_name"]:
            text += f"\n🏷 Filtro: {html.escape(rs[0]['filter_name'])}"
        following = rs[0]["status"] == "siguiendo"
        send_telegram(chat, text + ("\n✅ Ya lo sigues" if following else ""),
                      None if following else candidate_buttons(pid))


def _mail_entry(r) -> str:
    late = f' <span style="color:#888">(boletín del {fmt_date(r["bulletin_date"])})</span>' if r["late"] else ""
    links = [f'<a href="{html.escape(r["url"])}">Ver en la sede</a>']
    if process_link(r["pid"]):
        label = "Seguir o ignorar en Pregó" if r["reason"] == "candidato" else "Ver en Pregó"
        links.append(f'<a href="{html.escape(process_link(r["pid"]))}">{label}</a>')
    where = f'<div style="color:#555">{html.escape(_where(r))}</div>' if _where(r) else ""
    return (f'<li style="margin-bottom:12px"><b>{html.escape(r["title"])}</b>{late}{where}'
            f'<div>➡️ {html.escape(r["fase"] or "Novedad")}</div><div>{" · ".join(links)}</div></li>')


def _text_entry(r) -> str:
    parts = [f"- {r['title']}", f"  {_where(r)}" if _where(r) else "", f"  Fase: {r['fase'] or 'Novedad'}",
             f"  {r['url']}"]
    return "\n".join(p for p in parts if p)


def send_digest_email(user, rows: list) -> None:
    updates, cands = _group(rows)
    flat_cands = [r for rs in cands.values() for r in rs]
    n = len(updates) + len(cands)
    subject = f"Pregó: {n} novedad{'es' if n != 1 else ''}"
    html_parts, text_parts = [], []
    if updates:
        html_parts.append(f"<h3>📌 Procesos que sigues ({len(updates)})</h3><ul>"
                          + "".join(_mail_entry(r) for r in updates) + "</ul>")
        text_parts.append("PROCESOS QUE SIGUES\n" + "\n".join(_text_entry(r) for r in updates))
    if flat_cands:
        html_parts.append(f"<h3>🔎 Encajan con tus filtros ({len(cands)})</h3><ul>"
                          + "".join(_mail_entry(r) for r in flat_cands) + "</ul>")
        text_parts.append("ENCAJAN CON TUS FILTROS\n" + "\n".join(_text_entry(r) for r in flat_cands))
    foot = f'<p style="color:#888;font-size:12px">Pregó · <a href="{public_url()}/ajustes">Ajustes de avisos</a></p>' \
        if public_url() else '<p style="color:#888;font-size:12px">Pregó</p>'
    body = ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;max-width:700px">'
            + "".join(html_parts) + foot + "</div>")
    send_email(user["email"], subject, "\n\n".join(text_parts), body)


def send_digest(user) -> str:
    """Envía lo pendiente por los canales activos. Devuelve un texto para los registros."""
    rows = pending(user["id"])
    rows = [r for r in rows if not (r["reason"] == "candidato" and r["status"] == "ignorado")]
    ids = [r["nid"] for r in pending(user["id"])]
    if not ids:
        return "nada pendiente"
    sent, errors = [], []
    if not rows:  # solo quedaban candidatos ya ignorados
        _mark_sent(ids)
        return "nada pendiente"
    if user["notify_telegram"] and user["tg_chat_id"]:
        try:
            send_digest_telegram(user, rows)
            sent.append("Telegram")
        except Exception as e:  # noqa: BLE001
            errors.append(f"Telegram: {e}")
    if user["notify_email"] and user["email"]:
        try:
            send_digest_email(user, rows)
            sent.append("correo")
        except Exception as e:  # noqa: BLE001
            errors.append(f"correo: {e}")
    if sent:
        _mark_sent(ids)
    for err in errors:
        db.event("error", f"Resumen de {user['username']} — {err}")
    if sent:
        db.event("info", f"Resumen enviado a {user['username']} ({', '.join(sent)}): {len(rows)} novedades")
        return "enviado por " + ", ".join(sent)
    return "sin canal disponible" if not errors else "fallo al enviar"


def _mark_sent(ids: list[int]) -> None:
    with db.tx() as c:
        c.executemany("UPDATE notifications SET sent_at = ? WHERE id = ?", [(db.now(), i) for i in ids])


# ------------------------------------------------------------------ alertas y pruebas

def alert_admins(message: str) -> None:
    for u in db.all("SELECT * FROM users WHERE is_admin = 1"):
        try:
            if u["notify_telegram"] and u["tg_chat_id"]:
                send_telegram(u["tg_chat_id"], "⚠️ <b>Pregó</b>\n" + html.escape(message))
            if u["notify_email"] and u["email"]:
                send_email(u["email"], "Pregó: aviso del sistema", message,
                           f"<p>⚠️ {html.escape(message)}</p>")
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo avisar a %s: %s", u["username"], e)


def send_test(user) -> list[str]:
    results = []
    if user["tg_chat_id"]:
        try:
            send_telegram(user["tg_chat_id"], "✅ Prueba de Pregó: los avisos por Telegram funcionan.")
            results.append("Telegram: enviado")
        except Exception as e:  # noqa: BLE001
            results.append(f"Telegram: {e}")
    else:
        results.append("Telegram: sin vincular")
    if user["email"]:
        try:
            send_email(user["email"], "Pregó: prueba", "Los avisos por correo funcionan.",
                       "<p>✅ Los avisos por correo de Pregó funcionan.</p>")
            results.append("Correo: enviado")
        except Exception as e:  # noqa: BLE001
            results.append(f"Correo: {e}")
    else:
        results.append("Correo: sin dirección")
    return results
