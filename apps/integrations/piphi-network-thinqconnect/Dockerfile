FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS piphi-widget
WORKDIR /widget
COPY widgets/thinqconnect-overview/package*.json ./
RUN npm ci --ignore-scripts
COPY widgets/thinqconnect-overview/src ./src
RUN npm run build

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS resolver
WORKDIR /build
RUN python -m pip install --no-cache-dir "pdm==2.29.7"
COPY pyproject.toml pdm.lock ./
RUN pdm export --prod --output /requirements.txt

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG RELEASE_VERSION=0.0.0-unqualified
ARG SOURCE_REVISION=0000000000000000000000000000000000000000
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-network-thinqconnect
ARG MANIFEST_SHA256=unqualified
ARG BEHAVIORS_SHA256=unqualified

LABEL org.opencontainers.image.version="${RELEASE_VERSION}" \
    org.opencontainers.image.revision="${SOURCE_REVISION}" \
    org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
    io.piphi.manifest.sha256="${MANIFEST_SHA256}" \
    io.piphi.behaviors.sha256="${BEHAVIORS_SHA256}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/automation-actions.sqlite3

WORKDIR /app

RUN groupadd --system --gid 10001 piphi \
    && useradd --system --uid 10001 --gid piphi --home-dir /nonexistent --shell /usr/sbin/nologin piphi \
    && mkdir -p /var/lib/piphi \
    && chown piphi:piphi /var/lib/piphi

COPY pyproject.toml pdm.lock README.md /app/
COPY src /app/src
COPY --from=resolver /requirements.txt /tmp/requirements.txt

RUN python -m pip install --require-hashes --requirement /tmp/requirements.txt \
    && rm -rf /tmp/requirements.txt /root/.cache

USER piphi

VOLUME ["/var/lib/piphi"]
EXPOSE 3667

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json, os, urllib.request; port = int(os.getenv('PORT', '3667')); json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3))" || exit 1

COPY --from=piphi-widget /widget/dist /app/widgets/thinqconnect-overview/dist
COPY widgets/thinqconnect-overview/widget.manifest.json /app/widgets/thinqconnect-overview/widget.manifest.json
COPY widgets/thinqconnect-overview/previews /app/widgets/thinqconnect-overview/previews
ENV PIPHI_WIDGET_DIR=/app/widgets
CMD ["python", "-m", "piphi_network_thinqconnect.app"]
