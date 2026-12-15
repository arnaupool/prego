"""Què diu una disposició del DOGV, a partir del títol i de l'organisme.

Els títols de la secció II.A segueixen unes fórmules fixes:
- «RESOLUCIÓ de 2 de desembre de 2026, de la Direcció General de Funció Pública, per la qual es convoca…»
- «ANUNCI de les bases de la convocatòria del procés selectiu de… d'onze places d'agent de policia local»
- «ORDE 28/2026, de 20 de novembre, …, per la qual es deixa sense efecte…»

La part que diu què es fa (l'acte) va darrere de «per la qual»/«pel qual» en les resolucions i ordes, i
darrere del tipus de document en els anuncis. D'ahí ixen l'acte (convocatòria, llistes, tribunal…), el
tipus de procés amb el mateix vocabulari del PROP (perquè els filtres per tipus servisquen per a les dues
fonts), la província, el nombre de places i el grup.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import geo
from .filters import norm

# Acte → etiqueta que es guarda com a fase («DOGV: Convocatòria i bases»). En orde: guanya la primera
# regla que encaixa amb la part dispositiva del títol.
ACTES = {
    "correccio": "Correcció d'errades",
    "anullacio": "Anul·lació o desert",
    "adjudicacio": "Adjudicació i destins",
    "llistes": "Llista d'admesos",
    "comissio": "Tribunal o comissió",
    "resultats": "Aprovats i nomenaments",
    "borsa": "Borsa de treball",
    "oep": "Oferta d'ocupació pública",
    "convocatoria": "Convocatòria i bases",
    "altres": "Disposició",
}
_ACTE_RULES = (
    ("anullacio", r"deixa sense efecte|declaren? deserts?|\banulla|\brevoca|desisti"),
    ("adjudicacio", r"adjudi(quen|cacio)|eleccio de desti|\bdestins\b|\bdestinacions\b"),
    ("llistes", r"\badmes(os|es)?\b.*\bexclos(os|es)?\b"
                r"|llist\w* (provisional|definitiv)\w* d (admes|persones admes|persones aspirants admes)"),
    ("comissio", r"\btribunal\b|organ tecnic de seleccio|comissio (de seleccio|de valoracio|tecnica|qualificadora)"),
    ("resultats", r"han superat|han aprovat|\baprovats\b|\baprovades\b|resultat|relacio complementaria"
                  r"|qualificacions|puntuacio|\bnomen(a|en)\b|nomenament"),
    ("borsa", r"\bbors(a|es)\b"),
    ("oep", r"\b(aprovacio|aprova|addenda|rectificacio|modificacio)\b(?: \w+){0,3} oferta d ocupacio"),
    ("convocatoria", r"convo[cq]|\bbases\b|provisio|cobertura|oferta publica de"),
)
# El tipus de procés amb els mateixos noms que fa servir el PROP (columna «tipo»).
_TIPUS_RULES = (
    ("Anunci difícil cobertura (ADC)", r"dificil cobertura"),
    ("Lliure designació", r"lliure designacio"),
    ("Concurs de trasllats", r"concurs (ordinari|de trasllats)"),
    ("Concurs específic de mèrits", r"concurs especific"),
    ("Borsa de treball", r"\bbors(a|es)\b"),
    ("Procés d'estabilització", r"estabilitzacio"),
    ("Contractació laboral temporal", r"contractacio temporal|laboral temporal|contracte laboral"),
    ("Contractació laboral indefinida", r"contractacio indefinida|laboral fix|associat indefinit"),
    ("Oposició", r"\boposicio\b"),
)
_PROVINCIES = {"03": "Alacant/Alicante", "12": "Castelló/Castellón", "46": "València/Valencia"}
_PROV_AL_FINAL = re.compile(r"\b(?:de|d)\s+(valencia|castello|castellon|alacant|alicante)(?: de la plana)?$")
_NUMS = {"un": 1, "una": 1, "dos": 2, "dues": 2, "tres": 3, "quatre": 4, "cinc": 5, "sis": 6, "set": 7,
         "huit": 8, "vuit": 8, "nou": 9, "deu": 10, "onze": 11, "dotze": 12, "tretze": 13, "catorze": 14,
         "quinze": 15, "setze": 16, "vint": 20}
_PLACES = re.compile(r"\b(" + "|".join(_NUMS) + r"|\d{1,4}) (placa|places|lloc|llocs)\b")
_SUBGRUP = re.compile(r"\b([ABC][12])(?![\w/])")
_GRUP = re.compile(r"\bgrup ([ABCE])\b", re.I)
_DOC = re.compile(r"^(correccio d errades|resolucio|anunci|acord|orde|decret|edicte|instruccio|correccio)\b")
_CLAUSE = re.compile(r"\b(per la qual|pel qual|per el qual|per mitja de la qual)\b")
_CLAUSE_FEBLE = re.compile(r"\bper a\b")   # «RESOLUCIÓ d'1 de desembre, per a la substitució de…»


@dataclass
class Info:
    acte: str          # clau d'ACTES
    tipo: str          # vocabulari del PROP, o «»
    provincia: str     # «València/Valencia»…, o «»
    places: int | None
    grups: list[str]   # «A1», «C2»… o «grup A» si no diu el subgrup

    @property
    def fase(self) -> str:
        return ACTES[self.acte]

    def detall(self, doc_type: str) -> str:
        """«Resolució · 2 places · A1»"""
        parts = [doc_type]
        if self.places:
            parts.append("1 plaça" if self.places == 1 else f"{self.places} places")
        parts += self.grups
        return " · ".join(p for p in parts if p)


def dispositive(text: str) -> str:
    """La part del títol (normalitzat) que diu què es fa."""
    if _DOC.match(text) and not text.startswith(("anunci", "correccio")):
        m = _CLAUSE.search(text) or _CLAUSE_FEBLE.search(text)
        if m:
            return text[m.end():].strip()
    m = _DOC.match(text)
    return text[m.end():].strip() if m else text


def acte(title: str) -> str:
    text = norm(title)
    if text.startswith("correccio"):
        return "correccio"
    core = dispositive(text)
    for key, pattern in _ACTE_RULES:
        if re.search(pattern, core):
            return key
    return "altres"


def tipus(title: str) -> str:
    text = norm(title)
    if "promocio interna" in text and "torn lliure" not in text and "acces lliure" not in text:
        return "Promoció interna"
    return next((name for name, pattern in _TIPUS_RULES if re.search(pattern, text)), "")


def provincia(organo: str) -> str:
    code = geo.locate(organo)
    if code:
        return _PROVINCIES.get(code[:2], "")
    m = _PROV_AL_FINAL.search(norm(organo))
    return _PROVINCIES.get(geo.province_code(m.group(1)), "") if m else ""


def places(title: str) -> int | None:
    m = _PLACES.search(norm(title))
    if not m:
        return None
    n = m.group(1)
    return int(n) if n.isdigit() else _NUMS[n]


def grups(title: str) -> list[str]:
    subs = sorted(set(_SUBGRUP.findall(title)))
    if subs:
        return subs
    return [f"grup {g.upper()}" for g in sorted(set(_GRUP.findall(title)))]


def extract(title: str, organo: str) -> Info:
    return Info(acte(title), tipus(title), provincia(organo), places(title), grups(title))


# ------------------------------------------------------------------ títol curt per a les llistes

_ART = r"(?:l['’]|la\s+|les\s+|el\s+|els\s+)?"
_DOC_HEAD = re.compile(r"^(?:RESOLUCIÓ|ACORD|ORDE|DECRET|EDICTE|INSTRUCCIÓ)\b.*?,?\s+"
                       r"(?:per la qual|pel qual|per el qual|per mitjà de la qual)\s+(?:es\s+|s['’])?", re.I | re.S)
_DOC_PER_A = re.compile(r"^(?:RESOLUCIÓ|ACORD|ORDE|DECRET)\b[^,]*,\s+per a\s+", re.I)   # «…, per a la substitució»
_ANUNCI_HEAD = re.compile(r"^ANUNCI\s+(?:del?\s+[^,]{0,120}?\bsobre\s+" + _ART  # «ANUNCI del Consorci… sobre l'aprovació»
                          + r"|de\s+" + _ART + r"|sobre\s+" + _ART + r")", re.I)
_CORRECCIO_HEAD = re.compile(r"^CORRECCIÓ D['’]ERRADES\s+(?:de\s+)?" + _ART, re.I)


def short_title(title: str) -> str:
    """Títol sense el tipus de document, la data ni l'òrgan que el signa (ja ixen en altres llocs):
    «RESOLUCIÓ de 2 de desembre de 2026, de la Subsecretaria, per la qual es designen…» → «Designen…».
    Si no reconeix la fórmula, torna el títol tal qual."""
    t = title.strip()
    m = _CORRECCIO_HEAD.match(t)
    if m:
        rest = t[m.end():]
        return "Correcció d'errades: " + short_title(rest[:1].upper() + rest[1:])
    m = _DOC_HEAD.match(t) or _DOC_PER_A.match(t) or _ANUNCI_HEAD.match(t)
    if not m or m.end() >= len(t):
        return t
    rest = t[m.end():].lstrip(" ,")
    return rest[:1].upper() + rest[1:]
