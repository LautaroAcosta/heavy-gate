#!/bin/sh
# heavy-gate uninstaller.
#
#   ./uninstall.sh                                 remove scripts, guard service and the Claude hook from ~/.claude
#   ./uninstall.sh --claude-config-dir DIR ...     also remove the hook from other Claude config dirs
#   ./uninstall.sh --purge                         also delete ~/.heavy (config and logs)
set -eu

DEST="${HEAVY_PREFIX:-$HOME/.local/share/heavy-gate}"
BIN="${HEAVY_BIN_DIR:-$HOME/.local/bin}"
STATE="${HEAVY_HOME:-$HOME/.heavy}"
LABEL="dev.heavy-gate.guard"
PURGE=0
CLAUDE_DIRS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --claude-config-dir) shift; CLAUDE_DIRS="$CLAUDE_DIRS
$1" ;;
    --purge) PURGE=1 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

# Only stop the guard if it belongs to this installation (same DEST).
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UNIT="$HOME/.config/systemd/user/heavy-guard.service"
if [ "$(uname)" = "Darwin" ] && [ -f "$PLIST" ] && grep -q "$DEST/heavy-guard" "$PLIST"; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "✓ guard stopped"
elif [ -f "$UNIT" ] && grep -q "$DEST/heavy-guard" "$UNIT" && command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now heavy-guard.service 2>/dev/null || true
  rm -f "$UNIT"
  echo "✓ guard stopped"
fi

DIRS="${CLAUDE_CONFIG_DIR:-$HOME/.claude}$CLAUDE_DIRS"
echo "$DIRS" | while IFS= read -r d; do
  [ -n "$d" ] && [ -f "$d/settings.json" ] || continue
  python3 -I - "$d/settings.json" <<'PYEOF'
import json, sys
path = sys.argv[1]
with open(path) as f:
    data = json.load(f)
pre = data.get("hooks", {}).get("PreToolUse", [])
kept = [m for m in pre if not any("heavy-hook" in h.get("command", "") for h in m.get("hooks", []))]
if len(kept) != len(pre):
    data["hooks"]["PreToolUse"] = kept
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    print(f"✓ hook removed from {path}")
PYEOF
done

for f in heavy heavy-hook heavy-guard; do rm -f "$BIN/$f"; done
rm -rf "$DEST"
echo "✓ scripts removed"
if [ "$PURGE" = 1 ]; then rm -rf "$STATE"; echo "✓ $STATE removed"; else echo "  (kept $STATE with config and logs; use --purge to delete it)"; fi
