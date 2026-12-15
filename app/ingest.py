"""Entrada de boletines: guarda el .eml, lo analiza, actualiza procesos y prepara los avisos."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from dataclasses import dataclass

from . import db, filters
from .i18n import N_, _
from .config import EMAILS_DIR
from . import dogv
from .parser import Bulletin, Item, looks_like_bulletin, parse_eml

log = logging.getLogger("prego.ingest")


@dataclass
class Result:
    email_id: int | None
    status: str          # ok | vacio | duplicado | no_boletin | error
    n_items: int = 0
    subject: str = ""
    new_notifications: int = 0


def _message_id(b: Bulletin, raw: bytes) -> str:
    return b.message_id or "sha256:" + hashlib.sha256(raw).hexdigest()


def ingest(raw: bytes, source: str, notify: bool = True) -> Result:
    """source: «imap» o «subida». notify=False para importaciones (no genera avisos)."""
    try:
        b = parse_eml(raw)
    except Exception as e:  # noqa: BLE001 - un correo raro no debe tumbar la app
        log.exception("No s'ha pogut llegir el correu")
        db.event("error", f"No s'ha pogut llegir un correu ({source}): {e}")
        return Result(None, "error")
    mid = _message_id(b, raw)
    if db.one("SELECT id FROM emails WHERE message_id = ?", (mid,)):
        return Result(None, "duplicado", subject=b.subject)
    if not looks_like_bulletin(b.subject) and not b.items:
        return Result(None, "no_boletin", subject=b.subject)
    if source == "imap" and not b.authentic:
        # Sembla un butlletí però no ve de la GVA (o no es pot comprovar): no es guarda ni avisa ningú
        from . import notify as notify_mod
        msg = N_("S'ha descartat el correu «%(assumpte)s» de %(remitent)s: diu ser un butlletí però no porta la "
                 "firma de gva.es. Si és legítim, baixa'l de la bústia i importa'l des de Configuració → Importar.")
        values = {"assumpte": b.subject[:150], "remitent": b.sender[:80] or "?"}
        db.event("aviso", msg % values)
        notify_mod.alert_admins(msg, **values)
        return Result(None, "no_verificat", subject=b.subject)

    stamp = (b.bulletin_date.isoformat() if b.bulletin_date else "sin-fecha")
    raw_file = f"{stamp}_{hashlib.sha256(mid.encode()).hexdigest()[:12]}.eml"
    (EMAILS_DIR / raw_file).write_bytes(raw)
    status = "ok" if b.items else "vacio"
    if b.subject_date:
        db.event("aviso", f"«{b.subject}»: la data de l'assumpte ({b.subject_date:%d/%m/%Y}) és posterior a "
                          f"l'enviament; es fa servir la de l'enviament ({b.bulletin_date:%d/%m/%Y})")
    late = bool(b.bulletin_date and b.bulletin_date.isoformat() < db.today())

    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO emails(message_id, subject, bulletin_date, sent_at, received_at, source, raw_file,"
            " n_items, unknown_links, status, kind, number) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, b.subject, b.bulletin_date.isoformat() if b.bulletin_date else None,
             b.sent_at.isoformat() if b.sent_at else None, db.now(), source, raw_file,
             len(b.items), b.unknown_links, status, b.kind, b.number))
        email_id = cur.lastrowid
        new_values = _store_items(c, email_id, b)
        if b.repeated:
            c.execute("UPDATE emails SET n_items = ?, status = ? WHERE id = ?",
                      (len(b.items) - b.repeated, "ok" if len(b.items) > b.repeated else "vacio", email_id))
        n_notif = _queue_notifications(c, email_id, late) if notify else 0

    from . import notify as notify_mod  # import tardà: evita el cicle
    if status == "vacio":
        msg = (N_("El correu «%(assumpte)s» no té cap disposició reconeixible. Pot ser que la GVA haja canviat la plantilla.")
               if b.kind == "dogv" else
               N_("El correu «%(assumpte)s» no té cap convocatòria reconeixible. Pot ser que la GVA haja canviat la plantilla."))
        db.event("error", msg % {"assumpte": b.subject})
        notify_mod.alert_admins(msg, assumpte=b.subject)
    else:
        origin = "bústia" if source == "imap" else "importat"
        label = f"DOGV núm. {b.number}" if b.kind == "dogv" else b.subject
        what = "disposicions" if b.kind == "dogv" else "convocatòries"
        linked = sum(1 for it in b.items if it.kind != "dogv") if b.kind == "dogv" else 0
        db.event("info", f"{label}: {len(b.items) - b.repeated} {what} ({origin})"
                 + (f", {b.repeated} repetides de butlletins anteriors (no es guarden)" if b.repeated else "")
                 + (f", {linked} relacionades amb processos del PROP" if linked else "")
                 + (f", {n_notif} avisos en cua" if n_notif else ""))
    if b.kind == "prop" and b.items:
        from . import vigilancia  # import tardà, com notify
        vigilancia.check_bulletin(email_id, b.subject, len(b.items), b.repeated, alert=notify)
    if new_values and notify:
        names = {"ambito": N_("àmbit «%(valor)s»"), "tipo": N_("tipus de procés «%(valor)s»"),
                 "provincia": N_("província «%(valor)s»")}
        msg = N_("Valors nous al butlletí del %(dia)s: %(valors)s. Potser vols revisar els filtres.")
        day = b.bulletin_date.strftime("%d/%m/%Y") if b.bulletin_date else "?"
        values = lambda: "; ".join(_(names[f], valor=v) for f, v in new_values)  # noqa: E731  (en l'idioma de qui ho llig)
        db.event("aviso", msg % {"dia": day, "valors": "; ".join(names[f] % {"valor": v} for f, v in new_values)})
        notify_mod.alert_admins(msg, dia=day, valors=values)
    return Result(email_id, status, len(b.items), b.subject, n_notif)


def _store_items(c: sqlite3.Connection, email_id: int, b: Bulletin) -> list[tuple[str, str]]:
    """Guarda les convocatòries. Torna els valors d'àmbit/tipus/província que no s'havien vist mai
    (només quan ja n'hi havia d'altres d'eixe camp: la primera importació no compta com a «nou»)."""
    bdate = b.bulletin_date.isoformat() if b.bulletin_date else None
    touched: dict[int, Item] = {}
    new_values: list[tuple[str, str]] = []
    known_fields = {r["field"] for r in c.execute("SELECT DISTINCT field FROM catalog").fetchall()}
    if b.kind == "dogv":
        return _store_dogv(c, email_id, b, bdate)
    for it in b.items:
        for field in db.CATALOG_FIELDS:
            value = getattr(it, field)
            if not value:
                continue
            seen = c.execute("SELECT first_seen FROM catalog WHERE field = ? AND value = ?", (field, value)).fetchone()
            if seen is None:
                c.execute("INSERT INTO catalog(field, value, first_seen) VALUES(?,?,?)", (field, value, bdate))
                if field in known_fields and (field, value) not in new_values:
                    new_values.append((field, value))
            elif bdate and (seen["first_seen"] is None or bdate < seen["first_seen"]):
                c.execute("UPDATE catalog SET first_seen = ? WHERE field = ? AND value = ?", (bdate, field, value))
        row = c.execute("SELECT id FROM processes WHERE kind = ? AND ext_id = ?", (it.kind, it.ext_id)).fetchone()
        if row:
            pid = row["id"]
            if _already_published(c, pid, it, bdate):
                b.repeated += 1
                continue
        else:
            pid = c.execute(
                "INSERT INTO processes(kind, ext_id, title, bloque, ambito, tipo, provincia, organo)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (it.kind, it.ext_id, it.title, it.bloque, it.ambito, it.tipo, it.provincia, it.organo)).lastrowid
            if it.kind == "emp":
                _adopt_dogv(c, pid, it)
        c.execute(
            "INSERT INTO entries(process_id, email_id, bulletin_date, etapa, title, url, fase, fase_detalle,"
            " position) VALUES(?,?,?,?,?,?,?,?,?)",
            (pid, email_id, bdate, it.etapa, it.title, it.url, it.fase, it.fase_detalle, it.position))
        touched[pid] = it
    for pid, it in touched.items():
        _refresh_process(c, pid, it, bdate)
    return new_values


def _already_published(c: sqlite3.Connection, pid: int, it: Item, bdate: str | None) -> bool:
    """La mateixa fase (etapa, text i detall) d'eixe procés ja ha eixit en un butlletí d'eixe dia o d'abans.
    El PROP de vegades torna a enviar fases velles: el 15/12/2026 en va reenviar 545 de les últimes setmanes."""
    return c.execute(
        "SELECT 1 FROM entries WHERE process_id = ? AND source = 'prop' AND etapa = ? AND fase = ? AND fase_detalle = ?"
        " AND (bulletin_date IS NULL OR ? IS NULL OR bulletin_date <= ?) LIMIT 1",
        (pid, it.etapa, it.fase, it.fase_detalle, bdate, bdate)).fetchone() is not None


def _refresh_process(c: sqlite3.Connection, pid: int, it: Item, bdate: str | None) -> None:
    """Dates i última fase a partir de totes les aparicions; el títol, l'enllaç i el context, de l'última
    aparició de la seua font (una disposició del DOGV relacionada no canvia el títol d'un procés del PROP)."""
    kind = c.execute("SELECT kind FROM processes WHERE id = ?", (pid,)).fetchone()["kind"]
    own = "dogv" if kind == "dogv" else "prop"
    order = " ORDER BY m.bulletin_date DESC, e.email_id DESC, e.position DESC LIMIT 1"
    base = "SELECT e.* FROM entries e JOIN emails m ON m.id = e.email_id WHERE e.process_id = ?"
    latest = c.execute(base + order, (pid,)).fetchone()
    latest_own = c.execute(base + " AND e.source = ?" + order, (pid, own)).fetchone() or latest
    span = c.execute("SELECT MIN(bulletin_date) AS a, MAX(bulletin_date) AS b FROM entries WHERE process_id = ?",
                     (pid,)).fetchone()
    c.execute("UPDATE processes SET first_date = ?, last_date = ?, last_fase = ?, last_url = ?, title = ? WHERE id = ?",
              (span["a"], span["b"], latest["fase"], latest_own["url"], latest_own["title"], pid))
    own_last = c.execute("SELECT MAX(bulletin_date) AS d FROM entries WHERE process_id = ? AND source = ?",
                         (pid, own)).fetchone()["d"]
    if it.source == own and bdate and bdate >= (own_last or ""):
        c.execute("UPDATE processes SET bloque = ?, ambito = ?, tipo = ?, provincia = ?, organo = ? WHERE id = ?",
                  (it.bloque, it.ambito, it.tipo, it.provincia, it.organo, pid))


# ------------------------------------------------------------------ DOGV

def _store_dogv(c: sqlite3.Connection, email_id: int, b: Bulletin, bdate: str | None) -> list:
    """Cada disposició va als processos del PROP amb què es relaciona; si no n'hi ha cap, queda com a
    procés «dogv» propi. Les posicions van de 10 en 10 perquè una disposició pot citar dos processos."""
    candidates = c.execute("SELECT id, title, organo FROM processes WHERE kind = 'emp'").fetchall()
    touched: dict[int, Item] = {}
    for it in b.items:
        targets = [p["id"] for p in candidates if dogv.related(it.title, it.organo, p["title"], p["organo"])]
        if targets:
            it.kind = "emp"   # informa el registre: s'ha relacionat
        else:
            row = c.execute("SELECT id FROM processes WHERE kind = 'dogv' AND ext_id = ?", (it.ext_id,)).fetchone()
            targets = [row["id"] if row else c.execute(
                "INSERT INTO processes(kind, ext_id, title, bloque, tipo, provincia, organo) VALUES('dogv',?,?,?,?,?,?)",
                (it.ext_id, it.title, it.bloque, it.tipo, it.provincia, it.organo)).lastrowid]
        for j, pid in enumerate(targets):
            c.execute(
                "INSERT INTO entries(process_id, email_id, bulletin_date, etapa, title, url, fase, fase_detalle,"
                " position, source) VALUES(?,?,?,?,?,?,?,?,?,'dogv')",
                (pid, email_id, bdate, it.ext_id, it.title, it.url, it.fase, it.fase_detalle, it.position * 10 + j))
            touched[pid] = it
    for pid, it in touched.items():
        _refresh_process(c, pid, it, bdate)
    return []


def _adopt_dogv(c: sqlite3.Connection, pid: int, it: Item) -> None:
    """Un procés nou del PROP es queda les disposicions del DOGV que el citaven i que havien arribat abans:
    les que estaven soltes s'hi mouen; les que ja anaven amb un altre procés (cita de dos) s'hi copien."""
    rows = c.execute(
        "SELECT e.id, e.email_id, e.etapa, e.title, p.id AS old_pid, p.kind AS pkind, p.organo AS porg"
        " FROM entries e JOIN processes p ON p.id = e.process_id"
        " WHERE e.source = 'dogv' AND e.process_id != ? ORDER BY e.id", (pid,)).fetchall()
    seen: set[tuple[int, str]] = set()
    for r in rows:
        key = (r["email_id"], r["etapa"])
        if key in seen or not dogv.related(r["title"], r["porg"], it.title, it.organo):
            continue
        seen.add(key)
        if r["pkind"] == "dogv":
            c.execute("UPDATE entries SET process_id = ? WHERE process_id = ?", (pid, r["old_pid"]))
            for up in c.execute("SELECT user_id FROM user_process WHERE process_id = ?", (r["old_pid"],)).fetchall():
                if not c.execute("SELECT 1 FROM user_process WHERE user_id = ? AND process_id = ?",
                                 (up["user_id"], pid)).fetchone():
                    c.execute("UPDATE user_process SET process_id = ? WHERE user_id = ? AND process_id = ?",
                              (pid, up["user_id"], r["old_pid"]))
            c.execute("DELETE FROM processes WHERE id = ?", (r["old_pid"],))
        else:
            pos = c.execute("SELECT MAX(position) AS m FROM entries WHERE email_id = ?", (r["email_id"],)).fetchone()["m"]
            c.execute(
                "INSERT INTO entries(process_id, email_id, bulletin_date, etapa, title, url, fase, fase_detalle,"
                " position, source) SELECT ?, email_id, bulletin_date, etapa, title, url, fase, fase_detalle, ?, source"
                " FROM entries WHERE id = ?", (pid, (pos or 0) + 1, r["id"]))


def item_for_filter(row: sqlite3.Row | dict) -> dict:
    keys = row.keys() if hasattr(row, "keys") else row
    get = (lambda k: row[k] if k in keys else "")
    return {"kind": get("kind"), "title": get("title"), "organo": get("organo"), "ambito": get("ambito"),
            "tipo": get("tipo"), "provincia": get("provincia"), "fase": get("fase")}


def _queue_notifications(c: sqlite3.Connection, email_id: int, late: bool) -> int:
    entries = c.execute(
        "SELECT e.id AS entry_id, e.process_id, e.title, e.fase, p.kind, p.organo, p.ambito, p.tipo, p.provincia"
        " FROM entries e JOIN processes p ON p.id = e.process_id WHERE e.email_id = ? ORDER BY e.position",
        (email_id,)).fetchall()
    users = c.execute("SELECT id FROM users").fetchall()
    rules = {}
    for f in c.execute("SELECT id, user_id, rule FROM filters WHERE active = 1").fetchall():
        rules.setdefault(f["user_id"], []).append((f["id"], filters.load(f["rule"])))
    count = 0
    ts = db.now()
    for u in users:
        uid = u["id"]
        new_candidates: set[int] = set()
        for e in entries:
            st = c.execute("SELECT status FROM user_process WHERE user_id = ? AND process_id = ?",
                           (uid, e["process_id"])).fetchone()
            status = st["status"] if st else None
            reason, fid = None, None
            if status == "siguiendo":
                reason = "seguimiento"
            elif status == "candidato" and e["process_id"] in new_candidates:
                reason = "candidato"   # otra fase del mismo proceso en el mismo boletín
            elif status is None:
                for fid_, rule in rules.get(uid, []):
                    if filters.matches(rule, item_for_filter(e)):
                        reason, fid = "candidato", fid_
                        c.execute("INSERT INTO user_process(user_id, process_id, status, since, filter_id)"
                                  " VALUES(?,?,?,?,?)", (uid, e["process_id"], "candidato", ts, fid))
                        new_candidates.add(e["process_id"])
                        break
            if reason:
                c.execute("INSERT OR IGNORE INTO notifications(user_id, entry_id, reason, filter_id, late, created_at)"
                          " VALUES(?,?,?,?,?,?)", (uid, e["entry_id"], reason, fid, int(late), ts))
                count += 1
    return count


def reparse_email(email_id: int) -> tuple[int, int]:
    """Torna a analitzar un sol correu guardat (amb les regles actuals: data, fases repetides…) sense tocar
    la resta. Esborra les seues entrades i els avisos d'elles, les torna a crear i refà les dates dels
    processos afectats. Torna (entrades abans, entrades ara)."""
    row = db.one("SELECT id, raw_file FROM emails WHERE id = ?", (email_id,))
    if row is None:
        raise ValueError(f"No hi ha cap correu amb id {email_id}")
    b = parse_eml((EMAILS_DIR / row["raw_file"]).read_bytes())
    with db.tx() as c:
        old = [r["process_id"] for r in c.execute("SELECT DISTINCT process_id FROM entries WHERE email_id = ?",
                                                  (email_id,)).fetchall()]
        before = c.execute("SELECT COUNT(*) AS n FROM entries WHERE email_id = ?", (email_id,)).fetchone()["n"]
        c.execute("DELETE FROM entries WHERE email_id = ?", (email_id,))
        c.execute("UPDATE emails SET bulletin_date = ? WHERE id = ?",
                  (b.bulletin_date.isoformat() if b.bulletin_date else None, email_id))
        _store_items(c, email_id, b)
        after = c.execute("SELECT COUNT(*) AS n FROM entries WHERE email_id = ?", (email_id,)).fetchone()["n"]
        c.execute("UPDATE emails SET n_items = ?, status = ?, kind = ?, number = ? WHERE id = ?",
                  (after, "ok" if after else "vacio", b.kind, b.number, email_id))
        for pid in old:
            if c.execute("SELECT 1 FROM entries WHERE process_id = ? LIMIT 1", (pid,)).fetchone():
                _refresh_process(c, pid, Item(**{f: "" for f in _ITEM_TEXT}, position=0, source=""), None)
            else:
                c.execute("DELETE FROM processes WHERE id = ?", (pid,))
    db.event("info", f"S'ha reanalitzat «{b.subject}»: {before} entrades abans, {after} ara")
    return before, after


_ITEM_TEXT = ("kind", "ext_id", "etapa", "title", "url", "fase", "fase_detalle", "bloque", "ambito", "tipo",
              "provincia", "organo")


def reparse_all() -> int:
    """Vuelve a analizar todos los .eml guardados (tras mejorar el analizador). No genera avisos."""
    rows = db.all("SELECT id, raw_file FROM emails ORDER BY bulletin_date, id")
    for r in rows:
        path = EMAILS_DIR / r["raw_file"]
        if not path.exists():
            continue
        b = parse_eml(path.read_bytes())
        with db.tx() as c:
            c.execute("DELETE FROM entries WHERE email_id = ?", (r["id"],))
            _store_items(c, r["id"], b)
            c.execute("UPDATE emails SET n_items = ?, unknown_links = ?, status = ?, kind = ?, number = ? WHERE id = ?",
                      (len(b.items), b.unknown_links, "ok" if b.items else "vacio", b.kind, b.number, r["id"]))
    with db.tx() as c:
        c.execute("DELETE FROM processes WHERE id NOT IN (SELECT DISTINCT process_id FROM entries)")
    db.event("info", f"S'han reanalitzat {len(rows)} butlletins")
    return len(rows)
