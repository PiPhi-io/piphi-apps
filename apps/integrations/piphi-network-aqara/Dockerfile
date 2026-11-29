FROM python:3.12-slim AS python-deps
WORKDIR /build
COPY pyproject.toml pdm.lock ./
COPY README.md ./
COPY src ./src
RUN pip install --no-cache-dir "pdm==2.29.7" \
    && pdm export --prod --format requirements --output /tmp/requirements.txt \
    && pip wheel --no-cache-dir --require-hashes --requirement /tmp/requirements.txt --wheel-dir /wheels \
    && pip wheel --no-cache-dir --no-deps . --wheel-dir /wheels

FROM python:3.12-slim
ARG RELEASE_VERSION=0.2.0
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
WORKDIR /app
RUN groupadd --system --gid 10001 piphi \
    && useradd --system --uid 10001 --gid piphi --home-dir /nonexistent --shell /usr/sbin/nologin piphi \
    && mkdir -p /var/lib/piphi/aqara \
    && chown -R piphi:piphi /var/lib/piphi
COPY --from=python-deps /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels piphi-network-aqara \
    && rm -rf /wheels
ENV PIPHI_AQARA_CONFIG_STORE=/var/lib/piphi/aqara/configs.json \
    PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/aqara/automation-actions.sqlite3
LABEL org.opencontainers.image.source=$SOURCE_REPOSITORY \
      org.opencontainers.image.version=$RELEASE_VERSION \
      org.opencontainers.image.revision=$SOURCE_REVISION \
      io.piphi.manifest.sha256=$MANIFEST_SHA256 \
      io.piphi.behaviors.sha256=$BEHAVIORS_SHA256
VOLUME ["/var/lib/piphi/aqara"]
EXPOSE 3671
USER piphi
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json, urllib.request; json.load(urllib.request.urlopen('http://127.0.0.1:3671/health', timeout=3))" || exit 1
CMD ["uvicorn", "piphi_network_aqara.app:app", "--host", "0.0.0.0", "--port", "3671"]
