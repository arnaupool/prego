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
    assert r.status_code == 200 and "Importados" in r.text
    for url in ("/", "/procesos?estado=todos", "/correos", "/filtros", "/filtros/nuevo", "/ajustes", "/usuarios"):
        assert c.get(url).status_code == 200, url
    mail = db.one("SELECT id FROM emails ORDER BY bulletin_date DESC LIMIT 1")
    r = c.get(f"/correos/{mail['id']}")
    assert r.status_code == 200 and "Tècnic/a auditor/a" in r.text
    assert "sandbox" in c.get(f"/correos/{mail['id']}/original").headers["content-security-policy"]
    pid = db.one("SELECT id FROM processes WHERE ext_id = '111591'")["id"]
    r = c.post(f"/procesos/{pid}/estado", data={"estado": "siguiendo"}, headers={"hx-request": "true"})
    assert "Siguiendo" in r.text
    assert "Tècnic/a auditor/a" in c.get("/procesos?estado=siguiendo").text
    assert c.get(f"/procesos/{pid}").status_code == 200
    r = c.post("/filtros/vista-previa", data={"terms": "prevencio riscos"})
    assert "prevenció de riscos" in r.text
    r = c.post("/filtros/guardar", data={"name": "PRL", "terms": "prevencio riscos", "kinds": "emp"})
    assert r.status_code == 200 and "guardado" in r.text
    fid = db.one("SELECT id FROM filters WHERE name = 'PRL'")["id"]
    assert c.get(f"/filtros/{fid}").status_code == 200
    r = c.post("/usuarios", data={"username": "otra", "password": "12345678"})
    assert "creado" in r.text
    r = c.post("/ajustes/avisos", data={"digest_time": "07:30", "email": "a@b.es", "notify_email": "1"})
    assert "guardadas" in r.text


def test_non_admin_cannot_admin():
    c = client_for("normal")
    assert c.get("/usuarios").status_code == 403
    assert c.post("/admin/general", data={"public_url": ""}).status_code == 403
