from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

import agy_usage_bar as bar


SAMPLE_AGY_USAGE = {
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": "Models within this group: Gemini 4 Hydrogen, Gemini 4 Neon",
                    "buckets": [
                        {
                            "id": "gemini-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0.954,
                            "reset_time": "2026-12-23T15:35:42Z",
                        },
                        {
                            "id": "gemini-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remaining_fraction": 0.875,
                            "reset_time": "2026-12-16T20:35:42Z",
                        },
                    ],
                },
                {
                    "name": "Partner Models",
                    "description": "Models within this group: Claude Sonnet 5.5",
                    "buckets": [
                        {
                            "id": "partner-5h",
                            "window": "5h",
                            "remaining_fraction": 0.12,
                            "reset_time": "1970-01-01T00:00:00Z",
                        }
                    ],
                },
            ]
        },
    },
}


def test_extract_quota_matches_model_and_formats_countdown() -> None:
    now = datetime(2026, 12, 16, 18, 23, 42, tzinfo=timezone.utc)
    b5, b7 = bar.extract_quota_buckets(SAMPLE_AGY_USAGE, "Gemini 4 Hydrogen", now=now)
    assert b5 is not None and b5.remaining_pct == 87.5 and b5.countdown == "2h12m"
    assert b7 is not None and b7.remaining_pct == 95.4 and b7.countdown == "6d21h"

    p5, p7 = bar.extract_quota_buckets(SAMPLE_AGY_USAGE, "Claude Sonnet 5.5", now=now)
    assert p5 is not None and p5.remaining_pct == 12.0 and p5.countdown is None
    assert p7 is None


def test_stdin_effort_mode_and_direct_quota_priority(tmp_path: Path) -> None:
    ws = tmp_path / "my-app"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/feat/usage-bar\n", encoding="utf-8")

    stdin_payload = {
        "model": {"display_name": "Gemini 4 Hydrogen"},
        "plan_tier": "Pro",
        "effort": "high",
        "mode": "auto",
        "conversation_id": "conv-123",
        "workspace": {"current_dir": str(ws)},
        "context_window": {
            "used_percentage": 42.3,
            "context_window_size": 1_048_576,
            "current_usage": {"input_tokens": 12000, "cache_read_input_tokens": 30000},
        },
        "quota": {
            "5h": {"remaining_fraction": 0.65, "reset_time": "2026-12-16T20:35:42Z"},
            "weekly": {"remaining_fraction": 0.90, "reset_time": "2026-12-23T15:35:42Z"},
        },
    }
    now = datetime(2026, 12, 16, 18, 23, 42, tzinfo=timezone.utc)
    snap = bar.build_snapshot(stdin_payload, None, quota_source="none", now=now)
    assert snap.quota_source == "stdin"
    assert snap.effort == "high"
    assert snap.mode == "auto"
    assert snap.quota_5h is not None and snap.quota_5h.remaining_pct == 65.0
    assert snap.quota_7d is not None and snap.quota_7d.remaining_pct == 90.0
    assert snap.git_branch == "feat/usage-bar"

    plain = bar.format_statusline(snap, mode="remaining", bar_width=8, color=False, columns=130)
    assert "Gemini 4 Hydrogen (Pro·high·auto)" in plain
    assert "ctx ███░░░░░ 42% 42k/1.0M" in plain
    assert "5h █████░░░ 65% (2h12m)" in plain
    assert "7d ███████░ 90% (6d21h)" in plain
    assert "my-app:feat/usage-bar" in plain


def test_dynamic_solid_hue_and_narrow_compaction_and_hidden_na() -> None:
    snap = bar.UsageSnapshot(
        model_name="Gemini 4 Hydrogen",
        plan_tier="Workspace",
        effort="high",
        mode="auto",
        workspace_name="project_usagetrkr",
        git_branch="main",
        ctx_used_pct=45.0,
        ctx_tokens=450000,
        ctx_limit=1_048_576,
        quota_5h=None,
        quota_7d=None,
    )
    # Unavailable 5h/7d buckets are omitted cleanly (no N/A noise)
    wide = bar.format_statusline(snap, bar_width=8, color=False, columns=130)
    assert "5h" not in wide and "7d" not in wide and "N/A" not in wide
    assert "450k/1.0M" in wide

    # Medium split screen (78..114 cols): drops token hint, shortens model, 4-block bars, keeps 5h & 7d
    snap_with_quotas = bar.UsageSnapshot(
        model_name="Gemini 4 Hydrogen",
        plan_tier="Pro",
        effort="high",
        mode="auto",
        workspace_name="project_usagetrkr",
        git_branch="main",
        ctx_used_pct=45.0,
        ctx_tokens=450000,
        ctx_limit=1_048_576,
        quota_5h=bar.BucketMetric("5h", 74.0, 26.0, countdown="1h11m"),
        quota_7d=bar.BucketMetric("7d", 93.0, 7.0, countdown="6d20h"),
    )
    split = bar.format_statusline(snap_with_quotas, bar_width=6, color=False, columns=88)
    assert "450k/1.0M" not in split
    assert "G4 Hydrogen (high·auto)" in split
    assert "5h ███░ 74% 1h11m" in split
    assert "7d ████ 93% 6d20h" in split
    assert len(split) <= 88

    # Tight split (< 78 cols): ultra-compact so ctx, 5h, and 7d still fit
    tight = bar.format_statusline(snap_with_quotas, bar_width=6, color=False, columns=70)
    assert "Hydrogen|ctx 45%|5h ███░ 74% 1h11m|7d ████ 93% 6d20h" == tight
    assert len(tight) <= 70

    # Solid hue shifts continuously across Emerald -> Blue -> Coral Red
    low_rgb = bar.usage_rgb(5.0)
    mid_rgb = bar.usage_rgb(45.0)
    high_rgb = bar.usage_rgb(95.0)
    assert low_rgb != mid_rgb != high_rgb
    assert low_rgb[1] > low_rgb[0]
    assert high_rgb[0] > high_rgb[1]

    # Solid bar_style uses a single foreground hue for filled blocks; gradient varies across blocks
    bar_solid = bar.render_bar(50.0, width=4, used_pct_for_color=85.0, color=True, bar_style="solid")
    expected_hue = bar._fg_rgb(bar.usage_rgb(85.0))
    assert bar_solid.startswith(f"{expected_hue}██")

    bar_grad = bar.render_bar(50.0, width=4, used_pct_for_color=85.0, color=True, bar_style="gradient")
    assert bar_grad.count("\033[38;2;") == 3  # 2 distinct gradient block hues + track gray

    # Preset themes produce distinct RGB outputs and invalid env theme falls back safely
    cyber_rgb = bar.usage_rgb(50.0, theme="cyberpunk")
    ocean_rgb = bar.usage_rgb(50.0, theme="ocean")
    assert cyber_rgb != ocean_rgb
    assert bar.resolve_theme("nonexistent-theme").name == "antigravity"
    assert bar.main(["--list-themes"]) == 0

    # 256-color fallback emits standard xterm-256 sequences
    colored_256 = bar.format_statusline(snap, color=True, color_mode="256", columns=120)
    assert "\033[38;5;" in colored_256


def test_cold_start_sync_cache_and_sync_file_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("AGY_USAGE_CACHE_DIR", str(cache_dir))

    # Cold start fetches synchronously when cache is absent
    monkeypatch.setattr(bar, "fetch_agy_usage_json", lambda timeout_seconds=1.5: SAMPLE_AGY_USAGE)
    payload, source = bar.load_cached_quota(ttl_seconds=60.0, cold_start_timeout_seconds=1.5)
    assert source == "cold_start" and payload is not None
    assert (cache_dir / "quota.json").is_file()

    # Subsequent read hits fresh cache
    payload2, source2 = bar.load_cached_quota(ttl_seconds=60.0, allow_background_refresh=False)
    assert source2 == "cache_fresh" and payload2 is not None

    rc = bar.main(["--json", "--all-groups", "--no-color"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["quota_source"] == "cache_fresh"
    assert len(out["groups"]) == 2

    # --sync-file removes temp file after execution
    tmp_sync = tmp_path / "pending_sync.json"
    tmp_sync.write_text('{"model_name": "Gemini 4 Hydrogen"}', encoding="utf-8")
    monkeypatch.setenv("AGY_USAGE_SYNC_URL", "")
    assert bar.main(["--sync-file", str(tmp_sync)]) == 0
    assert not tmp_sync.exists()
