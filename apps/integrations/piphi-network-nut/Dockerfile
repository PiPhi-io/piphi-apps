FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
WORKDIR /app
RUN python -m venv /opt/venv
ENV VIRTUAL_ENV=/opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY pyproject.toml pdm.lock manifest.json capability-catalog.json ./
COPY src ./src
RUN /usr/local/bin/pip install --no-cache-dir "pdm==2.29.7" \
    && PDM_IGNORE_ACTIVE_VENV=0 /usr/local/bin/pdm sync --prod --no-editable

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG RELEASE_VERSION=0.1.2
ARG SOURCE_REVISION=unknown
ARG SOURCE_REPOSITORY=https://github.com/PiPhi-io/piphi-apps
ARG MANIFEST_SHA256=unknown
ARG BEHAVIORS_SHA256=unknown
LABEL org.opencontainers.image.title="PiPhi Network NUT" \
      org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.version="${RELEASE_VERSION}" \
      org.opencontainers.image.revision="${SOURCE_REVISION}" \
      io.piphi.manifest.sha256="${MANIFEST_SHA256}" \
      io.piphi.behaviors.sha256="${BEHAVIORS_SHA256}"
WORKDIR /app
ENV PIPHI_NUT_STATE_PATH=/data/nut-state.json
ENV VIRTUAL_ENV=/opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY --from=builder /opt/venv /opt/venv
RUN install -d -m 0700 -o 65532 -g 65532 /data
USER 65532:65532
EXPOSE 8090
CMD ["python", "-m", "piphi_network_nut.main"]
