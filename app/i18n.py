"""Idioma de la interfície i dels avisos: valencià (el text del codi) o castellà (diccionari i18n_es.json).

Els textos s'escriuen en valencià i es marquen amb _() (Python i plantilles) o ngettext() si depenen d'un
número. Les variables van com a %(nom)s. L'idioma actiu és per a cada petició o cada avís (contextvar):
el posa el middleware amb la preferència de l'usuari, i notify.py l'agafa de la persona que rep l'avís.

El contingut dels butlletins (títols, fases, òrgans) no es tradueix: arriba així de la GVA.
"""
from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterator

LANGS = {"va": "Valencià", "es": "Castellano"}
DEFAULT = "va"
HTML_LANG = {"va": "ca-valencia", "es": "es"}
_current: contextvars.ContextVar[str] = contextvars.ContextVar("prego_lang", default=DEFAULT)
CATALOG = Path(__file__).parent / "i18n_es.json"


@lru_cache(maxsize=1)
def catalog() -> dict[str, str]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def lang() -> str:
    return _current.get()


def set_lang(value: str | None) -> contextvars.Token:
    return _current.set(value if value in LANGS else DEFAULT)


@contextmanager
def using(value: str | None) -> Iterator[None]:
    token = set_lang(value)
    try:
        yield
    finally:
        _current.reset(token)


def translate(message: str) -> str:
    """Sense substituir variables (les plantilles ho fan soles)."""
    if _current.get() == "es":
        return catalog().get(message, message)
    return message


def gettext(message: str, **variables) -> str:
    out = translate(message)
    return out % variables if variables else out


def ngettext(singular: str, plural: str, num: int, **variables) -> str:
    variables.setdefault("num", num)
    return translate(singular if num == 1 else plural) % variables


_ = gettext


def N_(message: str) -> str:
    """Marca un text que es tradueix més avant (constants de mòdul); no fa res."""
    return message


def from_accept_language(header: str | None) -> str:
    """Per a qui encara no ha entrat: el primer idioma del navegador que tinguem."""
    for part in (header or "").split(","):
        code = part.split(";")[0].strip().lower()
        if code.startswith("es"):
            return "es"
        if code.startswith(("ca", "va")):
            return "va"
    return DEFAULT
