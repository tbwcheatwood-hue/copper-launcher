#!/usr/bin/env bash
# User-level installer for Copper Launcher. No sudo is required.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

PREFIX="${HOME}/.local"
XDG_DATA="${XDG_DATA_HOME:-${HOME}/.local/share}"
XDG_CONFIG="${XDG_CONFIG_HOME:-${HOME}/.config}"
APPS_DIR="${XDG_DATA}/applications"
ICONS_DIR="${XDG_DATA}/icons/hicolor"
AUTOSTART_DIR="${XDG_CONFIG}/autostart"
DATA_DIR="${XDG_DATA}/copper-launcher"
VENV_DIR="${DATA_DIR}/venv"
BIN_DIR="${PREFIX}/bin"
PYTHON="${PYTHON:-python3}"
SKIP_INSTALL=0
INSTALL_AUTOSTART=0
QUIET=0

usage() {
    cat <<'EOF'
Usage: scripts/install.sh [OPTIONS]

Install Copper Launcher for the current user (no sudo).

Options:
  --prefix DIR       Install prefix for the launcher wrapper (default: ~/.local)
  --venv DIR         Directory for the private Python venv
  --skip-install     Do not create a venv or run pip. Install wrappers and
                     desktop entries that run directly from this checkout.
  --autostart        Also install the login autostart entry.
  --quiet            Reduce output.
  -h, --help         Show this help.

Environment:
  HOME, XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_STATE_HOME, PYTHON

Examples:
  scripts/install.sh
  scripts/install.sh --autostart
  scripts/install.sh --skip-install --autostart   # offline source checkout
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "install.sh: --prefix needs a directory" >&2; exit 2; }
            PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#*=}"; shift ;;
        --venv)
            [ $# -ge 2 ] || { echo "install.sh: --venv needs a directory" >&2; exit 2; }
            VENV_DIR="$2"; shift 2 ;;
        --venv=*) VENV_DIR="${1#*=}"; shift ;;
        --skip-install) SKIP_INSTALL=1; shift ;;
        --autostart) INSTALL_AUTOSTART=1; shift ;;
        --quiet) QUIET=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "install.sh: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -z "${HOME:-}" ]; then
    echo "install.sh: HOME is not set" >&2
    exit 1
fi

BIN_DIR="${PREFIX}/bin"
DATA_DIR="${XDG_DATA}/copper-launcher"
if [ "$VENV_DIR" = "${XDG_DATA}/copper-launcher/venv" ]; then
    VENV_DIR="${DATA_DIR}/venv"
fi

say() {
    if [ "$QUIET" -eq 0 ]; then
        printf '%s\n' "$*"
    fi
}

desktop_quote() {
    local value="$1"
    if [[ "$value" =~ [[:space:]\"\'\\\$\`\;\&\|\<\>\(\)\*] ]]; then
        value="${value//\\/\\\\}"
        value="${value//\"/\\\"}"
        value="${value//\$/\\\$}"
        value="${value//\`/\\\`}"
        printf '"%s"' "$value"
    else
        printf '%s' "$value"
    fi
}

render_desktop() {
    local template="$1"
    local output="$2"
    local exec_line="$3"
    local icon_line="$4"
    "$PYTHON" - "$template" "$output" "$exec_line" "$icon_line" <<'PY'
import os
import pathlib
import sys

template, output, exec_line, icon_line = sys.argv[1:5]
text = pathlib.Path(template).read_text(encoding="utf-8")
if "@EXEC@" not in text or "@ICON@" not in text:
    raise SystemExit(f"Template {template} is missing @EXEC@ or @ICON@")
text = text.replace("@EXEC@", exec_line).replace("@ICON@", icon_line)
destination = pathlib.Path(output)
destination.parent.mkdir(parents=True, exist_ok=True)
temporary = destination.with_name(destination.name + ".tmp")
temporary.write_text(text, encoding="utf-8")
os.replace(temporary, destination)
PY
}

for template in "$ROOT/copper-launcher.desktop" "$ROOT/copper-launcher-autostart.desktop"; do
    if [ ! -f "$template" ]; then
        echo "install.sh: missing template: $template" >&2
        exit 1
    fi
done

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICONS_DIR/256x256/apps" "$ICONS_DIR/scalable/apps" "$DATA_DIR"

# Install icons (both raster and scalable).
cp -f "$ROOT/copper-launcher.png" "$ICONS_DIR/256x256/apps/copper-launcher.png"
cp -f "$ROOT/copper-launcher.svg" "$ICONS_DIR/scalable/apps/copper-launcher.svg"
ICON_PATH="$ICONS_DIR/256x256/apps/copper-launcher.png"

WRAPPER="$BIN_DIR/copper-launcher"
if [ "$SKIP_INSTALL" -eq 1 ]; then
    say "Skipping package install; wrapper runs from the checkout."
    PYTHON_BIN="$(command -v "$PYTHON" || true)"
    if [ -z "$PYTHON_BIN" ]; then
        echo "install.sh: python interpreter not found: $PYTHON" >&2
        exit 1
    fi
    cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$ROOT/copper_launcher.py") "\$@"
EOF
else
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        say "Creating virtual environment at $VENV_DIR"
        "$PYTHON" -m venv "$VENV_DIR"
    fi
    say "Installing Copper Launcher into $VENV_DIR"
    if [ "$QUIET" -eq 0 ]; then
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check "$ROOT"
    else
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --quiet "$ROOT"
    fi
    cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [ -x "$VENV_DIR/bin/copper-launcher" ]; then
    exec "$VENV_DIR/bin/copper-launcher" "\$@"
fi
exec "$VENV_DIR/bin/python" -m copper_launcher "\$@"
EOF
fi
chmod 0755 "$WRAPPER"

# A second convenience wrapper for desktop environments that expect a GUI entry.
GUI_WRAPPER="$BIN_DIR/copper-launcher-gui"
cat > "$GUI_WRAPPER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec $(printf '%q' "$WRAPPER") "\$@"
EOF
chmod 0755 "$GUI_WRAPPER"

EXEC_LINE="$(desktop_quote "$WRAPPER")"
DESKTOP_FILE="$APPS_DIR/copper-launcher.desktop"
render_desktop "$ROOT/copper-launcher.desktop" "$DESKTOP_FILE" "$EXEC_LINE" "$ICON_PATH"
say "Installed desktop entry: $DESKTOP_FILE"

if [ "$INSTALL_AUTOSTART" -eq 1 ]; then
    mkdir -p "$AUTOSTART_DIR"
    AUTOSTART_FILE="$AUTOSTART_DIR/copper-launcher.desktop"
    render_desktop "$ROOT/copper-launcher-autostart.desktop" "$AUTOSTART_FILE" "$EXEC_LINE" "$ICON_PATH"
    say "Installed autostart entry: $AUTOSTART_FILE"
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DESKTOP_FILE" >/dev/null 2>&1 || \
        echo "install.sh: warning: desktop-file-validate reported issues for $DESKTOP_FILE" >&2
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

say "Installed Copper Launcher wrapper: $WRAPPER"
say "Start it with: $WRAPPER"
