#!/bin/sh
# Arranca como root solo para dejar /data con el propietario correcto (Docker crea las carpetas
# que faltan como root) y después lanza Pregó con PUID:PGID (99:100 = nobody:users en Unraid).
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
umask "${UMASK:-000}"
if [ "$(id -u)" = "0" ]; then
  mkdir -p "$PREGO_DATA"
  chown -R "$PUID:$PGID" "$PREGO_DATA"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$0" "$@"
fi
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" \
  --proxy-headers --forwarded-allow-ips='*' --no-access-log
