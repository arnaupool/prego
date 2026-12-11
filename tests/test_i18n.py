import ast
import os
import re
import tempfile
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

from app import db, i18n  # noqa: E402
from app.main import templates  # noqa: E402
from test_web import client_for  # noqa: E402

APP = Path(__file__).parent.parent / "app"
FUNCS = {"_", "N_", "gettext", "ngettext"}


def _python_messages() -> set[str]:
    out = set()
    for path in APP.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS:
                n = 2 if node.func.id == "ngettext" else 1
                out.update(a.value for a in node.args[:n] if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return out


def _template_messages() -> set[str]:
    out = set()
    for path in (APP / "templates").glob("*.html"):
        for _line, _func, msg in templates.env.extract_translations(path.read_text(encoding="utf-8")):
            out.update(m for m in (msg if isinstance(msg, tuple) else (msg,)) if m)
    return out


def test_every_message_has_a_translation_and_none_is_stale():
    used = _python_messages() | _template_messages()
    catalog = i18n.catalog()
    missing = sorted(used - set(catalog))
    assert not missing, f"Falten traduccions: {missing}"
    stale = sorted(set(catalog) - used)
    assert not stale, f"Traduccions que ja no s'usen: {stale}"
    for va, es in catalog.items():   # les variables han de ser les mateixes
        assert sorted(re.findall(r"%\(\w+\)s", va)) == sorted(re.findall(r"%\(\w+\)s", es)), va


def test_gettext_and_language_switch():
    with i18n.using("es"):
        assert i18n._("Processos") == "Procesos"
        assert i18n.ngettext("%(num)s procés", "%(num)s processos", 3) == "3 procesos"
        assert i18n._("Text sense traducció") == "Text sense traducció"
    assert i18n._("Processos") == "Processos"
    assert i18n.from_accept_language("es-ES,es;q=0.9,en;q=0.8") == "es"
    assert i18n.from_accept_language("ca-ES,ca;q=0.9") == "va"
    assert i18n.from_accept_language("en-GB") == "va"


def test_preferences_theme_and_language():
    c = client_for("idioma", admin=True)
    uid = db.one("SELECT id FROM users WHERE username = 'idioma'")["id"]
    r = c.get("/procesos")
    assert 'data-theme="auto"' in r.text and 'lang="ca-valencia"' in r.text and ">Processos</a>" in r.text
    r = c.post("/preferencies", data={"theme": "dark", "lang": "es"}, headers={"referer": "http://testserver/procesos?estado=todos"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/procesos?estado=todos"
    row = db.one("SELECT theme, lang FROM users WHERE id = ?", (uid,))
    assert (row["theme"], row["lang"]) == ("dark", "es")
    r = c.get("/procesos?estado=todos")
    assert 'data-theme="dark"' in r.text and 'lang="es"' in r.text and ">Procesos</a>" in r.text
    # Totes les pàgines es poden pintar en castellà
    for url in ("/", "/procesos?estado=todos", "/mapa", "/correos", "/filtros", "/filtros/nuevo", "/usuarios",
                *(f"/ajustes?tab={t}" for t in ("avisos", "compte", "bustia", "eixida", "bot", "general", "mapa",
                                                 "importar", "registre"))):
        r = c.get(url)
        assert r.status_code == 200, url
    assert c.get("/mapa/dades?periode=6m").json()["etiqueta"] == "últimos 6 meses"
    r = c.post("/filtros/guardar", data={"name": "", "terms": ""})
    assert "Pon al menos un criterio" in r.text
    # Valors desconeguts: no es guarden
    c.post("/preferencies", data={"theme": "rosa", "lang": "fr"})
    row = db.one("SELECT theme, lang FROM users WHERE id = ?", (uid,))
    assert (row["theme"], row["lang"]) == ("dark", "es")
    c.post("/preferencies", data={"theme": "auto", "lang": "va"})


def test_login_page_follows_browser_language():
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).get("/login", headers={"accept-language": "es-ES,es;q=0.9"})
    assert "Contraseña" in r.text and 'lang="es"' in r.text
    r = TestClient(app).get("/login", headers={"accept-language": "ca"})
    assert "Contrasenya" in r.text


def test_long_date_and_notices_follow_each_user_language():
    from app import notify
    from app.main import long_date
    assert long_date("2026-10-01") == "dijous, 1 d'octubre de 2026"
    with i18n.using("es"):
        assert long_date("2026-10-01") == "jueves, 1 de octubre de 2026"
    user = {"id": 0, "tg_chat_id": None, "email": "", "lang": "es"}
    assert notify.send_test(user) == ["Telegram: no está conectado (Configuración → Avisos)", "Correo: sin dirección"]
    assert notify.send_test(user | {"lang": "va"})[1] == "Correu: sense adreça"
    assert i18n.lang() == "va"   # l'idioma de l'avís no s'escapa fora


def test_bot_answers_in_the_telegram_language(monkeypatch):
    from app import background, notify
    sent = []
    monkeypatch.setattr(notify, "send_telegram", lambda chat, text, buttons=None: sent.append(text))
    background.handle_update({"message": {"chat": {"id": 987654}, "from": {"language_code": "es"}, "text": "hola"}})
    background.handle_update({"message": {"chat": {"id": 987654}, "from": {"language_code": "ca"}, "text": "hola"}})
    assert sent == ["Este chat no está conectado. Entra en Pregó → Configuración → Avisos y pulsa «Conectar mi Telegram».",
                    "Este xat no està connectat. Entra en Pregó → Configuració → Avisos i prem «Connectar el meu Telegram»."]
