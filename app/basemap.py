"""Mapa de fons d'OpenStreetMap guardat en local (opcional).

Es descarrega una vegada, a petició d'un administrador, un retall de la Comunitat Valenciana de la build
diària del planeta que publica Protomaps (dades © OpenStreetMap, ODbL). L'eina `pmtiles extract` només
baixa les tessel·les del retall (unes 20.000 fins al zoom 14, uns 120 MB), sense comptes ni claus. Després el
navegador llig l'arxiu de Pregó per rangs: veure el mapa no fa cap petició fora.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path

import httpx

from . import db
from .config import DATA

log = logging.getLogger("prego.basemap")

DIR = DATA / "mapa"
FILE = DIR / "osm.pmtiles"
BUILDS_URL = "https://build-metadata.protomaps.dev/builds.json"
BUILD_BASE = "https://build.protomaps.com/"
BBOX = "-1.6,37.8,0.75,40.85"   # la Comunitat i un marge dels voltants
MAXZOOM = 14                    # carrers i noms; més enllà MapLibre amplia les del 14

_state: dict = {"running": False, "error": ""}
_lock = asyncio.Lock()


def binary() -> str | None:
    return os.environ.get("PREGO_PMTILES") or shutil.which("pmtiles")


def status() -> dict:
    exists = FILE.exists()
    return {"exists": exists, "size_mb": round(FILE.stat().st_size / 1e6) if exists else 0,
            "build": db.get_setting("mapa_osm_build"), "when": db.get_setting("mapa_osm_date"),
            "running": _state["running"], "error": _state["error"], "tool": bool(binary())}


async def latest_build() -> str:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(BUILDS_URL)
        r.raise_for_status()
        builds = r.json()
    return builds[-1]["key"]


def command(exe: str, key: str, out: Path) -> list[str]:
    return [exe, "extract", BUILD_BASE + key, str(out), f"--bbox={BBOX}", f"--maxzoom={MAXZOOM}"]


async def download() -> None:
    """Descarrega (o actualitza) el retall. Una sola alhora; l'arxiu anterior es manté fins al final."""
    if _lock.locked():
        return
    async with _lock:
        _state.update(running=True, error="")
        tmp = DIR / "osm.tmp.pmtiles"
        try:
            exe = binary()
            if not exe:
                raise RuntimeError("no es troba l'eina pmtiles")
            DIR.mkdir(parents=True, exist_ok=True)
            key = await latest_build()
            proc = await asyncio.create_subprocess_exec(
                *command(exe, key, tmp), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await proc.communicate()
            if proc.returncode != 0 or not tmp.exists():
                tail = out.decode("utf-8", "replace").strip().splitlines()[-1:] or ["sense eixida"]
                raise RuntimeError(f"pmtiles ha eixit amb el codi {proc.returncode}: {tail[0]}")
            os.replace(tmp, FILE)
            db.set_setting("mapa_osm_build", key.removesuffix(".pmtiles"))
            db.set_setting("mapa_osm_date", db.now())
            db.event("info", f"S'ha descarregat el mapa de fons ({round(FILE.stat().st_size / 1e6)} MB, "
                             f"build {key})")
        except Exception as e:  # noqa: BLE001 - es mostra en Configuració
            log.exception("No s'ha pogut descarregar el mapa de fons")
            _state["error"] = str(e)
            db.event("error", f"No s'ha pogut descarregar el mapa de fons: {e}")
            Path(tmp).unlink(missing_ok=True)
        finally:
            _state["running"] = False
