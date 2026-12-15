"""Usuarios, contraseñas (scrypt) y sesiones firmadas en una cookie."""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import secrets
import time

from . import db
from .config import ADMIN_PASSWORD, ADMIN_USER

log = logging.getLogger("prego.auth")
COOKIE = "prego_session"
SESSION_DAYS = 60
MIN_PASSWORD = 8


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(calc.hex(), digest)


def _secret() -> str:
    s = db.get_setting("secret")
    if not s:
        s = secrets.token_hex(32)
        db.set_setting("secret", s)
    return s


def create_user(username: str, password: str, is_admin: bool = False) -> int:
    username = username.strip()
    if not username or len(password) < MIN_PASSWORD:
        raise ValueError(f"Cal un nom i una contrasenya d'almenys {MIN_PASSWORD} caràcters")
    if db.one("SELECT id FROM users WHERE username = ?", (username,)):
        raise ValueError("Ja hi ha un usuari amb eixe nom")
    return db.run("INSERT INTO users(username, password_hash, is_admin, created_at, session_salt) VALUES(?,?,?,?,?)",
                  (username, hash_password(password), int(is_admin), db.now(), secrets.token_hex(8)))


def set_password(user_id: int, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"La contrasenya ha de tindre almenys {MIN_PASSWORD} caràcters")
    # Nueva sal de sesión: cierra las sesiones abiertas con la contraseña anterior
    db.run("UPDATE users SET password_hash = ?, session_salt = ? WHERE id = ?",
           (hash_password(password), secrets.token_hex(8), user_id))


def bootstrap_admin() -> None:
    """Primer arranque: crea el administrador con ADMIN_USER / ADMIN_PASSWORD."""
    if db.one("SELECT id FROM users LIMIT 1"):
        db.set_setting("bootstrap_error", "")
        return
    if not ADMIN_PASSWORD:
        problem = "No hi ha cap usuari: defineix la variable ADMIN_PASSWORD i reinicia el contenidor."
    elif len(ADMIN_PASSWORD) < MIN_PASSWORD:
        problem = (f"ADMIN_PASSWORD ha de tindre almenys {MIN_PASSWORD} caràcters: canvia-la i reinicia "
                   "el contenidor.")
    else:
        try:
            create_user(ADMIN_USER, ADMIN_PASSWORD, is_admin=True)
            db.event("info", f"S'ha creat l'administrador «{ADMIN_USER}»")
            db.set_setting("bootstrap_error", "")
            return
        except ValueError as e:
            problem = str(e)
    # La app arranca igualment i mostra el problema en la pantalla d'entrada
    log.warning(problem)
    db.event("aviso", problem)
    db.set_setting("bootstrap_error", problem)


def authenticate(username: str, password: str):
    user = db.one("SELECT * FROM users WHERE username = ?", (username.strip(),))
    if user and check_password(password, user["password_hash"]):
        return user
    check_password(password, hash_password("x"))  # mismo tiempo de respuesta exista o no el usuario
    return None


def _sign(payload: str, salt: str) -> str:
    return hmac.new((_secret() + salt).encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_session(user) -> str:
    payload = f"{user['id']}.{int(time.time())}"
    return f"{payload}.{_sign(payload, user['session_salt'])}"


def user_from_session(value: str | None):
    if not value or value.count(".") != 2:
        return None
    uid, ts, sig = value.split(".")
    if not uid.isdigit() or not ts.isdigit() or time.time() - int(ts) > SESSION_DAYS * 86400:
        return None
    user = db.one("SELECT * FROM users WHERE id = ?", (int(uid),))
    if not user or not hmac.compare_digest(sig, _sign(f"{uid}.{ts}", user["session_salt"])):
        return None
    return user


# ------------------------------------------------------------------ límit d'intents d'entrada (per IP)

MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
_fails: dict[str, list[float]] = {}   # en memòria: un reinici ho buida


def client_ip(request) -> str:
    """Darrere de Cloudflare, CF-Connecting-IP (Cloudflare el posa i no es pot falsejar passant per ell);
    en la xarxa local, l'adreça de la connexió (uvicorn ja aplica X-Forwarded-For de NPM)."""
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _recent(ip: str, now: float) -> list[float]:
    times = [t for t in _fails.get(ip, []) if now - t < LOCK_SECONDS]
    if times:
        _fails[ip] = times
    else:
        _fails.pop(ip, None)
    return times


def locked_minutes(ip: str, now: float | None = None) -> int:
    """Minuts que falten per a poder tornar a provar, o 0 si no està bloquejada."""
    now = time.time() if now is None else now
    times = _recent(ip, now)
    if len(times) < MAX_FAILS:
        return 0
    return max(1, math.ceil((times[-MAX_FAILS] + LOCK_SECONDS - now) / 60))


def register_fail(ip: str, now: float | None = None) -> bool:
    """Apunta un intent fallit. Torna True just quan l'IP queda bloquejada."""
    now = time.time() if now is None else now
    times = _recent(ip, now)
    times.append(now)
    _fails[ip] = times
    return len(times) == MAX_FAILS


def clear_fails(ip: str) -> None:
    _fails.pop(ip, None)
