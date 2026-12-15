"""Alertes del Portal del DOGV («Avís de l'alerta … DOGV núm. 10511, d'/de 10.12.2026»).

El correu té una estructura fixa: un <h4> amb fons gris per a la secció («II. AUTORITATS I PERSONAL»),
un <h4> per a l'apartat («A) OFERTES D'OCUPACIÓ PÚBLICA…»), un <h4> per a cada organisme i, davall,
un <p><a href="…resultat-dogv?signatura=2026/38026">títol</a></p> per cada disposició.

Del títol se n'extrau l'acte (convocatòria, llistes, tribunal…), que es guarda com a fase
(«DOGV: Llista d'admesos»), el tipus de procés i la província (vegeu dogv_extract).
Cada disposició és un document solt. Quan cita una convocatòria de la Generalitat que
també és al PROP (mateix tipus i número, mateix òrgan i, si tots dos el porten, mateix codi de cos),
es relaciona amb eixe procés. Si no, queda com a disposició del DOGV.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from . import dogv_extract, seguretat
from .filters import norm

SENDER = "portal_dogv@gva.es"
SUBJECT_INFO = re.compile(r"DOGV\s+n[úu]m\.?\s*(\d+).*?(\d{1,2})\.(\d{1,2})\.(\d{4})", re.I | re.S)
FASE_PREFIX = "DOGV"
DOC_TYPES = ("CORRECCIÓ D'ERRADES", "CORRECCIÓ D’ERRADES", "RESOLUCIÓ", "ANUNCI", "ACORD", "ORDE", "DECRET",
             "EDICTE", "CORRECCIÓ", "INSTRUCCIÓ")


def is_dogv(subject: str, sender: str = "") -> bool:
    return "portal del dogv" in subject.lower() or SENDER in sender.lower()


def subject_info(subject: str) -> tuple[str, date | None]:
    """(número de DOGV, data) a partir de l'assumpte."""
    m = SUBJECT_INFO.search(subject)
    if not m:
        return "", None
    try:
        return m.group(1), date(int(m.group(4)), int(m.group(3)), int(m.group(2)))
    except ValueError:
        return m.group(1), None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def doc_type(title: str) -> str:
    """«RESOLUCIÓ de 30 de novembre…» → «Resolució»."""
    upper = title.upper()
    for t in DOC_TYPES:
        if upper.startswith(t):
            return t.capitalize().replace("’", "'")
    return "Disposició"


def parse_html(html: str) -> tuple[list[dict], int]:
    """Torna (disposicions, enllaços sense signatura). Cada disposició és un dict amb els camps d'Item."""
    soup = BeautifulSoup(html, "html.parser")
    section = apartat = organo = ""
    items: list[dict] = []
    unknown = 0
    for el in soup.find_all(["h4", "p"]):
        if el.name == "h4":
            text = _clean(el.get_text(" "))
            if "background" in (el.get("style") or ""):
                section, apartat, organo = text, "", ""
            elif re.match(r"^[A-Z]\)\s", text) and not organo:
                apartat = text
            else:
                organo = text
            continue
        a = el.find("a", href=True)
        if a is None or "resultat-dogv" not in a["href"]:
            continue
        sig = (parse_qs(urlparse(a["href"]).query).get("signatura") or [""])[0]
        if not sig or not seguretat.is_gva_url(a["href"].strip()):   # res de «javascript:…» ni d'altres webs
            unknown += 1
            continue
        title = _clean(a.get_text(" "))
        title = title[:-1].rstrip() if title.endswith(".") else title
        info = dogv_extract.extract(title, organo)
        items.append({
            "kind": "dogv", "ext_id": sig, "etapa": "", "title": title, "url": a["href"].strip(),
            "fase": f"{FASE_PREFIX}: {info.fase}", "fase_detalle": info.detall(doc_type(title)),
            "bloque": " · ".join(x for x in ("DOGV", section, apartat) if x),
            "ambito": "", "tipo": info.tipo, "provincia": info.provincia, "organo": organo,
        })
    return items, unknown


# ------------------------------------------------------------------ relació amb els processos del PROP

YEAR = r"(\d{1,4})\s*/\s*(\d{2}(?:\d{2})?)\b"
CODE = re.compile(r"\b([ABC]\d(?:-\d{2}){1,2})\b")


def _num(n: str, y: str) -> tuple[str, str]:
    return n.lstrip("0") or "0", y[-2:]


def prop_refs(title: str) -> set[tuple[str, str, str]]:
    """Referències d'un procés del PROP: («op»|«ct»|«adc»|«aut»|«ld», número, any amb dos xifres)."""
    t = title.strip()
    m = re.match(r"^Convocat[oò]ria\s+" + YEAR, t, re.I)
    if m:
        return {("op", *_num(*m.groups()))}
    m = re.match(r"^(ADC|AUT|LD)\s+" + YEAR, t, re.I)
    if m:
        return {(m.group(1).lower(), *_num(m.group(2), m.group(3)))}
    m = re.match(r"^Concurs de trasllats\b.*?" + YEAR, t, re.I)
    if m:
        return {("ct", *_num(*m.groups()))}
    return set()


def dogv_refs(title: str) -> set[tuple[str, str, str]]:
    """Referències que cita una disposició del DOGV, amb el mateix format que prop_refs."""
    t = title
    refs: set[tuple[str, str, str]] = set()
    low = t.lower()
    if re.search(r"concurs (ordinari|de trasllats)", low):
        for n, y in re.findall(r"concurs (?:ordinari|de trasllats)[^.;]*?(?:n[uú]mero\s+)?" + YEAR, t, re.I):
            refs.add(("ct", *_num(n, y)))
    if "lliure designaci" in low:
        for n, y in re.findall(r"convocat[oò]ria\s+(?:n[uú]mero\s+)?" + YEAR, t, re.I):
            refs.add(("ld", *_num(n, y)))
    elif "difícil cobertura" in low or "dificil cobertura" in low:
        for n, y in re.findall(r"(?:ADC|convocat[oò]ria)\s+(?:n[uú]mero\s+)?" + YEAR, t, re.I):
            refs.add(("adc", *_num(n, y)))
    elif not refs:
        # «convocatòria 54/25», «convocatòries 42/26 i 43/26»
        for m in re.finditer(r"convocat[oò]ri(?:a|es)\s+((?:\d{1,4}\s*/\s*\d{2,4}(?:\s*(?:,|i|y)\s*)?)+)", t, re.I):
            for n, y in re.findall(YEAR, m.group(1)):
                refs.add(("op", *_num(n, y)))
    return refs


def codes(title: str) -> set[str]:
    return set(CODE.findall(title))


def codes_compatible(a: set[str], b: set[str]) -> bool:
    """Si tots dos porten codi de cos, n'han de compartir un (A2-04 és compatible amb A2-04-03)."""
    if not a or not b:
        return True
    return any(x.startswith(y) or y.startswith(x) for x in a for y in b)


def related(doc_title: str, doc_organo: str, proc_title: str, proc_organo: str) -> bool:
    refs = dogv_refs(doc_title)
    if not refs or not (refs & prop_refs(proc_title)):
        return False
    if norm(doc_organo) != norm(proc_organo):
        return False
    return codes_compatible(codes(doc_title), codes(proc_title))
