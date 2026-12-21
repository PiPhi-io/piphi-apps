FROM python:3.12-slim
WORKDIR /app
LABEL org.opencontainers.image.title="PiPhi Network Reolink" \
      org.opencontainers.image.source="https://github.com/PiPhi-io/piphi-network-reolink" \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PDM_CHECK_UPDATE=false PDM_USE_VENV=false PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml pdm.lock ./
RUN pip install --no-cache-dir "pdm==2.29.7" \
    && pdm sync --prod --no-self
COPY src ./src
RUN pdm sync --prod --no-editable \
    && mkdir -p /app/data \
    && chown -R 65532:65532 /app/data
USER 65532:65532
VOLUME ["/app/data"]
EXPOSE 4225
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["pdm", "run", "python", "-c", "import json, urllib.request; from piphi_network_reolink.settings import runtime_port; json.load(urllib.request.urlopen(f'http://127.0.0.1:{runtime_port()}/health', timeout=3))"]
CMD ["pdm", "run", "python", "-m", "piphi_network_reolink.main"]
