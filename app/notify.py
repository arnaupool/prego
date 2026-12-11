"""Avisos: resum diari per Telegram i per correu, i alertes immediates als administradors."""
from __future__ import annotations

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

from . import db, i18n
from .i18n import _, ngettext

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
        raise RuntimeError("No hi ha cap token de Telegram configurat")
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
        raise RuntimeError("El correu d'eixida (SMTP) no està configurat")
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
        "SELECT n.id AS nid, n.reason, n.late, n.filter_id, e.title, e.fase, e.fase_detalle, e.url, e.source,"
        " e.bulletin_date, p.id AS pid, p.kind, p.title AS ptitle, p.organo, p.provincia, p.tipo, p.ambito,"
        " up.status, f.name AS filter_name"
        " FROM notifications n JOIN entries e ON e.id = n.entry_id JOIN processes p ON p.id = e.process_id"
        " LEFT JOIN user_process up ON up.user_id = n.user_id AND up.process_id = p.id"
        " LEFT JOIN filters f ON f.id = n.filter_id"
        " WHERE n.user_id = ? AND n.sent_at IS NULL ORDER BY e.bulletin_date, e.email_id, e.position",
        (user_id,))


def _where(r) -> str:
    return " · ".join(x for x in (r["organo"], r["provincia"]) if x)


def _linked_dogv(r) -> bool:
    """Disposició del DOGV relacionada amb un procés del PROP."""
    return r["source"] == "dogv" and r["kind"] != "dogv"


def _headline(r) -> tuple[str, str]:
    """(títol, text de la disposició): una disposició relacionada es presenta amb el títol del procés."""
    if _linked_dogv(r):
        return r["ptitle"], r["title"]
    return r["title"], ""


def _link_label(r) -> str:
    return "DOGV" if r["source"] == "dogv" else _("Seu")


def _tg_entry(r) -> str:
    late = f" <i>({_('butlletí del %(dia)s', dia=fmt_date(r['bulletin_date']))})</i>" if r["late"] else ""
    title, doc = _headline(r)
    lines = [f"<b>{html.escape(title)}</b>{late}"]
    if _where(r):
        lines.append(html.escape(_where(r)))
    lines.append(f"➡️ {html.escape(r['fase'] or _('Novetat'))}")
    if doc:
        lines.append(f"📰 {html.escape(doc)}")
    links = [f'<a href="{html.escape(r["url"])}">{_link_label(r)}</a>']
    if process_link(r["pid"]):
        links.append(f'<a href="{html.escape(process_link(r["pid"]))}">Pregó</a>')
    lines.append(" · ".join(links))
    return "\n".join(lines)


def candidate_buttons(pid: int) -> list[list[dict]]:
    row = [{"text": "📌 " + _("Seguir"), "callback_data": f"s:{pid}"},
           {"text": "🙈 " + _("Ignorar"), "callback_data": f"i:{pid}"}]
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
        blocks = [f"📌 <b>{_('Novetats dels processos que segueixes')}</b> ({len(updates)})"] + [_tg_entry(r) for r in updates]
        for text in chunks(blocks):
            send_telegram(chat, text)
    if not cands:
        return
    if len(cands) > MAX_CANDIDATE_MSGS:
        blocks = [f"🔎 <b>{_('%(n)s coincidències noves amb els teus filtres', n=len(cands))}</b>"]
        blocks += [_tg_entry(rs[-1]) for rs in cands.values()]
        if public_url():
            blocks.append(_('Tria quins vols seguir en <a href="%(url)s">Pregó</a>.',
                            url=f"{public_url()}/procesos?estado=candidato"))
        for text in chunks(blocks):
            send_telegram(chat, text)
        return
    n = len(cands)
    head = ngettext("%(num)s coincidència nova amb els teus filtres",
                    "%(num)s coincidències noves amb els teus filtres", n)
    send_telegram(chat, f"🔎 <b>{head}</b>")
    for pid, rs in cands.items():
        text = "\n\n".join(_tg_entry(r) for r in rs)
        if rs[0]["filter_name"]:
            text += "\n🏷 " + _("Filtre: %(nom)s", nom=html.escape(rs[0]["filter_name"]))
        following = rs[0]["status"] == "siguiendo"
        send_telegram(chat, text + ("\n✅ " + _("Ja el segueixes") if following else ""),
                      None if following else candidate_buttons(pid))


def _mail_entry(r) -> str:
    late = f' <span style="color:#888">({_("butlletí del %(dia)s", dia=fmt_date(r["bulletin_date"]))})</span>' if r["late"] else ""
    title, doc = _headline(r)
    links = [f'<a href="{html.escape(r["url"])}">{_("Vore-ho en el DOGV") if r["source"] == "dogv" else _("Vore-ho en la seu")}</a>']
    if process_link(r["pid"]):
        label = _("Seguir o ignorar en Pregó") if r["reason"] == "candidato" else _("Vore-ho en Pregó")
        links.append(f'<a href="{html.escape(process_link(r["pid"]))}">{label}</a>')
    where = f'<div style="color:#555">{html.escape(_where(r))}</div>' if _where(r) else ""
    doc_html = f'<div style="color:#555">📰 {html.escape(doc)}</div>' if doc else ""
    return (f'<li style="margin-bottom:12px"><b>{html.escape(title)}</b>{late}{where}'
            f'<div>➡️ {html.escape(r["fase"] or _("Novetat"))}</div>{doc_html}<div>{" · ".join(links)}</div></li>')


def _text_entry(r) -> str:
    title, doc = _headline(r)
    parts = [f"- {title}", f"  {_where(r)}" if _where(r) else "", _("  Fase: %(fase)s", fase=r["fase"] or _("Novetat")),
             f"  {doc}" if doc else "", f"  {r['url']}"]
    return "\n".join(p for p in parts if p)


def send_digest_email(user, rows: list) -> None:
    updates, cands = _group(rows)
    flat_cands = [r for rs in cands.values() for r in rs]
    n = len(updates) + len(cands)
    subject = "Pregó: " + ngettext("%(num)s novetat", "%(num)s novetats", n)
    html_parts, text_parts = [], []
    if updates:
        html_parts.append(f"<h3>📌 {_('Processos que segueixes')} ({len(updates)})</h3><ul>"
                          + "".join(_mail_entry(r) for r in updates) + "</ul>")
        text_parts.append(_("Processos que segueixes").upper() + "\n" + "\n".join(_text_entry(r) for r in updates))
    if flat_cands:
        html_parts.append(f"<h3>🔎 {_('Encaixen amb els teus filtres')} ({len(cands)})</h3><ul>"
                          + "".join(_mail_entry(r) for r in flat_cands) + "</ul>")
        text_parts.append(_("Encaixen amb els teus filtres").upper() + "\n" + "\n".join(_text_entry(r) for r in flat_cands))
    foot = f'<p style="color:#888;font-size:12px">Pregó · <a href="{public_url()}/ajustes?tab=avisos">{_('Configuració dels avisos')}</a></p>' \
        if public_url() else '<p style="color:#888;font-size:12px">Pregó</p>'
    body = ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;max-width:700px">'
            + "".join(html_parts) + foot + "</div>")
    send_email(user["email"], subject, "\n\n".join(text_parts), body)


def send_digest(user) -> str:
    """Envia el que hi ha pendent pels canals actius, en l'idioma de la persona. Torna un text per a la web."""
    with i18n.using(user["lang"]):
        return _send_digest(user)


def _send_digest(user) -> str:
    rows = pending(user["id"])
    rows = [r for r in rows if not (r["reason"] == "candidato" and r["status"] == "ignorado")]
    ids = [r["nid"] for r in pending(user["id"])]
    if not ids:
        return _("no hi ha res pendent")
    sent, errors = [], []
    if not rows:  # solo quedaban candidatos ya ignorados
        _mark_sent(ids)
        return _("no hi ha res pendent")
    if user["notify_telegram"] and user["tg_chat_id"]:
        try:
            send_digest_telegram(user, rows)
            sent.append("Telegram")
        except Exception as e:  # noqa: BLE001
            errors.append(f"Telegram: {e}")
    if user["notify_email"] and user["email"]:
        try:
            send_digest_email(user, rows)
            sent.append(_("correu"))
        except Exception as e:  # noqa: BLE001
            errors.append(_("correu: %(error)s", error=e))
    if sent:
        _mark_sent(ids)
    for err in errors:
        db.event("error", f"Resum de {user['username']} — {err}")
    if sent:
        db.event("info", f"Resum enviat a {user['username']} ({', '.join(sent)}): {len(rows)} novetats")
        return _("enviat per %(canals)s", canals=", ".join(sent))
    return _("sense cap canal disponible") if not errors else _("no s'ha pogut enviar")


def _mark_sent(ids: list[int]) -> None:
    with db.tx() as c:
        c.executemany("UPDATE notifications SET sent_at = ? WHERE id = ?", [(db.now(), i) for i in ids])


# ------------------------------------------------------------------ alertas y pruebas

def alert_admins(message: str, **variables) -> None:
    """message: text en valencià amb %(variables)s. Cada administrador el rep en el seu idioma; una variable
    que siga una funció es crida dins de l'idioma de qui la rep (per a llistes amb parts traduïbles)."""
    for u in db.all("SELECT * FROM users WHERE is_admin = 1"):
        try:
            with i18n.using(u["lang"]):
                text = _(message, **{k: (v() if callable(v) else v) for k, v in variables.items()})
                if u["notify_telegram"] and u["tg_chat_id"]:
                    send_telegram(u["tg_chat_id"], "⚠️ <b>Pregó</b>\n" + html.escape(text))
                if u["notify_email"] and u["email"]:
                    send_email(u["email"], _("Pregó: avís del sistema"), text,
                               f"<p>⚠️ {html.escape(text)}</p>")
        except Exception as e:  # noqa: BLE001
            log.warning("No s'ha pogut avisar %s: %s", u["username"], e)


def send_test(user) -> list[str]:
    with i18n.using(user["lang"]):
        return _send_test(user)


def _send_test(user) -> list[str]:
    results = []
    if user["tg_chat_id"]:
        try:
            send_telegram(user["tg_chat_id"], "✅ " + _("Prova de Pregó: els avisos per Telegram funcionen."))
            results.append(_("Telegram: enviat"))
        except Exception as e:  # noqa: BLE001
            results.append(f"Telegram: {e}")
    else:
        results.append(_("Telegram: no està connectat (Configuració → Avisos)"))
    if user["email"]:
        try:
            send_email(user["email"], _("Pregó: prova"), _("Els avisos per correu funcionen."),
                       "<p>✅ " + _("Els avisos per correu de Pregó funcionen.") + "</p>")
            results.append(_("Correu: enviat"))
        except Exception as e:  # noqa: BLE001
            results.append(_("Correu: %(error)s", error=e))
    else:
        results.append(_("Correu: sense adreça"))
    return results
