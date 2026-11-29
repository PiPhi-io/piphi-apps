FROM python:3.14.2-slim@sha256:1a3c6dbfd2173971abba880c3cc2ec4643690901f6ad6742d0827bae6cefc925 AS requirements
WORKDIR /build
RUN python -m pip install --no-cache-dir "pdm==2.29.7"
COPY pyproject.toml pdm.lock ./
RUN pdm export --prod --output /requirements.txt

FROM python:3.14.2-slim@sha256:1a3c6dbfd2173971abba880c3cc2ec4643690901f6ad6742d0827bae6cefc925
ARG RELEASE_VERSION=0.1.0
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
LABEL org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${SOURCE_REVISION}" \
      org.opencontainers.image.version="${RELEASE_VERSION}" \
      io.piphi.manifest.sha256="${MANIFEST_SHA256}" \
      io.piphi.behaviors.sha256="${BEHAVIORS_SHA256}"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIPHI_IPP_STATE_PATH=/var/lib/piphi/ipp/runtime.json
WORKDIR /app
COPY --from=requirements /requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt
COPY pyproject.toml README.md capability-catalog.json ./
COPY src ./src
RUN python -m pip install --no-cache-dir --no-deps . \
    && groupadd --system --gid 10001 piphi \
    && useradd --system --uid 10001 --gid piphi --home-dir /nonexistent --shell /usr/sbin/nologin piphi \
    && mkdir -p /var/lib/piphi/ipp \
    && chown -R piphi:piphi /var/lib/piphi/ipp \
    && rm -rf /tmp/requirements.txt /root/.cache
USER 10001:10001
VOLUME ["/var/lib/piphi/ipp"]
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import json,os,urllib.request;json.load(urllib.request.urlopen(f\"http://127.0.0.1:{os.getenv('PORT','8090')}/health\",timeout=3))"]
CMD ["piphi_network_ipp"]
