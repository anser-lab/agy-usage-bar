from __future__ import annotations

import io
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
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
    assert "ctx ███▍░░░░ 42% 42k/1.0M" in plain
    assert "5h █████▎░░ 65% (2h12m)" in plain
    assert "7d ███████▎ 90% (6d21h)" in plain
    assert "my-app:feat/usage-bar" in plain

    coarse = bar.format_statusline(
        snap, mode="remaining", bar_width=8, color=False, columns=130, bar_precision="coarse"
    )
    assert "ctx ███░░░░░ 42% 42k/1.0M" in coarse
    assert "5h █████░░░ 65% (2h12m)" in coarse
    assert "7d ███████░ 90% (6d21h)" in coarse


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
    assert "7d ███▊ 93% 6d20h" in split
    assert len(split) <= 88

    # Tight split (< 78 cols): ultra-compact so ctx, 5h, and 7d still fit
    tight = bar.format_statusline(snap_with_quotas, bar_width=6, color=False, columns=70)
    assert "Hydrogen|ctx 45%|5h ███░ 74% 1h11m|7d ███▊ 93% 6d20h" == tight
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


def test_persistent_config_setters_and_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    cfg_file = tmp_path / "nested" / "config.json"
    monkeypatch.setenv("AGY_USAGE_CONFIG_FILE", str(cfg_file))
    for env_key in (
        "AGY_BAR_THEME",
        "AGY_BAR_STYLE",
        "AGY_BAR_MODE",
        "AGY_BAR_WIDTH",
        "AGY_BAR_COLOR_MODE",
        "AGY_BAR_PRECISION",
        "AGY_BAR_FORMAT",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # Pre-seed an unrelated key and verify setters preserve it
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text('{"custom_note": "keep-me", "width": 10}\n', encoding="utf-8")

    rc = bar.main(
        [
            "--set-theme",
            "ocean",
            "--set-style",
            "solid",
            "--set-mode",
            "used",
            "--set-precision",
            "coarse",
            "--set-format",
            "tmux",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Saved" in out and str(cfg_file) in out

    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["custom_note"] == "keep-me"
    assert saved["width"] == 10
    assert saved["theme"] == "ocean"
    assert saved["bar_style"] == "solid"
    assert saved["mode"] == "used"
    assert saved["bar_precision"] == "coarse"
    assert saved["format"] == "tmux"

    # Malformed config does not crash
    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text("{not valid json", encoding="utf-8")
    assert bar.load_config(bad_cfg) == {}

    # Precedence: CLI > Env > Config > Default
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("AGY_USAGE_CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(bar, "load_cached_quota", lambda **_: (SAMPLE_AGY_USAGE, "cache_fresh"))
    monkeypatch.setattr(bar, "maybe_sync_snapshot", lambda *a, **kw: False)

    # Env overrides Config (mode=used in config -> env sets remaining; format=tmux -> env sets plain)
    monkeypatch.setenv("AGY_BAR_MODE", "remaining")
    monkeypatch.setenv("AGY_BAR_FORMAT", "plain")
    monkeypatch.setenv("AGY_BAR_PRECISION", "coarse")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"model": "Gemini 4 Hydrogen"}'))
    monkeypatch.setenv("COLUMNS", "130")
    assert bar.main([]) == 0
    env_line = capsys.readouterr().out.strip()
    assert "\033[" not in env_line and "#[" not in env_line
    assert "5h █████████░ 88%" in env_line  # coarse width=10 from config, mode=remaining from env

    # CLI overrides Env (CLI --bar-precision smooth, --mode used, --width 8)
    monkeypatch.setattr("sys.stdin", io.StringIO('{"model": "Gemini 4 Hydrogen"}'))
    assert bar.main(["--bar-precision", "smooth", "--mode", "used", "--width", "8", "--format", "plain"]) == 0
    cli_line = capsys.readouterr().out.strip()
    # 5h used is 12.5% -> 12.5/100 * 64 = 8 eighths = 1 full block + 7 empty
    assert "5h █░░░░░░░ 12%" in cli_line or "5h █░░░░░░░ 13%" in cli_line


def test_smooth_subblock_bars_and_coarse_fallback() -> None:
    # 1/8th precision across all 8 sub-steps on width=1 (or partial cell)
    assert bar.render_bar(12.5, width=1, color=False, precision="smooth") == "▏"
    assert bar.render_bar(25.0, width=1, color=False, precision="smooth") == "▎"
    assert bar.render_bar(50.0, width=1, color=False, precision="smooth") == "▌"
    assert bar.render_bar(87.5, width=1, color=False, precision="smooth") == "▉"
    assert bar.render_bar(100.0, width=1, color=False, precision="smooth") == "█"
    assert bar.render_bar(0.0, width=4, color=False, precision="smooth") == "░░░░"

    # Colored smooth rendering in both gradient and solid styles includes partial glyph
    solid = bar.render_bar(56.25, width=4, used_pct_for_color=60.0, color=True, bar_style="solid", precision="smooth")
    # 56.25% of 32 eighths = 18 eighths = 2 full + 2/8 (▎) + 1 empty (░)
    assert "██▎" in solid
    assert "░" in solid
    assert solid.count("\033[38;2;") == 2  # 1 solid hue + track gray

    grad = bar.render_bar(56.25, width=4, used_pct_for_color=60.0, color=True, bar_style="gradient", precision="smooth")
    assert "▎" in grad and "░" in grad
    assert grad.count("\033[38;2;") == 4  # 3 gradient glyphs + track gray

    # Coarse fallback uses integer rounding without fractional glyphs
    assert bar.render_bar(56.25, width=4, color=False, precision="coarse") == "██░░"


def test_quota_intelligence_pace_alerts_and_rollover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("AGY_USAGE_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("AGY_USAGE_CONFIG_FILE", str(tmp_path / "missing_cfg.json"))

    t0 = datetime(2026, 12, 16, 18, 0, 0, tzinfo=timezone.utc)
    reset_iso = (t0 + timedelta(hours=3)).isoformat().replace("+00:00", "Z")

    def _make_payload(rem_5h: float, rem_7d: float, reset_5h: str) -> dict:
        return {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "g-5h", "window": "5h", "remaining_fraction": rem_5h / 100.0, "reset_time": reset_5h},
                                {"id": "g-7d", "window": "weekly", "remaining_fraction": rem_7d / 100.0, "reset_time": "2026-12-23T18:00:00Z"},
                            ],
                        }
                    ]
                }
            },
        }

    # Sample 1 at t=0: <3 samples -> no warning
    s1 = bar.build_snapshot({"context_window": {"used_percentage": 89.0}}, _make_payload(80.0, 95.0, reset_iso), quota_source="live", now=t0, track_history=True, cache_dir=cache_dir)
    assert s1.ctx_warning is True
    assert s1.pace_5h is not None and s1.pace_5h.pace_warning is False and s1.pace_5h.burn_rate_pct_per_hr == 0.0

    # Immediate ctx >= 85% shows ▲ next to ctx %, while 5h does not yet warn
    line1 = bar.format_statusline(s1, color=False, columns=120)
    assert "ctx " in line1 and "89%▲" in line1
    assert "80%▲" not in line1

    # Sample 2 at t=+120s: still <3 samples and <300s span -> no warning
    s2 = bar.build_snapshot({}, _make_payload(76.0, 95.0, reset_iso), quota_source="live", now=t0 + timedelta(seconds=120), track_history=True, cache_dir=cache_dir)
    assert s2.pace_5h is not None and s2.pace_5h.pace_warning is False

    # Sample 3 at t=+240s: 3 samples, but span=240s < 300s guardrail -> no warning
    s3 = bar.build_snapshot({}, _make_payload(72.0, 95.0, reset_iso), quota_source="live", now=t0 + timedelta(seconds=240), track_history=True, cache_dir=cache_dir)
    assert s3.pace_5h is not None and s3.pace_5h.pace_warning is False

    # Sample 4 at t=+360s (6m): span=360s >= 300s, dropped 80->68 (12% in 6m = 120%/hr, ETA ~34m < 2h54m*0.95) -> pace_warning=True!
    s4 = bar.build_snapshot({"context_window": {"used_percentage": 89.0}}, _make_payload(68.0, 95.0, reset_iso), quota_source="live", now=t0 + timedelta(seconds=360), track_history=True, cache_dir=cache_dir)
    assert s4.pace_5h is not None
    assert s4.pace_5h.pace_warning is True
    assert s4.pace_5h.burn_rate_pct_per_hr == 120.0
    assert s4.pace_5h.projected_exhaust_seconds is not None and s4.pace_5h.projected_exhaust_seconds < 3600.0
    assert s4.pace_7d is not None and s4.pace_7d.pace_warning is False

    line4 = bar.format_statusline(s4, color=False, columns=120)
    assert "89%▲" in line4
    assert "68%▲" in line4
    assert "95%▲" not in line4
    telemetry = bar.format_watch_telemetry(s4)
    assert "5h burn ~120.0%/hr ETA" in telemetry

    # Rollover guard: remaining jumping up by >5% clears prior history and resets pace
    s5 = bar.build_snapshot({}, _make_payload(100.0, 95.0, reset_iso), quota_source="live", now=t0 + timedelta(seconds=420), track_history=True, cache_dir=cache_dir)
    assert s5.pace_5h is not None and s5.pace_5h.pace_warning is False
    history = bar.load_quota_history(cache_dir)
    assert len(history["5h"]) == 1

    # Reset_time jumping forward >300s also clears prior history
    t1 = t0 + timedelta(seconds=720)
    bar.build_snapshot({}, _make_payload(98.0, 95.0, reset_iso), quota_source="live", now=t1, track_history=True, cache_dir=cache_dir)
    newer_reset = (t0 + timedelta(hours=8)).isoformat().replace("+00:00", "Z")
    s6 = bar.build_snapshot({}, _make_payload(97.0, 95.0, newer_reset), quota_source="live", now=t1 + timedelta(seconds=60), track_history=True, cache_dir=cache_dir)
    assert len(bar.load_quota_history(cache_dir)["5h"]) == 1
    assert s6.pace_5h is not None and s6.pace_5h.pace_warning is False

    # --json exposes pace_5h, pace_7d, and ctx_warning cleanly
    monkeypatch.setattr(bar, "load_cached_quota", lambda **_: (_make_payload(68.0, 95.0, newer_reset), "cache_fresh"))
    monkeypatch.setattr("sys.stdin", io.StringIO('{"context_window": {"used_percentage": 90.0}}'))
    assert bar.main(["--json"]) == 0
    payload_out = json.loads(capsys.readouterr().out)
    assert payload_out["ctx_warning"] is True
    assert "pace_5h" in payload_out and "pace_7d" in payload_out


def test_tmux_and_plain_formats_and_bsd_pty_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    snap = bar.UsageSnapshot(
        model_name="Gemini 4 Hydrogen",
        plan_tier="Pro",
        effort="high",
        mode="auto",
        workspace_name="project_usagetrkr",
        git_branch="main",
        ctx_used_pct=42.0,
        quota_5h=bar.BucketMetric("5h", 74.0, 26.0, countdown="1h11m"),
        quota_7d=bar.BucketMetric("7d", 93.0, 7.0, countdown="6d20h"),
    )

    tmux_out = bar.format_statusline(snap, color=True, columns=120, output_format="tmux")
    assert "\033" not in tmux_out
    assert "#[fg=#" in tmux_out
    assert "#[bold]" in tmux_out
    assert "#[default]" in tmux_out

    # tmux skips <78 ultra-tight truncation so bars remain rendered
    tmux_narrow = bar.format_statusline(snap, color=True, columns=65, output_format="tmux")
    assert "\033" not in tmux_narrow
    assert "█" in tmux_narrow and "5h" in tmux_narrow

    plain_out = bar.format_statusline(snap, color=True, columns=120, output_format="plain")
    assert "\033" not in plain_out and "#[" not in plain_out
    assert "Gemini 4 Hydrogen" in plain_out

    # CLI --format tmux and --format plain
    monkeypatch.setenv("AGY_USAGE_CONFIG_FILE", str(tmp_path / "no_cfg.json"))
    monkeypatch.setenv("AGY_USAGE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(bar, "load_cached_quota", lambda **_: (SAMPLE_AGY_USAGE, "cache_fresh"))
    monkeypatch.setattr(bar, "maybe_sync_snapshot", lambda *a, **kw: False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "120")

    monkeypatch.setattr("sys.stdin", io.StringIO('{"model": "Gemini 4 Hydrogen"}'))
    assert bar.main(["--format", "tmux"]) == 0
    cli_tmux = capsys.readouterr().out
    assert "\033" not in cli_tmux and "#[fg=#" in cli_tmux

    monkeypatch.setattr("sys.stdin", io.StringIO('{"model": "Gemini 4 Hydrogen"}'))
    assert bar.main(["--format", "plain"]) == 0
    cli_plain = capsys.readouterr().out
    assert "\033" not in cli_plain and "#[" not in cli_plain

    # Mocked macOS/BSD ps + TTY width fallback in _terminal_columns()
    monkeypatch.delenv("COLUMNS", raising=False)

    class _ClosedStream:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stderr", _ClosedStream())
    monkeypatch.setattr("sys.stdout", _ClosedStream())
    monkeypatch.setattr("sys.stdin", _ClosedStream())

    orig_open = bar.os.open
    orig_close = bar.os.close
    orig_getsize = bar.os.get_terminal_size

    def fake_open(path: str, flags: int, *args, **kwargs):
        if str(path).startswith("/proc/"):
            raise OSError("no /proc on macOS")
        if str(path) == "/dev/ttys007":
            return 999
        return orig_open(path, flags, *args, **kwargs)

    def fake_close(fd: int) -> None:
        if fd == 999:
            return None
        orig_close(fd)

    def fake_getsize(fd: int):
        if fd == 999:
            return bar.os.terminal_size((132, 40))
        return orig_getsize(fd)

    def fake_run(cmd, **kwargs):
        if cmd[0] == "ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="  4242 ttys007\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    monkeypatch.setattr(bar.os, "open", fake_open)
    monkeypatch.setattr(bar.os, "close", fake_close)
    monkeypatch.setattr(bar.os, "get_terminal_size", fake_getsize)
    monkeypatch.setattr(bar.subprocess, "run", fake_run)

    assert bar._terminal_columns() == 132
