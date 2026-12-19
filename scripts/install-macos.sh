#!/usr/bin/env bash
# Native install on macOS (#101), from a clone. Run it as your normal user: it
# needs no root. Safe to run again (it skips what is already done).
#
# Developed without a real Mac: run only on a macOS 14 virtual machine (Intel),
# as far as it allows. The check on a real Mac is #308 (docs/TESTED.md).
#
# Needs Homebrew (https://brew.sh), installed first by you: this script does not
# install it.
#
# What it changes (all under your user, nothing system-wide):
#   - Homebrew formulae: ffmpeg python@3.12 libbluray libaacs libbdplus libdvdread
#                        libdvdcss git; cask: macfuse (asks for your password and,
#                        on Apple Silicon, a kernel extension approval: see below)
#   - ~/.local/opt/spinema     edge264 decoder (built with the Command Line Tools'
#                              clang) + the program
#   - ~/.local/bin/spinema     command to start it
#   - ~/Spinema                folder to share; spinema creates and mounts Disks
#                              inside it itself
# No autostart (as on Linux) and no Docker (on macOS it would run in a VM that
# cannot see the drive). No virtualenv: the program needs no package outside
# Python's standard library (the FUSE adapter, mfusepy, ships in src/).
set -euo pipefail

PREFIX="$HOME/.local/opt/spinema"
BIN="$HOME/.local/bin"
BASE="$HOME/Spinema"
REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
EDGE264_REPO=https://github.com/jens-duttke/edge264-mvc.git
# one decoder version everywhere: the commit pinned in scripts/install.sh
EDGE264_COMMIT=$(sed -n 's/^EDGE264_COMMIT=//p' "$REPO_DIR/scripts/install.sh")

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

[ "$(uname -s)" = Darwin ] || { echo "This script is for macOS only (scripts/install.sh: Debian/Ubuntu)."; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not as root."; exit 1; }
[ -n "$EDGE264_COMMIT" ] || { echo "No EDGE264_COMMIT in scripts/install.sh."; exit 1; }
if ! command -v brew >/dev/null; then
    echo "Homebrew is needed first: https://brew.sh (then run this script again)."
    exit 1
fi
if ! xcode-select -p >/dev/null 2>&1; then
    echo "The Command Line Tools are needed to build edge264: xcode-select --install"
    exit 1
fi

step "1/4 Packages (Homebrew)"
formulae=(ffmpeg python@3.12 libbluray libaacs libbdplus libdvdread libdvdcss git)
brew install "${formulae[@]}"
brew list --cask macfuse >/dev/null 2>&1 || brew install --cask macfuse
python="$(brew --prefix python@3.12)/bin/python3.12"
"$python" --version

step "2/4 edge264-mvc decoder (MVC 3D)"
# built once per pinned commit: the one installed is recorded next to it
if [ "$(cat "$PREFIX/bin/edge264.commit" 2>/dev/null)" = "$EDGE264_COMMIT" ] \
        && [ -x "$PREFIX/bin/edge264mvc_test" ]; then
    echo "already built (${EDGE264_COMMIT:0:12})"
else
    build=$(mktemp -d)
    git clone --quiet "$EDGE264_REPO" "$build/edge264"
    git -C "$build/edge264" checkout --quiet "$EDGE264_COMMIT"
    # Apple's clang from the Command Line Tools, on the system PATH only: a
    # Homebrew toolchain can break the link step (as on Linux)
    env PATH=/usr/bin:/bin make -C "$build/edge264" -j"$(/usr/sbin/sysctl -n hw.ncpu)" CC=clang >/dev/null
    mkdir -p "$PREFIX/bin"
    # the program finds its library through @rpath, i.e. next to itself (docs/RESEARCH.md)
    install -m 755 "$build/edge264/edge264mvc_test" "$PREFIX/bin/"
    install -m 644 "$build/edge264/libedge264mvc.2.dylib" "$PREFIX/bin/"
    echo "$EDGE264_COMMIT" > "$PREFIX/bin/edge264.commit"
    rm -rf "$build"
fi
"$PREFIX/bin/edge264mvc_test" -h >/dev/null && echo "edge264mvc_test OK"

step "3/4 Program"
mkdir -p "$PREFIX/app" "$PREFIX/loaders" "$BIN" "$BASE"
install -m 644 "$REPO_DIR"/src/*.py "$PREFIX/app/"
install -m 644 "$REPO_DIR"/loaders/*.mp4 "$PREFIX/loaders/"
version=$(git -C "$REPO_DIR" describe --tags --always 2>/dev/null || echo unknown)
echo "$version" > "$PREFIX/app/version"
cat > "$BIN/spinema" <<WRAP
#!/bin/sh
PATH="$PREFIX/bin:\$PATH" exec "$python" "$PREFIX/app/bd3d_fs.py" "\$@"
WRAP
chmod 755 "$BIN/spinema"
echo "installed $version: $BIN/spinema"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "Add it to your PATH, e.g. in ~/.zshrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

step "4/4 What is left to you"
cat <<EOF
1. macFUSE: open System Settings > Privacy & Security and allow its system
   extension. On Apple Silicon, kernel extensions must first be enabled in
   Recovery (Startup Security Utility: Reduced Security, allow kernel
   extensions from identified developers), then allowed and the Mac restarted.
2. Share the files, one of:
   - File Sharing (SMB): System Settings > General > Sharing > File Sharing,
     add the folder $BASE, and give Everyone read-only access (or a user of
     yours, for a password). spinema mounts Disks inside it with allow_other.
   - DLNA only: start spinema with --share dlna (no macFUSE needed).
3. Reading the disc: if spinema says it cannot read /dev/rdiskN, let the
   desktop mount the disc, or add your user to the operator group:
     sudo dseditgroup -o edit -a "\$USER" -t user operator   (then log in again)
   (operator can read every raw disk, the system disk included.)
4. Your keys, where libaacs and libbdplus look on macOS:
   ~/Library/Preferences/aacs/KEYDB.cfg (Blu-ray), ~/Library/Preferences/bdplus/ (BD+).
5. Start it:  spinema --audio-lang ita,eng --subs ita,eng
   It works when the log shows a "watching" line per drive and "mounted on
   $BASE/Disks". Stop it with Ctrl+C.

Not tried on a real Mac: see #308.
EOF
