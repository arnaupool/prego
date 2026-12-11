"""Localitat d'un procés per al mapa, a partir de l'òrgan convocant.

Les dades de app/static/mapa/ són els 542 municipis de la Comunitat Valenciana (codi INE, nom i un punt
interior), derivades de les línies límit de l'IGN (CC BY 4.0) via el conjunt «georef-spain-municipio».

L'òrgan arriba de dos maneres:
- PROP, entitats locals: el nom oficial de l'INE, amb l'article al final i els noms bilingües separats per
  una barra («Romana, la», «Alcoi/Alcoy», «Alcora, l'»).
- DOGV: «Ajuntament de Meliana», «Ajuntament d'Altea».
Les universitats van a la localitat del seu campus principal. La resta (conselleries, altres comunitats,
mancomunitats, consorcis...) no té localitat.
"""
from __future__ import annotations

import calendar
import json
import re
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from .filters import norm
from .i18n import N_, _, ngettext

DATA_DIR = Path(__file__).parent / "static" / "mapa"

PROVINCES = {"03": "Alacant", "12": "Castelló", "46": "València"}
_PROV_BY_NAME = {"alacant": "03", "alicante": "03", "castello": "12", "castellon": "12",
                 "valencia": "46"}

# Òrgans que no són ajuntaments però tenen una seu clara
_ORGANS = {
    "universitat d alacant": "03122",          # Sant Vicent del Raspeig
    "universidad de alicante": "03122",
    "universitat de valencia": "46250",
    "universitat politecnica de valencia": "46250",
    "universitat jaume i": "12040",
    "universitat miguel hernandez": "03065",    # Elx
    "universidad miguel hernandez": "03065",
}

_ARTICLES = ("el", "la", "els", "les", "l", "los", "las")
_PREFIX = re.compile(r"^(excm[a-z]*\s+|il lm[a-z]*\s+)?(ajuntament|ayuntamiento)\s+(de|d)\s+")


@lru_cache(maxsize=1)
def municipalities() -> dict[str, dict]:
    """{codi INE: {"n": nom, "p": [lon, lat]}}"""
    return json.loads((DATA_DIR / "municipis.json").read_text(encoding="utf-8"))


def _variants(name: str) -> set[str]:
    """Formes normalitzades d'un nom: tal qual i sense l'article inicial."""
    n = norm(name)
    out = {n}
    first, _, rest = n.partition(" ")
    if first in _ARTICLES and rest:
        out.add(rest)
    return out


@lru_cache(maxsize=1)
def _index() -> dict[str, list[str]]:
    idx: dict[str, list[str]] = {}
    for code, m in municipalities().items():
        for v in _variants(m["n"]):
            idx.setdefault(v, []).append(code)
    return idx


def _uninvert(part: str) -> str:
    """«Romana, la» → «la Romana»; «Alcora, l'» → «l'Alcora»."""
    m = re.match(r"^(.*),\s*(el|la|els|les|l'|los|las)$", part.strip(), re.IGNORECASE)
    if not m:
        return part.strip()
    art = m.group(2)
    return f"{art}{m.group(1)}" if art.endswith("'") else f"{art} {m.group(1)}"


def province_code(provincia: str) -> str:
    return _PROV_BY_NAME.get(norm(provincia).split(" ")[0], "") if provincia else ""


@lru_cache(maxsize=4096)
def locate(organo: str, provincia: str = "") -> str | None:
    """Codi INE del municipi de l'òrgan, o None si no en té (o no es pot saber amb seguretat)."""
    if not organo:
        return None
    key = norm(organo)
    for prefix, code in _ORGANS.items():
        if key.startswith(prefix):
            return code
    prov = province_code(provincia)
    idx = _index()
    for part in organo.split("/"):
        cleaned = _PREFIX.sub("", norm(_uninvert(part)))
        codes = idx.get(cleaned)
        if not codes:
            continue
        if prov:
            codes = [c for c in codes if c.startswith(prov)] or codes
        if len(codes) == 1:
            return codes[0]
    return None


# ------------------------------------------------------------------ periodes i agregació per al mapa

PERIODS = {"30d": N_("30 dies"), "3m": N_("3 mesos"), "6m": N_("6 mesos"), "12m": N_("12 mesos"), "tot": N_("Tot")}
DEFAULT_PERIOD = "3m"
_PERIOD_RE = re.compile(r"^(\d{1,3})([dm])$")


def parse_period(value: str, today: date) -> tuple[str, str | None]:
    """«30d», «3m», «tot»... → (clau normalitzada, data mínima ISO o None per a tot)."""
    value = (value or "").strip().lower()
    if value == "tot":
        return "tot", None
    m = _PERIOD_RE.match(value)
    if not m or int(m.group(1)) == 0:
        return parse_period(DEFAULT_PERIOD, today)
    n, unit = min(int(m.group(1)), 240), m.group(2)
    if unit == "d":
        return f"{n}d", (today - timedelta(days=n)).isoformat()
    month = today.month - n
    year = today.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    day = min(today.day, calendar.monthrange(year, month)[1])
    return f"{n}m", date(year, month, day).isoformat()


def period_label(key: str) -> str:
    if key == "tot":
        return _("Tot")
    n, unit = int(key[:-1]), key[-1]
    if unit == "d":
        return ngettext("últim %(num)s dia", "últims %(num)s dies", n)
    return ngettext("últim %(num)s mes", "últims %(num)s mesos", n)


def processes_in_period(conn_rows: list) -> tuple[dict[str, list], list]:
    """Reparteix les files de processos per municipi. Torna ({codi: [files]}, [files sense localitat])."""
    by_mun: dict[str, list] = {}
    loose: list = []
    for r in conn_rows:
        code = locate(r["organo"], r["provincia"])
        (by_mun.setdefault(code, []) if code else loose).append(r)
    return by_mun, loose
