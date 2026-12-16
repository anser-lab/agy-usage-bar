# agy-usage-bar

A fast, zero-dependency usage status bar and terminal watcher for the **Google Antigravity CLI (`agy`)**, inspired by [`bhutano/claude-usage-bar`](https://github.com/bhutano/claude-usage-bar).

Renders live **context window (`ctx`)**, **5-hour session (`5h`)**, and **7-day weekly (`7d`)** quota bars with reset countdowns, model/effort/mode pills, and git branch detection — shifting dynamically across vibrant Antigravity colors as quota is consumed.

![agy-usage-bar status line preview](assets/statusline-preview.png)

## Features

- **Zero external runtime dependencies:** Core CLI ([`agy_usage_bar.py`](agy_usage_bar.py)) uses Python 3.11+ standard library only.
- **Vibrant Antigravity palette & 1/8th smooth bars:**
  - `✦ Model` badge renders with the active theme gradient (default Antigravity spectrum `#4285F4` → `#22D3EE` → `#34D399` → `#FBBC05` → `#EA4335`).
  - Usage bars use **1/8th sub-block precision** (`▏▎▍▌▋▊▉█`) across both `gradient` and `solid` fills (`--bar-precision smooth|coarse`), shifting dynamically across 5 built-in themes.
  - Persistent config (`~/.config/agy-usage-bar/config.json`) via `--set-theme`, `--set-style`, `--set-mode`, `--set-precision`, and `--set-format` (`CLI > Env > Config > Default` precedence).
- **Non-blocking quota caching & burn-rate intelligence:**
  - `ctx %`, model, `effort · mode`, and git branch update immediately from `agy`'s `statusLine` `stdin` payload.
  - `5h` and `7d` quotas cache `agy usage --json` in `~/.cache/agy-usage-bar/quota.json` (`25s` default TTL, `15s` lockfile guard) with a bounded `3.5s` cold-start fetch and detached async refreshes thereafter.
  - Tracks bounded rolling samples (`history.json`) to compute burn rate (`%/hr`) and exhaustion ETA vs. reset window, surfacing a terse `▲` alert on inline bars (conservative `>= 3` samples / `>= 5m` guardrail, plus immediate `ctx >= 85%`) and full burn telemetry in `--watch` / `--json`.
- **Cross-platform & multi-format responsive:** Inspects Linux `/proc` and macOS/BSD `ps`/TTY descriptors to auto-compact bars at `< 115` and `< 78` columns, plus native `--format tmux` (`#[fg=#...]`), `starship`, and `plain` outputs.
- **Optional FastAPI + SQLite telemetry viewer (`[viewer]`):** Strict-CSP dashboard featuring inline SVG trend sparklines, per-workspace rollups (`GET /usage/workspaces`), and a live theme switcher.

## Color Themes & Bar Styles

Five built-in palettes work in both `gradient` (default) and `solid` bar fill modes:

![agy-usage-bar color themes gallery](assets/themes-gallery.png)

```bash
# Preview all themes in your terminal
agy-usage-bar --list-themes

# Switch theme or toggle solid vs gradient fill
agy-usage-bar --once --theme cyberpunk
agy-usage-bar --once --theme ocean --bar-style solid
```

To persist settings cleanly for `agy`'s status line without editing shell RC files, use the `--set-*` flags (written to `~/.config/agy-usage-bar/config.json`; precedence is `CLI > Env > Config > Default`):

```bash
agy-usage-bar --set-theme cyberpunk
agy-usage-bar --set-style solid
agy-usage-bar --set-precision coarse   # switch back from 1/8th sub-blocks to whole █ blocks
```

Or override via shell environment variables (`~/.bashrc` / `~/.zshrc`):

```bash
export AGY_BAR_THEME="cyberpunk"   # antigravity | traffic | cyberpunk | ocean | mono
export AGY_BAR_STYLE="gradient"    # gradient | solid
```

## Installation

### Option 1: Install via `uv` (Zero-dependency CLI)

```bash
uv tool install git+https://github.com/anser-lab/agy-usage-bar
```

Then inside `agy`, run:

```text
/statusline agy-usage-bar
```

### Option 2: Clone & Configure `agy` Automatically

```bash
git clone https://github.com/anser-lab/agy-usage-bar.git
cd agy-usage-bar
bash install_statusline.sh --configure-agy
```

*(Creates `~/.local/bin/agy-usage-bar`, backs up `~/.gemini/antigravity-cli/settings.json`, sets `statusLine`, and primes the quota cache.)*

To uninstall the symlink:

```bash
bash install_statusline.sh --uninstall
```

## Standalone CLI Usage

![agy-usage-bar standalone CLI output](assets/cli-usage.png)

```bash
# Check agy CLI, quota output, and cache health
agy-usage-bar --doctor

# Print once with live quota fetch
agy-usage-bar --once

# Watch live updates in any terminal every 10 seconds
agy-usage-bar --watch 10

# Include all model quota groups or emit JSON
agy-usage-bar --once --all-groups
agy-usage-bar --once --json

# Toggle solid-hue bars, coarse blocks, preset themes, used-% mode, or tmux/starship formats
agy-usage-bar --list-themes
agy-usage-bar --once --theme cyberpunk --bar-style solid --bar-precision coarse --mode used
agy-usage-bar --once --format tmux
```

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `AGY_BAR_THEME` | `antigravity` | Color preset (`antigravity`, `traffic`, `cyberpunk`, `ocean`, `mono`) |
| `AGY_BAR_STYLE` | `gradient` | Bar fill style (`gradient` or `solid`) |
| `AGY_BAR_PRECISION` | `smooth` | Block precision (`smooth` 1/8th sub-blocks or `coarse` whole blocks) |
| `AGY_BAR_MODE` | `remaining` | Quota bar display (`remaining` or `used`) |
| `AGY_BAR_WIDTH` | `6` | Default bar width in wide terminals |
| `AGY_BAR_COLOR_MODE` | `truecolor` | ANSI color depth (`truecolor` or `256`) |
| `AGY_BAR_FORMAT` | `agy` | Output format (`agy`, `tmux`, `starship`, or `plain`) |
| `AGY_USAGE_CONFIG_FILE` | `~/.config/agy-usage-bar/config.json` | Persistent JSON config file path |
| `AGY_USAGE_TTL_SECONDS` | `25` | Cache TTL before triggering async quota refresh |
| `AGY_COLD_START_TIMEOUT_SECONDS` | `3.5` | Max wait on cold-start cache miss |
| `AGY_USAGE_CACHE_DIR` | `~/.cache/agy-usage-bar` | Cache, lockfile, and burn-rate history directory |
| `AGY_USAGE_SYNC_URL` | *(unset)* | Optional `POST /usage/snapshots` endpoint |
| `AGY_USAGE_SYNC_API_KEY` | *(unset)* | Optional `X-API-Key` header for remote sync |
| `NO_COLOR` | *(unset)* | Set non-empty to disable ANSI colors |

## Optional Cross-Project Web Viewer

Install with the `[viewer]` extra and start the single-worker FastAPI server:

```bash
uv sync --extra viewer
uv run uvicorn api:app --host 127.0.0.1 --port 8000 --workers 1
```

Enable background snapshot syncing in your shell profile (`~/.bashrc` / `~/.zshrc`):

```bash
export AGY_USAGE_SYNC_URL="http://127.0.0.1:8000/usage/snapshots"
```

Open `http://127.0.0.1:8000` to view inline SVG trend sparklines (`ctx`, `5h`, `7d`), per-workspace rollups (`GET /usage/workspaces`), theme switching (`Antigravity`, `Cyberpunk`, `Ocean`, `Traffic`, `Mono`), and snapshot history across projects. Non-loopback binds (`BIND_HOST=0.0.0.0`) fail closed unless `API_KEY` or `TENANT_API_KEYS` is set.

## Development & Testing

```bash
uv sync --extra viewer
uv run pytest -v
uv build
```

## License

[MIT](LICENSE)
