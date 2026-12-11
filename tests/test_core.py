import os
import tempfile
from pathlib import Path

os.environ["PREGO_DATA"] = tempfile.mkdtemp(prefix="prego-test-")
os.environ["PREGO_BACKGROUND"] = "0"

from app import auth, db, filters, ingest  # noqa: E402
from app.parser import parse_eml  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def raw(name: str) -> bytes:
    return (FIX / f"prop_{name}.eml").read_bytes()


def test_parse_counts_and_dates():
    for name, n, d in (("2026-10-30", 64, "2026-10-30"), ("2026-12-08", 45, "2026-12-08"),
                       ("2026-12-10", 40, "2026-12-10")):
        b = parse_eml(raw(name))
        assert len(b.items) == n
        assert b.unknown_links == 0
        assert b.bulletin_date.isoformat() == d


def test_parse_context():
    b = parse_eml(raw("2026-12-10"))
    by_id = {(i.kind, i.ext_id): i for i in b.items}
    adc = by_id[("emp", "116924")]
    assert adc.etapa == "2"
    assert adc.ambito == "Administració i sector públic de la Generalitat"
    assert adc.tipo == "Anunci difícil cobertura (ADC)"
    assert adc.organo == "Conselleria d'Economia, Hisenda i Administració Pública"
    assert adc.title == "ADC 280/26 A1-01. Cos Superior d'Administració"
    assert adc.fase == "Adjudicació provisional anunci difícil cobertura"
    local = by_id[("emp", "111591")]
    assert (local.provincia, local.organo, local.tipo) == ("València/Valencia", "València", "")
    assert local.fase == "Obertura de termini"
    balears = by_id[("emp", "117027")]
    assert balears.ambito == "Altres comunitats autònomes"
    assert balears.organo.startswith("Illes Balears. Consejería de Trabajo")
    epso = by_id[("emp", "117043")]
    assert epso.organo == "Oficina Europea de Selecció de Personal (EPSO)"
    proc = by_id[("proc", "G113637")]
    assert proc.organo.startswith("Vicepresidència Primera")
    assert (proc.fase, proc.fase_detalle) == ("Obri termini", "Procediment. Sol·licitud")
    # tabuladores y puntos dobles fuera
    med = by_id[("emp", "116271")]
    assert "\t" not in med.title and "  " not in med.title
    assert not by_id[("emp", "116270")].title.endswith("..")


def test_filters():
    item = {"kind": "emp", "title": "Tècnic/a de prevenció de riscos laborals. Oposició",
            "organo": "Sagunt/Sagunto", "ambito": "Entitats locals de la Comunitat Valenciana", "tipo": "",
            "provincia": "València/Valencia", "fase": "Obertura de termini"}
    assert filters.matches(filters.clean_rule({"terms": "tecnic prevencio"}), item)
    assert filters.matches(filters.clean_rule({"terms": "auditor\nriscos laborals"}), item)
    assert not filters.matches(filters.clean_rule({"terms": "auditor"}), item)
    assert not filters.matches(filters.clean_rule({"terms": "prevencio", "exclude": "sagunt"}), item)
    assert filters.matches(filters.clean_rule({"provincias": ["València/Valencia"], "fase": "obertura"}), item)
    assert not filters.matches(filters.clean_rule({"kinds": ["proc"], "terms": "prevencio"}), item)
    assert not filters.matches(filters.clean_rule({}), item)  # regla vacía no coincide con todo


def test_ingest_follow_and_notifications():
    uid = auth.create_user("ana", "contrasena1")
    db.run("INSERT INTO filters(user_id, name, rule, created_at) VALUES(?,?,?,?)",
           (uid, "ADC", '{"terms": ["ADC"]}', db.now()))
    # importación sin avisos
    r = ingest.ingest(raw("2026-10-30"), "subida", notify=False)
    assert r.status == "ok" and r.new_notifications == 0
    assert ingest.ingest(raw("2026-10-30"), "subida").status == "duplicado"
    # boletín nuevo con avisos: los ADC pasan a candidatos
    r = ingest.ingest(raw("2026-12-08"), "imap")
    assert r.new_notifications == 3
    cands = db.all("SELECT * FROM user_process WHERE user_id = ? AND status = 'candidato'", (uid,))
    assert len(cands) == 3
    # sigue un proceso que vuelve a salir en otro boletín
    pid = db.one("SELECT id FROM processes WHERE ext_id = '116924'")
    assert pid is None  # aún no ha salido
    r = ingest.ingest(raw("2026-12-10"), "imap")
    pid = db.one("SELECT id FROM processes WHERE ext_id = '116924'")["id"]
    assert db.one("SELECT status FROM user_process WHERE user_id = ? AND process_id = ?", (uid, pid))
    # proceso con dos fases en el mismo boletín
    p = db.one("SELECT * FROM processes WHERE ext_id = '114623'")
    assert db.one("SELECT COUNT(*) AS n FROM entries WHERE process_id = ?", (p["id"],))["n"] == 2
    assert p["last_fase"] == "Llista provisional. Termini d'al·legacions"


def test_sessions():
    uid = auth.create_user("berta", "contrasena2")
    user = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    token = auth.make_session(user)
    assert auth.user_from_session(token)["id"] == uid
    auth.set_password(uid, "otra-contrasena")
    assert auth.user_from_session(token) is None
    assert auth.authenticate("BERTA", "otra-contrasena")["id"] == uid
    assert auth.authenticate("berta", "mal") is None


def test_digest_and_telegram_bot(monkeypatch):
    from app import background, notify, tracking
    sent_tg, sent_mail, api = [], [], []
    monkeypatch.setattr(notify, "send_telegram", lambda chat, text, buttons=None: sent_tg.append((chat, text, buttons)))
    monkeypatch.setattr(notify, "send_email", lambda to, subj, text, body: sent_mail.append((to, subj, body)))
    monkeypatch.setattr(notify, "telegram_api", lambda method, payload, token=None: api.append((method, payload)) or {})
    uid = auth.create_user("carla", "contrasena3")
    db.run("UPDATE users SET tg_link_code = 'codigo123', email = 'c@x.es', notify_email = 1 WHERE id = ?", (uid,))
    # vinculación por /start
    background.handle_update({"update_id": 1, "message": {"chat": {"id": 555, "first_name": "Carla"},
                                                          "text": "/start codigo123"}})
    user = db.one("SELECT * FROM users WHERE id = ?", (uid,))
    assert user["tg_chat_id"] == "555" and user["notify_telegram"] == 1 and user["tg_link_code"] is None
    # un candidato y un seguido en cola
    e1, e2 = db.all("SELECT e.id, e.process_id FROM entries e ORDER BY e.id LIMIT 2")
    tracking.set_status(uid, e1["process_id"], "siguiendo")
    tracking.set_status(uid, e2["process_id"], "candidato")
    for e, reason in ((e1, "seguimiento"), (e2, "candidato")):
        db.run("INSERT INTO notifications(user_id, entry_id, reason, created_at) VALUES(?,?,?,?)",
               (uid, e["id"], reason, db.now()))
    sent_tg.clear()
    assert "enviat" in notify.send_digest(user)
    assert any("que segueixes" in t for _, t, _ in sent_tg)
    assert any(b and b[0][0]["callback_data"] == f"s:{e2['process_id']}" for _, _, b in sent_tg)
    assert sent_mail and "Pregó: 2 novetats" == sent_mail[0][1]
    assert notify.pending(uid) == []
    # botón «Seguir» desde Telegram
    background.handle_update({"update_id": 2, "callback_query": {
        "id": "cb1", "data": f"s:{e2['process_id']}", "message": {"chat": {"id": 555}, "message_id": 9}}})
    assert tracking.get_status(uid, e2["process_id"]) == "siguiendo"
    assert api[-1][0] == "answerCallbackQuery"


def test_catalog_grows_and_flags_new(monkeypatch):
    from app import notify
    alerts = []
    monkeypatch.setattr(notify, "alert_admins", lambda msg, **kw: alerts.append(msg % {k: v() if callable(v) else v for k, v in kw.items()}))
    before = {(r["field"], r["value"]) for r in db.all("SELECT field, value FROM catalog")}
    assert any(f == "ambito" for f, _ in before) and any(f == "tipo" for f, _ in before)
    b = parse_eml(raw("2026-12-10"))
    b.message_id = "<cataleg-nou@test>"
    b.items[0].tipo = "Procés inventat"
    monkeypatch.setattr(ingest, "parse_eml", lambda raw: b)
    assert ingest.ingest(b"x", "imap", notify=True).status == "ok"
    after = {(r["field"], r["value"]) for r in db.all("SELECT field, value FROM catalog")}
    assert after - before == {("tipo", "Procés inventat")}
    assert alerts and "Procés inventat" in alerts[-1]
    # el valor es queda encara que cap procés el tinga ja
    db.run("UPDATE processes SET tipo = '' WHERE tipo = 'Procés inventat'")
    assert db.one("SELECT 1 FROM catalog WHERE value = 'Procés inventat'")


def test_bootstrap_short_password(monkeypatch):
    from app import auth as a
    monkeypatch.setattr(a, "ADMIN_PASSWORD", "curta")
    monkeypatch.setattr(a.db, "one", lambda *args, **kw: None)  # com si no hi haguera cap usuari
    a.bootstrap_admin()  # no ha de petar
    monkeypatch.undo()
    assert "8" in db.get_setting("bootstrap_error")
