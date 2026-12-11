"""Xifres de la pestanya Dades: publicacions per dia, per tipus, per municipi i per òrgan en un periode."""
from __future__ import annotations

from collections import Counter

from . import db, fases, geo

TOP = 10


def _publications(since: str | None) -> list:
    """Una fila per publicació. Una disposició del DOGV que cita dos processos del PROP té dues entrades
    (una per procés) però és una sola publicació: es compta una vegada."""
    rows = db.all(
        "SELECT e.id, e.email_id, e.etapa, e.source, e.fase, e.bulletin_date, p.kind, p.tipo, p.organo, p.provincia"
        " FROM entries e JOIN processes p ON p.id = e.process_id"
        + (" WHERE e.bulletin_date >= ?" if since else "") + " ORDER BY e.bulletin_date, e.email_id, e.position",
        (since,) if since else ())
    seen, out = set(), []
    for r in rows:
        key = ("d", r["email_id"], r["etapa"]) if r["source"] == "dogv" and r["etapa"] else ("e", r["id"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _top(counter: Counter, n: int = TOP) -> list[tuple[str, int]]:
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]


def stats(since: str | None) -> dict:
    rows = _publications(since)
    days = [r["d"] for r in db.all(
        "SELECT DISTINCT bulletin_date AS d FROM emails WHERE bulletin_date IS NOT NULL"
        + (" AND bulletin_date >= ?" if since else "") + " ORDER BY d", (since,) if since else ())]
    per_day = {d: {"prop": 0, "dogv": 0} for d in days}
    for r in rows:
        per_day.setdefault(r["bulletin_date"], {"prop": 0, "dogv": 0})["dogv" if r["source"] == "dogv" else "prop"] += 1
    prop = [r for r in rows if r["source"] != "dogv"]
    fam = Counter(fases.family(r["fase"], r["source"]) for r in prop)
    dogv_fam = Counter(fases.family(r["fase"], r["source"]) for r in rows if r["source"] == "dogv")
    municipalities = geo.municipalities()
    places: Counter = Counter()
    for r in rows:
        code = geo.locate(r["organo"], r["provincia"]) if r["kind"] != "dogv" else None
        if code:
            places[code] += 1
    new = db.one("SELECT COUNT(*) AS n FROM processes WHERE kind != 'dogv'"
                 + (" AND first_date >= ?" if since else ""), (since,) if since else ())["n"]
    return {
        "total": len(rows),
        "prop": len(prop),
        "dogv": len(rows) - len(prop),
        "days": len(days),
        "avg": round(len(rows) / len(days), 1) if days else 0,
        "new": new,
        "per_day": [(d, v["prop"], v["dogv"]) for d, v in sorted(per_day.items())],
        "families": [(k, fam[k]) for k in fases.PROP if fam[k]],
        "dogv_families": [(k, dogv_fam[k]) for k in fases.DOGV if dogv_fam[k]],
        "tipus": _top(Counter(r["tipo"] for r in prop if r["tipo"])),
        "municipis": [(code, municipalities[code]["n"], n) for code, n in _top(places)],
        "organs": _top(Counter(r["organo"] for r in rows if r["organo"])),
    }
