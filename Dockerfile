# syntax=docker/dockerfile:1.7
# ferryarr image: a node stage builds the web UI, a uv stage builds the venv, the runtime is python:3.13-slim (trixie).

ARG PYTHON_IMAGE=python:3.13-slim-trixie
ARG NODE_IMAGE=node:22-trixie-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13

# ---------------------------------------------------------------------------------------------------------
FROM ${NODE_IMAGE} AS web
WORKDIR /web
ENV CI=true
RUN corepack enable
COPY web/package.json web/pnpm-lock.yaml web/.npmrc ./
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm run build

# ---------------------------------------------------------------------------------------------------------
FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src/ ./src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

# Tools from apt. Debian trixie: `7zip` ships the `7z` binary; `7zip-rar` and `unrar` live in non-free.
# Extend this list as host research confirms more packages.
ARG APT_PACKAGES="tini ca-certificates 7zip 7zip-rar unrar megatools"
RUN sed -i 's/^Components: main$/Components: main contrib non-free non-free-firmware/' \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends ${APT_PACKAGES} \
    && rm -rf /var/lib/apt/lists/*

# Default non-root user (uid/gid 1000). The image also runs under any --user uid:gid: everything it writes
# goes to /config and the download dir, both bind mounts, and HOME points at a world-writable tmp dir.
RUN groupadd --gid 1000 ferryarr \
    && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /tmp/ferryarr-home --shell /usr/sbin/nologin ferryarr \
    && mkdir -p /config /data/downloads/ferryarr /tmp/ferryarr-home \
    && chown 1000:1000 /config /data/downloads/ferryarr \
    && chmod 0777 /tmp/ferryarr-home \
    && chmod 0775 /config /data/downloads/ferryarr

WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=web /web/dist /app/web
COPY tests/live/sample-links.json /app/tests/live/sample-links.json

ARG FERRYARR_VERSION=0.0.0-dev
ARG FERRYARR_COMMIT=unknown
ARG FERRYARR_BUILD_DATE=unknown

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp/ferryarr-home \
    UMASK=002 \
    FERRYARR_WEB_DIR=/app/web \
    FERRYARR_CONFIG_DIR=/config \
    FERRYARR_DOWNLOAD_DIR=/data/downloads/ferryarr \
    FERRYARR_SHIPPED_TOOLS=megadl,7z,unrar,yt_dlp \
    FERRYARR_VERSION=${FERRYARR_VERSION} \
    FERRYARR_COMMIT=${FERRYARR_COMMIT} \
    FERRYARR_BUILD_DATE=${FERRYARR_BUILD_DATE}

LABEL org.opencontainers.image.title="ferryarr" \
      org.opencontainers.image.description="Direct-download manager for the *arr stack" \
      org.opencontainers.image.source="https://github.com/FranP-code/ferryarr" \
      org.opencontainers.image.url="https://github.com/FranP-code/ferryarr" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${FERRYARR_VERSION}" \
      org.opencontainers.image.revision="${FERRYARR_COMMIT}" \
      org.opencontainers.image.created="${FERRYARR_BUILD_DATE}"

USER 1000:1000
EXPOSE 8484
VOLUME ["/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('FERRYARR_PORT', '8484'), timeout=4).status == 200 else 1)"]

ENTRYPOINT ["tini", "--", "ferryarr"]
CMD ["serve"]
