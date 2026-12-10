"""Configuración que llega por variables de entorno (lo demás se guarda en la base de datos)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

DATA = Path(os.environ.get("PREGO_DATA", "./data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
EMAILS_DIR = DATA / "emails"
EMAILS_DIR.mkdir(exist_ok=True)
DB_PATH = DATA / "prego.db"

TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Madrid")
VERSION = os.environ.get("PREGO_VERSION", "dev")
COMMIT = os.environ.get("PREGO_COMMIT", "")

# Primer administrador: solo se usa si todavía no hay ningún usuario
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# Desactiva los procesos de fondo (tests)
BACKGROUND = os.environ.get("PREGO_BACKGROUND", "1") == "1"
