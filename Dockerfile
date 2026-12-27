ARG PYTHON_TAG=3.15-slim

# Build Stage
FROM python:${PYTHON_TAG} AS builder

# Von BuildKit gesetzt (amd64/arm64), bei --platform entsprechend
ARG TARGETARCH

ENV PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# mc kommt aus dem gepflegten Fork pgsty/mc (minio/mc ist archiviert). Der Fork liefert ein
# tar.gz mit dem Binary "mcli", das hier als /app/mc landet. Version und Prüfsummen der Archive
# stehen in mc-version.env, ein ausgetauschtes Archiv bricht den Build. Die Datei kommt per
# Bind-Mount herein: sie landet in keinem Layer und die Werte erscheinen nicht als Build-Args
# in "docker history". LICENSE und NOTICE (AGPL-3.0) kommen mit ins Image.
# Download mit Python statt curl, spart apt-get.
RUN --mount=type=bind,source=mc-version.env,target=/tmp/mc-version.env \
    set -eu \
    && . /tmp/mc-version.env \
    && case "${TARGETARCH:-amd64}" in \
      amd64) MC_SHA256="$MC_SHA256_LINUX_AMD64" ;; \
      arm64) MC_SHA256="$MC_SHA256_LINUX_ARM64" ;; \
      *) echo "Nicht unterstützte Architektur: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/mc.tar.gz')" \
       "https://github.com/pgsty/mc/releases/download/${MC_VERSION}/mcli_${MC_ARCHIVE_VERSION}_linux_${TARGETARCH:-amd64}.tar.gz" \
    && echo "${MC_SHA256}  /tmp/mc.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/mc /app/licenses/mc \
    && tar -xzf /tmp/mc.tar.gz -C /tmp/mc mcli LICENSE NOTICE \
    && install -m 0755 /tmp/mc/mcli /app/mc \
    && install -m 0644 /tmp/mc/LICENSE /tmp/mc/NOTICE /app/licenses/mc/ \
    && rm -rf /tmp/mc /tmp/mc.tar.gz

# Python-Abhängigkeiten in ein venv, nur fertige Wheels (kein Compiler im Build nötig)
COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r requirements.txt


# Runtime Stage
FROM python:${PYTHON_TAG}

ARG PYTHON_TAG
ARG REVISION=unknown

LABEL org.opencontainers.image.title="minioaccess" \
      org.opencontainers.image.description="Web-Oberfläche zur Verwaltung von MinIO-Benutzern, Buckets und Policies über den mc-Client" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.vendor="wlanboy" \
      org.opencontainers.image.source="https://github.com/wlanboy/minioaccess" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.base.name="python:${PYTHON_TAG}"

# MC_CONFIG_DIR unter /tmp: mc legt beim Start sein Konfigurationsverzeichnis an, das muss
# auch mit read-only Root-Dateisystem gehen. Zugangsdaten stehen dort nicht (MC_HOST_<alias>).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    MC_BINARY=/app/mc \
    MC_CONFIG_DIR=/tmp/.mc

# Non-root User mit fester UID (passend zu runAsUser im Cluster), ohne Home und Login-Shell
RUN groupadd -r -g 1000 appuser \
    && useradd -r -u 1000 -g appuser --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

# venv, mc und Anwendungscode gehören root: der App-User muss sie nur lesen und ausführen
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app/mc /app/mc
COPY --from=builder /app/licenses /app/licenses
COPY main.py mc_commands.py auth.py /app/
COPY static/ /app/static/

USER appuser

EXPOSE 9002

# Liveness ohne mc-Aufruf. Readiness (/readyz, prüft MinIO) gehört in die Kubernetes-Probe.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9002/healthz', timeout=2)"]

# --no-server-header: kein "server: uvicorn" in den Antworten
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9002", "--no-server-header"]
