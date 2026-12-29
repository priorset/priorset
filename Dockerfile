# syntax=docker/dockerfile:1
# Priorset in one container: the server and its own Postgres (with pgvector), so one `docker run` starts it.
# Notes are kept in /data. Set DATABASE_URL to use a Postgres of your own; the bundled one then never starts.
FROM pgvector/pgvector:pg18-trixie

# Python for the server, and Debian security fixes the base image may not have yet. The base image's own
# entrypoint and gosu go: this image never runs as root, so it never needs to switch users.
# Not pinned: each build should take Debian's current, patched python3.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/local/bin/gosu /usr/local/bin/docker-entrypoint.sh /usr/local/bin/docker-*-initdb.sh

# Install the exact versions in uv.lock, so every image ships what the tests ran against.
# uv is mounted only while building, so it isn't part of the image.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON=/usr/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.23,source=/uv,target=/usr/local/bin/uv \
    uv sync --frozen --no-dev --no-install-project --no-cache
COPY src ./src
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.23,source=/uv,target=/usr/local/bin/uv \
    uv sync --frozen --no-dev --no-editable --no-cache \
    && useradd --system --uid 10001 --no-create-home priorset \
    && mkdir -p /data /run/priorset \
    && chown 10001 /data /run/priorset \
    && chmod 700 /data /run/priorset
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/priorset-start

USER 10001
# The bundled database, reached through its socket. `docker exec ... priorset new-token` reads this too.
ENV DATABASE_URL="postgresql://ps@/ps?host=/run/priorset" \
    PS_HOST=0.0.0.0
# Tells the official MCP Registry that this image is the server it lists as dev.priorset/priorset.
LABEL io.modelcontextprotocol.server.name="dev.priorset/priorset"
VOLUME ["/data"]
# The server listens on every interface inside the container. Publish it on the host's localhost only:
# -p 127.0.0.1:8080:8080
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2)"]
ENTRYPOINT ["priorset-start"]
CMD ["priorset", "serve"]
