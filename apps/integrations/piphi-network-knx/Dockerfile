FROM python:3.12.12-slim@sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c AS builder
WORKDIR /app
COPY pyproject.toml pdm.lock ./
COPY src ./src
RUN pip install --no-cache-dir "pdm==2.29.7" \
    && pdm export --prod --without-hashes -o requirements.txt \
    && pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt .

FROM python:3.12.12-slim@sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c
ARG RELEASE_VERSION=0.2.5
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
LABEL org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${SOURCE_REVISION}" \
      org.opencontainers.image.version="${RELEASE_VERSION}" \
      io.piphi.contract.manifest-sha256="${MANIFEST_SHA256}" \
      io.piphi.contract.behaviors-sha256="${BEHAVIORS_SHA256}"
WORKDIR /app
RUN useradd --create-home --uid 10001 piphi
COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/* && rm -rf /wheels
RUN mkdir -p /app/data && chown -R piphi:piphi /app
VOLUME ["/app/data"]
USER piphi
EXPOSE 4223
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import json, urllib.request; from piphi_network_knx.settings import runtime_port; json.load(urllib.request.urlopen(f'http://127.0.0.1:{runtime_port()}/ready', timeout=2))"]
CMD ["python", "-m", "piphi_network_knx.main"]
