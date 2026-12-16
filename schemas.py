from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class UsageSnapshotIn(BaseModel):
    conversation_id: str = Field(default="", max_length=128)
    workspace_name: str = Field(default="", max_length=256)
    workspace_path: str = Field(default="", max_length=1024)
    git_branch: str = Field(default="", max_length=256)
    model_name: str = Field(default="Antigravity", max_length=128)
    plan_tier: str = Field(default="", max_length=128)
    effort: str = Field(default="", max_length=64)
    mode: str = Field(default="", max_length=64)
    ctx_used_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    ctx_tokens: int | None = Field(default=None, ge=0)
    ctx_limit: int | None = Field(default=None, ge=0)
    quota_5h_remaining_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    quota_5h_reset_at: str | None = Field(default=None, max_length=64)
    quota_7d_remaining_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    quota_7d_reset_at: str | None = Field(default=None, max_length=64)


class UsageSnapshotRecord(UsageSnapshotIn):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: str = "default"
    recorded_at: datetime
