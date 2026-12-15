"""El PROP va enviar el 15/12/2026 un «Butlletí de novetats PROP de 31/12/2026» amb 611 fases, 545 ja
publicades. Una data posterior a l'enviament no es fa servir i les fases repetides no es guarden."""
import os
import tempfile
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

from app import auth, db, ingest  # noqa: E402
from app.parser import parse_eml  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def resend(name: str, subject_date: str, sent: str, msg_id: str) -> bytes:
    """Una còpia del butlletí amb un altre Message-ID, una altra data a l'assumpte i un altre enviament."""
    raw = (FIX / f"{name}.eml").read_bytes()
    raw = raw.replace(b"PROP_de_10/12/2026", f"PROP_de_{subject_date}".encode())
    raw = raw.replace(b"Thu, 10 Dec 2026 01:12:13", sent.encode())
    return raw.replace(b"1573317417.28583.1796861533224@smtp.difusio.gva.es", msg_id.encode())


def setup_module():
    db.init()


def test_future_subject_date_uses_sent_date():
    b = parse_eml(resend("prop_2026-12-10", "31/12/2026", "Tue, 15 Dec 2026 01:20:12", "a@test"))
    assert b.bulletin_date.isoformat() == "2026-12-15" and b.subject_date.isoformat() == "2026-12-31"
    normal = parse_eml((FIX / "prop_2026-12-10.eml").read_bytes())
    assert normal.bulletin_date.isoformat() == "2026-12-10" and normal.subject_date is None


def test_repeated_phases_are_not_stored_and_reparse_one_email():
    ingest.ingest((FIX / "prop_2026-12-10.eml").read_bytes(), "subida", notify=False)   # o ja hi era
    first = db.one("SELECT id AS email_id FROM emails WHERE message_id LIKE '%1573317417.28583%'")
    assert db.one("SELECT COUNT(*) AS n FROM entries WHERE email_id = ?", (first["email_id"],))["n"] == 40
    uid = auth.create_user("reenviament", "una-contrasenya-de-prova", False)
    pid = db.one("SELECT process_id FROM entries WHERE email_id = ? LIMIT 1", (first["email_id"],))["process_id"]
    db.run("INSERT INTO user_process(user_id, process_id, status, since) VALUES(?,?,'siguiendo','2026-12-10')", (uid, pid))

    again = ingest.ingest(resend("prop_2026-12-10", "31/12/2026", "Tue, 15 Dec 2026 01:20:12", "b@test"), "imap")
    mail = db.one("SELECT bulletin_date, n_items, status FROM emails WHERE id = ?", (again.email_id,))
    assert dict(mail) == {"bulletin_date": "2026-12-15", "n_items": 0, "status": "vacio"}
    assert db.one("SELECT COUNT(*) AS n FROM entries WHERE email_id = ?", (again.email_id,))["n"] == 0
    assert again.new_notifications == 0                                   # cap avís repetit del que segueixes
    assert db.one("SELECT last_date FROM processes WHERE id = ?", (pid,))["last_date"] <= "2026-12-10"
    events = [r["message"] for r in db.all("SELECT message FROM events ORDER BY id")]
    assert any("40 repetides" in m for m in events) and any("posterior a l'enviament" in m for m in events)
    assert any("és estrany: 40 fases, 40 ja publicades" in m for m in events)       # avís de butlletí anòmal

    # Un correu guardat abans d'esta regla (amb les entrades duplicades i la data de l'assumpte) es repara sol
    with db.tx() as c:
        c.execute("UPDATE emails SET bulletin_date = '2026-12-31', n_items = 40, status = 'ok' WHERE id = ?",
                  (again.email_id,))
        c.execute("INSERT INTO entries(process_id, email_id, bulletin_date, etapa, title, url, fase, fase_detalle,"
                  " position) SELECT process_id, ?, '2026-12-31', etapa, title, url, fase, fase_detalle, position"
                  " FROM entries WHERE email_id = ?", (again.email_id, first["email_id"]))
        c.execute("UPDATE processes SET last_date = '2026-12-31' WHERE id IN"
                  " (SELECT process_id FROM entries WHERE email_id = ?)", (again.email_id,))
    assert ingest.reparse_email(again.email_id) == (40, 0)
    assert db.one("SELECT COUNT(*) AS n FROM processes WHERE last_date = '2026-12-31'")["n"] == 0
    assert db.one("SELECT bulletin_date FROM emails WHERE id = ?", (again.email_id,))["bulletin_date"] == "2026-12-15"
    assert db.one("SELECT COUNT(*) AS n FROM entries WHERE email_id = ?", (first["email_id"],))["n"] == 40
    # Deixa la base de prova com estava: la comparteixen els altres mòduls
    with db.tx() as c:
        c.execute("DELETE FROM emails WHERE id = ?", (again.email_id,))
        c.execute("DELETE FROM user_process WHERE user_id = ?", (uid,))
        c.execute("DELETE FROM users WHERE id = ?", (uid,))
