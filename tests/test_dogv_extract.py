"""Extracció de dades dels títols del DOGV (títols reals de la secció II.A)."""
import pytest

from app import dogv_extract as x

ECO = "Conselleria d'Economia, Hisenda i Administració Pública"


@pytest.mark.parametrize("title, acte", [
    ("RESOLUCIÓ de 2 de desembre de 2026, de la Direcció General de Funció Pública, per la qual es convoca la provisió, "
     "pel sistema de lliure designació, d'un lloc de treball vacant de naturalesa funcionarial, convocatòria número 178/2026",
     "convocatoria"),
    ("RESOLUCIÓ de 16 de novembre de 2026, del Rectorat, per la qual es convoquen proves selectives d’accés al grup A, "
     "subgrup A1", "convocatoria"),
    ("ANUNCI de les bases i la convocatòria del procés per a la provisió en propietat de dues places d’agent de policia local",
     "convocatoria"),
    ("RESOLUCIÓ de 2 de desembre de 2026, per la qual es publiquen les llistes provisionals d’admesos i exclosos en el "
     "procés selectiu per a l’ingrés en l’escala superior d’administració (referència A02/26)", "llistes"),
    ("RESOLUCIÓ d'1 de desembre de 2026, per a la substitució de persones integrants de l’òrgan tècnic de selecció",
     "comissio"),
    ("RESOLUCIÓ de 3 de desembre de 2026, de la Presidència, per la qual es modifica la composició nominal de la comissió "
     "de selecció corresponent a la convocatòria del concurs oposició d'auxiliar administratiu (CO/34/24)", "comissio"),
    ("ACORD de 24 de novembre de 2026, del tribunal que ha de jutjar el concurs oposició per a la provisió de vacants, "
     "pel qual es publica la llista definitiva del concurs oposició per l’orde de puntuació total aconseguida", "resultats"),
    ("RESOLUCIÓ de 4 de desembre de 2026, de la Direcció General de Funció Pública, per la qual s'adjudiquen destins a les "
     "persones que han superat les proves selectives d'accés al cos superior d'administració A1-01", "adjudicacio"),
    ("RESOLUCIÓ de 2 de desembre de 2026, de la Direcció General de Funció Pública, per la qual es convoquen, per a "
     "l'elecció de destí, les persones que han superat les proves selectives", "adjudicacio"),
    ("RESOLUCIÓ de 4 de desembre de 2026, del Rectorat, per la qual es convoca la creació de la borsa de treball temporal "
     "del grup A, subgrup A2 (A2_26124BOL)", "borsa"),
    ("ANUNCI de la rectificació de l'oferta d'ocupació pública de l'exercici 2026", "oep"),
    ("ANUNCI del Consorci per a la Gestió de Residus Zonal V5 sobre l'aprovació de l'oferta d'ocupació pública de 2026",
     "oep"),
    ("ORDE 28/2026, de 20 de novembre, de la Conselleria d’Educació, Cultura i Universitats, per la qual es deixa sense "
     "efecte l’Orde 9/2026", "anullacio"),
    ("CORRECCIÓ D'ERRADES de l'anunci de la convocatòria per a la provisió de llocs de treball per promoció interna",
     "correccio"),
])
def test_acte(title, acte):
    assert x.acte(title) == acte


@pytest.mark.parametrize("title, tipus", [
    ("…per la qual es convoca la provisió, pel sistema de lliure designació, d'un lloc", "Lliure designació"),
    ("…per la qual es convoca el concurs ordinari número 130/2026", "Concurs de trasllats"),
    ("…per la qual es convoca un concurs específic de mèrits", "Concurs específic de mèrits"),
    ("…dins del procés d'estabilització d'ocupació temporal", "Procés d'estabilització"),
    ("…per a la contractació indefinida de personal d’investigació", "Contractació laboral indefinida"),
    ("…oferta pública de diferents places amb contracte laboral a càrrec de diverses línies", "Contractació laboral temporal"),
    ("…de dos places d'oficial de policia local, per promoció interna ordinària", "Promoció interna"),
    ("…torn lliure i promoció interna, pel sistema de concurs oposició", "Oposició"),
    ("ANUNCI de la convocatòria per a la provisió en propietat d'una plaça de tècnic", ""),
])
def test_tipus(title, tipus):
    assert x.tipus(title) == tipus


@pytest.mark.parametrize("organo, provincia", [
    ("Ajuntament de Pedreguer", "Alacant/Alicante"),
    ("Ajuntament de Vinalesa", "València/Valencia"),
    ("Universitat Jaume I de Castelló", "Castelló/Castellón"),
    ("Consorci Provincial de Bombers de Castelló", "Castelló/Castellón"),
    ("Consorci Hospital General Universitari de València", "València/Valencia"),
    (ECO, ""),
    ("Mancomunitat de Municipis de la Safor", ""),
])
def test_provincia(organo, provincia):
    assert x.provincia(organo) == provincia


def test_places_grups_i_detall():
    t = ("ANUNCI de les bases de la convocatòria del procés selectiu de funcionari o funcionària de carrera d'onze places "
         "d'agent de policia local")
    assert x.places(t) == 11
    assert x.places("…la cobertura d'una plaça d'auxiliar administratiu") == 1
    assert x.places("…de diversos llocs de treball vacants") is None
    assert x.grups("…accés al grup A (subgrup A2), pel torn lliure (C15/26)") == ["A2"]
    assert x.grups("…del cos A1-01 i del cos A2-04-03") == ["A1", "A2"]
    assert x.grups("…de l'escala d'administració general, grup C") == ["grup C"]
    assert x.grups("…(referència C02/26) (A2_26124BOL)") == []
    info = x.extract("ANUNCI de les bases per a la provisió en propietat d’una plaça de tècnic, enquadrada en el grup A, "
                     "subgrup A2, per concurs oposició i torn de promoció interna", "Ajuntament de Benifaió")
    assert (info.fase, info.tipo, info.provincia) == ("Convocatòria i bases", "Promoció interna", "València/Valencia")
    assert info.detall("Anunci") == "Anunci · 1 plaça · A2"


@pytest.mark.parametrize("title, short", [
    ("RESOLUCIÓ de 9 de desembre de 2026, de la Direcció General de Personal Docent, per la qual es declara aprovada "
     "la llista definitiva de persones aspirants admeses", "Declara aprovada la llista definitiva de persones aspirants admeses"),
    ("RESOLUCIÓ de 4 de desembre de 2026, de la Direcció General de Funció Pública, per la qual s'adjudiquen destins",
     "Adjudiquen destins"),
    ("ORDE 28/2026, de 20 de novembre, de la Conselleria d’Educació, Cultura i Universitats, per la qual es deixa sense "
     "efecte l’Orde 9/2026", "Deixa sense efecte l’Orde 9/2026"),
    ("ACORD de 24 de novembre de 2026, del tribunal que ha de jutjar el concurs oposició per a la provisió de vacants, "
     "pel qual es publica la llista definitiva", "Publica la llista definitiva"),
    ("RESOLUCIÓ d'1 de desembre de 2026, per a la substitució de persones integrants de l’òrgan tècnic de selecció",
     "La substitució de persones integrants de l’òrgan tècnic de selecció"),
    ("ANUNCI de les bases de la convocatòria del procés selectiu d'onze places d'agent de policia local",
     "Bases de la convocatòria del procés selectiu d'onze places d'agent de policia local"),
    ("ANUNCI del Consorci per a la Gestió de Residus Zonal V5 sobre l'aprovació de l'oferta d'ocupació pública de 2026",
     "Aprovació de l'oferta d'ocupació pública de 2026"),
    ("CORRECCIÓ D'ERRADES de l'anunci de la convocatòria per a la provisió de llocs de treball per promoció interna",
     "Correcció d'errades: Convocatòria per a la provisió de llocs de treball per promoció interna"),
    ("Convocatòria per a proveir la plaça número 5 del lloc de treball número 6",       # sense fórmula: tal qual
     "Convocatòria per a proveir la plaça número 5 del lloc de treball número 6"),
    ("RESOLUCIÓ de 2 de desembre de 2026", "RESOLUCIÓ de 2 de desembre de 2026"),
])
def test_short_title(title, short):
    assert x.short_title(title) == short
