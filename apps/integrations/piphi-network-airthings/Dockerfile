FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS resolver

WORKDIR /build
RUN python -m pip install --no-cache-dir "pdm==2.29.7"
COPY pyproject.toml pdm.lock /build/
RUN pdm export --prod --output /requirements.txt

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

ARG RELEASE_VERSION=0.0.0-unqualified
ARG SOURCE_REVISION=0000000000000000000000000000000000000000
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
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
    PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/automation-actions.sqlite3 \
    PIPHI_CONFIG_SNAPSHOT_PATH=/var/lib/piphi/configs.json

WORKDIR /app

RUN groupadd --system --gid 10001 piphi \
    && useradd --system --uid 10001 --gid piphi --home-dir /nonexistent --shell /usr/sbin/nologin piphi \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/piphi

COPY pyproject.toml pdm.lock README.md /app/
COPY src /app/src
COPY --from=resolver /requirements.txt /tmp/requirements.txt

RUN python -m pip install --require-hashes --requirement /tmp/requirements.txt \
    && rm -rf /tmp/requirements.txt /root/.cache

USER piphi

VOLUME ["/var/lib/piphi"]
EXPOSE 3669

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json, os, urllib.request; port=int(os.getenv('PORT', os.getenv('PIPHI_RUNTIME_PORT', '3669'))); json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/health', timeout=3))" || exit 1

CMD ["python", "-m", "piphi_network_airthings.app"]
