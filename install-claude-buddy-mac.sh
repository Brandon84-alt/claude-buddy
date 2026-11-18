#!/bin/bash
# Install (or remove) Claude Buddy on a Mac, for the current user: a menu-bar icon and a
# small on-screen list that remind you when a Claude Desktop chat is waiting on you.
#
#   bash install-claude-buddy-mac.sh               install, start at every login, start now
#   bash install-claude-buddy-mac.sh --sync        same, plus one list with your other computers
#                                                  (Cloud PC) through your OneDrive
#   bash install-claude-buddy-mac.sh --github      same, and it updates itself from GitHub: run
#                                                  it from a git clone of the repo (README)
#   bash install-claude-buddy-mac.sh --uninstall   stop it and remove it
#
# --sync and --github go together. No admin rights. Needs Python 3.9+ (python.org or
# Homebrew). PyQt5 goes into its own virtual environment, nothing is installed system-wide.
# It takes claude_buddy.py, claude_buddy_qt.py and claude_buddy_tray.py from its own
# folder, or from src/ next to it.
set -euo pipefail

LABEL="local.claudebuddy"
APPDIR="$HOME/Library/Application Support/TimeTracker"
DST="$APPDIR/claude_buddy"
DATA="$APPDIR/data"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HERE="$(cd "$(dirname "$0")" && pwd)"
GUI="gui/$(id -u)"

SYNC=0; GITHUB=0; UNINSTALL=0
for arg in "$@"; do
    case "$arg" in
        --sync) SYNC=1 ;;
        --github) GITHUB=1 ;;
        --uninstall) UNINSTALL=1 ;;
        *) echo "Unknown option: $arg (use --sync, --github or --uninstall)"; exit 1 ;;
    esac
done

stop_buddy() {
    launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
    # An older install under another "<...>.claudebuddy" label: stopped and removed too.
    for old in "$HOME"/Library/LaunchAgents/*.claudebuddy.plist; do
        [ -e "$old" ] && [ "$old" != "$PLIST" ] || continue
        launchctl bootout "$GUI/$(basename "$old" .plist)" 2>/dev/null || true
        rm -f "$old"
    done
    pkill -f "claude_buddy/claude_buddy_tray.py" 2>/dev/null || true
}

if [ "$UNINSTALL" = 1 ]; then
    stop_buddy
    rm -f "$PLIST"
    rm -rf "$DST"
    echo "Claude Buddy removed. Settings and the panel position stay in: $DATA"
    exit 0
fi

PY="$(command -v python3 || true)"
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    echo "Python 3.9 or newer is needed: install it from https://www.python.org/downloads/macos/ and run this again."
    exit 1
fi
SRC="$HERE"
[ -f "$HERE/src/claude_buddy.py" ] && SRC="$HERE/src"
for f in claude_buddy.py claude_buddy_qt.py claude_buddy_tray.py; do
    [ -f "$SRC/$f" ] || { echo "Missing $f in $SRC."; exit 1; }
done
if [ "$GITHUB" = 1 ]; then
    if [ ! -d "$HERE/.git" ]; then
        echo "--github needs this script to run from a git clone of the repo:"
        echo "  git clone https://github.com/Brandon84-alt/claude-buddy.git ~/claude-buddy"
        echo "  bash ~/claude-buddy/install-claude-buddy-mac.sh --sync --github"
        exit 1
    fi
    if ! git -C "$HERE" fetch --quiet --tags origin; then
        echo "This Mac cannot reach the repo on GitHub with git: sign in (for example: gh auth login), then run this again."
        exit 1
    fi
fi

mkdir -p "$DST" "$DATA" "$HOME/Library/LaunchAgents"
if [ ! -x "$DST/venv/bin/python" ]; then
    echo "Creating the Python environment (first install only)..."
    "$PY" -m venv "$DST/venv"
fi
VPY="$DST/venv/bin/python"
if ! "$VPY" -c 'import PyQt5.QtWidgets' 2>/dev/null; then
    echo "Installing PyQt5 (a minute or two)..."
    "$VPY" -m pip install --quiet --upgrade pip
    if ! "$VPY" -m pip install --quiet PyQt5; then
        echo "PyQt5 did not install. With Homebrew: brew install pyqt@5, then run this again."
        exit 1
    fi
fi
cp "$SRC/claude_buddy.py" "$SRC/claude_buddy_qt.py" "$SRC/claude_buddy_tray.py" "$DST/"

set_setting() {   # set_setting <key> <value>: one key of claude_buddy.json, the others kept
    "$VPY" - "$DATA/claude_buddy.json" "$1" "$2" <<'PYEOF'
import json, sys
path, key, value = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, encoding="utf-8-sig") as f:
        settings = json.load(f)
except (OSError, ValueError):
    settings = {}
settings[key] = value
with open(path, "w", encoding="utf-8") as f:
    json.dump(settings, f, indent=2, ensure_ascii=False)
PYEOF
}

if [ "$SYNC" = 1 ]; then
    OD="$(ls -d "$HOME"/Library/CloudStorage/OneDrive-* 2>/dev/null | grep -v -- '-Personal$' | head -n 1 || true)"
    if [ -z "$OD" ]; then
        echo "No OneDrive folder in ~/Library/CloudStorage: sign in to OneDrive on this Mac, then run this again."
        exit 1
    fi
    mkdir -p "$OD/Claude Buddy"
    set_setting sync_dir "$OD/Claude Buddy"
    echo "One list with your other computers, through: $OD/Claude Buddy"
fi
if [ "$GITHUB" = 1 ]; then
    set_setting update_repo "$HERE"
    echo "Updates itself from GitHub releases, through the clone at: $HERE"
fi

# KeepAlive: started again if it ever crashes (a normal quit, or an update's restart, is left alone).
# PATH: git and its sign-in helpers (Homebrew's gh) for the updates from GitHub.
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$VPY</string>
        <string>$DST/claude_buddy_tray.py</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key><false/>
    </dict>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>ProcessType</key><string>Interactive</string>
    <key>LimitLoadToSessionType</key><string>Aqua</string>
    <key>StandardErrorPath</key><string>$DATA/claude_buddy.log</string>
</dict>
</plist>
EOF

stop_buddy
launchctl bootstrap "$GUI" "$PLIST"
echo
"$VPY" "$DST/claude_buddy_tray.py" --check || true
echo
echo "Claude Buddy is installed and running (menu-bar icon). It starts at every login."
echo "No session folder above? Open a chat in the Claude app's Code tab once, then check again:"
echo "  \"$VPY\" \"$DST/claude_buddy_tray.py\" --check"
