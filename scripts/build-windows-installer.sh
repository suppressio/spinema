#!/usr/bin/env bash
# Builds the Windows installer (#107, #232): the tree scripts/build-windows-files.sh
# assembles, scripts/windows/spinema.cmd, the WinFsp MSI (pinned, checked) and
# scripts/windows/spinema-installer.nsi, compiled with makensis.
#   scripts/build-windows-installer.sh [output dir]      default: dist/windows
# Needs makensis, plus everything scripts/build-windows-files.sh needs (curl, unzip,
# tar with zstd, python3, sha256sum, and the mingw-w64 cross toolchain for edge264 and
# libdvdread). Downloads are kept in $CACHE (default ~/.cache/spinema-windows).
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
OUT=${1:-"$REPO_DIR/dist/windows"}
# absolute: makensis resolves a relative path from the .nsi's folder, not from here
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
CACHE=${CACHE:-"${XDG_CACHE_HOME:-$HOME/.cache}/spinema-windows"}
STAGE="$OUT/Spinema"

WINFSP_VERSION=2.2.26323
WINFSP_SHA256=36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19

command -v makensis >/dev/null || { echo "Missing tool: makensis" >&2; exit 1; }

# fetch <url> <sha256>: the file in the cache, downloaded once and always checked
# (same as scripts/build-windows-files.sh's own fetch())
fetch() {
    local file
    file="$CACHE/$(basename "$1")"
    if [ ! -f "$file" ]; then
        curl -sSfL -o "$file.part" "$1"
        mv "$file.part" "$file"
    fi
    if ! echo "$2  $file" | sha256sum -c --quiet; then
        rm -f "$file"   # the next run downloads it again
        echo "Checksum mismatch: $1" >&2
        exit 1
    fi
    printf '%s\n' "$file"
}

mkdir -p "$CACHE" "$OUT"
bash "$REPO_DIR/scripts/build-windows-files.sh" "$STAGE"

echo "WinFsp $WINFSP_VERSION"
winfsp_msi=$(fetch "https://github.com/winfsp/winfsp/releases/download/v${WINFSP_VERSION%.*}/winfsp-$WINFSP_VERSION.msi" \
    "$WINFSP_SHA256")

echo "NSIS installer"
version=$(git -c safe.directory='*' -C "$REPO_DIR" describe --tags --always 2>/dev/null || echo unknown)
out_file="$OUT/spinema-installer.exe"
makensis \
    "-DSTAGE_DIR=$STAGE" \
    "-DLAUNCHER=$REPO_DIR/scripts/windows/spinema.cmd" \
    "-DSHARE_SCRIPT=$REPO_DIR/scripts/windows/spinema-share.ps1" \
    "-DGET_DVDCSS_SCRIPT=$REPO_DIR/scripts/windows/get-libdvdcss.py" \
    "-DLICENSE_FILE=$REPO_DIR/LICENSE" \
    "-DWINFSP_MSI=$winfsp_msi" \
    "-DVERSION=$version" \
    "-DOUT_FILE=$out_file" \
    "$REPO_DIR/scripts/windows/spinema-installer.nsi"
echo "Built $out_file"
