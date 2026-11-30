#!/bin/sh
# heavy-gate installer (macOS + Linux). Idempotent: run it again to update.
#
#   ./install.sh                         install heavy + heavy-guard
#   ./install.sh --claude-hook           also add the Claude Code hook to ~/.claude/settings.json
#   ./install.sh --claude-hook --claude-config-dir DIR [--claude-config-dir DIR2 ...]
#                                        add the hook to other Claude config dirs too
#                                        (e.g. profiles used by orchestrators that set CLAUDE_CONFIG_DIR)
#   ./install.sh --no-guard              skip the memory guard service
set -eu

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${HEAVY_PREFIX:-$HOME/.local/share/heavy-gate}"
BIN="${HEAVY_BIN_DIR:-$HOME/.local/bin}"
STATE="${HEAVY_HOME:-$HOME/.heavy}"
LABEL="dev.heavy-gate.guard"
WITH_HOOK=0
WITH_GUARD=1
CLAUDE_DIRS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --claude-hook) WITH_HOOK=1 ;;
    --claude-config-dir) shift; CLAUDE_DIRS="$CLAUDE_DIRS
$1" ;;
    --no-guard) WITH_GUARD=0 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

# 1. Python 3.8+ (stdlib only, no pip packages)
PY="$(command -v python3 || true)"
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
  echo "error: python3 >= 3.8 is required (macOS: brew install python, or xcode-select --install)" >&2
  exit 1
fi
# keep the stable path (e.g. /opt/homebrew/bin/python3), not the versioned one, so upgrades do not break it

# 2. Copy the scripts outside ~/Documents / ~/Desktop: on macOS, launchd jobs cannot
#    read those folders without a privacy (TCC) grant and would hang on open().
mkdir -p "$DEST" "$BIN" "$STATE"
for f in heavy heavy-hook heavy-guard; do
  { echo "#!$PY -I"; tail -n +2 "$SRC/bin/$f"; } > "$DEST/$f.tmp"
  chmod 755 "$DEST/$f.tmp"
  mv "$DEST/$f.tmp" "$DEST/$f"
  ln -sf "$DEST/$f" "$BIN/$f"
done
[ -f "$STATE/config.json" ] || cp "$SRC/examples/config.json" "$STATE/config.json"
echo "✓ installed heavy, heavy-hook, heavy-guard in $DEST (linked from $BIN)"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "! $BIN is not in your PATH; add it to your shell profile" ;; esac

# 3. Memory guard as a user service
if [ "$WITH_GUARD" = 1 ]; then
  if [ "$(uname)" = "Darwin" ]; then
    PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$DEST/heavy-guard</string></array>
  <key>EnvironmentVariables</key><dict><key>HEAVY_HOME</key><string>$STATE</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>WorkingDirectory</key><string>$STATE</string>
  <key>StandardErrorPath</key><string>$STATE/guard.err</string>
</dict></plist>
PL
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "✓ heavy-guard running as LaunchAgent $LABEL"
  elif command -v systemctl >/dev/null 2>&1; then
    UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/heavy-guard.service" <<UNIT
[Unit]
Description=heavy-gate memory guard

[Service]
Environment=HEAVY_HOME=$STATE
ExecStart=$DEST/heavy-guard
Restart=always

[Install]
WantedBy=default.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable --now heavy-guard.service
    echo "✓ heavy-guard running as systemd user service"
  else
    echo "! no launchd/systemd found: run '$DEST/heavy-guard' yourself to enable the guard"
  fi
fi

# 4. Claude Code hook (merged into existing settings, never replacing them)
if [ "$WITH_HOOK" = 1 ]; then
  DIRS="${CLAUDE_CONFIG_DIR:-$HOME/.claude}$CLAUDE_DIRS"
  echo "$DIRS" | while IFS= read -r d; do
    [ -n "$d" ] || continue
    "$PY" -I - "$d/settings.json" "$BIN/heavy-hook" <<'PYEOF'
import json, os, shutil, sys, time
path, hook = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(path), exist_ok=True)
data = {}
if os.path.exists(path):
    with open(path) as f:
        data = json.load(f)
    shutil.copy(path, f"{path}.bak-heavy-{time.strftime('%Y%m%d%H%M%S')}")
pre = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
if any("heavy-hook" in h.get("command", "") for m in pre for h in m.get("hooks", [])):
    print(f"✓ hook already present in {path}")
else:
    pre.append({"matcher": "Bash", "hooks": [{"type": "command", "command": hook, "timeout": 10}]})
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    print(f"✓ hook added to {path}")
PYEOF
  done
fi

echo
echo "Done. Try:  heavy status   |   heavy-guard --once"
