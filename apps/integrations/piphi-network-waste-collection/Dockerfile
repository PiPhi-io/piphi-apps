FROM python:3.12-slim
WORKDIR /app
LABEL org.opencontainers.image.title="PiPhi Network Waste Collection" \
      org.opencontainers.image.source="https://github.com/PiPhi-io/piphi-network-waste-collection" \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PDM_CHECK_UPDATE=false PDM_USE_VENV=false PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIPHI_SCHEDULE_DB_PATH=/app/data/manual-schedules.sqlite3 \
    PIPHI_AUTOMATION_LEDGER_PATH=/app/data/automation-actions.sqlite3
COPY pyproject.toml pdm.lock ./
RUN pip install --no-cache-dir "pdm==2.29.7" \
    && pdm sync --prod --no-self
COPY src ./src
RUN pdm sync --prod --no-editable \
    && mkdir -p /app/data \
    && chown -R 65532:65532 /app/data
USER 65532:65532
VOLUME ["/app/data"]
EXPOSE 4205
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["pdm", "run", "python", "-c", "import json, urllib.request; from piphi_network_waste_collection.settings import runtime_port; json.load(urllib.request.urlopen(f'http://127.0.0.1:{runtime_port()}/health', timeout=3))"]
CMD ["pdm", "run", "python", "-m", "piphi_network_waste_collection.main"]
