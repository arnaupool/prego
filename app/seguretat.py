"""Què se'n fia Pregó del que arriba per correu.

La bústia la pot escriure qualsevol que en sàpia l'adreça, i el remitent es pot falsejar. Per això:
- un butlletí que arriba per la bústia ha de vindre de gva.es i el servidor que el rep (Gmail) ha d'haver
  comprovat la firma DKIM (o l'SPF) de gva.es. Les importacions manuals les fa un administrador: no es miren.
- només s'accepten enllaços https de gva.es: un «javascript:…» en un correu fals no arriba a cap pàgina.
"""
from __future__ import annotations

import re
from email.message import Message
from email.utils import parseaddr
from urllib.parse import urlparse

DOMAIN = "gva.es"

_DKIM = re.compile(r"\bdkim=pass\b[^;]*?\bheader\.[id]=@?([\w.-]+)", re.I)
_SPF = re.compile(r"\bspf=pass\b[^;]*?\bsmtp\.mailfrom=\"?[^\s;\"]*?@([\w.-]+)", re.I)


def _ours(domain: str) -> bool:
    domain = domain.lower().rstrip(".")
    return domain == DOMAIN or domain.endswith("." + DOMAIN)


def is_gva_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and _ours(p.hostname or "")


def authentic(msg: Message) -> bool:
    """El remitent és de gva.es i la capçalera Authentication-Results de dalt de tot (la que afig l'últim
    servidor, el nostre) diu que la firma DKIM o l'SPF de gva.es són vàlids. Les de més avall les pot
    haver posat qualsevol."""
    sender = parseaddr(str(msg.get("From", "")))[1]
    if not _ours(sender.rpartition("@")[2]):
        return False
    results = msg.get_all("Authentication-Results") or []
    if not results:
        return False
    top = re.sub(r"\s+", " ", str(results[0]))
    return any(_ours(d) for d in _DKIM.findall(top)) or any(_ours(d) for d in _SPF.findall(top))
