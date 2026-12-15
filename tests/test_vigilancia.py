"""Vigilància: ping a Uptime Kuma, butlletins anòmals i límit d'intents d'entrada."""
import asyncio
import http.server
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, vigilancia  # noqa: E402
from app import main  # noqa: E402
from test_web import client_for  # noqa: E402

CET = timezone(timedelta(hours=1))


class FakeKuma(http.server.BaseHTTPRequestHandler):
    calls: list = []

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        FakeKuma.calls.append((u.path, {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}))
        ok = u.path == "/api/push/TOKENSECRET"
        self.send_response(200 if ok else 404)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(b'{"ok":true}' if ok else b'{"ok":false,"msg":"Monitor not found or not active."}')

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def kuma():
    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeKuma)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_status_messages(monkeypatch):
    last = datetime(2026, 12, 15, 1, 24, tzinfo=CET)
    monkeypatch.setattr(vigilancia, "last_prop_bulletin", lambda: last)
    assert vigilancia.status(now=last + timedelta(hours=20)) == (True, "últim butlletí del PROP: 15/12 01:24")
    ok, msg = vigilancia.status(now=last + timedelta(hours=51))
    assert not ok and msg.startswith("Fa 51 h que no arriba cap butlletí del PROP")
    assert vigilancia.status("LOGIN failed") == (False, "La bústia falla: LOGIN failed")
    monkeypatch.setattr(vigilancia, "last_prop_bulletin", lambda: None)
    assert vigilancia.status()[0] is True


def test_push_url_and_ping(kuma):
    db.init()
    assert vigilancia.valid_push_url(f"{kuma}/api/push/TOKENSECRET?status=up&msg=OK&ping=")
    assert not vigilancia.valid_push_url("https://kuma.example/dashboard/3")
    vigilancia.save_push_url(f"{kuma}/api/push/TOKENSECRET?status=up&msg=OK&ping=")
    assert db.get_setting(vigilancia.SETTING) == f"{kuma}/api/push/TOKENSECRET"   # sense la consulta
    FakeKuma.calls.clear()
    assert asyncio.run(vigilancia.ping()) == ""
    path, params = FakeKuma.calls[-1]
    assert path == "/api/push/TOKENSECRET" and params["status"] in ("up", "down") and "msg" in params
    assert asyncio.run(vigilancia.ping("IMAP caigut")) == ""
    assert FakeKuma.calls[-1][1]["status"] == "down" and vigilancia.last_ping()["state"] == "down"
    vigilancia.save_push_url(f"{kuma}/api/push/UNALTRE")
    assert "404" in asyncio.run(vigilancia.ping()) and vigilancia.last_ping()["error"]
    vigilancia.save_push_url("")
    assert asyncio.run(vigilancia.ping()) == ""                     # sense configurar no fa res


def test_settings_page_hides_token(kuma):
    c = client_for("vigila", admin=True)
    r = c.post("/admin/vigilancia", data={"kuma_url": "https://kuma.example/dashboard"}, follow_redirects=True)
    assert "api/push" in r.text and db.get_setting(vigilancia.SETTING) == ""
    r = c.post("/admin/vigilancia", data={"kuma_url": f"{kuma}/api/push/TOKENSECRET?status=up"}, follow_redirects=True)
    assert r.status_code == 200 and "127.0.0.1" in r.text and "TOKENSECRET" not in r.text
    assert c.post("/admin/vigilancia/provar", follow_redirects=True).status_code == 200
    c.post("/admin/vigilancia/quitar")
    assert db.get_setting(vigilancia.SETTING) == ""


@pytest.mark.parametrize("total, repeated, usual, anomalous", [
    (611, 545, 45, True),     # el «butlletí del 31/12»
    (40, 40, 45, True),       # tot repetit
    (45, 3, 45, False),       # un dia normal
    (160, 0, 45, True),       # més del triple de l'habitual
    (90, 0, 25, False),       # el triple, però menys de 100
    (10, 8, 45, False),       # massa curt per a dir res
    (300, 0, None, False),    # encara no hi ha prou historial
])
def test_is_anomalous(total, repeated, usual, anomalous):
    assert vigilancia.is_anomalous(total, repeated, usual) is anomalous


def test_login_lockout_by_ip(monkeypatch):
    async def no_wait(_s):
        return None
    monkeypatch.setattr(main.asyncio, "sleep", no_wait)
    db.init()
    if not db.one("SELECT 1 FROM users WHERE username = 'bloqueig'"):
        auth.create_user("bloqueig", "contrasenya-bona", False)
    c = TestClient(main.app)
    attacker, other = {"CF-Connecting-IP": "203.0.113.9"}, {"CF-Connecting-IP": "198.51.100.7"}
    for _ in range(auth.MAX_FAILS):
        r = c.post("/login", data={"username": "bloqueig", "password": "dolenta"}, headers=attacker, follow_redirects=False)
        assert "err=" in r.headers["location"] and "Massa" not in r.headers["location"]
    r = c.post("/login", data={"username": "bloqueig", "password": "contrasenya-bona"}, headers=attacker, follow_redirects=False)
    assert auth.COOKIE not in r.cookies and "Massa%20intents" in r.headers["location"]   # ni amb la bona
    r = c.post("/login", data={"username": "bloqueig", "password": "contrasenya-bona"}, headers=other, follow_redirects=False)
    assert auth.COOKIE in r.cookies                                   # una altra IP entra
    assert any("203.0.113.9" in e["message"] for e in db.all("SELECT message FROM events WHERE level = 'aviso'"))
    auth.clear_fails("203.0.113.9")


def test_lockout_expires():
    t0 = 1_000_000.0
    for i in range(auth.MAX_FAILS):
        blocked = auth.register_fail("192.0.2.1", t0 + i)
    assert blocked and auth.locked_minutes("192.0.2.1", t0 + 10) == 15
    assert auth.locked_minutes("192.0.2.1", t0 + auth.LOCK_SECONDS + 5) == 0
