import os
import tempfile
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

from app import auth, db, dogv, ingest, notify, tracking  # noqa: E402
from app.parser import parse_eml  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
ECO = "Conselleria d'Economia, Hisenda i Administració Pública"


def raw(name: str) -> bytes:
    return (FIX / f"{name}.eml").read_bytes()


def setup_module():
    db.init()
    for name in ("prop_2026-10-30", "prop_2026-12-08", "prop_2026-12-10"):
        ingest.ingest(raw(name), "subida", notify=False)   # «duplicado» si ja hi eren


def test_parse_dogv():
    for name, n, num, d in (("dogv_2026-12-04", 14, "10508", "2026-12-04"),
                            ("dogv_2026-12-07", 19, "10509", "2026-12-07"),
                            ("dogv_2026-12-09", 12, "10510", "2026-12-09")):
        b = parse_eml(raw(name))
        assert (b.kind, len(b.items), b.number, b.bulletin_date.isoformat(), b.unknown_links) == ("dogv", n, num, d, 0)
    b = parse_eml(raw("dogv_2026-12-07"))
    first = b.items[0]
    assert first.kind == "dogv" and first.ext_id == "2026/38265" and first.organo == ECO
    assert first.fase == "DOGV: Tribunal o comissió" and first.fase_detalle == "Resolució · A2"
    assert first.url.startswith("https://dogv.gva.es/")
    assert b.items[2].organo == "Conselleria de Sanitat" and b.items[2].fase == "DOGV: Aprovats i nomenaments"
    assert (b.items[2].fase_detalle, b.items[2].tipo) == ("Acord", "Oposició")
    assert parse_eml(raw("prop_2026-12-10")).kind == "prop"


def test_refs_and_rules():
    assert dogv.dogv_refs("…de fisioteràpia, convocatòries 42/26 i 43/26.") == {("op", "42", "26"), ("op", "43", "26")}
    assert dogv.dogv_refs("…es convoca el concurs ordinari, amb fase de resultes, número 122/2026, per a…") == \
        {("ct", "122", "26")}
    assert dogv.dogv_refs("…pel sistema de lliure designació, d'un lloc…, convocatòria número 174/2026.") == \
        {("ld", "174", "26")}
    assert dogv.prop_refs("Concurs de trasllats amb fases de resultes 122/2026, del cos A1-04-02") == {("ct", "122", "26")}
    assert dogv.prop_refs("ADC 280/26 A1-01. Cos Superior d'Administració") == {("adc", "280", "26")}
    doc = "RESOLUCIÓ … cos superior facultatiu, escala enginyeria de mines, A1-04-05, convocatòria 11/25, torn lliure"
    proc = "Convocatòria 11/25. Proves selectives d'accés al cos A1-04-05. Escala Enginyeria de Mines. TORN LLIURE"
    assert dogv.related(doc, ECO, proc, ECO)
    assert not dogv.related(doc, "Palau de les Arts", proc, ECO)                       # un altre òrgan
    assert not dogv.related(doc.replace("A1-04-05", "A2-02-03"), ECO, proc, ECO)      # un altre cos
    assert not dogv.related("concurs ordinari número 11/2025", ECO, proc, ECO)          # una altra sèrie


def test_links_to_prop_and_notifies_followers():
    uid = auth.create_user("dora", "contrasena-dogv")
    db.run("UPDATE users SET tg_chat_id = '9', notify_telegram = 1 WHERE id = ?", (uid,))
    p42 = db.one("SELECT id FROM processes WHERE kind = 'emp' AND title LIKE 'Convocatòria 42/26.%'")["id"]
    tracking.set_status(uid, p42, "siguiendo")
    title_before = db.one("SELECT title FROM processes WHERE id = ?", (p42,))["title"]
    assert ingest.ingest(raw("dogv_2026-12-07"), "imap", notify=True).status == "ok"
    linked = {r["title"][:16] for r in db.all(
        "SELECT p.title FROM entries e JOIN processes p ON p.id = e.process_id"
        " WHERE e.source = 'dogv' AND p.kind = 'emp'")}
    assert {"Convocatòria 11/", "Convocatòria 42/", "Convocatòria 43/"} <= linked
    # el procés manté el seu títol i el seu enllaç a la seu
    proc = db.one("SELECT * FROM processes WHERE id = ?", (p42,))
    assert proc["title"] == title_before and "sede.gva.es" in proc["last_url"]
    assert proc["last_fase"] != "DOGV: Resolució"   # el PROP del 08/12 porta una fase posterior al DOGV del 07/12
    assert db.one("SELECT 1 FROM entries WHERE process_id = ? AND source = 'dogv' AND bulletin_date = '2026-12-07'",
                  (p42,))
    # la resta queden com a disposicions soltes
    assert db.one("SELECT COUNT(*) AS n FROM processes WHERE kind = 'dogv' AND ext_id LIKE '2026/%'")["n"] >= 16
    # qui segueix el 42/26 rep la disposició, presentada amb el títol del procés
    rows = notify.pending(uid)
    assert [r["reason"] for r in rows] == ["seguimiento"] and rows[0]["source"] == "dogv"
    assert notify._headline(rows[0])[0] == title_before
    sent = []
    import app.notify as n
    orig = n.send_telegram
    n.send_telegram = lambda chat, text, buttons=None: sent.append(text)
    try:
        assert "enviat" in notify.send_digest(db.one("SELECT * FROM users WHERE id = ?", (uid,)))
    finally:
        n.send_telegram = orig
    assert "📰" in sent[0] and ">DOGV<" in sent[0]


def test_prop_arriving_later_adopts_dogv(monkeypatch):
    """Si el DOGV arriba abans que el procés del PROP, el procés nou es queda la disposició."""
    d = parse_eml(raw("dogv_2026-12-09"))
    d.message_id = "dogv-abans@test"
    d.items = d.items[:1]
    d.items[0].ext_id = "2026/99999"
    d.items[0].organo = ECO
    d.items[0].title = "RESOLUCIÓ … cos A2-01, convocatòries 98/26 i 99/26, torn lliure"
    p = parse_eml(raw("prop_2026-12-10"))
    p.message_id = "prop-despres@test"
    p.items = p.items[:2]
    for it, n in zip(p.items, ("98", "99")):
        it.ext_id, it.organo, it.title = f"9000{n}", ECO, f"Convocatòria {n}/26. Proves selectives d'accés al cos A2-01"
    for b in (d, p):
        monkeypatch.setattr(ingest, "parse_eml", lambda _raw, b=b: b)
        assert ingest.ingest(b"x", "subida", notify=False).status == "ok"
    assert not db.one("SELECT 1 FROM processes WHERE kind = 'dogv' AND ext_id = '2026/99999'")
    owners = sorted(r["ext_id"] for r in db.all(
        "SELECT p.ext_id FROM entries e JOIN processes p ON p.id = e.process_id WHERE e.etapa = '2026/99999'"))
    assert owners == ["900098", "900099"]


def test_filter_kind_dogv():
    from app import filters
    rule = filters.clean_rule({"terms": "Altea", "kinds": ["dogv"]})
    assert filters.describe(rule) == "paraules: Altea · DOGV"
    ingest.ingest(raw("dogv_2026-12-09"), "subida", notify=False)
    row = db.one("SELECT * FROM processes WHERE kind = 'dogv' AND organo = 'Ajuntament d''Altea'")
    assert filters.matches(rule, ingest.item_for_filter(row))
    assert not filters.matches(filters.clean_rule({"terms": "Altea", "kinds": ["emp"]}), ingest.item_for_filter(row))
