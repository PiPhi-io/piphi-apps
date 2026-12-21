FROM python:3.12-slim
ARG RELEASE_VERSION=0.3.1
ARG SOURCE_REVISION=unknown
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
LABEL org.opencontainers.image.title="PiPhi SolarEdge" \
      org.opencontainers.image.version=$RELEASE_VERSION \
      org.opencontainers.image.revision=$SOURCE_REVISION \
      io.piphi.manifest.sha256=$MANIFEST_SHA256 \
      io.piphi.behaviors.sha256=$BEHAVIORS_SHA256
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
RUN addgroup --system piphi && adduser --system --ingroup piphi piphi \
    && mkdir -p /var/lib/piphi \
    && chown -R piphi:piphi /var/lib/piphi
ENV PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/automation-actions.sqlite3
ENV PIPHI_SOLAREDGE_CONFIG_STORE_PATH=/var/lib/piphi/solaredge-configs.json
VOLUME ["/var/lib/piphi"]
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import json, urllib.request; from solar_edge.settings import runtime_port; json.load(urllib.request.urlopen(f'http://127.0.0.1:{runtime_port()}/health', timeout=3))"]
USER piphi
CMD ["python", "-m", "solar_edge.main"]
