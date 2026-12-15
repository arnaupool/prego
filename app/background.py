"""Tareas de fondo: comprobación del buzón, resúmenes diarios y bot de Telegram (long polling)."""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime

import httpx

from . import db, i18n, imap_client, notify, tracking, vigilancia
from .i18n import _
from .config import TZ

log = logging.getLogger("prego.background")
_check_now = asyncio.Event()


def request_check() -> None:
    """La web pide una comprobación del buzón inmediata."""
    _check_now.set()


async def check_mail() -> dict | None:
    if not imap_client.configured():
        return None
    try:
        summary = await asyncio.to_thread(imap_client.fetch_new)
        db.set_setting("imap_last_error", "")
        if summary["leidos"]:
            log.info("Buzón: %s", summary)
        await vigilancia.ping()
        return summary
    except Exception as e:  # noqa: BLE001
        msg = f"No s'ha pogut llegir la bústia: {e}"
        log.warning(msg)
        if db.get_setting("imap_last_error") != str(e):  # no repetir el mismo error cada media hora
            db.event("error", msg)
        db.set_setting("imap_last_error", str(e))
        await vigilancia.ping(str(e))
        return None


async def mail_loop() -> None:
    await asyncio.sleep(5)
    while True:
        await check_mail()
        minutes = max(5, int(imap_client.setting("poll_minutes") or 30))
        try:
            await asyncio.wait_for(_check_now.wait(), timeout=minutes * 60)
        except asyncio.TimeoutError:
            pass
        _check_now.clear()


async def digest_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_due_digests)
        except Exception:  # noqa: BLE001
            log.exception("Error en los resúmenes")
        await asyncio.sleep(60)


def run_due_digests() -> None:
    now = datetime.now(TZ)
    today, hhmm = now.date().isoformat(), now.strftime("%H:%M")
    for u in db.all("SELECT * FROM users WHERE (last_digest_date IS NULL OR last_digest_date < ?)"
                    " AND digest_time <= ?", (today, hhmm)):
        if not db.one("SELECT 1 FROM notifications WHERE user_id = ? AND sent_at IS NULL LIMIT 1", (u["id"],)):
            continue  # sin nada pendiente no se gasta el envío del día: lo que llegue después sale enseguida
        if not ((u["notify_telegram"] and u["tg_chat_id"]) or (u["notify_email"] and u["email"])):
            continue
        notify.send_digest(u)
        db.run("UPDATE users SET last_digest_date = ? WHERE id = ?", (today, u["id"]))


# ------------------------------------------------------------------ bot de Telegram

async def telegram_loop() -> None:
    offset = 0
    token_in_use = ""
    async with httpx.AsyncClient(timeout=70) as client:
        while True:
            token = db.get_setting("telegram_token")
            if not token:
                await asyncio.sleep(30)
                continue
            base = f"https://api.telegram.org/bot{token}"
            try:
                if token != token_in_use:
                    me = (await client.get(f"{base}/getMe")).json()
                    if not me.get("ok"):
                        raise RuntimeError(me.get("description", "token no vàlid"))
                    db.set_setting("telegram_bot_username", me["result"].get("username", ""))
                    await client.post(f"{base}/deleteWebhook")
                    token_in_use, offset = token, 0
                    db.set_setting("telegram_error", "")
                r = await client.post(f"{base}/getUpdates", json={
                    "offset": offset, "timeout": 50, "allowed_updates": ["message", "callback_query"]})
                data = r.json()
                if not data.get("ok"):
                    raise RuntimeError(data.get("description", r.status_code))
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    try:
                        await asyncio.to_thread(handle_update, upd)
                    except Exception:  # noqa: BLE001
                        log.exception("Error atendiendo un mensaje de Telegram")
            except (httpx.TimeoutException, httpx.TransportError):
                await asyncio.sleep(5)
            except Exception as e:  # noqa: BLE001
                log.warning("Bot de Telegram: %s", e)
                if db.get_setting("telegram_error") != str(e):
                    db.event("error", f"Bot de Telegram: {e}")
                db.set_setting("telegram_error", str(e))
                token_in_use = ""
                await asyncio.sleep(60)


def handle_update(upd: dict) -> None:
    """Respon en l'idioma de la persona connectada o, si no n'hi ha, en el del seu Telegram."""
    src = upd.get("message") or upd.get("callback_query") or {}
    chat = (src.get("chat") or (src.get("message") or {}).get("chat") or {})
    user = db.one("SELECT lang FROM users WHERE tg_chat_id = ?", (str(chat.get("id", "")),)) if chat else None
    lang = user["lang"] if user else i18n.from_accept_language((src.get("from") or {}).get("language_code"))
    with i18n.using(lang):
        _handle_update(upd)


def _handle_update(upd: dict) -> None:
    if "message" in upd:
        msg = upd["message"]
        chat_id = str(msg["chat"]["id"])
        text = (msg.get("text") or "").strip()
        if text.startswith("/start"):
            code = text[6:].strip()
            user = db.one("SELECT * FROM users WHERE tg_link_code = ?", (code,)) if code else None
            if user:
                name = msg["chat"].get("username") or msg["chat"].get("first_name") or chat_id
                db.run("UPDATE users SET tg_chat_id = NULL, notify_telegram = 0 WHERE tg_chat_id = ?", (chat_id,))
                db.run("UPDATE users SET tg_chat_id = ?, tg_name = ?, tg_link_code = NULL, notify_telegram = 1"
                       " WHERE id = ?", (chat_id, name, user["id"]))
                with i18n.using(user["lang"]):
                    notify.send_telegram(chat_id, "✅ " + _("Connectat amb l'usuari <b>%(nom)s</b> de Pregó. Ací rebràs "
                                                         "els teus resums.", nom=html.escape(user["username"])))
                return
        user = db.one("SELECT * FROM users WHERE tg_chat_id = ?", (chat_id,))
        if user:
            notify.send_telegram(chat_id, _("Ací t'arriben els resums de Pregó. Els filtres i els processos es "
                                            "gestionen en la web."))
        else:
            notify.send_telegram(chat_id, _("Este xat no està connectat. Entra en Pregó → Configuració → Avisos "
                                            "i prem «Connectar el meu Telegram»."))
        return
    cb = upd.get("callback_query")
    if not cb:
        return
    chat_id = str(cb["message"]["chat"]["id"]) if cb.get("message") else ""
    user = db.one("SELECT * FROM users WHERE tg_chat_id = ?", (chat_id,))
    data = cb.get("data") or ""
    answer = _("No reconec este xat")
    if user and ":" in data:
        action, _sep, pid = data.partition(":")
        proc = db.one("SELECT * FROM processes WHERE id = ?", (int(pid),)) if pid.isdigit() else None
        if proc:
            status = {"s": "siguiendo", "i": "ignorado", "u": None}.get(action, "x")
            if status != "x":
                tracking.set_status(user["id"], proc["id"], status)
                answer = {"siguiendo": "📌 " + _("El segueixes"), "ignorado": "🙈 " + _("Ignorat"),
                          None: _("S'ha llevat la marca")}[status]
                buttons = ([[{"text": "↩️ " + _("Desfer"), "callback_data": f"u:{proc['id']}"}]] if status
                           else notify.candidate_buttons(proc["id"]))
                try:
                    notify.telegram_api("editMessageReplyMarkup", {
                        "chat_id": chat_id, "message_id": cb["message"]["message_id"],
                        "reply_markup": {"inline_keyboard": buttons}})
                except Exception:  # noqa: BLE001
                    pass
    notify.telegram_api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": answer})
