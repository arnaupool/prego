import os
import tempfile
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.config import VERSION  # noqa: E402
from app.main import app  # noqa: E402
from test_web import client_for  # noqa: E402

STATIC = Path(__file__).parent.parent / "app" / "static"


def test_manifest_installable():
    r = TestClient(app).get("/manifest.webmanifest")  # sense sessió
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["scope"] == "/" and m["id"] == "/"
    sizes = {(i["sizes"], i.get("purpose", "any")) for i in m["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes and ("512x512", "maskable") in sizes
    for icon in m["icons"]:
        assert (STATIC / icon["src"].removeprefix("/static/")).is_file(), icon["src"]
    assert [s["url"] for s in m["shortcuts"]] == ["/", "/procesos"]


def test_manifest_follows_language():
    es = TestClient(app).get("/manifest.webmanifest", headers={"accept-language": "es-ES,es;q=0.9"}).json()
    va = TestClient(app).get("/manifest.webmanifest", headers={"accept-language": "ca"}).json()
    assert es["lang"] == "es" and es["description"].startswith("Avisos de las")
    assert va["lang"] == "ca-valencia" and va["description"].startswith("Avisos de les")


def test_service_worker():
    r = TestClient(app).get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"
    assert "__VERSION__" not in r.text and f'const VERSION = "{VERSION}"' in r.text
    # tot el que es precarrega ha d'existir i no pot demanar sessió
    c = TestClient(app)
    for url in ("/offline", f"/static/style.css?v={VERSION}", f"/static/app.js?v={VERSION}",
                "/static/vendor/htmx.min.js", "/static/icon.svg"):
        assert url.split("?v=")[0] in r.text
        assert c.get(url, follow_redirects=False).status_code == 200, url


def test_offline_page_public():
    r = TestClient(app).get("/offline", follow_redirects=False)
    assert r.status_code == 200 and "Sense connexió" in r.text and "tabbar" not in r.text


def test_mobile_shell():
    html = client_for("pwa").get("/").text
    assert 'rel="manifest"' in html and "viewport-fit=cover" in html
    assert "/static/icons/apple-touch-icon.png" in html and 'name="theme-color"' in html
    # barra inferior: quatre seccions i «Més» amb la resta (Usuaris només per a admins)
    assert 'class="tabbar"' in html and 'href="/correos"' in html.split('class="sheet"')[1]
    assert 'href="/usuarios"' not in html.split('class="sheet"')[1]
    admin = client_for("pwa-admin", admin=True).get("/").text
    assert 'href="/usuarios"' in admin.split('class="sheet"')[1]
