#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${SCRIPT_DIR}/agy_usage_bar.py"
BIN_DIR="${HOME}/.local/bin"
DEST="${BIN_DIR}/agy-usage-bar"
SETTINGS_FILE="${HOME}/.gemini/antigravity-cli/settings.json"

CONFIGURE_AGY=false
UNINSTALL=false

for arg in "$@"; do
  case "$arg" in
    --configure-agy) CONFIGURE_AGY=true ;;
    --uninstall) UNINSTALL=true ;;
    -h|--help)
      cat <<EOF
Usage: bash install_statusline.sh [--configure-agy | --uninstall]

Installs agy-usage-bar into ~/.local/bin/agy-usage-bar for use across all projects.
  --configure-agy  Backup and update ~/.gemini/antigravity-cli/settings.json statusLine
  --uninstall      Remove ~/.local/bin/agy-usage-bar symlink
EOF
      exit 0
      ;;
  esac
done

if [ "$UNINSTALL" = true ]; then
  rm -f "$DEST"
  echo "Removed $DEST"
  echo "To restore the built-in agy status line, run inside agy: /statusline reset"
  exit 0
fi

chmod +x "$SRC"
mkdir -p "$BIN_DIR"
ln -sf "$SRC" "$DEST"
echo "Installed symlink: $DEST -> $SRC"

if [ "$CONFIGURE_AGY" = true ]; then
  python3 - "$SETTINGS_FILE" "$DEST" <<'PY'
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

settings_path = Path(sys.argv[1])
cmd_path = sys.argv[2]
settings_path.parent.mkdir(parents=True, exist_ok=True)

data = {}
if settings_path.is_file():
    raw = settings_path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = settings_path.with_name(f"settings.json.bak.{stamp}")
    shutil.copy2(settings_path, backup)
    print(f"Backed up settings to {backup}")

data["statusLine"] = {
    "type": "command",
    "command": cmd_path,
    "enabled": True,
    "padding": 0,
    "stack_with_default": False,
}
settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Updated statusLine in {settings_path}")
PY
else
  echo ""
  echo "To enable across all projects inside Antigravity CLI, run:"
  echo "  /statusline ~/.local/bin/agy-usage-bar"
  echo ""
  echo "Or re-run this script with --configure-agy to write ~/.gemini/antigravity-cli/settings.json."
fi

echo ""
echo "Priming quota cache & running diagnostics:"
"$DEST" --once --no-color || true
"$DEST" --doctor || true
