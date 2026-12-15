"""Pregó: web (FastAPI + Jinja + htmx) i arrancada de les tasques de fons."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, background, basemap, dades, db, dogv_extract, fases, filters, geo, i18n, imap_client, ingest, notify, tracking, vigilancia
from .i18n import N_, _, ngettext
from .config import BACKGROUND, COMMIT, EMAILS_DIR, VERSION
from .parser import parse_eml

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # registraria les URL amb el token del bot
log = logging.getLogger("prego")
HERE = Path(__file__).parent
PER_PAGE = 50
NEW_DAYS = 30  # durant quants dies es marca com a «nou» un àmbit o tipus

WEEKDAYS = {"va": ("dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"),
            "es": ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")}
MONTHS = {"va": ("gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre",
                 "novembre", "desembre"),
          "es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
                 "octubre", "noviembre", "diciembre")}
THEMES = ("auto", "light", "dark")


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


def fmt_dt(iso: str | None) -> str:
    if not iso:
        return "—"
    return f"{notify.fmt_date(iso[:10])} {iso[11:16]}"


def long_date(iso: str | None) -> str:
    """«dijous, 10 de desembre de 2026» / «jueves, 10 de diciembre de 2026»"""
    if not iso:
        return "—"
    d = date.fromisoformat(iso[:10])
    lang = i18n.lang()
    month = MONTHS[lang][d.month - 1]
    de = "d'" if lang == "va" and month[0] in "aeiou" else "de "
    return f"{WEEKDAYS[lang][d.weekday()]}, {d.day} {de}{month} de {d.year}"


templates.env.filters.update(fecha=notify.fmt_date, fechahora=fmt_dt, llarga=long_date, curt=dogv_extract.short_title)
templates.env.filters.update(
    zip=lambda a, b: list(zip(a, b)),
    dd_day_rows=lambda rows: [(long_date(d), p, x, p + x) for d, p, x in rows])
templates.env.globals.update(familia=fases.family, fam_labels=fases.LABELS, fam_counts=lambda items: fases.counts(r for r, _h in items),
                             version=VERSION, commit=COMMIT[:7], labels=tracking.LABELS, langs=i18n.LANGS,
                             html_lang=lambda: i18n.HTML_LANG[i18n.lang()], current_lang=i18n.lang)
templates.env.add_extension("jinja2.ext.i18n")
templates.env.policies["ext.i18n.trimmed"] = True
templates.env.install_gettext_callables(  # type: ignore[attr-defined]
    i18n.translate, lambda s, p, n: i18n.translate(s if n == 1 else p), newstyle=True)

PUBLIC = {"/login", "/static/style.css", "/static/icon.svg", "/manifest.webmanifest", "/sw.js", "/offline"}


# ------------------------------------------------------------------ sessió i protecció

@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if request.method == "POST":
        # Protecció CSRF: un formulari d'una altra web no pot publicar ací
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return Response("Origen no permés", status_code=403)
    user = auth.user_from_session(request.cookies.get(auth.COOKIE))
    request.state.user = user
    i18n.set_lang(user["lang"] if user else i18n.from_accept_language(request.headers.get("accept-language")))
    if user is None and path not in PUBLIC and not path.startswith("/static/"):
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)
    return await call_next(request)


# Cabeceres de seguretat. La CSP no deixa executar JavaScript en línia sense el nonce de la petició: un
# enllaç «javascript:…» o un <script> injectat no s'executen. Les respostes amb CSP pròpia (el correu
# original, aïllat en un iframe) la conserven.
def _csp(nonce: str) -> str:
    return ("default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
            "worker-src 'self' blob:; child-src 'self' blob:; frame-src 'self'; "
            "frame-ancestors 'self'; base-uri 'self'; form-action 'self'; object-src 'none'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    request.state.csp_nonce = secrets.token_urlsafe(16)
    resp = await call_next(request)
    h = resp.headers
    h.setdefault("Content-Security-Policy", _csp(request.state.csp_nonce))
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    if request.url.scheme == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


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


@app.post("/preferencies")
async def preferences(request: Request, theme: str = Form(""), lang: str = Form("")):
    """Botons de la capçalera: tema (auto → clar → fosc) i idioma."""
    uid = request.state.user["id"]
    if theme in THEMES:
        db.run("UPDATE users SET theme = ? WHERE id = ?", (theme, uid))
    if lang in i18n.LANGS:
        db.run("UPDATE users SET lang = ? WHERE id = ?", (lang, uid))
    ref = urlparse(request.headers.get("referer") or "/")
    return RedirectResponse(safe_next(ref.path + (f"?{ref.query}" if ref.query else "")), status_code=303)


def require_admin(request: Request):
    if not request.state.user["is_admin"]:
        raise HTTPException(403, _("Només per a administradors"))


def safe_next(value: str | None) -> str:
    # «/\\evil.example» el navegador el tracta com «//evil.example»: fora també les barres invertides
    ok = value and value.startswith("/") and not value.startswith("//") and "\\" not in value \
        and not any(ord(ch) < 32 for ch in value)
    return value if ok else "/"


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    no_users = db.one("SELECT 1 FROM users LIMIT 1") is None
    return page(request, "login.html", next=safe_next(next), no_users=no_users,
                bootstrap_error=db.get_setting("bootstrap_error") if no_users else "")


@app.post("/login")
async def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    ip = auth.client_ip(request)
    again = f"/login?next={quote(safe_next(next))}"
    minutes = auth.locked_minutes(ip)
    if minutes:
        return back(again, err=_("Massa intents fallits. Torna a provar d'ací a %(min)s minuts.", min=minutes))
    user = auth.authenticate(username, password)
    if not user:
        await asyncio.sleep(1)
        if auth.register_fail(ip):
            msg = N_("S'ha bloquejat l'entrada des de %(ip)s durant 15 minuts després de %(n)s intents fallits"
                     " (l'últim, amb l'usuari «%(usuari)s»).")
            values = {"ip": ip, "n": auth.MAX_FAILS, "usuari": username[:40]}
            db.event("aviso", msg % values)
            await asyncio.to_thread(notify.alert_admins, msg, **values)
        return back(again, err=_("Usuari o contrasenya incorrectes"))
    auth.clear_fails(ip)
    resp = RedirectResponse(safe_next(next), status_code=303)
    resp.set_cookie(auth.COOKIE, auth.make_session(user), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.post("/logout")
async def logout(request: Request):
    # Nova sal: la cookie deixa de valdre encara que algú l'haguera copiat (tanca la sessió en tots els aparells)
    db.run("UPDATE users SET session_salt = ? WHERE id = ?", (secrets.token_hex(8), request.state.user["id"]))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/manifest.webmanifest")
async def manifest():
    # Instal·lable com a aplicació (PWA). Les icones «maskable» no tenen cantons: Android les retalla.
    data = {"id": "/", "name": "Pregó", "short_name": "Pregó", "start_url": "/", "scope": "/",
            "display": "standalone", "orientation": "any", "lang": i18n.HTML_LANG[i18n.lang()], "dir": "ltr",
            "description": _("Avisos de les convocatòries del PROP i del DOGV"),
            "background_color": "#f6f7f9", "theme_color": "#0f766e",
            "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                      {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/static/icons/maskable-512.png", "sizes": "512x512", "type": "image/png",
                       "purpose": "maskable"}],
            "shortcuts": [{"name": _("Inici"), "url": "/",
                           "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}]},
                          {"name": _("Processos"), "url": "/procesos",
                           "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}]}]}
    return Response(json.dumps(data, ensure_ascii=False), media_type="application/manifest+json")


# El service worker ha d'eixir de l'arrel perquè el seu abast siga tota l'aplicació
_SW = (HERE / "static" / "sw.js").read_text(encoding="utf-8").replace("__VERSION__", VERSION)


@app.get("/sw.js")
async def service_worker():
    return Response(_SW, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/offline", response_class=HTMLResponse)
async def offline(request: Request):
    # La guarda el service worker en instal·lar-se i la mostra quan no hi ha connexió
    return templates.TemplateResponse(request, "offline.html", {"request": request, "user": None})


# ------------------------------------------------------------------ utilitats de dades

def user_rules(uid: int, only_active: bool = True) -> list[tuple]:
    sql = "SELECT * FROM filters WHERE user_id = ?" + (" AND active = 1" if only_active else "") + " ORDER BY name"
    return [(f, filters.load(f["rule"])) for f in db.all(sql, (uid,))]


def matching_filters(rules: list[tuple], item) -> list[str]:
    it = ingest.item_for_filter(item)
    return [f["name"] for f, rule in rules if filters.matches(rule, it)]


def catalog_values() -> dict[str, list[dict]]:
    """Valors per a les llistes dels filtres; «nou» si va eixir per primera vegada fa poc."""
    limit = (date.fromisoformat(db.today()) - timedelta(days=NEW_DAYS)).isoformat()
    out: dict[str, list[dict]] = {f: [] for f in db.CATALOG_FIELDS}
    for r in db.all("SELECT * FROM catalog ORDER BY value"):
        out[r["field"]].append({"value": r["value"], "nou": bool(r["first_seen"] and r["first_seen"] >= limit),
                                "first_seen": r["first_seen"]})
    return out


def entry_rows(uid: int, where: str, params: tuple) -> list:
    return db.all(
        "SELECT e.*, p.kind, p.title AS ptitle, p.organo, p.ambito, p.tipo, p.provincia, p.bloque, p.id AS pid,"
        " up.status, m.kind AS mkind FROM entries e JOIN processes p ON p.id = e.process_id"
        " JOIN emails m ON m.id = e.email_id"
        " LEFT JOIN user_process up ON up.process_id = p.id AND up.user_id = ?"
        f" WHERE {where} ORDER BY e.email_id, e.position", (uid, *params))


def merge_dogv(items: list) -> list:
    """Una disposició del DOGV que cita dos processos del PROP es mostra una sola vegada, amb els dos."""
    out: list = []
    seen: dict[tuple, int] = {}
    for r, hits in items:
        if r["source"] == "dogv" and r["kind"] != "dogv":
            key = (r["email_id"], r["etapa"])
            if key in seen:
                d, h = out[seen[key]]
                d["also"].append({"pid": r["pid"], "ptitle": r["ptitle"]})
                h.extend(x for x in hits if x not in h)
                continue
            seen[key] = len(out)
            d = dict(r)
            d["also"] = [{"pid": r["pid"], "ptitle": r["ptitle"]}]
            out.append((d, list(hits)))
        else:
            out.append((r, hits))
    return out


# ------------------------------------------------------------------ inici: butlletí per dies

SOURCES = ("prop", "dogv")
VIEWS = {"tots": N_("Tots"), "filtres": N_("Encaixen amb els meus filtres"), "seguint": N_("Els que seguisc")}


@app.get("/", response_class=HTMLResponse)
async def home(request: Request, dia: str = "", ver: str = "tots", font: str = ""):
    uid = request.state.user["id"]
    days = [r["d"] for r in db.all("SELECT DISTINCT bulletin_date AS d FROM emails WHERE bulletin_date IS NOT NULL"
                                   " ORDER BY bulletin_date")]
    note = ""
    current = days[-1] if days else None
    if dia and days:
        if dia in days:
            current = dia
        else:
            before = [d for d in days if d < dia]
            current = before[-1] if before else days[0]
            note = _("El %(dia)s no hi ha butlletí: es mostra el del %(altre)s.", dia=notify.fmt_date(dia), altre=notify.fmt_date(current))
    prev_day = next_day = None
    items, total = [], 0
    rules = user_rules(uid)
    if current:
        i = days.index(current)
        prev_day = days[i - 1] if i > 0 else None
        next_day = days[i + 1] if i + 1 < len(days) else None
        rows = entry_rows(uid, "m.bulletin_date = ?", (current,))
        items = merge_dogv([(r, matching_filters(rules, r)) for r in rows])
        total = len(items)
        if ver == "filtres":
            items = [(r, h) for r, h in items if h]
        elif ver == "seguint":
            items = [(r, h) for r, h in items if r["status"] == "siguiendo"]
    mails = db.all("SELECT id, subject, kind, number, n_items FROM emails WHERE bulletin_date = ?"
                   " ORDER BY kind DESC, id", (current,)) if current else []
    # una pestanya per font (PROP / DOGV) i, dins, un bloc per correu
    src = lambda m: "dogv" if m["kind"] == "dogv" else "prop"  # noqa: E731
    present = [k for k in SOURCES if any(src(m) == k for m in mails)]
    font = font if font in present else (present[0] if present else "prop")
    by_mail = {m["id"]: src(m) for m in mails}
    font_counts = {k: sum(1 for r, _h in items if by_mail.get(r["email_id"]) == k) for k in present}
    sections = [(m, [(r, h) for r, h in items if r["email_id"] == m["id"]]) for m in mails if src(m) == font]
    counts = {r["status"]: r["n"] for r in db.all(
        "SELECT status, COUNT(*) AS n FROM user_process WHERE user_id = ? GROUP BY status", (uid,))}
    pend = db.one("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND sent_at IS NULL", (uid,))["n"]
    followed = db.all(
        "SELECT e.*, p.title AS ptitle, p.kind, p.organo, p.id AS pid FROM entries e JOIN processes p ON p.id = e.process_id"
        " JOIN user_process up ON up.process_id = p.id AND up.user_id = ? AND up.status = 'siguiendo'"
        " ORDER BY e.bulletin_date DESC, e.position LIMIT 15", (uid,))
    user = request.state.user
    no_channel = not ((user["notify_telegram"] and user["tg_chat_id"]) or (user["notify_email"] and user["email"]))
    return page(request, "inicio.html", "inicio", followed=followed, current=current, no_channel=no_channel, prev_day=prev_day, next_day=next_day,
                first_day=days[0] if days else None, last_day=days[-1] if days else None, note=note,
                items=items, total=total, ver=ver if ver in VIEWS else "tots", views=VIEWS, sections=sections,
                font=font, fonts=present, font_counts=font_counts,
                counts=counts, pending=pend, has_filters=bool(rules), imap_ok=imap_client.configured())


# ------------------------------------------------------------------ processos

@app.get("/procesos", response_class=HTMLResponse)
async def processes(request: Request, estado: str = "siguiendo", q: str = "", tipo: str = "", p: int = 1):
    uid = request.state.user["id"]
    where, params = [], [uid]
    if estado in tracking.STATUSES:
        where.append("up.status = ?")
        params.append(estado)
    elif estado == "sin":
        where.append("up.status IS NULL")
    if tipo in filters.KINDS:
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
        raise HTTPException(404, _("No existeix eixe procés"))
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


# ------------------------------------------------------------------ mapa

def map_rows(uid: int, periode: str) -> tuple[str, list]:
    """Processos amb alguna fase publicada dins del periode (sense els ignorats), amb la marca de l'usuari."""
    key, since = geo.parse_period(periode, date.fromisoformat(db.today()))
    sql = ("SELECT p.*, up.status FROM processes p LEFT JOIN user_process up ON up.process_id = p.id"
           " AND up.user_id = ? WHERE (up.status IS NULL OR up.status != 'ignorado')")
    params: list = [uid]
    if since:
        sql += " AND p.last_date >= ?"
        params.append(since)
    return key, db.all(sql + " ORDER BY p.last_date DESC, p.id DESC", params)


# ------------------------------------------------------------------ dades

@app.get("/dades", response_class=HTMLResponse)
async def data_page(request: Request, periode: str = geo.DEFAULT_PERIOD):
    key, since = geo.parse_period(periode, date.fromisoformat(db.today()))
    st = await asyncio.to_thread(dades.stats, since)
    labels = {k: _(v) for k, v in fases.LABELS.items()}
    charts = {   # el que dibuixa Chart.js; les taules equivalents es pinten en la plantilla
        "dia": {"labels": [notify.fmt_date(d)[:5] for d, _p, _d in st["per_day"]],
                "full": [long_date(d) for d, _p, _d in st["per_day"]],
                "prop": [p for _d, p, _x in st["per_day"]], "dogv": [x for _d, _p, x in st["per_day"]]},
        "families": {"labels": [labels[k] for k, _n in st["families"]], "data": [n for _k, n in st["families"]]},
        "dogv_families": {"labels": [labels[k] for k, _n in st["dogv_families"]], "data": [n for _k, n in st["dogv_families"]]},
        "tipus": {"labels": [t for t, _n in st["tipus"]], "data": [n for _t, n in st["tipus"]]},
        "municipis": {"labels": [m for _c, m, _n in st["municipis"]], "data": [n for _c, _m, n in st["municipis"]]},
        "organs": {"labels": [o for o, _n in st["organs"]], "data": [n for _o, n in st["organs"]]},
    }
    return page(request, "dades.html", "dades", periode=key, periods=geo.PERIODS, custom=key not in geo.PERIODS,
                etiqueta=geo.period_label(key), st=st, charts=charts, fam_names=labels)


@app.get("/mapa", response_class=HTMLResponse)
async def map_page(request: Request, periode: str = geo.DEFAULT_PERIOD):
    key, _ = geo.parse_period(periode, date.fromisoformat(db.today()))
    return page(request, "mapa.html", "mapa", periode=key, periods=geo.PERIODS, osm=basemap.FILE.exists(),
                custom=key not in geo.PERIODS)


@app.get("/mapa/dades")
async def map_data(request: Request, periode: str = geo.DEFAULT_PERIOD):
    key, rows = map_rows(request.state.user["id"], periode)
    by_mun, loose = geo.processes_in_period(rows)
    muns = geo.municipalities()
    out = [{"c": code, "n": muns[code]["n"], "p": muns[code]["p"], "t": len(items),
            "s": sum(1 for r in items if r["status"] == "siguiendo"),
            "k": sum(1 for r in items if r["status"] == "candidato")}
           for code, items in by_mun.items()]
    out.sort(key=lambda m: -m["t"])
    return {"periode": key, "etiqueta": geo.period_label(key), "total": len(rows), "sense": len(loose),
            "municipis": out}


@app.get("/mapa/municipi/{code}", response_class=HTMLResponse)
async def map_municipality(request: Request, code: str, periode: str = geo.DEFAULT_PERIOD):
    mun = geo.municipalities().get(code)
    if not mun:
        raise HTTPException(404, _("No existeix eixe municipi"))
    key, rows = map_rows(request.state.user["id"], periode)
    items = geo.processes_in_period(rows)[0].get(code, [])
    if len(items) == 1:
        return map_process_fragment(request, items[0]["id"], back_url="")
    return templates.TemplateResponse(request, "_mapa_llista.html", {
        "title": mun["n"], "subtitle": geo.PROVINCES.get(code[:2], ""), "items": items,
        "periode": key, "etiqueta": geo.period_label(key), "self_url": f"/mapa/municipi/{code}?periode={key}"})


@app.get("/mapa/sense", response_class=HTMLResponse)
async def map_loose(request: Request, periode: str = geo.DEFAULT_PERIOD):
    key, rows = map_rows(request.state.user["id"], periode)
    return templates.TemplateResponse(request, "_mapa_llista.html", {
        "title": _("Sense localitat"), "subtitle": _("Àmbit autonòmic, altres administracions o òrgan sense municipi"),
        "items": geo.processes_in_period(rows)[1], "periode": key, "etiqueta": geo.period_label(key),
        "self_url": f"/mapa/sense?periode={key}"})


def map_process_fragment(request: Request, pid: int, back_url: str):
    uid = request.state.user["id"]
    proc = db.one("SELECT * FROM processes WHERE id = ?", (pid,))
    if not proc:
        raise HTTPException(404, _("No existeix eixe procés"))
    entries = db.all("SELECT * FROM entries WHERE process_id = ?"
                     " ORDER BY bulletin_date DESC, email_id DESC, position DESC", (pid,))
    up = db.one("SELECT status FROM user_process WHERE user_id = ? AND process_id = ?", (uid, pid))
    code = geo.locate(proc["organo"], proc["provincia"])
    return templates.TemplateResponse(request, "_mapa_proces.html", {
        "proc": proc, "entries": entries, "status": up["status"] if up else None, "back_url": back_url,
        "municipi": geo.municipalities()[code]["n"] if code else ""})


@app.get("/mapa/proces/{pid}", response_class=HTMLResponse)
async def map_process(request: Request, pid: int, tornar: str = ""):
    return map_process_fragment(request, pid, back_url=tornar if tornar.startswith("/mapa/") else "")


@app.get("/mapa/osm.pmtiles")
async def map_tiles():
    if not basemap.FILE.exists():
        raise HTTPException(404, _("Encara no s'ha descarregat el mapa de fons"))
    return FileResponse(basemap.FILE, media_type="application/octet-stream",
                        headers={"Cache-Control": "private, max-age=86400"})


@app.post("/admin/mapa/descarregar")
async def admin_map_download(request: Request):
    require_admin(request)
    if not basemap.status()["running"]:
        asyncio.create_task(basemap.download())
    if request.headers.get("hx-request"):
        return templates.TemplateResponse(request, "_mapa_estat.html", {"mapa": basemap.status() | {"running": True}})
    return back(settings_url("mapa"), ok=_("S'ha començat a descarregar el mapa de fons"))


@app.get("/admin/mapa/estat", response_class=HTMLResponse)
async def admin_map_status(request: Request):
    require_admin(request)
    return templates.TemplateResponse(request, "_mapa_estat.html", {"mapa": basemap.status()})


# ------------------------------------------------------------------ correus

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
        raise HTTPException(404, _("No existeix eixe correu"))
    rules = user_rules(uid)
    rows = entry_rows(uid, "e.email_id = ?", (eid,))
    return page(request, "correo.html", "correos", mail=mail,
                items=merge_dogv([(r, matching_filters(rules, r)) for r in rows]))


def _mail_file(eid: int) -> Path:
    mail = db.one("SELECT raw_file FROM emails WHERE id = ?", (eid,))
    path = EMAILS_DIR / mail["raw_file"] if mail else None
    if not path or not path.exists():
        raise HTTPException(404, _("No es troba el fitxer del correu"))
    return path


@app.get("/correos/{eid}/original")
async def email_original(eid: int):
    html = parse_eml(_mail_file(eid).read_bytes()).html
    # Es mostra dins d'un iframe aïllat: sense scripts ni accés a la sessió
    return HTMLResponse(html, headers={"Content-Security-Policy": "sandbox allow-popups allow-popups-to-escape-sandbox",
                                       "X-Frame-Options": "SAMEORIGIN"})


@app.get("/correos/{eid}/eml")
async def email_download(eid: int):
    path = _mail_file(eid)
    return FileResponse(path, media_type="message/rfc822", filename=path.name)


# ------------------------------------------------------------------ filtres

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
    return page(request, "filtro_form.html", "filtros", f=f, rule=rule, values=catalog_values(), new_days=NEW_DAYS)


@app.post("/filtros/guardar")
async def filter_save(request: Request):
    uid = request.state.user["id"]
    form = await request.form()
    rule = _rule_from_form(form)
    name = str(form.get("name", "")).strip() or "Filtre sense nom"
    fid = str(form.get("id", ""))
    if filters.is_empty(rule):
        return back(f"/filtros/{fid}" if fid else "/filtros/nuevo",
                    err=_("Posa almenys un criteri (paraules, àmbit…)"))
    if fid.isdigit() and db.one("SELECT 1 FROM filters WHERE id = ? AND user_id = ?", (int(fid), uid)):
        db.run("UPDATE filters SET name = ?, rule = ? WHERE id = ?",
               (name, json.dumps(rule, ensure_ascii=False), int(fid)))
    else:
        db.run("INSERT INTO filters(user_id, name, rule, created_at) VALUES(?,?,?,?)",
               (uid, name, json.dumps(rule, ensure_ascii=False), db.now()))
    return back("/filtros", ok=_("S'ha guardat el filtre «%(nom)s»", nom=name))


@app.post("/filtros/{fid}/activar")
async def filter_toggle(request: Request, fid: int):
    db.run("UPDATE filters SET active = 1 - active WHERE id = ? AND user_id = ?", (fid, request.state.user["id"]))
    return back("/filtros")


@app.post("/filtros/{fid}/borrar")
async def filter_delete(request: Request, fid: int):
    db.run("DELETE FROM filters WHERE id = ? AND user_id = ?", (fid, request.state.user["id"]))
    return back("/filtros", ok=_("S'ha esborrat el filtre"))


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


# ------------------------------------------------------------------ configuració (en pestanyes)

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
USER_TABS = {"avisos": N_("Avisos"), "compte": N_("Compte")}
ADMIN_TABS = {"bustia": N_("Bústia"), "eixida": N_("Correu d'eixida"), "bot": N_("Bot de Telegram"), "general": N_("General"),
              "mapa": N_("Mapa de fons"), "importar": N_("Importar"), "registre": N_("Registre")}


def settings_url(tab: str) -> str:
    return f"/ajustes?tab={tab}"


@app.get("/ajustes", response_class=HTMLResponse)
async def settings_page(request: Request, tab: str = "avisos"):
    user = request.state.user
    tabs = dict(USER_TABS)
    if user["is_admin"]:
        tabs.update(ADMIN_TABS)
    if tab not in tabs:
        tab = "avisos"
    ctx = {"tab": tab, "user_tabs": USER_TABS, "admin_tabs": ADMIN_TABS if user["is_admin"] else {},
           "bot": db.get_setting("telegram_bot_username"), "smtp_ok": notify.smtp_configured()}
    if tab == "avisos" and ctx["bot"] and not user["tg_chat_id"]:
        # L'enllaç per a connectar Telegram ja està preparat: un sol clic
        code = user["tg_link_code"]
        if not code:
            code = secrets.token_urlsafe(12)
            db.run("UPDATE users SET tg_link_code = ? WHERE id = ?", (code, user["id"]))
        ctx["link_code"] = code
    elif tab == "bustia":
        keys = ("imap_host", "imap_port", "imap_user", "imap_folder", "poll_minutes")
        ctx["imap"] = {k: imap_client.setting(k) for k in keys}
        ctx["imap"]["has_password"] = bool(db.get_setting("imap_password"))
        ctx["imap_last_check"] = db.get_setting("imap_last_check")
        ctx["imap_last_error"] = db.get_setting("imap_last_error")
    elif tab == "eixida":
        ctx["smtp"] = {k: db.get_setting(k, notify.SMTP_DEFAULTS.get(k, ""))
                       for k in ("smtp_host", "smtp_port", "smtp_user")}
        ctx["smtp"]["has_password"] = bool(db.get_setting("smtp_password"))
    elif tab == "bot":
        ctx["telegram_error"] = db.get_setting("telegram_error")
        ctx["tg_linked"] = db.one("SELECT COUNT(*) AS n FROM users WHERE tg_chat_id IS NOT NULL")["n"]
        ctx["n_users"] = db.one("SELECT COUNT(*) AS n FROM users")["n"]
    elif tab == "general":
        ctx["public_url"] = db.get_setting("public_url")
        ctx["kuma_host"] = vigilancia.configured_host()
        ctx["kuma_last"] = vigilancia.last_ping()
    elif tab == "mapa":
        ctx["mapa"] = basemap.status()
    elif tab == "importar":
        ctx["n_emails"] = db.one("SELECT COUNT(*) AS n FROM emails")["n"]
    elif tab == "registre":
        ctx["events"] = db.all("SELECT * FROM events ORDER BY id DESC LIMIT 200")
    return page(request, "ajustes.html", "ajustes", **ctx)


@app.post("/ajustes/avisos")
async def settings_notify(request: Request, email: str = Form(""), notify_email: str = Form(""),
                          notify_telegram: str = Form(""), digest_time: str = Form("08:00")):
    user = request.state.user
    email = email.strip()
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return back(settings_url("avisos"), err=_("L'adreça de correu no pareix vàlida"))
    if not TIME_RE.match(digest_time):
        return back(settings_url("avisos"), err=_("Hora no vàlida (format HH:MM)"))
    db.run("UPDATE users SET email = ?, notify_email = ?, notify_telegram = ?, digest_time = ? WHERE id = ?",
           (email, int(bool(notify_email and email)), int(bool(notify_telegram and user["tg_chat_id"])),
            digest_time, user["id"]))
    return back(settings_url("avisos"), ok=_("S'han guardat les preferències d'avisos"))


@app.post("/ajustes/password")
async def settings_password(request: Request, current: str = Form(""), new: str = Form(""), repeat: str = Form("")):
    user = request.state.user
    if not auth.check_password(current, user["password_hash"]):
        return back(settings_url("compte"), err=_("La contrasenya actual no és correcta"))
    if new != repeat:
        return back(settings_url("compte"), err=_("Les contrasenyes noves no coincidixen"))
    try:
        auth.set_password(user["id"], new)
    except ValueError as e:
        return back(settings_url("compte"), err=str(e))
    fresh = db.one("SELECT * FROM users WHERE id = ?", (user["id"],))
    resp = back(settings_url("compte"), ok=_("S'ha canviat la contrasenya"))
    resp.set_cookie(auth.COOKIE, auth.make_session(fresh), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.post("/ajustes/telegram/vincular")
async def telegram_link(request: Request):
    """Genera un enllaç nou (per si l'anterior s'ha compartit o no funciona)."""
    if not db.get_setting("telegram_bot_username"):
        return back(settings_url("avisos"), err=_("El bot de Telegram encara no està configurat (ho fa un administrador)"))
    db.run("UPDATE users SET tg_link_code = ? WHERE id = ?", (secrets.token_urlsafe(12), request.state.user["id"]))
    return back(settings_url("avisos") + "#telegram", ok=_("S'ha generat un enllaç nou"))


@app.get("/ajustes/telegram/estat")
async def telegram_status(request: Request):
    """La pàgina d'Avisos ho pregunta cada pocs segons mentre esperes: quan ja estàs connectat, es recarrega."""
    if request.state.user["tg_chat_id"]:
        return Response("", headers={"HX-Refresh": "true"})
    return Response(status_code=204)


@app.post("/ajustes/telegram/desvincular")
async def telegram_unlink(request: Request):
    db.run("UPDATE users SET tg_chat_id = NULL, tg_name = NULL, tg_link_code = NULL, notify_telegram = 0 WHERE id = ?",
           (request.state.user["id"],))
    return back(settings_url("avisos"), ok=_("S'ha desconnectat Telegram"))


@app.post("/ajustes/prueba")
async def settings_test(request: Request):
    results = await asyncio.to_thread(notify.send_test, request.state.user)
    return back(settings_url("avisos"), ok=" · ".join(results))


@app.post("/ajustes/enviar-ahora")
async def settings_send_now(request: Request):
    result = await asyncio.to_thread(notify.send_digest, request.state.user)
    return back(settings_url("avisos"), ok=_("Resum: %(resultat)s", resultat=result))


# ------------------------------------------------------------------ administració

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
        return back(settings_url("bustia"), err=_("El port i l'interval han de ser números"))
    old = (db.get_setting("imap_host"), db.get_setting("imap_user"), db.get_setting("imap_folder"))
    _save("imap_host", imap_host)
    _save("imap_port", imap_port)
    _save("imap_user", imap_user)
    _save("imap_password", imap_password.replace(" ", ""), keep_if_empty=True)  # Gmail la mostra en grups
    _save("imap_folder", imap_folder or "INBOX")
    _save("poll_minutes", str(max(5, int(poll_minutes))))
    if old != (db.get_setting("imap_host"), db.get_setting("imap_user"), db.get_setting("imap_folder")):
        db.set_setting("imap_uidvalidity", "")  # una altra bústia: començar des del principi
    background.request_check()
    return back(settings_url("bustia"), ok=_("S'ha guardat la bústia; es comprovarà de seguida"))


@app.post("/admin/buzon/probar")
async def admin_mailbox_test(request: Request):
    require_admin(request)
    try:
        msg = await asyncio.to_thread(imap_client.test_connection)
        return back(settings_url("bustia"), ok=msg)
    except Exception as e:  # noqa: BLE001
        return back(settings_url("bustia"), err=_("No s'ha pogut connectar: %(error)s", error=e))


@app.post("/admin/buzon/comprobar")
async def admin_mailbox_check(request: Request):
    require_admin(request)
    summary = await background.check_mail()
    if summary is None:
        err = db.get_setting("imap_last_error") or _("La bústia no està configurada")
        return back(settings_url("bustia"), err=err)
    return back(settings_url("bustia"), ok=_("Comprovat: %(leidos)s correus nous, %(boletines)s butlletins, %(duplicados)s repetits, "
                                             "%(otros)s que no són butlletins", **summary))


@app.post("/admin/smtp")
async def admin_smtp(request: Request, smtp_host: str = Form(""), smtp_port: str = Form("465"),
                     smtp_user: str = Form(""), smtp_password: str = Form("")):
    require_admin(request)
    _save("smtp_host", smtp_host)
    _save("smtp_port", smtp_port)
    _save("smtp_user", smtp_user)
    _save("smtp_password", smtp_password.replace(" ", ""), keep_if_empty=True)
    return back(settings_url("eixida"), ok=_("S'ha guardat el correu d'eixida"))


@app.post("/admin/telegram")
async def admin_telegram(request: Request, telegram_token: str = Form("")):
    require_admin(request)
    token = telegram_token.strip()
    if not token:
        return back(settings_url("bot"), err=_("Apega el token que et dona @BotFather"))
    try:
        me = await asyncio.to_thread(notify.telegram_api, "getMe", {}, token)
    except Exception as e:  # noqa: BLE001
        return back(settings_url("bot"), err=_("Token no vàlid: %(error)s", error=e))
    db.set_setting("telegram_token", token)
    db.set_setting("telegram_bot_username", me.get("username", ""))
    return back(settings_url("bot"), ok=_("S'ha connectat el bot @%(bot)s. Ara cada persona ha de connectar el seu xat en "
                                         "Configuració → Avisos", bot=me.get("username")))


@app.post("/admin/telegram/quitar")
async def admin_telegram_remove(request: Request):
    require_admin(request)
    db.set_setting("telegram_token", "")
    db.set_setting("telegram_bot_username", "")
    return back(settings_url("bot"), ok=_("S'ha desconnectat el bot"))


@app.post("/admin/general")
async def admin_general(request: Request, public_url: str = Form("")):
    require_admin(request)
    url = public_url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        return back(settings_url("general"), err=_("L'URL ha de començar per http:// o https://"))
    db.set_setting("public_url", url)
    return back(settings_url("general"), ok=_("S'ha guardat"))


@app.post("/admin/vigilancia")
async def admin_monitor(request: Request, kuma_url: str = Form("")):
    require_admin(request)
    url = kuma_url.strip()
    if not vigilancia.valid_push_url(url):
        return back(settings_url("general"), err=_("Ha de ser l'URL «push» d'un monitor d'Uptime Kuma (…/api/push/…)"))
    vigilancia.save_push_url(url)
    error = await vigilancia.ping(db.get_setting("imap_last_error"))
    if error:
        return back(settings_url("general"), err=_("S'ha guardat, però Uptime Kuma no respon: %(error)s", error=error))
    return back(settings_url("general"), ok=_("S'ha guardat i s'ha enviat el primer avís a Uptime Kuma"))


@app.post("/admin/vigilancia/provar")
async def admin_monitor_test(request: Request):
    require_admin(request)
    error = await vigilancia.ping(db.get_setting("imap_last_error"))
    return back(settings_url("general"), err=_("Uptime Kuma no respon: %(error)s", error=error) if error else "",
                ok="" if error else _("S'ha enviat l'avís a Uptime Kuma"))


@app.post("/admin/vigilancia/quitar")
async def admin_monitor_remove(request: Request):
    require_admin(request)
    vigilancia.save_push_url("")
    return back(settings_url("general"), ok=_("Ja no s'avisa Uptime Kuma"))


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
    others = counts["no_boletin"] + counts["error"]
    msg = (_("S'han importat %(n)s butlletins", n=counts["ok"])
           + (_(", %(n)s ja hi eren", n=counts["duplicado"]) if counts["duplicado"] else "")
           + (_(", %(n)s sense convocatòries", n=counts["vacio"]) if counts["vacio"] else "")
           + (_(", %(n)s no eren butlletins", n=others) if others else ""))
    return back(settings_url("importar"), ok=msg)


@app.post("/admin/reanalizar")
async def admin_reparse(request: Request):
    require_admin(request)
    n = await asyncio.to_thread(ingest.reparse_all)
    return back(settings_url("importar"), ok=_("S'han reanalitzat %(n)s butlletins", n=n))


# ------------------------------------------------------------------ usuaris

@app.get("/usuarios", response_class=HTMLResponse)
async def users_page(request: Request):
    require_admin(request)
    rows = db.all("SELECT u.*, (SELECT COUNT(*) FROM user_process WHERE user_id = u.id AND status = 'siguiendo')"
                  " AS n_follow, (SELECT COUNT(*) FROM filters WHERE user_id = u.id) AS n_filters"
                  " FROM users u ORDER BY username")
    return page(request, "usuarios.html", "usuarios", rows=rows)


@app.post("/usuarios")
async def users_create(request: Request, username: str = Form(""), password: str = Form(""), is_admin: str = Form("")):
    require_admin(request)
    try:
        auth.create_user(username, password, bool(is_admin))
    except ValueError as e:
        return back("/usuarios", err=str(e))
    return back("/usuarios", ok=_("S'ha creat l'usuari «%(nom)s»", nom=username.strip()))


def _admins() -> int:
    return db.one("SELECT COUNT(*) AS n FROM users WHERE is_admin = 1")["n"]


@app.post("/usuarios/{uid}/password")
async def users_password(request: Request, uid: int, password: str = Form("")):
    require_admin(request)
    try:
        auth.set_password(uid, password)
    except ValueError as e:
        return back("/usuarios", err=str(e))
    return back("/usuarios", ok=_("S'ha canviat la contrasenya i s'han tancat les seues sessions obertes"))


@app.post("/usuarios/{uid}/admin")
async def users_toggle_admin(request: Request, uid: int):
    require_admin(request)
    target = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    if not target:
        raise HTTPException(404)
    if target["is_admin"] and _admins() <= 1:
        return back("/usuarios", err=_("Ha de quedar almenys un administrador"))
    db.run("UPDATE users SET is_admin = 1 - is_admin WHERE id = ?", (uid,))
    return back("/usuarios", ok=_("S'ha canviat el rol"))


@app.post("/usuarios/{uid}/borrar")
async def users_delete(request: Request, uid: int):
    require_admin(request)
    if uid == request.state.user["id"]:
        return back("/usuarios", err=_("No pots esborrar el teu propi usuari"))
    target = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    if target and target["is_admin"] and _admins() <= 1:
        return back("/usuarios", err=_("Ha de quedar almenys un administrador"))
    db.run("DELETE FROM users WHERE id = ?", (uid,))
    return back("/usuarios", ok=_("S'ha esborrat l'usuari amb els seus filtres i seguiments"))
