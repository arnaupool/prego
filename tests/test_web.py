import os
import tempfile
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db  # noqa: E402
from app.main import app  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def client_for(username: str, admin: bool = False) -> TestClient:
    db.init()
    if not db.one("SELECT 1 FROM users WHERE username = ?", (username,)):
        auth.create_user(username, "contrasena-web", admin)
    c = TestClient(app)
    r = c.post("/login", data={"username": username, "password": "contrasena-web"}, follow_redirects=False)
    assert r.status_code == 303 and auth.COOKIE in r.cookies
    return c


def test_requires_login():
    c = TestClient(app)
    r = c.get("/procesos", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_csrf_blocked():
    c = client_for("csrf", admin=True)
    r = c.post("/admin/general", data={"public_url": ""}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_full_flow():
    c = client_for("webadmin", admin=True)
    files = [("files", (p.name, p.read_bytes(), "message/rfc822")) for p in sorted(FIX.glob("*.eml"))]
    r = c.post("/admin/importar", files=files)
    assert r.status_code == 200 and "han importat" in r.text
    tabs = [f"/ajustes?tab={t}" for t in ("avisos", "compte", "bustia", "eixida", "bot", "general", "importar",
                                           "registre")]
    for url in ("/", "/procesos?estado=todos", "/correos", "/filtros", "/filtros/nuevo", "/usuarios", *tabs):
        assert c.get(url).status_code == 200, url
    mail = db.one("SELECT id FROM emails ORDER BY bulletin_date DESC LIMIT 1")
    r = c.get(f"/correos/{mail['id']}")
    assert r.status_code == 200 and "Tècnic/a auditor/a" in r.text
    assert "sandbox" in c.get(f"/correos/{mail['id']}/original").headers["content-security-policy"]
    pid = db.one("SELECT id FROM processes WHERE ext_id = '111591'")["id"]
    r = c.post(f"/procesos/{pid}/estado", data={"estado": "siguiendo"}, headers={"hx-request": "true"})
    assert "Seguint" in r.text
    assert "Tècnic/a auditor/a" in c.get("/procesos?estado=siguiendo").text
    assert c.get(f"/procesos/{pid}").status_code == 200
    r = c.post("/filtros/vista-previa", data={"terms": "prevencio riscos"})
    assert "prevenció de riscos" in r.text
    r = c.post("/filtros/guardar", data={"name": "PRL", "terms": "prevencio riscos", "kinds": "emp"})
    assert r.status_code == 200 and "guardat el filtre" in r.text
    fid = db.one("SELECT id FROM filters WHERE name = 'PRL'")["id"]
    assert c.get(f"/filtros/{fid}").status_code == 200
    r = c.post("/usuarios", data={"username": "otra", "password": "12345678"})
    assert "creat" in r.text
    r = c.post("/ajustes/avisos", data={"digest_time": "07:30", "email": "a@b.es", "notify_email": "1"})
    assert "les preferències" in r.text


def test_home_by_day():
    c = client_for("dies", admin=True)
    days = [r["d"] for r in db.all("SELECT DISTINCT bulletin_date AS d FROM emails ORDER BY 1")]
    assert len(days) >= 3
    r = c.get("/")  # per defecte, l'últim butlletí
    assert f'value="{days[-1]}"' in r.text and f"?dia={days[-2]}" in r.text
    r = c.get(f"/?dia={days[0]}")
    assert f'value="{days[0]}"' in r.text and f"?dia={days[1]}" in r.text
    r = c.get("/?dia=2026-12-05")  # dissabte, sense butlletí: es mostra l'anterior (DOGV del 04/12)
    assert "no hi ha butlletí" in r.text and 'value="2026-12-04"' in r.text and "Núm. 10508" in r.text
    r = c.get("/?dia=2026-12-10")  # el mateix dia: un bloc per al PROP i un altre per al DOGV, si n'hi ha
    assert "Butlletí de novetats" in r.text
    mail = db.one("SELECT id FROM emails WHERE kind = 'dogv' ORDER BY bulletin_date LIMIT 1")
    r = c.get(f"/correos/{mail['id']}")
    assert r.status_code == 200 and "<h1>DOGV núm. 10508 de 04/12/2026</h1>" in r.text
    assert c.get("/procesos?estado=todos&tipo=dogv").status_code == 200
    r = c.get(f"/?dia={days[-1]}&ver=seguint")
    assert r.status_code == 200
    assert 'class="pill"' in c.get("/filtros/nuevo").text


def test_non_admin_cannot_admin():
    c = client_for("normal")
    assert c.get("/usuarios").status_code == 403
    assert c.post("/admin/general", data={"public_url": ""}).status_code == 403
    r = c.get("/ajustes?tab=bustia")  # una pestanya d'administració: torna a Avisos
    assert r.status_code == 200 and "Hora del resum" in r.text and "Bústia (IMAP)" not in r.text


def test_telegram_connect_flow():
    c = client_for("tgweb")
    uid = db.one("SELECT id FROM users WHERE username = 'tgweb'")["id"]
    db.set_setting("telegram_bot_username", "")
    r = c.get("/")
    assert "No rebràs cap avís" in r.text
    assert "primer un administrador ha de connectar el bot" in c.get("/ajustes?tab=avisos").text
    db.set_setting("telegram_bot_username", "prego_test_bot")
    try:
        r = c.get("/ajustes?tab=avisos")
        code = db.one("SELECT tg_link_code FROM users WHERE id = ?", (uid,))["tg_link_code"]
        assert code and f"https://t.me/prego_test_bot?start={code}" in r.text and "Connectar el meu Telegram" in r.text
        assert c.get("/ajustes?tab=avisos").text.count(code) == 1          # el codi no canvia en cada visita
        assert c.get("/ajustes/telegram/estat").status_code == 204          # encara esperant
        db.run("UPDATE users SET tg_chat_id = '77', tg_name = 'Tg', tg_link_code = NULL, notify_telegram = 1"
               " WHERE id = ?", (uid,))                                    # el bot rep /start
        r = c.get("/ajustes/telegram/estat")
        assert r.status_code == 200 and r.headers.get("HX-Refresh") == "true"
        assert "✅ Connectat amb" in c.get("/ajustes?tab=avisos").text
        assert "No rebràs cap avís" not in c.get("/").text
        c.post("/ajustes/telegram/desvincular")
        assert db.one("SELECT tg_chat_id FROM users WHERE id = ?", (uid,))["tg_chat_id"] is None
        admin = client_for("tgadmin", admin=True)
        assert "el xat connectat" in admin.get("/ajustes?tab=bot").text
    finally:
        db.set_setting("telegram_bot_username", "")


def test_filter_editor_pills_and_preview():
    """Criteris amb caselles (no <select multiple>) i vista prèvia que no hereta el formulari."""
    import re
    c = client_for("pastilles")
    vals = db.all("SELECT DISTINCT ambito AS v FROM processes WHERE ambito != '' ORDER BY 1 LIMIT 2")
    assert len(vals) == 2
    page = c.get("/filtros/nuevo").text
    assert "<select" not in page and "multiple" not in page
    assert 'name="ambitos"' in page and "data-pills-clear" in page
    prev = re.search(r'<div id="preview"[^>]*>', page).group(0)
    assert 'hx-disinherit="*"' in prev and "refresh-preview from:#ff" in prev
    assert "change from:#ff" not in prev  # perdre el focus no ha de refrescar-la
    assert "<svg" in page.split('id="totop"')[1].split("</button>")[0]
    # dos valors marcats es guarden i tornen a eixir marcats
    r = c.post("/filtros/guardar", data={"name": "Dos", "terms": "", "ambitos": [vals[0]["v"], vals[1]["v"]]})
    assert r.status_code == 200
    fid = db.one("SELECT id FROM filters WHERE name = 'Dos' ORDER BY id DESC LIMIT 1")["id"]
    page = c.get(f"/filtros/{fid}").text
    checked = re.findall(r'name="ambitos" value="([^"]*)" checked', page)
    assert sorted(checked) == sorted(v["v"] for v in vals)
    # la vista prèvia té botons d'estat que funcionen per si sols
    r = c.post("/filtros/vista-previa", data={"ambitos": vals[0]["v"]})
    assert "/estado" in r.text
