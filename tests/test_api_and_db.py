from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api
from db import SCHEMA_VERSION, UsageDB
from observability import redact_secrets, register_runtime_secret
from schemas import UsageSnapshotIn


def test_v1_to_v7_migration_and_secret_redaction(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE legacy_meta (k TEXT PRIMARY KEY);")
    conn.commit()
    conn.close()

    db = UsageDB(db_path)
    check = db._connect()
    try:
        assert check.execute("PRAGMA user_version;").fetchone()[0] == SCHEMA_VERSION
    finally:
        check.close()

    register_runtime_secret("super-secret-token-999")
    rec = db.record_usage_snapshot(
        UsageSnapshotIn(
            workspace_name="proj-super-secret-token-999",
            model_name="Gemini 4 Hydrogen",
            effort="high",
            mode="auto",
            ctx_used_pct=25.0,
            quota_5h_remaining_pct=88.0,
        ),
        tenant_id="default",
    )
    assert "super-secret-token-999" not in rec.workspace_name
    assert redact_secrets("Bearer eyJhbGciOiJIUzI1NiJ9.abcdef") == "Bearer [REDACTED]"


def test_remote_bind_host_fails_closed_without_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "failclosed.db"))
    monkeypatch.setenv("BIND_HOST", "0.0.0.0")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("TENANT_API_KEYS", raising=False)

    with pytest.raises(RuntimeError, match="Refusing to start on non-loopback"):
        with TestClient(api.app):
            pass


def test_loopback_viewer_csp_and_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "loopback.db"))
    monkeypatch.setenv("BIND_HOST", "127.0.0.1")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("TENANT_API_KEYS", raising=False)

    with TestClient(api.app) as client:
        h = client.get("/health")
        assert h.status_code == 200 and h.json()["db_ok"] is True

        idx = client.get("/")
        assert idx.status_code == 200
        csp = idx.headers["content-security-policy"]
        assert "script-src 'self'" in csp
        assert "'unsafe-inline'" not in csp


def test_multi_tenant_usage_endpoints_and_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "tenants.db"))
    monkeypatch.setenv("BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("TENANT_API_KEYS", "t1:key-t1-123,t2:key-t2-456")
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "3")
    monkeypatch.setenv("TRUSTED_PROXIES", "testclient,127.0.0.1")

    with TestClient(api.app) as client:
        assert client.get("/usage/latest").status_code == 401

        r1 = client.post(
            "/usage/snapshots",
            headers={"X-API-Key": "key-t1-123", "X-Forwarded-For": "198.51.100.1"},
            json={
                "workspace_name": "project_usagetrkr",
                "git_branch": "main",
                "model_name": "Gemini 4 Hydrogen",
                "plan_tier": "Pro",
                "effort": "high",
                "mode": "auto",
                "ctx_used_pct": 33.5,
                "quota_5h_remaining_pct": 88.0,
                "quota_7d_remaining_pct": 95.0,
            },
        )
        assert r1.status_code == 201
        assert r1.json()["tenant_id"] == "t1"
        assert r1.json()["effort"] == "high"

        latest_t1 = client.get(
            "/usage/latest",
            headers={"X-API-Key": "key-t1-123", "X-Forwarded-For": "198.51.100.1"},
        )
        assert latest_t1.status_code == 200
        assert latest_t1.json()["snapshot"]["workspace_name"] == "project_usagetrkr"

        # Cross-tenant isolation
        latest_t2 = client.get(
            "/usage/latest",
            headers={"X-API-Key": "key-t2-456", "X-Forwarded-For": "198.51.100.1"},
        )
        assert latest_t2.status_code == 200
        assert latest_t2.json()["snapshot"] is None

        # 3rd request allowed, 4th triggers rate limit for t1
        assert (
            client.get(
                "/usage/history",
                headers={"X-API-Key": "key-t1-123", "X-Forwarded-For": "198.51.100.1"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/usage/history",
                headers={"X-API-Key": "key-t1-123", "X-Forwarded-For": "198.51.100.1"},
            ).status_code
            == 429
        )
