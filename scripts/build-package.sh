#!/usr/bin/env bash
# Build a reproducible Debian package (.deb) for Copper Launcher.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

OUTPUT_DIR="$ROOT/dist"
ARCH="${ARCH:-all}"
VERSION=""
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-315532800}"  # 1980-01-01 UTC, fixed default

usage() {
    cat <<'EOF'
Usage: scripts/build-package.sh [OPTIONS]

Build a reproducible Debian package (.deb) into dist/ (or --output).

Options:
  --output DIR       Output directory (default: ./dist)
  --version VERSION  Override the package version (default: copper_launcher.__version__)
  --arch ARCH        Debian package architecture (default: all)
  -h, --help         Show this help.

Environment:
  SOURCE_DATE_EPOCH  Fixed timestamp for reproducible output (default: 315532800)

The package installs the Python package under /usr/lib/copper-launcher, a
/usr/bin/copper-launcher wrapper, the desktop entry, icons, and a login
autostart entry. It depends on the distribution Python 3, PySide6, psutil and
requests packages. Requires dpkg-deb.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --output)
            [ $# -ge 2 ] || { echo "build-package.sh: --output needs a directory" >&2; exit 2; }
            OUTPUT_DIR="$2"; shift 2 ;;
        --output=*) OUTPUT_DIR="${1#*=}"; shift ;;
        --version)
            [ $# -ge 2 ] || { echo "build-package.sh: --version needs a value" >&2; exit 2; }
            VERSION="$2"; shift 2 ;;
        --version=*) VERSION="${1#*=}"; shift ;;
        --arch)
            [ $# -ge 2 ] || { echo "build-package.sh: --arch needs a value" >&2; exit 2; }
            ARCH="$2"; shift 2 ;;
        --arch=*) ARCH="${1#*=}"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "build-package.sh: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ ! -f "$ROOT/copper_launcher/__init__.py" ]; then
    echo "build-package.sh: cannot find copper_launcher package under $ROOT" >&2
    exit 1
fi
if [ -z "$VERSION" ]; then
    VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/copper_launcher/__init__.py" | head -n 1)"
fi
if [ -z "$VERSION" ]; then
    echo "build-package.sh: could not determine package version" >&2
    exit 1
fi
if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "build-package.sh: dpkg-deb is required (install the dpkg-dev package)" >&2
    exit 1
fi

export LC_ALL=C
export TZ=UTC
export SOURCE_DATE_EPOCH

WORK="$(mktemp -d "${TMPDIR:-/tmp}/copper-launcher-deb.XXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT

PKGROOT="$WORK/copper-launcher_${VERSION}_${ARCH}"
mkdir -p \
    "$PKGROOT/DEBIAN" \
    "$PKGROOT/usr/bin" \
    "$PKGROOT/usr/lib/copper-launcher" \
    "$PKGROOT/usr/share/applications" \
    "$PKGROOT/usr/share/icons/hicolor/256x256/apps" \
    "$PKGROOT/usr/share/icons/hicolor/scalable/apps" \
    "$PKGROOT/etc/xdg/autostart"

# Install the Python package from the checkout (no bytecode for reproducibility).
cp -R "$ROOT/copper_launcher" "$PKGROOT/usr/lib/copper-launcher/"
find "$PKGROOT/usr/lib/copper-launcher" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$PKGROOT/usr/lib/copper-launcher" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete

# Wrapper runs the package with the system Python.
cat > "$PKGROOT/usr/bin/copper-launcher" <<'EOF'
#!/bin/sh
PYTHONPATH="/usr/lib/copper-launcher${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec /usr/bin/python3 -m copper_launcher "$@"
EOF
chmod 0755 "$PKGROOT/usr/bin/copper-launcher"

sed -e 's|@EXEC@|/usr/bin/copper-launcher|g' \
    -e 's|@ICON@|copper-launcher|g' \
    "$ROOT/copper-launcher.desktop" > "$PKGROOT/usr/share/applications/copper-launcher.desktop"
sed -e 's|@EXEC@|/usr/bin/copper-launcher|g' \
    -e 's|@ICON@|copper-launcher|g' \
    "$ROOT/copper-launcher-autostart.desktop" > "$PKGROOT/etc/xdg/autostart/copper-launcher.desktop"

cp -f "$ROOT/copper-launcher.png" "$PKGROOT/usr/share/icons/hicolor/256x256/apps/copper-launcher.png"
cp -f "$ROOT/copper-launcher.svg" "$PKGROOT/usr/share/icons/hicolor/scalable/apps/copper-launcher.svg"

INSTALLED_SIZE="$(du -sk "$PKGROOT" | cut -f1)"
cat > "$PKGROOT/DEBIAN/control" <<EOF
Package: copper-launcher
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Maintainer: Copper Launcher <copper-launcher@localhost>
Depends: python3 (>= 3.10), python3-psutil, python3-requests, python3-pyside6.qtwidgets | python3-pyside6
Description: Native desktop startup launcher with readiness checks
 Copper Launcher checks the machine and starts a lineup of programs in
 sequence with health checks, profiles, and a control deck.
EOF

# Normalize ownership and modification times for reproducible archives.
find "$PKGROOT" -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +
chmod 0644 "$PKGROOT/DEBIAN/control"

mkdir -p "$OUTPUT_DIR"
DEB_PATH="$OUTPUT_DIR/copper-launcher_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group -Zgzip --build "$PKGROOT" "$DEB_PATH" >/dev/null
chmod 0644 "$DEB_PATH"
printf '%s\n' "$DEB_PATH"
