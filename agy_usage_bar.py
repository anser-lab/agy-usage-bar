#!/usr/bin/env python3
"""Antigravity CLI (agy) usage status bar & standalone watcher.

Stdlib-only implementation inspired by bhutano/claude-usage-bar:
- Reads `agy` statusLine JSON from stdin (model, effort/mode, context_window, workspace, git, plan_tier, quota).
- Polls and caches `agy usage --json` quota buckets (5h session + 7d weekly remaining & reset countdowns),
  performing a bounded cold-start fetch (1.5s) if no cache exists and non-blocking background refreshes thereafter.
- Renders dynamic vibrant truecolor bars shifting smoothly as usage is consumed.
- Supports standalone terminal modes: `--once`, `--watch`, `--json`, `--all-groups`, and `--doctor`.
- Optionally syncs snapshots in the background when `AGY_USAGE_SYNC_URL` is configured.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
BLUE = "\033[38;2;66;133;244m"
TRACK_GRAY = "\033[38;2;75;85;99m"

DEFAULT_CACHE_TTL_SECONDS = 25.0
DEFAULT_COLD_START_TIMEOUT_SECONDS = 3.5
DEFAULT_SYNC_INTERVAL_SECONDS = 15.0
EPOCH_PREFIX = "1970-01-01"

@dataclass(frozen=True)
class ThemePreset:
    name: str
    description: str
    logo_gradient: tuple[tuple[int, int, int], ...]
    usage_gradient: tuple[tuple[float, tuple[int, int, int]], ...]
    accent_rgb: tuple[int, int, int]


THEME_PRESETS: dict[str, ThemePreset] = {
    "antigravity": ThemePreset(
        name="antigravity",
        description="Google AI / Antigravity vibrant spectrum (Emerald -> Cyan -> Blue -> Gold -> Tangerine -> Red)",
        logo_gradient=(
            (66, 133, 244),
            (34, 211, 238),
            (52, 211, 153),
            (251, 188, 5),
            (234, 67, 53),
        ),
        usage_gradient=(
            (0.00, (52, 211, 153)),
            (0.25, (34, 211, 238)),
            (0.45, (66, 133, 244)),
            (0.68, (251, 188, 5)),
            (0.84, (255, 115, 29)),
            (1.00, (234, 67, 53)),
        ),
        accent_rgb=(66, 133, 244),
    ),
    "traffic": ThemePreset(
        name="traffic",
        description="Classic status lights (Green -> Amber -> Red)",
        logo_gradient=((34, 197, 94), (56, 189, 248)),
        usage_gradient=(
            (0.00, (34, 197, 94)),
            (0.55, (34, 197, 94)),
            (0.70, (245, 158, 11)),
            (0.85, (239, 68, 68)),
            (1.00, (220, 38, 38)),
        ),
        accent_rgb=(56, 189, 248),
    ),
    "cyberpunk": ThemePreset(
        name="cyberpunk",
        description="Neon synthwave (Mint -> Cyan -> Violet -> Hot Pink -> Crimson)",
        logo_gradient=((0, 245, 212), (155, 93, 229), (241, 91, 181)),
        usage_gradient=(
            (0.00, (0, 245, 212)),
            (0.30, (0, 187, 249)),
            (0.58, (155, 93, 229)),
            (0.80, (241, 91, 181)),
            (1.00, (255, 42, 109)),
        ),
        accent_rgb=(0, 187, 249),
    ),
    "ocean": ThemePreset(
        name="ocean",
        description="Deep-sea cool tones shifting to warm coral on high usage",
        logo_gradient=((37, 99, 235), (56, 189, 248), (45, 212, 191)),
        usage_gradient=(
            (0.00, (45, 212, 191)),
            (0.35, (56, 189, 248)),
            (0.60, (59, 130, 246)),
            (0.80, (99, 102, 241)),
            (1.00, (251, 113, 133)),
        ),
        accent_rgb=(45, 212, 191),
    ),
    "mono": ThemePreset(
        name="mono",
        description="Minimal silver/white scale with warm alert tip above 85%",
        logo_gradient=((244, 244, 245), (161, 161, 170)),
        usage_gradient=(
            (0.00, (212, 212, 216)),
            (0.55, (161, 161, 170)),
            (0.80, (250, 250, 250)),
            (0.90, (245, 158, 11)),
            (1.00, (239, 68, 68)),
        ),
        accent_rgb=(161, 161, 170),
    ),
}

LOGO_GRADIENT = THEME_PRESETS["antigravity"].logo_gradient
USAGE_GRADIENT = THEME_PRESETS["antigravity"].usage_gradient


def resolve_theme(name: str | None = None) -> ThemePreset:
    key = (name or os.getenv("AGY_BAR_THEME", "antigravity")).strip().lower()
    return THEME_PRESETS.get(key, THEME_PRESETS["antigravity"])


@dataclass
class BucketMetric:
    window: str
    remaining_pct: float
    used_pct: float
    reset_time: str | None = None
    countdown: str | None = None


@dataclass
class UsageSnapshot:
    model_name: str = "Antigravity"
    plan_tier: str | None = None
    effort: str | None = None
    mode: str | None = None
    conversation_id: str | None = None
    workspace_name: str | None = None
    workspace_path: str | None = None
    git_branch: str | None = None
    ctx_used_pct: float | None = None
    ctx_tokens: int | None = None
    ctx_limit: int | None = None
    quota_5h: BucketMetric | None = None
    quota_7d: BucketMetric | None = None
    quota_source: str = "none"
    recorded_at: str = ""


def _cache_dir() -> Path:
    raw = os.getenv("AGY_USAGE_CACHE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    xdg = os.getenv("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "agy-usage-bar"


def _find_agy_binary() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _parent_pid(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat.rfind(")")
        if rparen == -1:
            return None
        fields = stat[rparen + 2 :].split()
        # fields[0] is state, fields[1] is ppid
        return int(fields[1]) if len(fields) > 1 else None
    except (OSError, ValueError):
        return None


def _terminal_columns() -> int:
    raw_cols = os.getenv("COLUMNS", "").strip()
    if raw_cols.isdigit() and int(raw_cols) > 0:
        return int(raw_cols)
    for stream in (sys.stderr, sys.stdout, sys.stdin):
        try:
            if stream is not None and stream.isatty():
                return os.get_terminal_size(stream.fileno()).columns
        except OSError:
            pass
    pid: int | None = os.getpid()
    for _ in range(4):
        if not pid or pid <= 1:
            break
        for fd_num in (1, 2, 0):
            try:
                fd = os.open(f"/proc/{pid}/fd/{fd_num}", os.O_RDONLY)
                try:
                    return os.get_terminal_size(fd).columns
                finally:
                    os.close(fd)
            except OSError:
                pass
        pid = _parent_pid(pid)
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        try:
            return os.get_terminal_size(fd).columns
        finally:
            os.close(fd)
    except OSError:
        return 80


def parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or raw.startswith(EPOCH_PREFIX):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_countdown(reset_time: str | None, *, now: datetime | None = None) -> str | None:
    target = parse_iso_utc(reset_time)
    if target is None:
        return None
    ref = now or datetime.now(timezone.utc)
    delta_secs = int((target - ref).total_seconds())
    if delta_secs <= 0:
        return "now"
    days, rem = divmod(delta_secs, 86_400)
    hours, rem = divmod(rem, 3_600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}d{hours}h"
    if hours > 0:
        return f"{hours}h{mins:02d}m"
    if mins > 0:
        return f"{mins}m"
    return "<1m"


def format_compact_tokens(count: int | None) -> str | None:
    if count is None or count < 0:
        return None
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{round(count / 1_000)}k"
    return str(count)


def _fg_rgb(rgb: tuple[int, int, int], *, color_mode: str = "truecolor") -> str:
    r, g, b = rgb
    if color_mode == "256":
        idx = 16 + (36 * round(r * 5 / 255)) + (6 * round(g * 5 / 255)) + round(b * 5 / 255)
        return f"\033[38;5;{idx}m"
    return f"\033[38;2;{r};{g};{b}m"


def _lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    clamped = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * clamped)),
        int(round(c1[1] + (c2[1] - c1[1]) * clamped)),
        int(round(c1[2] + (c2[2] - c1[2]) * clamped)),
    )


def usage_rgb(used_pct: float, *, theme: str | ThemePreset = "antigravity") -> tuple[int, int, int]:
    """Interpolates a vibrant RGB color from the selected preset theme based on % consumed (0..100)."""
    preset = theme if isinstance(theme, ThemePreset) else resolve_theme(theme)
    stops = preset.usage_gradient
    frac = max(0.0, min(1.0, used_pct / 100.0))
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if frac <= p1:
            span = max(1e-6, p1 - p0)
            return _lerp_rgb(c0, c1, (frac - p0) / span)
    return stops[-1][1]


def colorize_gradient_text(
    text: str,
    *,
    color: bool = True,
    color_mode: str = "truecolor",
    theme: str | ThemePreset = "antigravity",
) -> str:
    if not color or not text:
        return text
    preset = theme if isinstance(theme, ThemePreset) else resolve_theme(theme)
    n = len(text)
    stops = preset.logo_gradient
    out: list[str] = [BOLD]
    for i, ch in enumerate(text):
        pos = (i / max(1, n - 1)) * (len(stops) - 1)
        idx = min(len(stops) - 2, int(pos))
        rgb = _lerp_rgb(stops[idx], stops[idx + 1], pos - idx)
        out.append(f"{_fg_rgb(rgb, color_mode=color_mode)}{ch}")
    out.append(RESET)
    return "".join(out)


def render_bar(
    pct: float,
    *,
    width: int = 8,
    used_pct_for_color: float | None = None,
    color: bool = False,
    color_mode: str = "truecolor",
    bar_style: str = "gradient",
    theme: str | ThemePreset = "antigravity",
) -> str:
    """Renders a progress bar using either a dynamic gradient sweep or a solid consumption hue."""
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    if clamped > 0 and filled == 0 and width > 0:
        filled = 1
    empty = width - filled
    if not color:
        return ("█" * filled) + ("░" * empty)

    target_used = clamped if used_pct_for_color is None else max(0.0, min(100.0, used_pct_for_color))
    blocks: list[str] = []
    if filled > 0:
        if bar_style == "solid" or filled == 1:
            hue = _fg_rgb(usage_rgb(target_used, theme=theme), color_mode=color_mode)
            blocks.append(f"{hue}{'█' * filled}")
        else:
            start_used = max(0.0, target_used - 35.0)
            end_used = min(100.0, max(target_used, 22.0))
            for i in range(filled):
                t = i / (filled - 1)
                step_used = start_used + (end_used - start_used) * t
                blocks.append(f"{_fg_rgb(usage_rgb(step_used, theme=theme), color_mode=color_mode)}█")
    if empty > 0:
        blocks.append(f"{TRACK_GRAY}{'░' * empty}")
    blocks.append(RESET)
    return "".join(blocks)


def fetch_agy_usage_json(*, timeout_seconds: float = 5.0) -> dict[str, Any] | None:
    agy_bin = _find_agy_binary()
    if not agy_bin:
        return None
    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def refresh_quota_cache(cache_dir: Path | None = None, *, timeout_seconds: float = 5.0) -> dict[str, Any] | None:
    cdir = cache_dir or _cache_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    cache_file = cdir / "quota.json"
    lock_file = cdir / "quota.lock"

    payload = fetch_agy_usage_json(timeout_seconds=timeout_seconds)
    if payload is not None:
        wrapped = {"fetched_at": time.time(), "payload": payload}
        tmp = cdir / f"quota.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(wrapped), encoding="utf-8")
        tmp.replace(cache_file)
    try:
        lock_file.unlink(missing_ok=True)
    except OSError:
        pass
    return payload


def _trigger_background_refresh(cdir: Path) -> None:
    cdir.mkdir(parents=True, exist_ok=True)
    lock_file = cdir / "quota.lock"
    now = time.time()
    try:
        if lock_file.exists() and (now - lock_file.stat().st_mtime) < 15.0:
            return
        lock_file.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return

    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--refresh-cache-only"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        try:
            lock_file.unlink(missing_ok=True)
        except OSError:
            pass


def load_cached_quota(
    cache_dir: Path | None = None,
    *,
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    allow_background_refresh: bool = True,
    cold_start_timeout_seconds: float = DEFAULT_COLD_START_TIMEOUT_SECONDS,
) -> tuple[dict[str, Any] | None, str]:
    cdir = cache_dir or _cache_dir()
    cache_file = cdir / "quota.json"
    now = time.time()

    if cache_file.is_file():
        try:
            wrapped = json.loads(cache_file.read_text(encoding="utf-8"))
            fetched_at = float(wrapped.get("fetched_at", 0.0))
            payload = wrapped.get("payload")
            if isinstance(payload, dict):
                if (now - fetched_at) <= ttl_seconds:
                    return payload, "cache_fresh"
                if allow_background_refresh:
                    _trigger_background_refresh(cdir)
                return payload, "cache_stale"
        except Exception:
            pass

    if cold_start_timeout_seconds > 0:
        payload = refresh_quota_cache(cdir, timeout_seconds=cold_start_timeout_seconds)
        if payload is not None:
            return payload, "cold_start"

    if allow_background_refresh:
        _trigger_background_refresh(cdir)
    return None, "none"


def _select_quota_group(groups: list[dict[str, Any]], model_name: str) -> dict[str, Any] | None:
    if not groups:
        return None
    needle = model_name.strip().lower()
    if needle:
        for grp in groups:
            desc = f"{grp.get('name', '')} {grp.get('description', '')}".lower()
            if needle in desc:
                return grp
        for token in needle.replace("-", " ").split():
            if len(token) >= 4 and token not in ("gemini", "models", "model", "high", "medium", "low"):
                for grp in groups:
                    desc = f"{grp.get('name', '')} {grp.get('description', '')}".lower()
                    if token in desc:
                        return grp
    return groups[0]


def _extract_buckets_from_group(
    group: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[BucketMetric | None, BucketMetric | None]:
    b_5h: BucketMetric | None = None
    b_7d: BucketMetric | None = None
    for bucket in group.get("buckets") or []:
        if not isinstance(bucket, dict):
            continue
        window = str(bucket.get("window") or "").lower()
        bid = str(bucket.get("id") or "").lower()
        bname = str(bucket.get("name") or "").lower()
        frac = bucket.get("remaining_fraction")
        if frac is None:
            continue
        try:
            rem_pct = max(0.0, min(100.0, float(frac) * 100.0))
        except (TypeError, ValueError):
            continue
        reset_raw = bucket.get("reset_time")
        reset_clean = None if (not reset_raw or str(reset_raw).startswith(EPOCH_PREFIX)) else str(reset_raw)
        metric = BucketMetric(
            window=window or bid,
            remaining_pct=round(rem_pct, 1),
            used_pct=round(100.0 - rem_pct, 1),
            reset_time=reset_clean,
            countdown=format_countdown(reset_clean, now=now),
        )
        if window == "5h" or "5h" in bid or "five hour" in bname:
            b_5h = metric
        elif window in ("weekly", "7d") or "weekly" in bid or "week" in bname:
            b_7d = metric
    return b_5h, b_7d


def extract_quota_buckets(
    quota_payload: dict[str, Any] | None,
    model_name: str,
    *,
    now: datetime | None = None,
) -> tuple[BucketMetric | None, BucketMetric | None]:
    if not quota_payload:
        return None, None
    data = quota_payload.get("command", {}).get("data", {})
    groups = data.get("groups")
    if not isinstance(groups, list) or not groups:
        return None, None

    group = _select_quota_group([g for g in groups if isinstance(g, dict)], model_name)
    if not group:
        return None, None
    return _extract_buckets_from_group(group, now=now)


def extract_all_quota_groups(
    quota_payload: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> list[tuple[str, BucketMetric | None, BucketMetric | None]]:
    if not quota_payload:
        return []
    groups = quota_payload.get("command", {}).get("data", {}).get("groups")
    if not isinstance(groups, list):
        return []
    out: list[tuple[str, BucketMetric | None, BucketMetric | None]] = []
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        name = str(grp.get("name") or "Quota")
        b5, b7 = _extract_buckets_from_group(grp, now=now)
        out.append((name, b5, b7))
    return out


def _extract_stdin_quota(
    s: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[BucketMetric | None, BucketMetric | None]:
    """Extracts 5h/7d buckets directly from statusLine stdin JSON when provided by agy."""
    q = s.get("quota")
    if not isinstance(q, dict):
        return None, None

    def _from_entry(window: str, obj: Any, fallback_reset: Any = None) -> BucketMetric | None:
        if obj is None:
            return None
        if isinstance(obj, (int, float)):
            rem = float(obj)
            if 0.0 <= rem <= 1.0:
                rem *= 100.0
            rem = max(0.0, min(100.0, rem))
            reset_raw = str(fallback_reset) if fallback_reset else None
            reset_clean = None if (not reset_raw or reset_raw.startswith(EPOCH_PREFIX)) else reset_raw
            return BucketMetric(
                window=window,
                remaining_pct=round(rem, 1),
                used_pct=round(100.0 - rem, 1),
                reset_time=reset_clean,
                countdown=format_countdown(reset_clean, now=now),
            )
        if isinstance(obj, dict):
            rem_val = obj.get("remaining_percentage")
            if rem_val is None and obj.get("remaining_fraction") is not None:
                rem_val = float(obj["remaining_fraction"]) * 100.0
            if rem_val is None:
                return None
            rem = max(0.0, min(100.0, float(rem_val)))
            reset_raw = obj.get("reset_time") or obj.get("resets_at") or fallback_reset
            reset_clean = None if (not reset_raw or str(reset_raw).startswith(EPOCH_PREFIX)) else str(reset_raw)
            return BucketMetric(
                window=window,
                remaining_pct=round(rem, 1),
                used_pct=round(100.0 - rem, 1),
                reset_time=reset_clean,
                countdown=format_countdown(reset_clean, now=now),
            )
        return None

    reset_obj = s.get("reset") if isinstance(s.get("reset"), dict) else {}
    b5 = _from_entry("5h", q.get("5h") or q.get("five_hour") or q.get("session"), reset_obj.get("5h"))
    b7 = _from_entry("weekly", q.get("weekly") or q.get("7d"), reset_obj.get("weekly") or reset_obj.get("7d"))
    if b5 is None and q.get("remaining_percentage") is not None:
        b5 = _from_entry("5h", q, s.get("reset"))
    return b5, b7


def _detect_git_branch(workspace_path: str | None) -> str | None:
    if not workspace_path:
        return None
    try:
        head = Path(workspace_path) / ".git" / "HEAD"
        if not head.is_file():
            cur = Path(workspace_path)
            for _ in range(3):
                cand = cur / ".git" / "HEAD"
                if cand.is_file():
                    head = cand
                    break
                if cur.parent == cur:
                    break
                cur = cur.parent
        if head.is_file():
            content = head.read_text(encoding="utf-8", errors="replace").strip()
            if content.startswith("ref: refs/heads/"):
                return content[len("ref: refs/heads/") :]
            return content[:7]
    except OSError:
        return None
    return None


def build_snapshot(
    stdin_payload: dict[str, Any] | None,
    quota_payload: dict[str, Any] | None,
    *,
    quota_source: str = "none",
    now: datetime | None = None,
) -> UsageSnapshot:
    s = stdin_payload or {}
    now_dt = now or datetime.now(timezone.utc)

    model_raw = s.get("model")
    if isinstance(model_raw, dict):
        model_name = str(model_raw.get("display_name") or model_raw.get("name") or model_raw.get("id") or "Antigravity")
    elif isinstance(model_raw, str) and model_raw.strip():
        model_name = model_raw.strip()
    else:
        model_name = str(s.get("modelName") or "Antigravity")

    effort_raw = s.get("effort") or s.get("reasoning_effort") or s.get("thinking_level")
    if not effort_raw and isinstance(model_raw, dict):
        effort_raw = model_raw.get("effort") or model_raw.get("thinking_level")
    effort = str(effort_raw).strip() if effort_raw else None

    mode_raw = s.get("mode") or s.get("permission_mode")
    if not mode_raw and isinstance(s.get("agent"), dict):
        mode_raw = s["agent"].get("mode") or s["agent"].get("state")
    elif not mode_raw and s.get("agent_state"):
        mode_raw = s.get("agent_state")
    mode = str(mode_raw).strip() if mode_raw else None

    ws_raw = s.get("workspace")
    ws_path: str | None = None
    if isinstance(ws_raw, dict):
        ws_path = ws_raw.get("current_dir") or ws_raw.get("project_dir")
    if not ws_path:
        ws_paths = s.get("workspacePaths")
        if isinstance(ws_paths, list) and ws_paths:
            ws_path = str(ws_paths[0])
    if not ws_path and s.get("cwd"):
        ws_path = str(s["cwd"])
    ws_name = Path(ws_path).name if ws_path else None

    git_raw = s.get("git")
    git_branch = git_raw.get("branch") if isinstance(git_raw, dict) else None
    if not git_branch:
        git_branch = _detect_git_branch(ws_path)

    ctx_used_pct: float | None = None
    ctx_tokens: int | None = None
    ctx_limit: int | None = None
    ctx = s.get("context_window")
    if isinstance(ctx, dict):
        if ctx.get("used_percentage") is not None:
            try:
                ctx_used_pct = round(float(ctx["used_percentage"]), 1)
            except (TypeError, ValueError):
                pass
        elif ctx.get("remaining_percentage") is not None:
            try:
                ctx_used_pct = round(100.0 - float(ctx["remaining_percentage"]), 1)
            except (TypeError, ValueError):
                pass
        if ctx.get("context_window_size") is not None:
            try:
                ctx_limit = int(ctx["context_window_size"])
            except (TypeError, ValueError):
                pass
        cur_usage = ctx.get("current_usage")
        if isinstance(cur_usage, dict):
            in_t = int(cur_usage.get("input_tokens") or 0)
            cache_read = int(cur_usage.get("cache_read_input_tokens") or 0)
            cache_create = int(cur_usage.get("cache_creation_input_tokens") or 0)
            ctx_tokens = in_t + cache_read + cache_create
        elif ctx.get("total_input_tokens") is not None:
            try:
                ctx_tokens = int(ctx["total_input_tokens"]) + int(ctx.get("total_output_tokens") or 0)
            except (TypeError, ValueError):
                pass

    b_5h, b_7d = _extract_stdin_quota(s, now=now_dt)
    q_5h, q_7d = extract_quota_buckets(quota_payload, model_name, now=now_dt)
    stdin_hit = b_5h is not None or b_7d is not None
    if b_5h is None:
        b_5h = q_5h
    if b_7d is None:
        b_7d = q_7d
    effective_source = "stdin" if stdin_hit and q_5h is None and q_7d is None else (
        f"stdin+{quota_source}" if stdin_hit and quota_source != "none" else (
            "stdin" if stdin_hit else quota_source
        )
    )

    return UsageSnapshot(
        model_name=model_name,
        plan_tier=s.get("plan_tier"),
        effort=effort,
        mode=mode,
        conversation_id=s.get("conversation_id") or s.get("conversationId") or s.get("session_id"),
        workspace_name=ws_name,
        workspace_path=ws_path,
        git_branch=git_branch,
        ctx_used_pct=ctx_used_pct,
        ctx_tokens=ctx_tokens,
        ctx_limit=ctx_limit,
        quota_5h=b_5h,
        quota_7d=b_7d,
        quota_source=effective_source,
        recorded_at=now_dt.isoformat(),
    )


def _compact_model_name(name: str, compact_level: int) -> str:
    if compact_level == 0:
        return name
    short = name.replace("Gemini 4 ", "G4 ").replace("Gemini 3.5 ", "G3.5 ")
    short = short.replace("Claude ", "").replace("Sonnet ", "S").replace("Opus ", "O").replace("Haiku ", "H")
    if compact_level >= 2:
        short = short.replace("G4 ", "").replace("G3.5 ", "")
        return short[:12].strip()
    return short


def format_statusline(
    snap: UsageSnapshot,
    *,
    mode: str = "remaining",
    bar_width: int = 6,
    color: bool = True,
    color_mode: str = "truecolor",
    bar_style: str = "gradient",
    theme: str | ThemePreset = "antigravity",
    columns: int | None = None,
) -> str:
    preset = theme if isinstance(theme, ThemePreset) else resolve_theme(theme)
    cols = columns if columns is not None else _terminal_columns()
    compact_level = 2 if cols < 78 else (1 if cols < 115 else 0)
    eff_width = min(bar_width, 4) if compact_level >= 1 else bar_width

    sep = f" {DIM}│{RESET} " if (color and compact_level == 0) else (f"{DIM}│{RESET}" if color else (" | " if compact_level == 0 else "|"))
    parts: list[str] = []

    display_model = _compact_model_name(snap.model_name, compact_level)
    badge = f"✦ {display_model}" if color else display_model
    model_str = colorize_gradient_text(badge, color=color, color_mode=color_mode, theme=preset)

    pills: list[str] = []
    if snap.plan_tier and compact_level == 0:
        pills.append(snap.plan_tier)
    if snap.effort and compact_level < 2:
        pills.append(snap.effort)
    if snap.mode and compact_level < 2:
        pills.append(snap.mode)
    if pills:
        pill_txt = f"({'·'.join(pills)})"
        model_str = f"{model_str} {DIM}{pill_txt}{RESET}" if color else f"{model_str} {pill_txt}"
    parts.append(model_str)

    if snap.ctx_used_pct is not None:
        hue = _fg_rgb(usage_rgb(snap.ctx_used_pct, theme=preset), color_mode=color_mode) if color else ""
        end_c = RESET if color else ""
        if compact_level >= 2:
            parts.append(f"ctx {BOLD if color else ''}{hue}{snap.ctx_used_pct:.0f}%{end_c}")
        else:
            bar = render_bar(
                snap.ctx_used_pct,
                width=eff_width,
                used_pct_for_color=snap.ctx_used_pct,
                color=color,
                color_mode=color_mode,
                bar_style=bar_style,
                theme=preset,
            )
            tok_hint = ""
            if cols >= 130 and snap.ctx_tokens is not None and snap.ctx_limit:
                hint_txt = f" {format_compact_tokens(snap.ctx_tokens)}/{format_compact_tokens(snap.ctx_limit)}"
                tok_hint = f"{DIM}{hint_txt}{RESET}" if color else hint_txt
            parts.append(f"ctx {bar} {BOLD if color else ''}{hue}{snap.ctx_used_pct:.0f}%{end_c}{tok_hint}")

    def _fmt_bucket(label: str, b: BucketMetric) -> str:
        val = b.used_pct if mode == "used" else b.remaining_pct
        hue = _fg_rgb(usage_rgb(b.used_pct, theme=preset), color_mode=color_mode) if color else ""
        bar = render_bar(
            val,
            width=eff_width,
            used_pct_for_color=b.used_pct,
            color=color,
            color_mode=color_mode,
            bar_style=bar_style,
            theme=preset,
        )
        if compact_level == 0:
            cd = f" {DIM}({b.countdown}){RESET}" if (b.countdown and color) else (f" ({b.countdown})" if b.countdown else "")
        else:
            cd = f" {DIM}{b.countdown}{RESET}" if (b.countdown and color) else (f" {b.countdown}" if b.countdown else "")
        end_c = RESET if color else ""
        return f"{label} {bar} {BOLD if color else ''}{hue}{val:.0f}%{end_c}{cd}"

    # Hide unavailable 5h/7d buckets cleanly (e.g., Workspace or API-key accounts)
    if snap.quota_5h is not None:
        parts.append(_fmt_bucket("5h", snap.quota_5h))
    if snap.quota_7d is not None:
        parts.append(_fmt_bucket("7d", snap.quota_7d))

    if snap.workspace_name and cols >= 96:
        loc = snap.workspace_name
        if snap.git_branch and cols >= 115:
            loc = f"{loc}:{snap.git_branch}"
        accent = _fg_rgb(preset.accent_rgb, color_mode=color_mode) if color else ""
        parts.append(f"{accent}{loc}{RESET}" if color else loc)

    return sep.join(parts)


def maybe_sync_snapshot(
    snap: UsageSnapshot,
    *,
    cache_dir: Path | None = None,
    sync_url: str | None = None,
    api_key: str | None = None,
    min_interval_seconds: float = DEFAULT_SYNC_INTERVAL_SECONDS,
    background: bool = True,
) -> bool:
    url = (sync_url or os.getenv("AGY_USAGE_SYNC_URL", "")).strip()
    if not url:
        return False

    cdir = cache_dir or _cache_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    stamp_file = cdir / "last_sync.ts"
    now = time.time()
    try:
        if stamp_file.is_file() and (now - float(stamp_file.read_text().strip() or "0")) < min_interval_seconds:
            return False
        stamp_file.write_text(str(now), encoding="utf-8")
    except OSError:
        pass

    payload = {
        "conversation_id": snap.conversation_id or "",
        "workspace_name": snap.workspace_name or "",
        "workspace_path": snap.workspace_path or "",
        "git_branch": snap.git_branch or "",
        "model_name": snap.model_name,
        "plan_tier": snap.plan_tier or "",
        "effort": snap.effort or "",
        "mode": snap.mode or "",
        "ctx_used_pct": snap.ctx_used_pct,
        "ctx_tokens": snap.ctx_tokens,
        "ctx_limit": snap.ctx_limit,
        "quota_5h_remaining_pct": snap.quota_5h.remaining_pct if snap.quota_5h else None,
        "quota_5h_reset_at": snap.quota_5h.reset_time if snap.quota_5h else None,
        "quota_7d_remaining_pct": snap.quota_7d.remaining_pct if snap.quota_7d else None,
        "quota_7d_reset_at": snap.quota_7d.reset_time if snap.quota_7d else None,
    }
    raw_body = json.dumps(payload).encode("utf-8")

    if background:
        sync_file = cdir / f"pending_sync.{os.getpid()}.{time.time_ns()}.json"
        try:
            sync_file.write_bytes(raw_body)
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--sync-file", str(sync_file)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            sync_file.unlink(missing_ok=True)
        return True

    return _post_sync_payload(raw_body, url=url, api_key=api_key)


def _post_sync_payload(raw_body: bytes, *, url: str | None = None, api_key: str | None = None) -> bool:
    target = (url or os.getenv("AGY_USAGE_SYNC_URL", "")).strip()
    if not target:
        return False
    headers = {"Content-Type": "application/json", "User-Agent": "agy-usage-bar/1.0"}
    key = (api_key or os.getenv("AGY_USAGE_SYNC_API_KEY", "")).strip()
    if key:
        headers["X-API-Key"] = key
    try:
        req = urllib.request.Request(target, data=raw_body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _read_stdin_json() -> dict[str, Any] | None:
    if sys.stdin is None or sys.stdin.isatty():
        return None
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def run_doctor() -> int:
    agy_bin = _find_agy_binary()
    print(f"agy binary   : {agy_bin or 'NOT FOUND'}")
    print(f"cache dir    : {_cache_dir()}")
    payload = fetch_agy_usage_json(timeout_seconds=5.0)
    if payload and payload.get("status") == "SUCCESS":
        groups = extract_all_quota_groups(payload)
        print(f"agy usage    : OK ({len(groups)} group(s))")
        for gname, b5, b7 in groups:
            s5 = f"{b5.remaining_pct:.0f}% ({b5.countdown})" if b5 else "N/A"
            s7 = f"{b7.remaining_pct:.0f}% ({b7.countdown})" if b7 else "N/A"
            print(f"  - {gname}: 5h={s5} | 7d={s7}")
    else:
        print("agy usage    : UNAVAILABLE (API-key, Workspace, or signed-out account)")
    sync_url = os.getenv("AGY_USAGE_SYNC_URL", "").strip()
    print(f"sync url     : {sync_url or 'disabled (set AGY_USAGE_SYNC_URL to enable)'}")
    return 0 if agy_bin else 1


def list_themes_preview(*, color: bool = True, color_mode: str = "truecolor", bar_style: str = "gradient") -> int:
    sample = UsageSnapshot(
        model_name="Gemini 4 Hydrogen",
        plan_tier="Pro",
        effort="high",
        mode="auto",
        workspace_name="project",
        ctx_used_pct=42.0,
        quota_5h=BucketMetric("5h", 74.0, 26.0, countdown="1h49m"),
        quota_7d=BucketMetric("7d", 18.0, 82.0, countdown="6d20h"),
    )
    for name, preset in THEME_PRESETS.items():
        rendered = format_statusline(
            sample,
            color=color,
            color_mode=color_mode,
            bar_style=bar_style,
            theme=preset,
            columns=120,
        )
        print(f"{name:<12} {preset.description}")
        print(f"  {rendered}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Antigravity CLI (agy) usage status bar")
    parser.add_argument("--once", action="store_true", help="Fetch fresh quota and print once")
    parser.add_argument("--watch", type=float, metavar="SECONDS", help="Poll and print live bar every N seconds")
    parser.add_argument("--refresh", action="store_true", help="Force synchronous quota refresh")
    parser.add_argument("--all-groups", action="store_true", help="Include all quota groups when printing")
    parser.add_argument("--doctor", action="store_true", help="Check agy CLI, quota output, and cache health")
    parser.add_argument("--list-themes", action="store_true", help="Preview available color preset themes")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON snapshot")
    parser.add_argument("--mode", choices=("remaining", "used"), default=os.getenv("AGY_BAR_MODE", "remaining"))
    parser.add_argument("--width", type=int, default=int(os.getenv("AGY_BAR_WIDTH", "6")))
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color codes")
    parser.add_argument(
        "--color-mode",
        choices=("truecolor", "256"),
        default=os.getenv("AGY_BAR_COLOR_MODE", "truecolor"),
        help="ANSI color depth (default: truecolor)",
    )
    parser.add_argument(
        "--bar-style",
        choices=("gradient", "solid"),
        default=os.getenv("AGY_BAR_STYLE", "gradient"),
        help="Bar fill style: gradient sweep or solid hue (default: gradient)",
    )
    parser.add_argument(
        "--theme",
        choices=tuple(THEME_PRESETS.keys()),
        default=resolve_theme().name,
        help="Color preset theme (default: antigravity)",
    )
    parser.add_argument("--refresh-cache-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--sync-file", type=str, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.refresh_cache_only:
        refresh_quota_cache()
        return 0

    if args.sync_file:
        p = Path(args.sync_file)
        try:
            if p.is_file():
                _post_sync_payload(p.read_bytes())
        finally:
            p.unlink(missing_ok=True)
        return 0

    if args.doctor:
        return run_doctor()

    use_color = not args.no_color and os.getenv("NO_COLOR", "") == ""
    if args.list_themes:
        return list_themes_preview(color=use_color, color_mode=args.color_mode, bar_style=args.bar_style)

    ttl = float(os.getenv("AGY_USAGE_TTL_SECONDS", str(DEFAULT_CACHE_TTL_SECONDS)))
    cold_timeout = float(os.getenv("AGY_COLD_START_TIMEOUT_SECONDS", str(DEFAULT_COLD_START_TIMEOUT_SECONDS)))

    def _emit_output(snap: UsageSnapshot, quota_payload: dict[str, Any] | None, *, cr: bool = False) -> None:
        if args.json:
            data = asdict(snap)
            if args.all_groups:
                data["groups"] = [
                    {"name": n, "quota_5h": asdict(b5) if b5 else None, "quota_7d": asdict(b7) if b7 else None}
                    for n, b5, b7 in extract_all_quota_groups(quota_payload)
                ]
            print(json.dumps(data), flush=True)
            return
        line = format_statusline(
            snap,
            mode=args.mode,
            bar_width=args.width,
            color=use_color,
            color_mode=args.color_mode,
            bar_style=args.bar_style,
            theme=args.theme,
        )
        if args.all_groups and quota_payload:
            extras: list[str] = []
            for gname, b5, b7 in extract_all_quota_groups(quota_payload):
                s5 = f"{b5.remaining_pct:.0f}%({b5.countdown})" if b5 else "N/A"
                s7 = f"{b7.remaining_pct:.0f}%({b7.countdown})" if b7 else "N/A"
                extras.append(f"[{gname}: 5h {s5}, 7d {s7}]")
            if extras:
                line = f"{line}  {' '.join(extras)}"
        if cr:
            print(f"\r\033[K{line}", end="", flush=True)
        else:
            print(line)

    if args.watch is not None:
        interval = max(1.0, args.watch)
        try:
            while True:
                quota_payload = refresh_quota_cache()
                snap = build_snapshot(
                    {"cwd": os.getcwd()},
                    quota_payload,
                    quota_source="live" if quota_payload else "none",
                )
                _emit_output(snap, quota_payload, cr=not args.json)
                maybe_sync_snapshot(snap, background=False)
                time.sleep(interval)
        except KeyboardInterrupt:
            print()
            return 0

    stdin_payload = _read_stdin_json()
    if args.once or args.refresh:
        quota_payload = refresh_quota_cache()
        source = "live" if quota_payload else "none"
        if stdin_payload is None:
            stdin_payload = {"cwd": os.getcwd()}
    else:
        quota_payload, source = load_cached_quota(
            ttl_seconds=ttl,
            allow_background_refresh=True,
            cold_start_timeout_seconds=cold_timeout,
        )

    snap = build_snapshot(stdin_payload, quota_payload, quota_source=source)
    maybe_sync_snapshot(snap, background=not args.once)
    _emit_output(snap, quota_payload, cr=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
