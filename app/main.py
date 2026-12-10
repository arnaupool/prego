"""Pregó: web (FastAPI + Jinja + htmx) y arranque de las tareas de fondo."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, background, db, filters, imap_client, ingest, notify, tracking
from .config import BACKGROUND, COMMIT, EMAILS_DIR, VERSION
from .parser import parse_eml

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # registraría las URL con el token del bot
log = logging.getLogger("prego")
HERE = Path(__file__).parent
PER_PAGE = 50


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    auth.bootstrap_admin()
    log.info("Pregó %s", VERSION)
    tasks = []
    if BACKGROUND:
        tasks = [asyncio.create_task(background.mail_loop()), asyncio.create_task(background.digest_loop()),
                 asyncio.create_task(background.telegram_loop())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Pregó", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["fecha"] = notify.fmt_date
templates.env.globals.update(version=VERSION, commit=COMMIT[:7], labels=tracking.LABELS)


def fmt_dt(iso: str | None) -> str:
    if not iso:
        return "—"
    return f"{notify.fmt_date(iso[:10])} {iso[11:16]}"


templates.env.filters["fechahora"] = fmt_dt

PUBLIC = {"/login", "/static/style.css", "/static/icon.svg", "/manifest.webmanifest"}


# ------------------------------------------------------------------ sesión y protección

@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if request.method == "POST":
        # Protección CSRF: un formulario de otra web no puede publicar aquí
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return Response("Origen no permitido", status_code=403)
    user = auth.user_from_session(request.cookies.get(auth.COOKIE))
    request.state.user = user
    if user is None and path not in PUBLIC and not path.startswith("/static/"):
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)
    return await call_next(request)


def page(request: Request, name: str, nav: str = "", **ctx):
    ctx.update(request=request, user=request.state.user, nav=nav,
               ok=request.query_params.get("ok"), err=request.query_params.get("err"))
    return templates.TemplateResponse(request, name, ctx)


def back(url: str, ok: str = "", err: str = "") -> RedirectResponse:
    url, _, anchor = url.partition("#")
    sep = "&" if "?" in url else "?"
    if ok:
        url += f"{sep}ok={quote(ok)}"
    elif err:
        url += f"{sep}err={quote(err)}"
    return RedirectResponse(url + (f"#{anchor}" if anchor else ""), status_code=303)


def require_admin(request: Request):
    if not request.state.user["is_admin"]:
        raise HTTPException(403, "Solo para administradores")


def safe_next(value: str | None) -> str:
    return value if value and value.startswith("/") and not value.startswith("//") else "/"


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    no_users = db.one("SELECT 1 FROM users LIMIT 1") is None
    return page(request, "login.html", next=safe_next(next), no_users=no_users)


@app.post("/login")
async def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    user = auth.authenticate(username, password)
    if not user:
        await asyncio.sleep(1)
        return back(f"/login?next={quote(safe_next(next))}", err="Usuario o contraseña incorrectos")
    resp = RedirectResponse(safe_next(next), status_code=303)
    resp.set_cookie(auth.COOKIE, auth.make_session(user), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.post("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/manifest.webmanifest")
async def manifest():
    return {"name": "Pregó", "short_name": "Pregó", "start_url": "/", "display": "standalone",
            "background_color": "#ffffff", "theme_color": "#0f766e",
            "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}


# ------------------------------------------------------------------ utilidades de datos

def user_rules(uid: int, only_active: bool = True) -> list[tuple]:
    sql = "SELECT * FROM filters WHERE user_id = ?" + (" AND active = 1" if only_active else "") + " ORDER BY name"
    return [(f, filters.load(f["rule"])) for f in db.all(sql, (uid,))]


def matching_filters(rules: list[tuple], item) -> list[str]:
    it = ingest.item_for_filter(item)
    return [f["name"] for f, rule in rules if filters.matches(rule, it)]


def distinct_values() -> dict[str, list[str]]:
    out = {}
    for col in ("ambito", "tipo", "provincia"):
        out[col] = [r[col] for r in db.all(f"SELECT DISTINCT {col} FROM processes WHERE {col} != '' ORDER BY {col}")]
    return out


# ------------------------------------------------------------------ inicio

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    uid = request.state.user["id"]
    last = db.one("SELECT * FROM emails ORDER BY bulletin_date DESC, id DESC LIMIT 1")
    rules = user_rules(uid)
    items = []
    if last:
        rows = db.all(
            "SELECT e.*, p.kind, p.organo, p.ambito, p.tipo, p.provincia, p.bloque, p.id AS pid, up.status"
            " FROM entries e JOIN processes p ON p.id = e.process_id"
            " LEFT JOIN user_process up ON up.process_id = p.id AND up.user_id = ?"
            " WHERE e.email_id = ? ORDER BY e.position", (uid, last["id"]))
        items = [(r, matching_filters(rules, r)) for r in rows]
    followed = db.all(
        "SELECT e.*, p.title AS ptitle, p.organo, p.id AS pid FROM entries e JOIN processes p ON p.id = e.process_id"
        " JOIN user_process up ON up.process_id = p.id AND up.user_id = ? AND up.status = 'siguiendo'"
        " ORDER BY e.bulletin_date DESC, e.position LIMIT 15", (uid,))
    counts = {r["status"]: r["n"] for r in db.all(
        "SELECT status, COUNT(*) AS n FROM user_process WHERE user_id = ? GROUP BY status", (uid,))}
    pend = db.one("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND sent_at IS NULL", (uid,))["n"]
    return page(request, "inicio.html", "inicio", last=last, items=items, followed=followed, counts=counts,
                pending=pend, has_filters=bool(rules), imap_ok=imap_client.configured())


# ------------------------------------------------------------------ procesos

@app.get("/procesos", response_class=HTMLResponse)
async def processes(request: Request, estado: str = "siguiendo", q: str = "", tipo: str = "", p: int = 1):
    uid = request.state.user["id"]
    where, params = [], [uid]
    if estado in tracking.STATUSES:
        where.append("up.status = ?")
        params.append(estado)
    elif estado == "sin":
        where.append("up.status IS NULL")
    if tipo in ("emp", "proc"):
        where.append("p.kind = ?")
        params.append(tipo)
    sql = ("SELECT p.*, up.status FROM processes p LEFT JOIN user_process up ON up.process_id = p.id"
           " AND up.user_id = ?" + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY p.last_date DESC, p.id DESC")
    rows = db.all(sql, params)
    if q.strip():
        words = filters.norm(q).split()
        rows = [r for r in rows if all(w in filters.norm(f"{r['title']} {r['organo']} {r['ext_id']} "
                                                        f"{r['provincia']}") for w in words)]
    total = len(rows)
    pages = max(1, math.ceil(total / PER_PAGE))
    p = min(max(1, p), pages)
    counts = {r["status"]: r["n"] for r in db.all(
        "SELECT status, COUNT(*) AS n FROM user_process WHERE user_id = ? GROUP BY status", (uid,))}
    counts["todos"] = db.one("SELECT COUNT(*) AS n FROM processes")["n"]
    return page(request, "procesos.html", "procesos", rows=rows[(p - 1) * PER_PAGE:p * PER_PAGE], total=total,
                estado=estado, q=q, tipo=tipo, p=p, pages=pages, counts=counts)


@app.get("/procesos/{pid}", response_class=HTMLResponse)
async def process_detail(request: Request, pid: int):
    uid = request.state.user["id"]
    proc = db.one("SELECT * FROM processes WHERE id = ?", (pid,))
    if not proc:
        raise HTTPException(404, "No existe ese proceso")
    entries = db.all(
        "SELECT e.*, m.subject, m.id AS mid FROM entries e JOIN emails m ON m.id = e.email_id"
        " WHERE e.process_id = ? ORDER BY e.bulletin_date DESC, e.email_id DESC, e.position DESC", (pid,))
    up = db.one("SELECT * FROM user_process WHERE user_id = ? AND process_id = ?", (uid, pid))
    via = db.one("SELECT name FROM filters WHERE id = ?", (up["filter_id"],)) if up and up["filter_id"] else None
    item = dict(proc)
    item["fase"] = proc["last_fase"]
    return page(request, "proceso.html", "procesos", proc=proc, entries=entries, up=up, via=via,
                matches=matching_filters(user_rules(uid), item))


@app.post("/procesos/{pid}/estado", response_class=HTMLResponse)
async def process_status(request: Request, pid: int, estado: str = Form(...), compact: str = Form("")):
    uid = request.state.user["id"]
    if not db.one("SELECT 1 FROM processes WHERE id = ?", (pid,)):
        raise HTTPException(404)
    tracking.set_status(uid, pid, estado if estado in tracking.STATUSES else None)
    if request.headers.get("hx-request"):
        return templates.TemplateResponse(request, "_status.html", {
            "pid": pid, "status": tracking.get_status(uid, pid), "compact": bool(compact)})
    return back(request.headers.get("referer") or f"/procesos/{pid}")


# ------------------------------------------------------------------ correos

@app.get("/correos", response_class=HTMLResponse)
async def emails(request: Request, p: int = 1):
    uid = request.state.user["id"]
    total = db.one("SELECT COUNT(*) AS n FROM emails")["n"]
    pages = max(1, math.ceil(total / PER_PAGE))
    p = min(max(1, p), pages)
    rows = db.all("SELECT * FROM emails ORDER BY bulletin_date DESC, id DESC LIMIT ? OFFSET ?",
                  (PER_PAGE, (p - 1) * PER_PAGE))
    mine = {r["email_id"]: r["n"] for r in db.all(
        "SELECT e.email_id, COUNT(*) AS n FROM entries e JOIN user_process up ON up.process_id = e.process_id"
        " AND up.user_id = ? AND up.status IN ('siguiendo', 'candidato') GROUP BY e.email_id", (uid,))}
    return page(request, "correos.html", "correos", rows=rows, mine=mine, p=p, pages=pages, total=total)


@app.get("/correos/{eid}", response_class=HTMLResponse)
async def email_detail(request: Request, eid: int):
    uid = request.state.user["id"]
    mail = db.one("SELECT * FROM emails WHERE id = ?", (eid,))
    if not mail:
        raise HTTPException(404, "No existe ese correo")
    rules = user_rules(uid)
    rows = db.all(
        "SELECT e.*, p.kind, p.organo, p.ambito, p.tipo, p.provincia, p.bloque, p.id AS pid, up.status"
        " FROM entries e JOIN processes p ON p.id = e.process_id"
        " LEFT JOIN user_process up ON up.process_id = p.id AND up.user_id = ?"
        " WHERE e.email_id = ? ORDER BY e.position", (uid, eid))
    return page(request, "correo.html", "correos", mail=mail, items=[(r, matching_filters(rules, r)) for r in rows])


def _mail_file(eid: int) -> Path:
    mail = db.one("SELECT raw_file FROM emails WHERE id = ?", (eid,))
    path = EMAILS_DIR / mail["raw_file"] if mail else None
    if not path or not path.exists():
        raise HTTPException(404, "No se encuentra el archivo del correo")
    return path


@app.get("/correos/{eid}/original")
async def email_original(eid: int):
    html = parse_eml(_mail_file(eid).read_bytes()).html
    # Se muestra dentro de un iframe aislado: sin scripts ni acceso a la sesión
    return HTMLResponse(html, headers={"Content-Security-Policy": "sandbox allow-popups allow-popups-to-escape-sandbox",
                                       "X-Frame-Options": "SAMEORIGIN"})


@app.get("/correos/{eid}/eml")
async def email_download(eid: int):
    path = _mail_file(eid)
    return FileResponse(path, media_type="message/rfc822", filename=path.name)


# ------------------------------------------------------------------ filtros

FILTER_FIELDS = ("terms", "exclude", "organo", "fase")


def _rule_from_form(form) -> dict:
    raw = {k: form.get(k, "") for k in FILTER_FIELDS}
    raw["kinds"] = form.getlist("kinds")
    for k in ("ambitos", "tipos", "provincias"):
        raw[k] = form.getlist(k)
    return filters.clean_rule(raw)


@app.get("/filtros", response_class=HTMLResponse)
async def filter_list(request: Request):
    uid = request.state.user["id"]
    rows = [(f, filters.describe(rule)) for f, rule in user_rules(uid, only_active=False)]
    return page(request, "filtros.html", "filtros", rows=rows)


@app.get("/filtros/nuevo", response_class=HTMLResponse)
async def filter_new(request: Request):
    return await filter_form(request, None)


@app.get("/filtros/{fid}", response_class=HTMLResponse)
async def filter_form(request: Request, fid: int | None = None):
    f, rule = None, filters.clean_rule({})
    if fid is not None:
        f = db.one("SELECT * FROM filters WHERE id = ? AND user_id = ?", (fid, request.state.user["id"]))
        if not f:
            raise HTTPException(404)
        rule = filters.load(f["rule"])
    return page(request, "filtro_form.html", "filtros", f=f, rule=rule, values=distinct_values())


@app.post("/filtros/guardar")
async def filter_save(request: Request):
    uid = request.state.user["id"]
    form = await request.form()
    rule = _rule_from_form(form)
    name = str(form.get("name", "")).strip() or "Filtro sin nombre"
    fid = str(form.get("id", ""))
    if filters.is_empty(rule):
        return back(f"/filtros/{fid}" if fid else "/filtros/nuevo", err="Pon al menos un criterio (palabras, ámbito…)")
    if fid.isdigit() and db.one("SELECT 1 FROM filters WHERE id = ? AND user_id = ?", (int(fid), uid)):
        db.run("UPDATE filters SET name = ?, rule = ? WHERE id = ?", (name, json.dumps(rule, ensure_ascii=False), int(fid)))
    else:
        db.run("INSERT INTO filters(user_id, name, rule, created_at) VALUES(?,?,?,?)",
               (uid, name, json.dumps(rule, ensure_ascii=False), db.now()))
    return back("/filtros", ok=f"Filtro «{name}» guardado")


@app.post("/filtros/{fid}/activar")
async def filter_toggle(request: Request, fid: int):
    db.run("UPDATE filters SET active = 1 - active WHERE id = ? AND user_id = ?", (fid, request.state.user["id"]))
    return back("/filtros")


@app.post("/filtros/{fid}/borrar")
async def filter_delete(request: Request, fid: int):
    db.run("DELETE FROM filters WHERE id = ? AND user_id = ?", (fid, request.state.user["id"]))
    return back("/filtros", ok="Filtro borrado")


@app.post("/filtros/vista-previa", response_class=HTMLResponse)
async def filter_preview(request: Request):
    uid = request.state.user["id"]
    rule = _rule_from_form(await request.form())
    hits = []
    if not filters.is_empty(rule):
        rows = db.all(
            "SELECT p.*, p.last_fase AS fase, up.status FROM processes p LEFT JOIN user_process up"
            " ON up.process_id = p.id AND up.user_id = ? ORDER BY p.last_date DESC, p.id DESC", (uid,))
        hits = [r for r in rows if filters.matches(rule, ingest.item_for_filter(r))]
    return templates.TemplateResponse(request, "_preview.html", {
        "hits": hits[:100], "total": len(hits), "empty": filters.is_empty(rule),
        "n_processes": db.one("SELECT COUNT(*) AS n FROM processes")["n"]})


# ------------------------------------------------------------------ ajustes personales

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@app.get("/ajustes", response_class=HTMLResponse)
async def settings_page(request: Request):
    user = request.state.user
    ctx = {"bot": db.get_setting("telegram_bot_username"), "tg_token": bool(db.get_setting("telegram_token")),
           "smtp_ok": notify.smtp_configured()}
    if user["is_admin"]:
        keys = ("imap_host", "imap_port", "imap_user", "imap_folder", "poll_minutes")
        ctx["imap"] = {k: imap_client.setting(k) for k in keys}
        ctx["imap"]["has_password"] = bool(db.get_setting("imap_password"))
        ctx["smtp"] = {k: db.get_setting(k, notify.SMTP_DEFAULTS.get(k, "")) for k in ("smtp_host", "smtp_port", "smtp_user")}
        ctx["smtp"]["has_password"] = bool(db.get_setting("smtp_password"))
        ctx["public_url"] = db.get_setting("public_url")
        ctx["imap_last_check"] = db.get_setting("imap_last_check")
        ctx["imap_last_error"] = db.get_setting("imap_last_error")
        ctx["telegram_error"] = db.get_setting("telegram_error")
        ctx["events"] = db.all("SELECT * FROM events ORDER BY id DESC LIMIT 60")
        ctx["n_emails"] = db.one("SELECT COUNT(*) AS n FROM emails")["n"]
    return page(request, "ajustes.html", "ajustes", **ctx)


@app.post("/ajustes/avisos")
async def settings_notify(request: Request, email: str = Form(""), notify_email: str = Form(""),
                          notify_telegram: str = Form(""), digest_time: str = Form("08:00")):
    user = request.state.user
    email = email.strip()
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return back("/ajustes", err="La dirección de correo no parece válida")
    if not TIME_RE.match(digest_time):
        return back("/ajustes", err="Hora no válida (formato HH:MM)")
    db.run("UPDATE users SET email = ?, notify_email = ?, notify_telegram = ?, digest_time = ? WHERE id = ?",
           (email, int(bool(notify_email and email)), int(bool(notify_telegram and user["tg_chat_id"])),
            digest_time, user["id"]))
    return back("/ajustes", ok="Preferencias de avisos guardadas")


@app.post("/ajustes/password")
async def settings_password(request: Request, current: str = Form(""), new: str = Form(""), repeat: str = Form("")):
    user = request.state.user
    if not auth.check_password(current, user["password_hash"]):
        return back("/ajustes", err="La contraseña actual no es correcta")
    if new != repeat:
        return back("/ajustes", err="Las contraseñas nuevas no coinciden")
    try:
        auth.set_password(user["id"], new)
    except ValueError as e:
        return back("/ajustes", err=str(e))
    fresh = db.one("SELECT * FROM users WHERE id = ?", (user["id"],))
    resp = back("/ajustes", ok="Contraseña cambiada")
    resp.set_cookie(auth.COOKIE, auth.make_session(fresh), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.post("/ajustes/telegram/vincular")
async def telegram_link(request: Request):
    if not db.get_setting("telegram_bot_username"):
        return back("/ajustes", err="El bot de Telegram aún no está configurado (lo hace un administrador)")
    db.run("UPDATE users SET tg_link_code = ? WHERE id = ?", (secrets.token_urlsafe(12), request.state.user["id"]))
    return back("/ajustes#telegram")


@app.post("/ajustes/telegram/desvincular")
async def telegram_unlink(request: Request):
    db.run("UPDATE users SET tg_chat_id = NULL, tg_name = NULL, tg_link_code = NULL, notify_telegram = 0 WHERE id = ?",
           (request.state.user["id"],))
    return back("/ajustes", ok="Telegram desvinculado")


@app.post("/ajustes/prueba")
async def settings_test(request: Request):
    results = await asyncio.to_thread(notify.send_test, request.state.user)
    return back("/ajustes", ok=" · ".join(results))


@app.post("/ajustes/enviar-ahora")
async def settings_send_now(request: Request):
    result = await asyncio.to_thread(notify.send_digest, request.state.user)
    return back("/ajustes", ok=f"Resumen: {result}")


# ------------------------------------------------------------------ administración

def _save(key: str, value: str, keep_if_empty: bool = False) -> None:
    value = value.strip()
    if keep_if_empty and not value:
        return
    db.set_setting(key, value)


@app.post("/admin/buzon")
async def admin_mailbox(request: Request, imap_host: str = Form(""), imap_port: str = Form("993"),
                        imap_user: str = Form(""), imap_password: str = Form(""), imap_folder: str = Form("INBOX"),
                        poll_minutes: str = Form("30")):
    require_admin(request)
    if not imap_port.strip().isdigit() or not poll_minutes.strip().isdigit():
        return back("/ajustes#buzon", err="Puerto e intervalo deben ser números")
    old = (db.get_setting("imap_host"), db.get_setting("imap_user"), db.get_setting("imap_folder"))
    _save("imap_host", imap_host)
    _save("imap_port", imap_port)
    _save("imap_user", imap_user)
    _save("imap_password", imap_password.replace(" ", ""), keep_if_empty=True)  # Gmail la muestra en grupos
    _save("imap_folder", imap_folder or "INBOX")
    _save("poll_minutes", str(max(5, int(poll_minutes))))
    if old != (db.get_setting("imap_host"), db.get_setting("imap_user"), db.get_setting("imap_folder")):
        db.set_setting("imap_uidvalidity", "")  # otro buzón: empezar desde el principio
    background.request_check()
    return back("/ajustes#buzon", ok="Buzón guardado; se comprobará enseguida")


@app.post("/admin/buzon/probar")
async def admin_mailbox_test(request: Request):
    require_admin(request)
    try:
        msg = await asyncio.to_thread(imap_client.test_connection)
        return back("/ajustes#buzon", ok=msg)
    except Exception as e:  # noqa: BLE001
        return back("/ajustes#buzon", err=f"No se pudo conectar: {e}")


@app.post("/admin/buzon/comprobar")
async def admin_mailbox_check(request: Request):
    require_admin(request)
    summary = await background.check_mail()
    if summary is None:
        err = db.get_setting("imap_last_error") or "El buzón no está configurado"
        return back("/ajustes#buzon", err=err)
    return back("/ajustes#buzon", ok="Comprobado: {leidos} correos nuevos, {boletines} boletines, "
                                     "{duplicados} repetidos, {otros} que no son boletines".format(**summary))


@app.post("/admin/smtp")
async def admin_smtp(request: Request, smtp_host: str = Form(""), smtp_port: str = Form("465"),
                     smtp_user: str = Form(""), smtp_password: str = Form("")):
    require_admin(request)
    _save("smtp_host", smtp_host)
    _save("smtp_port", smtp_port)
    _save("smtp_user", smtp_user)
    _save("smtp_password", smtp_password.replace(" ", ""), keep_if_empty=True)
    return back("/ajustes#smtp", ok="Correo saliente guardado")


@app.post("/admin/telegram")
async def admin_telegram(request: Request, telegram_token: str = Form("")):
    require_admin(request)
    token = telegram_token.strip()
    if token:
        try:
            me = await asyncio.to_thread(notify.telegram_api, "getMe", {}, token)
        except Exception as e:  # noqa: BLE001
            return back("/ajustes#bot", err=f"Token no válido: {e}")
        db.set_setting("telegram_token", token)
        db.set_setting("telegram_bot_username", me.get("username", ""))
        return back("/ajustes#bot", ok=f"Bot @{me.get('username')} configurado")
    return back("/ajustes#bot", err="Pega el token que te da @BotFather")


@app.post("/admin/telegram/quitar")
async def admin_telegram_remove(request: Request):
    require_admin(request)
    db.set_setting("telegram_token", "")
    db.set_setting("telegram_bot_username", "")
    return back("/ajustes#bot", ok="Bot desconectado")


@app.post("/admin/general")
async def admin_general(request: Request, public_url: str = Form("")):
    require_admin(request)
    url = public_url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        return back("/ajustes#general", err="La URL debe empezar por http:// o https://")
    db.set_setting("public_url", url)
    return back("/ajustes#general", ok="Guardado")


@app.post("/admin/importar")
async def admin_import(request: Request, files: list[UploadFile]):
    require_admin(request)
    counts = {"ok": 0, "vacio": 0, "duplicado": 0, "no_boletin": 0, "error": 0}
    for f in files:
        data = await f.read()
        if not data:
            continue
        res = await asyncio.to_thread(ingest.ingest, data, "subida", False)
        counts[res.status] = counts.get(res.status, 0) + 1
    msg = (f"Importados {counts['ok']} boletines" + (f", {counts['duplicado']} ya estaban" if counts["duplicado"] else "")
           + (f", {counts['vacio']} sin convocatorias" if counts["vacio"] else "")
           + (f", {counts['no_boletin'] + counts['error']} no eran boletines" if counts["no_boletin"] + counts["error"]
              else ""))
    return back("/ajustes#importar", ok=msg)


@app.post("/admin/reanalizar")
async def admin_reparse(request: Request):
    require_admin(request)
    n = await asyncio.to_thread(ingest.reparse_all)
    return back("/ajustes#importar", ok=f"Reanalizados {n} boletines")


# ------------------------------------------------------------------ usuarios

@app.get("/usuarios", response_class=HTMLResponse)
async def users_page(request: Request):
    require_admin(request)
    rows = db.all("SELECT u.*, (SELECT COUNT(*) FROM user_process WHERE user_id = u.id AND status = 'siguiendo') AS n_follow,"
                  " (SELECT COUNT(*) FROM filters WHERE user_id = u.id) AS n_filters FROM users u ORDER BY username")
    return page(request, "usuarios.html", "usuarios", rows=rows)


@app.post("/usuarios")
async def users_create(request: Request, username: str = Form(""), password: str = Form(""), is_admin: str = Form("")):
    require_admin(request)
    try:
        auth.create_user(username, password, bool(is_admin))
    except ValueError as e:
        return back("/usuarios", err=str(e))
    return back("/usuarios", ok=f"Usuario «{username.strip()}» creado")


def _admins() -> int:
    return db.one("SELECT COUNT(*) AS n FROM users WHERE is_admin = 1")["n"]


@app.post("/usuarios/{uid}/password")
async def users_password(request: Request, uid: int, password: str = Form("")):
    require_admin(request)
    try:
        auth.set_password(uid, password)
    except ValueError as e:
        return back("/usuarios", err=str(e))
    return back("/usuarios", ok="Contraseña cambiada; sus sesiones abiertas se han cerrado")


@app.post("/usuarios/{uid}/admin")
async def users_toggle_admin(request: Request, uid: int):
    require_admin(request)
    target = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    if not target:
        raise HTTPException(404)
    if target["is_admin"] and _admins() <= 1:
        return back("/usuarios", err="Tiene que quedar al menos un administrador")
    db.run("UPDATE users SET is_admin = 1 - is_admin WHERE id = ?", (uid,))
    return back("/usuarios", ok="Rol cambiado")


@app.post("/usuarios/{uid}/borrar")
async def users_delete(request: Request, uid: int):
    require_admin(request)
    if uid == request.state.user["id"]:
        return back("/usuarios", err="No puedes borrar tu propio usuario")
    target = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    if target and target["is_admin"] and _admins() <= 1:
        return back("/usuarios", err="Tiene que quedar al menos un administrador")
    db.run("DELETE FROM users WHERE id = ?", (uid,))
    return back("/usuarios", ok="Usuario borrado con sus filtros y seguimientos")
