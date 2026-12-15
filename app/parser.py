"""Analizador del «Butlletí de novetats PROP» de la Generalitat Valenciana.

El boletín sale de una plantilla fija: cada fila de la tabla lleva una clase CSS que dice qué es.
Se recorre en orden y se arrastra el contexto (bloque → ámbito → tipo/provincia → órgano) hasta
cada enlace, que es una convocatoria (id_emp + id_etapa) o un trámite (id_proc).

No hay IA ni heurísticas difusas: si la GVA cambia la plantilla, el resultado sale vacío y la app
avisa a los administradores.
"""
from __future__ import annotations

import email
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from email import policy
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

from . import dogv, seguretat

BASE_URL = "https://sede.gva.es/"
SUBJECT_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


@dataclass
class Item:
    kind: str            # "emp" (ocupación pública) o "proc" (procedimientos y servicios)
    ext_id: str          # id_emp o id_proc
    etapa: str           # id_etapa ("" en los trámites)
    title: str
    url: str
    fase: str            # texto en negrita: «Obertura de termini», «Bases i obertura de termini»…
    fase_detalle: str    # resto del texto de la fase (en trámites: «Procediment. Sol·licitud.»)
    bloque: str          # «Novetats d'ocupació pública» / «Novetats de procediments, serveis i enllaços»
    ambito: str          # «Administració i sector públic de la Generalitat», «Entitats locals…»
    tipo: str            # «Oposició», «Anunci difícil cobertura (ADC)»… (vacío en entidades locales)
    provincia: str       # solo en entidades locales
    organo: str          # conselleria, ayuntamiento, universidad, organismo…
    position: int        # orden dentro del boletín
    source: str = "prop"  # «prop» o «dogv» (disposiciones del DOGV: kind «dogv», ext_id = signatura)


@dataclass
class Bulletin:
    message_id: str
    subject: str
    bulletin_date: date | None
    sent_at: datetime | None
    html: str
    items: list[Item] = field(default_factory=list)
    unknown_links: int = 0   # enlaces de convocatorias que no se han sabido leer
    kind: str = "prop"       # «prop» (Butlletí de novetats PROP) o «dogv» (alerta del Portal del DOGV)
    number: str = ""         # número del DOGV
    subject_date: date | None = None   # data de l'assumpte quan no s'ha fet servir (era posterior a l'enviament)
    repeated: int = 0        # fases que ja s'havien publicat en un butlletí anterior (no es guarden)
    authentic: bool = True   # firma DKIM/SPF de gva.es comprovada pel servidor que el rep (vegeu seguretat)
    sender: str = ""


def clean(text: str) -> str:
    """Espacios y tabuladores colapsados, sin puntos repetidos al final."""
    text = re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()
    text = re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)   # «Administració.. Borsa», sin tocar «...»
    return text


def _strip_dot(text: str) -> str:
    return text[:-1].rstrip() if text.endswith(".") else text


def _cell_text(td: Tag) -> str:
    """Texto de una celda de cabecera (la de «grupo» lleva un <p>&nbsp;</p> delante)."""
    parts = [clean(p.get_text()) for p in td.find_all("p")] or [clean(td.get_text())]
    return " ".join(p for p in parts if p)


def html_from_message(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html",))
    if part is None:
        return ""
    return part.get_content()


def parse_eml(raw: bytes) -> Bulletin:
    msg = email.message_from_bytes(raw, policy=policy.default)
    subject = clean(str(msg.get("Subject", "")))
    message_id = clean(str(msg.get("Message-ID", ""))).strip("<>")
    sent_at = None
    try:
        if msg.get("Date"):
            sent_at = parsedate_to_datetime(str(msg["Date"]))
    except (TypeError, ValueError):
        pass
    bdate = None
    m = SUBJECT_DATE.search(subject)
    if m:
        try:
            bdate = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            bdate = None
    future = None
    if bdate is not None and sent_at is not None and bdate > sent_at.date():
        # El PROP va enviar el 15/12/2026 un «Butlletí de novetats PROP de 31/12/2026» amb 600 fases ja
        # publicades: una data posterior a l'enviament no és de fiar, mana la de l'enviament.
        future, bdate = bdate, sent_at.date()
    if bdate is None and sent_at is not None:
        bdate = sent_at.date()
    html = html_from_message(msg)
    if dogv.is_dogv(subject, str(msg.get("From", ""))):
        number, ddate = dogv.subject_info(subject)
        b = Bulletin(message_id=message_id, subject=subject, bulletin_date=ddate or (sent_at.date() if sent_at else None),
                     sent_at=sent_at, html=html, kind="dogv", number=number)
        found, b.unknown_links = dogv.parse_html(html)
        b.items = [Item(**d, position=i, source="dogv") for i, d in enumerate(found)]
        b.authentic, b.sender = seguretat.authentic(msg), clean(str(msg.get("From", "")))
        return b
    b = Bulletin(message_id=message_id, subject=subject, bulletin_date=bdate, sent_at=sent_at, html=html,
                 subject_date=future)
    b.items, b.unknown_links = parse_html(html)
    b.authentic, b.sender = seguretat.authentic(msg), clean(str(msg.get("From", "")))
    return b


def _classes(tag: Tag) -> set[str]:
    return set(tag.get("class") or [])


def _ids(url: str) -> tuple[str, str, str] | None:
    """(kind, ext_id, etapa) a partir del enlace a la sede."""
    q = parse_qs(urlparse(url).query)
    if "id_emp" in q:
        return "emp", q["id_emp"][0], (q.get("id_etapa") or [""])[0]
    if "id_proc" in q:
        return "proc", q["id_proc"][0], ""
    return None


def _prefix_text(span: Tag, link: Tag) -> str:
    """Texto que hay en el span.enlace antes del <a>: el organismo cuando no hay fila de órgano
    («ILLES BALEARS. Consejería…», «Oficina Europea…», la conselleria en negrita de los trámites)."""
    parts = []
    for node in span.children:
        if node is link:
            break
        parts.append(node.get_text() if isinstance(node, Tag) else str(node))
    return _strip_dot(clean("".join(parts)))


def parse_html(html: str) -> tuple[list[Item], int]:
    soup = BeautifulSoup(html, "html.parser")
    ctx = {"bloque": "", "ambito": "", "tipo": "", "provincia": "", "organo": ""}
    items: list[Item] = []
    unknown = 0
    for el in soup.find_all(["td", "span"]):
        cls = _classes(el)
        if el.name == "td":
            if "grupo" in cls:
                ctx = {"bloque": _cell_text(el), "ambito": "", "tipo": "", "provincia": "", "organo": ""}
            elif "apartado" in cls:
                ctx.update(ambito=_cell_text(el), tipo="", provincia="", organo="")
            elif "tipo" in cls:
                ctx.update(tipo=_cell_text(el), provincia="", organo="")
            elif "provincia" in cls:
                ctx.update(provincia=_cell_text(el), organo="")
            elif "organo" in cls:
                ctx.update(organo=_cell_text(el))
            continue
        if "enlace" not in cls:
            continue
        link = el.find("a", href=True)
        if link is None:
            continue
        url = urljoin(BASE_URL, link["href"].strip())
        ids = _ids(url)
        if ids is None or not seguretat.is_gva_url(url):   # res de «javascript:…» ni d'altres webs
            unknown += 1
            continue
        kind, ext_id, etapa = ids
        organo = ctx["organo"] or _prefix_text(el, link)
        fase, detalle = "", ""
        sib = el.find_next_sibling("span")
        if sib is not None and "tipo" in _classes(sib):
            bold = sib.find("b")
            fase = _strip_dot(clean(bold.get_text())) if bold else _strip_dot(clean(sib.get_text()))
            if bold:
                rest = "".join(
                    (n.get_text() if isinstance(n, Tag) else str(n)) for n in sib.children if n is not bold
                )
                detalle = _strip_dot(clean(rest).strip(". "))
        items.append(Item(
            kind=kind, ext_id=ext_id, etapa=etapa, title=_strip_dot(clean(link.get_text())), url=url,
            fase=fase, fase_detalle=detalle, bloque=ctx["bloque"], ambito=ctx["ambito"], tipo=ctx["tipo"],
            provincia=ctx["provincia"], organo=organo, position=len(items),
        ))
    return items, unknown


def looks_like_bulletin(subject: str, sender: str = "") -> bool:
    s = subject.lower()
    return ("novetats prop" in s or "novedades prop" in s or "subscripcion_prop@gva.es" in sender.lower()
            or dogv.is_dogv(subject, sender))


__all__ = ["Bulletin", "Item", "parse_eml", "parse_html", "looks_like_bulletin", "clean", "NavigableString"]
