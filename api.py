from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from db import UsageDB
from observability import redact_secrets, register_runtime_secret
from schemas import UsageSnapshotIn, UsageSnapshotRecord


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_secrets(record.getMessage()),
        }
        if record.exc_info:
            payload["exc"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def _configure_logging() -> logging.Logger:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("agy_usage_viewer")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False
    return root


logger = _configure_logging()
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def enforce_bind_host_auth_policy(bind_host: str, tenant_keys: dict[str, str]) -> None:
    """Loopback-open / remote-locked auth: refuses non-loopback binds without API keys."""
    if not is_loopback_host(bind_host) and not tenant_keys:
        raise RuntimeError(
            f"Refusing to start on non-loopback BIND_HOST='{bind_host}' without API_KEY or TENANT_API_KEYS configured."
        )


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 120, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        if self.max_requests <= 0:
            return
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                raise HTTPException(status_code=429, detail="Rate limit exceeded")
            q.append(now)


class AppState:
    db: UsageDB
    rate_limiter: SlidingWindowRateLimiter = SlidingWindowRateLimiter(max_requests=120, window_seconds=60.0)
    trusted_proxies: frozenset[str] = frozenset({"127.0.0.1", "::1"})
    tenant_keys: dict[str, str] = {}
    bind_host: str = "127.0.0.1"


state = AppState()


def _parse_tenant_keys() -> dict[str, str]:
    raw = os.getenv("TENANT_API_KEYS", "").strip()
    mapping: dict[str, str] = {}
    if raw:
        for pair in raw.split(","):
            if ":" in pair:
                tenant, key = pair.split(":", 1)
                t, k = tenant.strip(), key.strip()
                if t and k:
                    mapping[t] = k
                    register_runtime_secret(k)
    single = os.getenv("API_KEY", "").strip()
    if single:
        mapping.setdefault("default", single)
        register_runtime_secret(single)
    return mapping


def _resolve_client_ip(request: Request) -> str:
    peer_ip = request.client.host if request.client else "unknown"
    if peer_ip in state.trusted_proxies:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            for hop in reversed(hops):
                if hop not in state.trusted_proxies:
                    return hop
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
    return peer_ip


def require_tenant(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> str:
    if not state.tenant_keys:
        if is_loopback_host(state.bind_host):
            return "default"
        raise HTTPException(status_code=401, detail="Authentication required on non-loopback host")
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")
    for tenant_id, expected in state.tenant_keys.items():
        if secrets.compare_digest(x_api_key, expected):
            return tenant_id
    raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")


def enforce_rate_limit(request: Request, tenant_id: str = Depends(require_tenant)) -> None:
    state.rate_limiter.check(f"{tenant_id}:{_resolve_client_ip(request)}")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    state.bind_host = os.getenv("BIND_HOST", "127.0.0.1").strip()
    state.tenant_keys = _parse_tenant_keys()
    enforce_bind_host_auth_policy(state.bind_host, state.tenant_keys)

    db_path = os.getenv("DB_PATH", "./usage_tracker.db")
    rate_limit = int(os.getenv("RATE_LIMIT_PER_MIN", "120"))
    proxies = {p.strip() for p in os.getenv("TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if p.strip()}
    state.trusted_proxies = frozenset(proxies)
    state.rate_limiter = SlidingWindowRateLimiter(max_requests=rate_limit, window_seconds=60.0)
    state.db = UsageDB(db_path)

    if not state.tenant_keys:
        logger.warning("Running keyless on loopback BIND_HOST=%s (local dev mode)", state.bind_host)
    logger.info("Antigravity CLI Usage Viewer started (bind_host=%s)", state.bind_host)
    yield


app = FastAPI(title="Antigravity CLI Usage Viewer", lifespan=lifespan)

_STATIC_DIR = Path(__file__).parent / "static"
if _STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next) -> Response:
    response: Response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(Path(__file__).parent / "index.html")


@app.get("/health")
def health() -> JSONResponse:
    db_ok = state.db.ping()
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={"status": "ok" if db_ok else "unhealthy", "db_ok": db_ok},
    )


@app.post(
    "/usage/snapshots",
    status_code=201,
    response_model=UsageSnapshotRecord,
    dependencies=[Depends(enforce_rate_limit)],
)
def record_usage_snapshot(
    req: UsageSnapshotIn,
    tenant_id: str = Depends(require_tenant),
) -> UsageSnapshotRecord:
    return state.db.record_usage_snapshot(req, tenant_id=tenant_id)


@app.get("/usage/latest", dependencies=[Depends(enforce_rate_limit)])
def get_latest_usage(tenant_id: str = Depends(require_tenant)) -> dict:
    latest = state.db.get_latest_usage_snapshot(tenant_id=tenant_id)
    return {"tenant_id": tenant_id, "snapshot": latest.model_dump() if latest else None}


@app.get("/usage/history", dependencies=[Depends(enforce_rate_limit)])
def list_usage_history(
    limit: int = Query(default=50, ge=1, le=200),
    tenant_id: str = Depends(require_tenant),
) -> dict:
    return {"tenant_id": tenant_id, "snapshots": state.db.list_usage_snapshots(tenant_id=tenant_id, limit=limit)}


@app.get("/usage/workspaces", dependencies=[Depends(enforce_rate_limit)])
def list_usage_workspaces(
    limit: int = Query(default=50, ge=1, le=200),
    tenant_id: str = Depends(require_tenant),
) -> dict:
    return {"tenant_id": tenant_id, "workspaces": state.db.list_workspace_rollups(tenant_id=tenant_id, limit=limit)}
