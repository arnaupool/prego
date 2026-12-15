"""Seguretat: correus falsos, enllaços «javascript:», cabeceres, redireccions i tancament de sessió."""
import os
import re
import tempfile
from email.message import EmailMessage
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, ingest, seguretat  # noqa: E402
from app.main import app, safe_next  # noqa: E402
from app.parser import parse_eml  # noqa: E402
from test_web import client_for  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
GMAIL_OK = ("mx.google.com; dkim=pass header.i=@gva.es header.s=esa header.b=X; spf=pass (google.com: domain of "
            "subscripcion_prop@gva.es designates 1.2.3.4 as permitted sender) smtp.mailfrom=subscripcion_prop@gva.es")


def fake(html_change=None, sender="subscripcion_prop@gva.es", auth_results=(), msg_id="fals@exemple.invalid") -> bytes:
    """Un butlletí del PROP fet a mà a partir d'un de real."""
    real = parse_eml((FIX / "prop_2026-12-10.eml").read_bytes())
    html = html_change(real.html) if html_change else real.html
    m = EmailMessage()
    for value in auth_results:                    # la primera és la de dalt (la del nostre servidor)
        m["Authentication-Results"] = value
    m["Subject"] = "Butlletí de novetats PROP de 13/12/2026"
    m["From"] = sender
    m["Message-ID"] = f"<{msg_id}>"
    m["Date"] = "Sun, 13 Dec 2026 01:00:00 +0100"
    m.set_content("x")
    m.add_alternative(html, subtype="html")
    return bytes(m)


def js_link(html: str) -> str:
    href = re.search(r'href="([^"]*id_emp[^"]*)"', html).group(1)
    return html.replace(href, "javascript:alert(document.domain)//?id_emp=99999", 1)


def setup_module():
    db.init()


@pytest.mark.parametrize("url, ok", [
    ("https://sede.gva.es/va/detall-ocupacio-publica?id_emp=1", True),
    ("https://dogv.gva.es/va/resultat-dogv?signatura=2026/1", True),
    ("javascript:alert(1)//?id_emp=1", False),
    ("http://sede.gva.es/?id_emp=1", False),
    ("https://sede.gva.es.exemple.invalid/?id_emp=1", False),
    ("https://exemple.invalid/gva.es?id_emp=1", False),
])
def test_only_gva_links(url, ok):
    assert seguretat.is_gva_url(url) is ok


@pytest.mark.parametrize("sender, results, ok", [
    ("subscripcion_prop@gva.es", [GMAIL_OK], True),
    ("subscripcion_prop@gva.es", [], False),                                         # sense comprovar
    ("subscripcion_prop@gva.es", ["mx.google.com; dkim=fail header.i=@gva.es; spf=softfail"], False),
    ("subscripcion_prop@gva.es", ["mx.google.com; dkim=none; spf=fail", GMAIL_OK], False),   # la falsa, de baix
    ("subscripcion_prop@gva.es", ["mx.google.com; dkim=pass header.i=@exemple.invalid; spf=pass "
                                  "smtp.mailfrom=x@exemple.invalid"], False),
    ("algu@exemple.invalid", [GMAIL_OK], False),                                    # remitent d'altre lloc
])
def test_authentic(sender, results, ok):
    assert parse_eml(fake(sender=sender, auth_results=results)).authentic is ok


def test_fake_bulletin_from_mailbox_is_discarded():
    n = db.one("SELECT COUNT(*) AS n FROM emails")["n"]
    r = ingest.ingest(fake(js_link, sender="subscripcion_prop@gva.es", msg_id="atac@exemple.invalid"), "imap")
    assert r.status == "no_verificat" and db.one("SELECT COUNT(*) AS n FROM emails")["n"] == n
    assert any("no porta la firma de gva.es" in e["message"] for e in db.all("SELECT message FROM events"))


def test_javascript_link_never_reaches_a_page():
    b = parse_eml(fake(js_link, auth_results=[GMAIL_OK]))
    assert b.authentic and b.unknown_links == 1 and all(it.url.startswith("https://sede.gva.es/") for it in b.items)
    r = ingest.ingest(fake(js_link, auth_results=[GMAIL_OK], msg_id="signat@exemple.invalid"), "imap", notify=False)
    assert r.status == "ok"
    page = client_for("seguretat").get("/?dia=2026-12-13").text
    assert "javascript:" not in page
    db.run("DELETE FROM emails WHERE id = ?", (r.email_id,))      # base de prova compartida


def test_security_headers_and_nonce():
    c = client_for("cabeceres")
    r = c.get("/?dia=2026-12-10")
    csp = r.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert "script-src 'self' 'nonce-" in csp and "unsafe-inline" not in csp.split("style-src")[0]
    assert "frame-ancestors 'self'" in csp and "object-src 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "same-origin"
    scripts = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", r.text)
    assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)            # cap script en línia sense nonce
    assert not re.search(r"\son(click|change|submit|input|load)=", r.text)
    assert c.get("/?dia=2026-12-10").headers["content-security-policy"] != csp   # un nonce nou cada vegada
    eid = db.one("SELECT id FROM emails WHERE kind = 'prop' LIMIT 1")["id"]
    original = c.get(f"/correos/{eid}/original").headers["content-security-policy"]
    assert original.startswith("sandbox")                                       # conserva la seua
    assert "content-security-policy" in TestClient(app).get("/login").headers


@pytest.mark.parametrize("value, expected", [
    ("/procesos?x=1", "/procesos?x=1"), ("//evil.example", "/"), ("/\\evil.example", "/"),
    ("/\\/evil.example", "/"), ("https://evil.example", "/"), ("/\tevil", "/"), ("", "/"), (None, "/"),
])
def test_safe_next(value, expected):
    assert safe_next(value) == expected


def test_logout_invalidates_the_cookie():
    c = client_for("eixida")
    cookie = c.cookies.get(auth.COOKIE)
    assert c.post("/logout", follow_redirects=False).status_code == 303
    thief = TestClient(app)
    thief.cookies.set(auth.COOKIE, cookie)
    assert thief.get("/procesos", follow_redirects=False).headers["location"].startswith("/login")
