FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c AS build
WORKDIR /build
RUN pip install --no-cache-dir pdm==2.26.2
COPY pyproject.toml pdm.lock ./
RUN pdm export --prod --without-hashes -o requirements.txt

FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c
ARG RELEASE_VERSION=0.1.3
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
LABEL org.opencontainers.image.title="piphi-network-shelly" \
      org.opencontainers.image.version=$RELEASE_VERSION \
      org.opencontainers.image.revision=$SOURCE_REVISION \
      org.opencontainers.image.source=$SOURCE_REPOSITORY \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8090
WORKDIR /app
RUN addgroup --system --gid 10001 piphi && adduser --system --uid 10001 --ingroup piphi piphi \
    && mkdir -p /app/data /app/certs && chown -R piphi:piphi /app
COPY --from=build /build/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY manifest.json capability-matrix.json ./
USER 10001:10001
EXPOSE 8090
CMD ["sh", "-c", "uvicorn piphi_network_shelly.main:app --app-dir /app/src --host 0.0.0.0 --port ${PORT}"]
