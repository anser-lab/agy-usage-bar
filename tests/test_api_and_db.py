from __future__ import annotations

import re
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


def test_workspace_rollups_aggregation_and_tenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "rollups.db"))
    monkeypatch.setenv("BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("TENANT_API_KEYS", "t1:key-t1-abc,t2:key-t2-def")
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "100")
    monkeypatch.setenv("TRUSTED_PROXIES", "testclient,127.0.0.1")

    with TestClient(api.app) as client:
        assert client.get("/usage/workspaces").status_code == 401

        t1_headers = {"X-API-Key": "key-t1-abc", "X-Forwarded-For": "198.51.100.10"}
        t2_headers = {"X-API-Key": "key-t2-def", "X-Forwarded-For": "198.51.100.10"}

        # t1 snapshot 1: alpha (older)
        assert (
            client.post(
                "/usage/snapshots",
                headers=t1_headers,
                json={
                    "workspace_name": "alpha",
                    "git_branch": "feat/old",
                    "model_name": "Gemini 4 Carbon",
                    "ctx_used_pct": 20.0,
                    "quota_5h_remaining_pct": 90.0,
                    "quota_7d_remaining_pct": 95.0,
                },
            ).status_code
            == 201
        )
        # t1 snapshot 2: empty workspace -> "global"
        assert (
            client.post(
                "/usage/snapshots",
                headers=t1_headers,
                json={
                    "workspace_name": "",
                    "git_branch": "",
                    "model_name": "Gemini 4 Hydrogen",
                    "ctx_used_pct": 10.0,
                    "quota_5h_remaining_pct": 85.0,
                    "quota_7d_remaining_pct": 94.0,
                },
            ).status_code
            == 201
        )
        # t1 snapshot 3: alpha (newer, so alpha ranks first)
        assert (
            client.post(
                "/usage/snapshots",
                headers=t1_headers,
                json={
                    "workspace_name": "alpha",
                    "git_branch": "main",
                    "model_name": "Gemini 4 Hydrogen",
                    "ctx_used_pct": 40.0,
                    "quota_5h_remaining_pct": 72.0,
                    "quota_7d_remaining_pct": 91.0,
                },
            ).status_code
            == 201
        )
        # t2 snapshot: beta (must stay isolated from t1)
        assert (
            client.post(
                "/usage/snapshots",
                headers=t2_headers,
                json={
                    "workspace_name": "beta",
                    "git_branch": "dev",
                    "model_name": "Antigravity",
                    "ctx_used_pct": 55.0,
                    "quota_5h_remaining_pct": 60.0,
                    "quota_7d_remaining_pct": 80.0,
                },
            ).status_code
            == 201
        )

        res_t1 = client.get("/usage/workspaces", headers=t1_headers)
        assert res_t1.status_code == 200
        body_t1 = res_t1.json()
        assert body_t1["tenant_id"] == "t1"
        workspaces_t1 = body_t1["workspaces"]
        assert [w["workspace_name"] for w in workspaces_t1] == ["alpha", "global"]

        alpha = workspaces_t1[0]
        assert alpha["snapshot_count"] == 2
        assert alpha["avg_ctx_used_pct"] == pytest.approx(30.0)
        assert alpha["latest_ctx_used_pct"] == pytest.approx(40.0)
        assert alpha["git_branch"] == "main"
        assert alpha["model_name"] == "Gemini 4 Hydrogen"
        assert alpha["latest_quota_5h_remaining_pct"] == pytest.approx(72.0)
        assert alpha["latest_quota_7d_remaining_pct"] == pytest.approx(91.0)
        assert alpha["last_recorded_at"]

        global_ws = workspaces_t1[1]
        assert global_ws["snapshot_count"] == 1
        assert global_ws["avg_ctx_used_pct"] == pytest.approx(10.0)
        assert global_ws["latest_ctx_used_pct"] == pytest.approx(10.0)

        res_t2 = client.get("/usage/workspaces", headers=t2_headers)
        assert res_t2.status_code == 200
        body_t2 = res_t2.json()
        assert body_t2["tenant_id"] == "t2"
        assert [w["workspace_name"] for w in body_t2["workspaces"]] == ["beta"]


def test_strict_csp_and_dom_safety() -> None:
    root = Path(__file__).resolve().parent.parent
    index_html = (root / "index.html").read_text(encoding="utf-8")
    app_js = (root / "static" / "app.js").read_text(encoding="utf-8")

    # No inline style attributes anywhere in index.html
    assert not re.search(r"\bstyle\s*=", index_html, flags=re.IGNORECASE)

    # Every <script> tag must load an external script via src= with empty body
    script_blocks = re.findall(r"<script\b([^>]*)>(.*?)</script>", index_html, flags=re.IGNORECASE | re.DOTALL)
    assert len(script_blocks) == 1
    attrs, inner = script_blocks[0]
    assert 'src="/static/app.js"' in attrs
    assert inner.strip() == ""

    # Required dashboard controls and containers exist
    for element_id in ("themeSelect", "trendsGrid", "workspacesBox"):
        assert f'id="{element_id}"' in index_html

    # Strict DOM safety in static/app.js (no HTML injection or inline style attributes)
    assert "innerHTML" not in app_js
    assert "insertAdjacentHTML" not in app_js
    assert "outerHTML" not in app_js
    assert '.setAttribute("style"' not in app_js
    assert ".setAttribute('style'" not in app_js
    assert ".style." not in app_js
    assert 'createElementNS("http://www.w3.org/2000/svg"' in app_js or "createElementNS(SVG_NS" in app_js

