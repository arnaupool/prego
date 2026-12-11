"""Famílies de fases: agrupen les ~30 fases que publica el PROP (i els tipus de disposició del DOGV)
en uns pocs botons estables. Una fase nova que no encaixe en cap regla va a «Altres»."""
from __future__ import annotations

from .filters import norm
from .i18n import N_

PROP = {"bases": N_("Bases i terminis"), "comissio": N_("Comissió i tribunal"), "proves": N_("Proves"),
        "llistes": N_("Llistes i resultats"), "adjudicacio": N_("Adjudicacions"), "altres": N_("Altres")}
DOGV = {"resolucio": N_("Resolucions"), "anunci": N_("Anuncis"), "correccio": N_("Correccions"),
        "dogv-altres": N_("Altres")}
LABELS = PROP | DOGV

# En orde: guanya la primera regla que encaixa («Llista provisional. Termini d'al·legacions» és una llista,
# no una obertura de termini; «Correcció d'errors (convocatòria acte d'adjudicació)» és una correcció).
_PROP_RULES = (
    ("altres", ("correccio", "informacio", "nota informativa", "cessio de dades")),
    ("llistes", ("llista", "puntuacio", "proposta de resolucio", "aprovats", "resultat", "qualificacio")),
    ("adjudicacio", ("adjudicacio", "eleccio de desti", "acte unic")),
    ("comissio", ("comissio", "tribunal")),
    ("proves", ("examen", "aules", "prova", "exercici")),
    ("bases", ("bases", "termini", "ampliacio de places", "convocatoria")),
    ("llistes", ("nomenament",)),   # un nomenament que no és de comissió: el resultat del procés
)
_DOGV_RULES = (("resolucio", ("resolucio",)), ("anunci", ("anunci",)), ("correccio", ("correccio",)))


def family(fase: str | None, source: str = "") -> str:
    text = norm(fase or "")
    if source == "dogv" or text.startswith("dogv "):
        for key, words in _DOGV_RULES:
            if any(w in text for w in words):
                return key
        return "dogv-altres"
    for key, words in _PROP_RULES:
        if any(w in text for w in words):
            return key
    return "altres"


def counts(rows) -> list[tuple[str, int]]:
    """(família, quantes) en l'orde fix dels botons, només les que hi són."""
    n: dict[str, int] = {}
    for r in rows:
        k = family(r["fase"], r["source"])
        n[k] = n.get(k, 0) + 1
    return [(k, n[k]) for k in LABELS if k in n]
