import os
import tempfile

os.environ.setdefault("PREGO_DATA", tempfile.mkdtemp(prefix="prego-test-"))
os.environ["PREGO_BACKGROUND"] = "0"

import pytest  # noqa: E402

from app import dades, db, fases  # noqa: E402
from test_mapa import _load_fixtures  # noqa: E402
from test_web import client_for  # noqa: E402


@pytest.mark.parametrize("fase, source, family", [
    ("Bases i obertura de termini", "prop", "bases"),
    ("Obri termini", "prop", "bases"),
    ("Ampliació de places", "prop", "bases"),
    ("Nomenament comissió de valoració", "prop", "comissio"),
    ("Modificació composició del tribunal", "prop", "comissio"),
    ("Instruccions realització examen", "prop", "proves"),
    ("Distribució d'aules", "prop", "proves"),
    ("Llista provisional. Termini d'al·legacions", "prop", "llistes"),   # llista, no obertura de termini
    ("Puntuació final (fases d'oposició i concurs). Pendent de publicació en DOGV. Termini de recurs", "prop", "llistes"),
    ("Nomenament", "prop", "llistes"),
    ("Adjudicació difícil cobertura", "prop", "adjudicacio"),
    ("Acte elecció de destí", "prop", "adjudicacio"),
    ("Correcció d'errors (convocatòria acte d'adjudicació)", "prop", "altres"),
    ("Informació d'interès", "prop", "altres"),
    ("Una fase que encara no existeix", "prop", "altres"),
    (None, "prop", "altres"),
    ("DOGV: Convocatòria i bases", "dogv", "dogv-convocatoria"),
    ("DOGV: Llista d'admesos", "dogv", "dogv-llistes"),
    ("DOGV: Tribunal o comissió", "dogv", "dogv-comissio"),
    ("DOGV: Aprovats i nomenaments", "dogv", "dogv-resultats"),
    ("DOGV: Adjudicació i destins", "dogv", "dogv-adjudicacio"),
    ("DOGV: Borsa de treball", "dogv", "dogv-borsa"),
    ("DOGV: Correcció d'errades", "dogv", "dogv-altres"),
    ("DOGV: Resolució", "dogv", "dogv-altres"),   # fase d'abans de reanalitzar
])
def test_family(fase, source, family):
    assert fases.family(fase, source) == family


def test_home_tabs_and_family_buttons(monkeypatch):
    _load_fixtures()
    c = client_for("pestanyes")
    r = c.get("/?dia=2026-12-10")
    assert 'href="/?dia=2026-12-10&ver=tots&font=prop" class="on">PROP' in r.text
    assert "font=dogv" not in r.text                       # este dia no hi ha DOGV
    assert 'class="fams"' in r.text and 'data-fam="bases"' in r.text and 'data-fam="comissio"' in r.text
    r = c.get("/?dia=2026-12-04")                          # dia només amb DOGV
    assert 'font=dogv" class="on">DOGV' in r.text and 'data-fam="dogv-convocatoria"' in r.text
    # títol curt a dues línies; el complet, en el tooltip
    assert 'class="title clamp" title="RESOLUCIÓ de 27 de novembre de 2026, de la Direcció General de Funció Pública' in r.text
    assert '>Convoca el concurs ordinari número 130/2026' in r.text and 'class="link small more-t"' in r.text
    r = c.get("/?dia=2026-12-10&font=dogv")                # pestanya que no hi és: es mostra la que hi ha
    assert 'font=prop" class="on">PROP' in r.text
    assert 'id="next"' in r.text and "&font=prop" in r.text
    eid = db.one("SELECT id FROM emails WHERE bulletin_date = '2026-12-10'")["id"]
    assert 'class="fams"' in c.get(f"/correos/{eid}").text
    assert 'id="totop"' in r.text


def test_stats_and_page(monkeypatch):
    _load_fixtures()
    monkeypatch.setattr(db, "today", lambda: "2026-12-11")
    st = dades.stats(None)
    assert st["days"] == 6
    assert st["total"] == st["prop"] + st["dogv"] == sum(p + d for _day, p, d in st["per_day"])
    assert st["total"] <= db.one("SELECT COUNT(*) AS n FROM entries")["n"]   # les disposicions repetides es compten una vegada
    assert sum(n for _k, n in st["families"]) == st["prop"]
    assert sum(n for _k, n in st["dogv_families"]) == st["dogv"]
    tops = [code for code, _name, _n in st["municipis"]]
    assert tops[0] == "03122"         # Sant Vicent del Raspeig: les disposicions del DOGV de la Universitat d'Alacant
    assert "12027" in tops            # Benicarló, del PROP
    assert len(st["organs"]) <= dades.TOP and st["organs"] == sorted(st["organs"], key=lambda kv: (-kv[1], kv[0]))
    assert dades.stats("2026-11-11")["total"] < st["total"]

    c = client_for("dades")
    r = c.get("/dades?periode=tot")
    assert r.status_code == 200 and 'id="dd-dia"' in r.text and "Publicacions per dia" in r.text
    assert f"<b>{st['total']}</b>" in r.text and "chart.umd.min.js" in r.text
    db.run("UPDATE users SET lang = 'es' WHERE username = 'dades'")
    r = c.get("/dades?periode=tot")
    assert "Publicaciones por día" in r.text and "Bases y plazos" in r.text
    db.run("UPDATE users SET lang = 'va' WHERE username = 'dades'")
    monkeypatch.setattr(db, "today", lambda: "2030-01-01")
    assert "No hi ha cap publicació en este periode." in c.get("/dades?periode=30d").text
    assert c.get("/static/vendor/chartjs/chart.umd.min.js").status_code == 200
