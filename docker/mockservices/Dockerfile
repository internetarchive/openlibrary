FROM python:3.14.5-slim-trixie

# Install mailpit (SMTP capture + web UI)
ARG MAILPIT_VERSION=1.21.6
RUN apt-get update && apt-get install -y --no-install-recommends wget ca-certificates \
    && wget -q "https://github.com/axllent/mailpit/releases/download/v${MAILPIT_VERSION}/mailpit-linux-amd64.tar.gz" \
       -O /tmp/mailpit.tar.gz \
    && tar -xzf /tmp/mailpit.tar.gz -C /usr/local/bin mailpit \
    && chmod +x /usr/local/bin/mailpit \
    && rm /tmp/mailpit.tar.gz \
    && apt-get purge -y wget \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/
# Outside /app, which compose.override.yaml mounts over
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
# Use the image's Python, never one uv downloads
ENV UV_PYTHON_DOWNLOADS=never
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /app
# --frozen, not --locked: checking the lock fetches the git dependencies, and this image has no git
RUN --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-cache --only-group mockservices

COPY docker/mockservices/main.py .
COPY docker/mockservices/start.sh .
RUN chmod +x start.sh

# FastAPI mock on 8090; mailpit SMTP on 1025; mailpit web UI on 8025
EXPOSE 8090 1025 8025

CMD ["sh", "/app/start.sh"]
