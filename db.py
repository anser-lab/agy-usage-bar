from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from observability import redact_secrets
from schemas import UsageSnapshotIn, UsageSnapshotRecord

SCHEMA_VERSION = 7

BASE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usage_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    conversation_id TEXT NOT NULL DEFAULT '',
    workspace_name TEXT NOT NULL DEFAULT '',
    workspace_path TEXT NOT NULL DEFAULT '',
    git_branch TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT 'Antigravity',
    plan_tier TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    ctx_used_pct REAL,
    ctx_tokens INTEGER,
    ctx_limit INTEGER,
    quota_5h_remaining_pct REAL,
    quota_5h_reset_at TEXT,
    quota_7d_remaining_pct REAL,
    quota_7d_reset_at TEXT,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_snapshots_tenant
    ON usage_snapshots(tenant_id, id DESC);
"""


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_usage_snapshots(conn: sqlite3.Connection) -> None:
    conn.executescript(BASE_SCHEMA_SQL)
    cols = _cols(conn, "usage_snapshots")
    if "effort" not in cols:
        conn.execute("ALTER TABLE usage_snapshots ADD COLUMN effort TEXT NOT NULL DEFAULT '';")
    if "mode" not in cols:
        conn.execute("ALTER TABLE usage_snapshots ADD COLUMN mode TEXT NOT NULL DEFAULT '';")


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    2: lambda _conn: None,
    3: lambda _conn: None,
    4: lambda _conn: None,
    5: lambda _conn: None,
    6: lambda _conn: None,
    7: _ensure_usage_snapshots,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UsageDB:
    """SQLite WAL store for cross-project Antigravity CLI usage snapshots."""

    def __init__(self, db_path: str | Path = "./usage_tracker.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _tx(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            current = int(conn.execute("PRAGMA user_version;").fetchone()[0])
            if current == 0:
                existing = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if existing:
                    current = 1
                else:
                    conn.executescript(BASE_SCHEMA_SQL)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
                    return
            if current < SCHEMA_VERSION:
                for ver in range(current + 1, SCHEMA_VERSION + 1):
                    migrate = MIGRATIONS.get(ver)
                    if migrate is not None:
                        migrate(conn)
                    conn.execute(f"PRAGMA user_version = {ver};")
            else:
                _ensure_usage_snapshots(conn)
        finally:
            conn.close()

    def ping(self) -> bool:
        try:
            conn = self._connect()
            try:
                conn.execute("SELECT 1").fetchone()
                return True
            finally:
                conn.close()
        except Exception:
            return False

    def record_usage_snapshot(
        self,
        snap: UsageSnapshotIn,
        *,
        tenant_id: str = "default",
    ) -> UsageSnapshotRecord:
        now = _utc_now_iso()
        with self._tx(immediate=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO usage_snapshots (
                    tenant_id, conversation_id, workspace_name, workspace_path, git_branch,
                    model_name, plan_tier, effort, mode, ctx_used_pct, ctx_tokens, ctx_limit,
                    quota_5h_remaining_pct, quota_5h_reset_at,
                    quota_7d_remaining_pct, quota_7d_reset_at, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    redact_secrets(snap.conversation_id),
                    redact_secrets(snap.workspace_name),
                    redact_secrets(snap.workspace_path),
                    redact_secrets(snap.git_branch),
                    redact_secrets(snap.model_name),
                    redact_secrets(snap.plan_tier),
                    redact_secrets(snap.effort),
                    redact_secrets(snap.mode),
                    snap.ctx_used_pct,
                    snap.ctx_tokens,
                    snap.ctx_limit,
                    snap.quota_5h_remaining_pct,
                    snap.quota_5h_reset_at,
                    snap.quota_7d_remaining_pct,
                    snap.quota_7d_reset_at,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM usage_snapshots WHERE id = ?", (cur.lastrowid,)).fetchone()
            return UsageSnapshotRecord.model_validate(dict(row))

    def get_latest_usage_snapshot(self, *, tenant_id: str = "default") -> UsageSnapshotRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM usage_snapshots WHERE tenant_id = ? ORDER BY id DESC LIMIT 1",
                (tenant_id,),
            ).fetchone()
            return UsageSnapshotRecord.model_validate(dict(row)) if row else None
        finally:
            conn.close()

    def list_usage_snapshots(
        self,
        *,
        tenant_id: str = "default",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM usage_snapshots WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
                (tenant_id, limit),
            ).fetchall()
            return [UsageSnapshotRecord.model_validate(dict(r)).model_dump() for r in rows]
        finally:
            conn.close()

    def list_workspace_rollups(
        self,
        *,
        tenant_id: str = "default",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Aggregate usage snapshots per workspace for a single tenant, newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                WITH scoped AS (
                    SELECT
                        id,
                        CASE WHEN TRIM(workspace_name) = '' THEN 'global' ELSE workspace_name END AS ws_name,
                        git_branch,
                        model_name,
                        ctx_used_pct,
                        quota_5h_remaining_pct,
                        quota_7d_remaining_pct,
                        recorded_at
                    FROM usage_snapshots
                    WHERE tenant_id = ?
                ),
                agg AS (
                    SELECT
                        ws_name,
                        COUNT(*) AS snapshot_count,
                        AVG(ctx_used_pct) AS avg_ctx_used_pct,
                        MAX(id) AS max_id
                    FROM scoped
                    GROUP BY ws_name
                )
                SELECT
                    a.ws_name AS workspace_name,
                    s.git_branch AS git_branch,
                    s.model_name AS model_name,
                    a.snapshot_count AS snapshot_count,
                    a.avg_ctx_used_pct AS avg_ctx_used_pct,
                    s.ctx_used_pct AS latest_ctx_used_pct,
                    s.quota_5h_remaining_pct AS latest_quota_5h_remaining_pct,
                    s.quota_7d_remaining_pct AS latest_quota_7d_remaining_pct,
                    s.recorded_at AS last_recorded_at
                FROM agg a
                JOIN scoped s ON s.id = a.max_id
                ORDER BY a.max_id DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
