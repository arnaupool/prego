FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

# Eina pmtiles (BSD-3, Protomaps): descarrega el mapa de fons quan un admin ho demana en Configuració
ARG PMTILES_VERSION=1.31.2
ARG TARGETARCH
RUN set -e; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x86_64; sum=3ed7dbf4ec2e6dfe5e25b6f70d1ffc932729f93c86db353bf514dd71010a312f ;; \
      arm64) arch=arm64;  sum=f8bd47e7ea866863489cad588fbaf2f31f42e5821f7a03f009b3769f05801cb1 ;; \
      *) echo "Arquitectura no suportada: $TARGETARCH"; exit 1 ;; \
    esac; \
    python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/pmtiles.tgz')" \
      "https://github.com/protomaps/go-pmtiles/releases/download/v${PMTILES_VERSION}/go-pmtiles_${PMTILES_VERSION}_Linux_${arch}.tar.gz"; \
    echo "$sum  /tmp/pmtiles.tgz" | sha256sum -c -; \
    tar -xzf /tmp/pmtiles.tgz -C /usr/local/bin pmtiles; \
    rm /tmp/pmtiles.tgz; \
    pmtiles version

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
