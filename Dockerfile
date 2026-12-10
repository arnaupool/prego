FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# La GitHub Action pasa la fecha y el commit de la build (se ven en Ajustes)
ARG PREGO_VERSION=dev
ARG PREGO_COMMIT=
ENV PREGO_VERSION=$PREGO_VERSION \
    PREGO_COMMIT=$PREGO_COMMIT \
    PREGO_DATA=/data \
    TZ=Europe/Madrid \
    PYTHONUNBUFFERED=1 \
    PORT=8080
VOLUME ["/data"]
EXPOSE 8080
# Pregó corre como PUID:PGID (por defecto 99:100 = nobody:users, como en Unraid); ver entrypoint.sh
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/static/icon.svg', timeout=4)" || exit 1
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
