FROM python:3.12-slim AS python-deps
WORKDIR /build
COPY pyproject.toml pdm.lock ./
COPY src ./src
RUN pip install --no-cache-dir "pdm==2.29.7" \
    && pdm export --prod --format requirements --output /tmp/requirements.txt \
    && pip wheel --no-cache-dir --require-hashes --requirement /tmp/requirements.txt --wheel-dir /wheels \
    && pip wheel --no-cache-dir --no-deps . --wheel-dir /wheels

FROM python:3.12-slim
ARG RELEASE_VERSION=0.0.0-dev
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
WORKDIR /app
RUN groupadd --system --gid 10001 piphi \
    && useradd --system --uid 10001 --gid piphi --home-dir /nonexistent --shell /usr/sbin/nologin piphi \
    && mkdir -p /var/lib/piphi/tesla-ev \
    && chown -R piphi:piphi /var/lib/piphi
COPY --from=python-deps /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels piphi-network-tesla-ev \
    && rm -rf /wheels
ENV PIPHI_TESLA_DATA_DIR=/var/lib/piphi/tesla-ev
LABEL org.opencontainers.image.source=$SOURCE_REPOSITORY \
      org.opencontainers.image.version=$RELEASE_VERSION \
      org.opencontainers.image.revision=$SOURCE_REVISION \
      io.piphi.manifest.sha256=$MANIFEST_SHA256 \
      io.piphi.behaviors.sha256=$BEHAVIORS_SHA256
VOLUME ["/var/lib/piphi/tesla-ev"]
EXPOSE 3090
USER piphi
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json, os, urllib.request; port = int(os.getenv('PORT', '3090')); json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3))" || exit 1
CMD ["python", "-m", "piphi_network_tesla_ev.main"]
