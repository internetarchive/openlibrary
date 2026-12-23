FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

# The same base as docker/Dockerfile.olbase, so its layers are already on disk; Alpine would add more
FROM python:3.14.5-slim-trixie

# SMTP capture + web UI
COPY --from=axllent/mailpit:v1.21.6 /mailpit /usr/local/bin/

# Outside /app, which compose.override.yaml mounts over
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
# Use the image's Python, never one uv downloads
ENV UV_PYTHON_DOWNLOADS=never
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /app
# uv is mounted, not copied, to keep its 35 MB out of the image.
# --frozen, not --locked: checking the lock fetches the git dependencies, and this image has no git
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-cache --only-group mockservices

COPY docker/mockservices/main.py .
COPY docker/mockservices/start.sh .

# FastAPI mock on 8090; mailpit SMTP on 1025; mailpit web UI on 8025
EXPOSE 8090 1025 8025

CMD ["sh", "/app/start.sh"]
