FROM python:3.12-slim
ARG RELEASE_VERSION=0.2.2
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
    && mkdir -p /var/lib/piphi/bermuda-presence \
    && chown -R piphi:piphi /var/lib/piphi
ENV PIPHI_AUTOMATION_LEDGER_PATH=/var/lib/piphi/bermuda-presence/automation-actions.sqlite3 \
    PIPHI_BERMUDA_STATE_PATH=/var/lib/piphi/bermuda-presence/state.json \
    PYTHONDONTWRITEBYTECODE=1
VOLUME ["/var/lib/piphi/bermuda-presence"]
USER piphi
EXPOSE 4206
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4206/health', timeout=3)"]
CMD ["uvicorn", "piphi_network_bermuda_presence.main:app", "--host", "0.0.0.0", "--port", "4206"]
