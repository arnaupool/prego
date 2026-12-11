import asyncio
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

import pytest  # noqa: E402

from app import basemap, db, geo, ingest, tracking  # noqa: E402
from test_web import client_for  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("organo, provincia, code", [
    ("Ajuntament de Meliana", "", "46166"),
    ("Ajuntament d'Altea", "", "03018"),
    ("Ajuntament de Castelló de la Plana", "", "12040"),
    ("Romana, la", "Alacant/Alicante", "03114"),
    ("Alcora, l'", "Castelló/Castellón", "12005"),
    ("Borriana/Burriana", "Castelló/Castellón", "12032"),
    ("Alcoi/Alcoy", "Alacant/Alicante", "03009"),
    ("Sagunt/Sagunto", "València/Valencia", "46220"),
    ("Castelló", "València/Valencia", "46257"),          # la Ribera Alta, no Castelló de la Plana
    ("Vall d'Alba", "Castelló/Castellón", "12124"),
    ("Sant Joan d'Alacant", "Alacant/Alicante", "03119"),
    ("Universitat d'Alacant", "", "03122"),              # Sant Vicent del Raspeig
    ("Universitat Miguel Hernández d'Elx", "", "03065"),
    ("Universitat de València (Estudi General)", "", "46250"),
    ("Conselleria de Sanitat", "", None),
    ("Mancomunitat Comarcal de la Marina Alta", "", None),
    ("Consorci Hospital General Universitari de València", "", None),
    ("Castilla y León. Consejería de la Presidencia", "", None),
    ("", "", None),
])
def test_locate(organo, provincia, code):
    assert geo.locate(organo, provincia) == code


def test_municipality_data_is_consistent():
    muns = geo.municipalities()
    assert len(muns) == 542
    shapes = json.loads((geo.DATA_DIR / "municipis.geojson").read_text(encoding="utf-8"))
    assert {f["properties"]["c"] for f in shapes["features"]} == set(muns)
    for m in muns.values():
        lon, lat = m["p"]
        assert -1.6 < lon < 0.7 and 37.8 < lat < 40.8, m


def test_parse_period():
    today = date(2026, 12, 11)
    assert geo.parse_period("30d", today) == ("30d", "2026-11-11")
    assert geo.parse_period("3m", today) == ("3m", "2026-09-11")
    assert geo.parse_period("12m", today) == ("12m", "2025-12-11")
    assert geo.parse_period("tot", today) == ("tot", None)
    assert geo.parse_period("", today) == geo.parse_period(geo.DEFAULT_PERIOD, today)
    assert geo.parse_period("0m", today) == geo.parse_period(geo.DEFAULT_PERIOD, today)
    assert geo.parse_period("x; drop", today) == geo.parse_period(geo.DEFAULT_PERIOD, today)
    assert geo.parse_period("1m", date(2026, 3, 31)) == ("1m", "2026-02-28")
    assert geo.parse_period("13m", date(2026, 1, 15)) == ("13m", "2024-12-15")
    assert geo.period_label("7m") == "últims 7 mesos" and geo.period_label("30d") == "últims 30 dies"


def _load_fixtures():
    for p in sorted(FIX.glob("*.eml")):
        ingest.ingest(p.read_bytes(), "subida", False)   # els repetits es descarten sols


def test_map_web(monkeypatch):
    _load_fixtures()
    monkeypatch.setattr(db, "today", lambda: "2026-12-11")
    c = client_for("mapa", admin=True)
    uid = db.one("SELECT id FROM users WHERE username = 'mapa'")["id"]
    assert c.get("/mapa").status_code == 200

    d = c.get("/mapa/dades?periode=tot").json()
    assert d["periode"] == "tot" and d["sense"] > 0
    assert sum(m["t"] for m in d["municipis"]) + d["sense"] == d["total"]
    by_code = {m["c"]: m for m in d["municipis"]}
    assert by_code["12027"]["n"] == "Benicarló" and by_code["12027"]["t"] == 4
    assert "03122" in by_code                        # Universitat d'Alacant
    assert c.get("/mapa/dades?periode=30d").json()["total"] < d["total"]   # el butlletí del 30/10 queda fora

    # Llista d'un municipi amb diversos processos i fitxa directa si només n'hi ha un
    r = c.get("/mapa/municipi/12027?periode=tot")
    assert r.status_code == 200 and "Benicarló" in r.text and r.text.count('class="mp-title"') == 4
    single = next(m["c"] for m in d["municipis"] if m["t"] == 1)
    r = c.get(f"/mapa/municipi/{single}?periode=tot")
    assert "Fitxa completa" in r.text and "Tornar a la llista" not in r.text
    pid = db.one("SELECT id FROM processes WHERE organo = 'Benicarló' LIMIT 1")["id"]
    assert "Tornar a la llista" in c.get(f"/mapa/proces/{pid}?tornar=/mapa/municipi/12027").text
    assert "Tornar a la llista" not in c.get(f"/mapa/proces/{pid}?tornar=https://example.com/").text
    assert "Sense localitat" in c.get("/mapa/sense?periode=tot").text
    assert c.get("/mapa/municipi/99999").status_code == 404
    assert c.get("/mapa/proces/999999").status_code == 404

    # Els seguits es compten a part i els ignorats desapareixen del mapa
    tracking.set_status(uid, pid, "siguiendo")
    m = {x["c"]: x for x in c.get("/mapa/dades?periode=tot").json()["municipis"]}["12027"]
    assert m["s"] == 1
    tracking.set_status(uid, pid, "ignorado")
    m = {x["c"]: x for x in c.get("/mapa/dades?periode=tot").json()["municipis"]}["12027"]
    assert m["t"] == 3 and m["s"] == 0
    assert c.get("/mapa/municipi/12027?periode=tot").text.count('class="mp-title"') == 3
    tracking.set_status(uid, pid, None)


def test_basemap_file_and_admin(monkeypatch):
    c = client_for("mapa-admin", admin=True)
    basemap.FILE.unlink(missing_ok=True)
    assert c.get("/mapa/osm.pmtiles").status_code == 404
    assert "Encara no s'ha descarregat" in c.get("/ajustes?tab=mapa").text
    basemap.DIR.mkdir(parents=True, exist_ok=True)
    basemap.FILE.write_bytes(bytes(range(256)) * 4)
    try:
        r = c.get("/mapa/osm.pmtiles", headers={"Range": "bytes=10-19"})
        assert r.status_code == 206 and r.content == bytes(range(10, 20))
        assert "Descarregat" in c.get("/ajustes?tab=mapa").text
    finally:
        basemap.FILE.unlink(missing_ok=True)
    normal = client_for("mapa-normal")
    assert normal.post("/admin/mapa/descarregar").status_code == 403
    assert normal.get("/admin/mapa/estat").status_code == 403
    assert normal.get("/mapa").status_code == 200


def test_basemap_download(monkeypatch):
    async def fake_build():
        return "20261211.pmtiles"
    monkeypatch.setattr(basemap, "latest_build", fake_build)
    monkeypatch.setattr(basemap, "binary", lambda: sys.executable)
    script = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_bytes(b'PMTiles')"
    monkeypatch.setattr(basemap, "command", lambda exe, key, out: [exe, "-c", script, str(out)])
    try:
        asyncio.run(basemap.download())
        st = basemap.status()
        assert st["exists"] and st["build"] == "20261211" and not st["error"] and not st["running"]
        assert basemap.FILE.read_bytes() == b"PMTiles"
        # Si l'eina falla, l'arxiu anterior es queda i l'error es mostra
        monkeypatch.setattr(basemap, "command", lambda exe, key, out: [exe, "-c", "print('boom'); raise SystemExit(3)"])
        asyncio.run(basemap.download())
        st = basemap.status()
        assert st["exists"] and "codi 3" in st["error"] and "boom" in st["error"]
        assert not (basemap.DIR / "osm.tmp.pmtiles").exists()
    finally:
        basemap.FILE.unlink(missing_ok=True)
