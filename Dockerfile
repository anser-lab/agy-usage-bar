FROM python:3.11-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.16 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --extra viewer --no-install-project

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    BIND_HOST=0.0.0.0 \
    DB_PATH=/data/usage_tracker.db \
    LOG_LEVEL=INFO \
    RATE_LIMIT_PER_MIN=120 \
    TRUSTED_PROXIES=127.0.0.1,::1

RUN useradd --create-home appuser \
    && mkdir -p /data \
    && chown appuser:appuser /data

WORKDIR /app

COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv
COPY --chown=appuser:appuser schemas.py observability.py db.py api.py agy_usage_bar.py index.html ./
COPY --chown=appuser:appuser static ./static

USER appuser

VOLUME ["/data"]
EXPOSE 8000

CMD ["sh", "-c", "uvicorn api:app --host ${BIND_HOST:-0.0.0.0} --port 8000 --workers 1"]
