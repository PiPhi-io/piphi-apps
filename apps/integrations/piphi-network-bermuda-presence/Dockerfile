FROM python:3.12-slim
ARG RELEASE_VERSION=0.2.3
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
LABEL org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${SOURCE_REVISION}" \
      org.opencontainers.image.version="${RELEASE_VERSION}" \
      io.piphi.manifest.sha256="${MANIFEST_SHA256}" \
      io.piphi.behaviors.sha256="${BEHAVIORS_SHA256}"
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
RUN useradd --create-home --uid 10001 piphi \
    && install -d -o piphi -g piphi -m 0700 /var/lib/piphi/bermuda-presence
ENV PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/bermuda-presence/automation-actions.sqlite3 \
    PIPHI_BERMUDA_STATE_PATH=/var/lib/piphi/bermuda-presence/state.json \
    PYTHONDONTWRITEBYTECODE=1
VOLUME ["/var/lib/piphi/bermuda-presence"]
USER piphi
EXPOSE 4206
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import json, urllib.request; from piphi_network_bermuda_presence.settings import runtime_port; json.load(urllib.request.urlopen(f'http://127.0.0.1:{runtime_port()}/health', timeout=3))"]
CMD ["piphi_network_bermuda_presence"]
