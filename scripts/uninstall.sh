#!/usr/bin/env bash
# Remove a user-level Copper Launcher installation.
set -euo pipefail

PREFIX="${HOME}/.local"
XDG_DATA="${XDG_DATA_HOME:-${HOME}/.local/share}"
XDG_CONFIG="${XDG_CONFIG_HOME:-${HOME}/.config}"
BIN_DIR="${PREFIX}/bin"
APPS_DIR="${XDG_DATA}/applications"
ICONS_DIR="${XDG_DATA}/icons/hicolor"
AUTOSTART_DIR="${XDG_CONFIG}/autostart"
DATA_DIR="${XDG_DATA}/copper-launcher"
PURGE=0
QUIET=0

usage() {
    cat <<'EOF'
Usage: scripts/uninstall.sh [OPTIONS]

Remove a user-level Copper Launcher installation. User configuration under
~/.config/copper-launcher (sequence, profiles) is kept unless --purge is used.

Options:
  --prefix DIR     Install prefix used for the wrapper (default: ~/.local)
  --data-dir DIR   Installed data directory (default: ~/.local/share/copper-launcher)
  --purge          Also remove ~/.config/copper-launcher
  --quiet          Reduce output.
  -h, --help       Show this help.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "uninstall.sh: --prefix needs a directory" >&2; exit 2; }
            PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#*=}"; shift ;;
        --data-dir)
            [ $# -ge 2 ] || { echo "uninstall.sh: --data-dir needs a directory" >&2; exit 2; }
            DATA_DIR="$2"; shift 2 ;;
        --data-dir=*) DATA_DIR="${1#*=}"; shift ;;
        --purge) PURGE=1; shift ;;
        --quiet) QUIET=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "uninstall.sh: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -z "${HOME:-}" ]; then
    echo "uninstall.sh: HOME is not set" >&2
    exit 1
fi

BIN_DIR="${PREFIX}/bin"
APPS_DIR="${XDG_DATA}/applications"
ICONS_DIR="${XDG_DATA}/icons/hicolor"
AUTOSTART_DIR="${XDG_CONFIG}/autostart"
CONFIG_DIR="${XDG_CONFIG}/copper-launcher"

say() {
    if [ "$QUIET" -eq 0 ]; then
        printf '%s\n' "$*"
    fi
}

remove_file() {
    local path="$1"
    if [ -e "$path" ] || [ -L "$path" ]; then
        rm -f -- "$path"
        say "Removed $path"
    fi
}

remove_file "$BIN_DIR/copper-launcher"
remove_file "$BIN_DIR/copper-launcher-gui"
remove_file "$APPS_DIR/copper-launcher.desktop"
remove_file "$AUTOSTART_DIR/copper-launcher.desktop"
remove_file "$ICONS_DIR/256x256/apps/copper-launcher.png"
remove_file "$ICONS_DIR/scalable/apps/copper-launcher.svg"

case "${DATA_DIR:-}" in
    ""|"/"|"$HOME")
        echo "uninstall.sh: refusing to remove unsafe data directory: ${DATA_DIR:-<empty>}" >&2
        exit 1
        ;;
esac
if [ -d "$DATA_DIR" ]; then
    rm -rf -- "$DATA_DIR"
    say "Removed $DATA_DIR"
fi

if [ "$PURGE" -eq 1 ] && [ -d "$CONFIG_DIR" ]; then
    rm -rf -- "$CONFIG_DIR"
    say "Removed $CONFIG_DIR"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

say "Copper Launcher uninstalled."
