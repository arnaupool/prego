"""Filtros de cada usuario.

Una regla (JSON en filters.rule) tiene estos campos; los vacíos no restringen nada y todos se combinan con Y:

- terms:      líneas de palabras. Coincide si ALGUNA línea tiene TODAS sus palabras en el título o el órgano.
- exclude:    líneas de palabras. Si ALGUNA línea encaja (mismas reglas), el filtro no coincide.
- kinds:      ["emp"] ocupación pública, ["proc"] procedimientos, ["dogv"] disposiciones del DOGV sin
              proceso del PROP; vacío = todos.
- ambitos, tipos, provincias: valores exactos tal como salen en el boletín (cualquiera de ellos).
- organo:     líneas; el órgano debe contener alguna.
- fase:       líneas; la fase debe contener alguna (p. ej. «obertura de termini»).

Las comparaciones no distinguen mayúsculas ni acentos, y se buscan como trozos de palabra:
«tecnic» encaja con «Tècnic/a» y «tècnics».
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Mapping

from .i18n import N_, _

KINDS = {"emp": N_("ocupació"), "proc": N_("tràmits"), "dogv": "DOGV"}
FIELDS_LIST = ("terms", "exclude", "kinds", "ambitos", "tipos", "provincias", "organo", "fase")


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("·", "").replace("l.l", "ll")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _lines(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    return [v.strip() for v in (value or []) if str(v).strip()]


def clean_rule(raw: Mapping[str, Any]) -> dict[str, list[str]]:
    rule = {k: _lines(raw.get(k)) for k in FIELDS_LIST}
    rule["kinds"] = [k for k in rule["kinds"] if k in KINDS]
    return rule


def load(rule_json: str) -> dict[str, list[str]]:
    try:
        return clean_rule(json.loads(rule_json or "{}"))
    except ValueError:
        return clean_rule({})


def is_empty(rule: Mapping[str, list[str]]) -> bool:
    """Una regla sin ningún criterio coincidiría con todo: no se permite guardarla activa."""
    return not any(rule.get(k) for k in FIELDS_LIST if k not in ("exclude",))


def _line_hits(line: str, haystack: str) -> bool:
    words = norm(line).split()
    return bool(words) and all(w in haystack for w in words)


def matches(rule: Mapping[str, list[str]], item: Mapping[str, Any]) -> bool:
    """item: cualquier cosa con kind, title, organo, ambito, tipo, provincia, fase."""
    if is_empty(rule):
        return False
    haystack = " " + norm(f"{item.get('title', '')} {item.get('organo', '')}") + " "
    if rule.get("kinds") and item.get("kind") not in rule["kinds"]:
        return False
    for key, field in (("ambitos", "ambito"), ("tipos", "tipo"), ("provincias", "provincia")):
        allowed = rule.get(key)
        if allowed and norm(item.get(field, "")) not in {norm(a) for a in allowed}:
            return False
    if rule.get("organo"):
        organo = norm(item.get("organo", ""))
        if not any(norm(o) in organo for o in rule["organo"]):
            return False
    if rule.get("fase"):
        fase = norm(item.get("fase", ""))
        if not any(norm(f) in fase for f in rule["fase"]):
            return False
    if rule.get("terms") and not any(_line_hits(t, haystack) for t in rule["terms"]):
        return False
    if any(_line_hits(x, haystack) for x in rule.get("exclude", [])):
        return False
    return True


def describe(rule: Mapping[str, list[str]]) -> str:
    """Resumen legible para las listas."""
    parts = []
    if rule.get("terms"):
        parts.append(_("paraules: %(llista)s", llista=" | ".join(rule["terms"])))
    if rule.get("exclude"):
        parts.append(_("sense: %(llista)s", llista=" | ".join(rule["exclude"])))
    if rule.get("kinds"):
        parts.append(_(" i ").join(_(KINDS[k]) for k in KINDS if k in rule["kinds"]))
    for key, label in (("ambitos", N_("àmbit: %(llista)s")), ("tipos", N_("tipus: %(llista)s")),
                       ("provincias", N_("província: %(llista)s")), ("organo", N_("òrgan: %(llista)s")),
                       ("fase", N_("fase: %(llista)s"))):
        if rule.get(key):
            parts.append(_(label, llista=" | ".join(rule[key])))
    return " · ".join(p for p in parts if p) or _("sense criteris")
