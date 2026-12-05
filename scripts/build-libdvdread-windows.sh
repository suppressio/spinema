#!/usr/bin/env bash
# Cross-compiles libdvdread for Windows x86-64 from Linux (#231): libdvdread-8.dll
# WITHOUT a link to libdvdcss, so that it loads libdvdcss-2.dll at run time when
# the user has installed it, as Debian's libdvdread does. MSYS2's build links
# libdvdcss directly: without libdvdcss it does not load at all, and no DVD
# works, not even an unencrypted one. libdvdcss is not shipped (same line as the
# .deb): the user gets it. The C runtime is ucrt, the one Python and the MSYS2
# libraries use: libdvdread reads DVDREAD_NOKEYS with getenv(), and msvcrt keeps
# an environment of its own that would not see what Python sets (src/dvd.py).
# libgcc is linked in statically, so the DLL imports only Windows' own DLLs.
#   scripts/build-libdvdread-windows.sh [output dir]      default: dist/windows/dll
# Needs MinGW-w64 GCC, meson, ninja and curl:
#   sudo apt install gcc-mingw-w64-x86-64-win32 meson ninja-build curl xz-utils
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
OUTPUT_DIR=${1:-"$REPO_DIR/dist/windows/dll"}
VERSION=7.1.1
SHA256=a0d47876548bec806774bbf8dbf20bb19ba139464383156b32eb8e59915b90a9
URL="https://download.videolan.org/pub/videolan/libdvdread/$VERSION/libdvdread-$VERSION.tar.xz"
MINGW_PREFIX=${MINGW_PREFIX:-x86_64-w64-mingw32}

for command in "$MINGW_PREFIX-gcc" "$MINGW_PREFIX-strip" meson ninja curl; do
    command -v "$command" >/dev/null || {
        echo "Missing build tool: $command (sudo apt install gcc-mingw-w64-x86-64-win32 meson ninja-build curl xz-utils)" >&2
        exit 1
    }
done

build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
curl -sSfL -o "$build/src.tar.xz" "$URL"
echo "$SHA256  $build/src.tar.xz" | sha256sum -c --quiet
tar -xf "$build/src.tar.xz" -C "$build"

cat > "$build/cross.ini" <<CROSS
[binaries]
c = '$MINGW_PREFIX-gcc'
ar = '$MINGW_PREFIX-ar'
strip = '$MINGW_PREFIX-strip'
windres = '$MINGW_PREFIX-windres'

[built-in options]
c_args = ['-mcrtdll=ucrt']
c_link_args = ['-mcrtdll=ucrt', '-static-libgcc']

[host_machine]
system = 'windows'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'
CROSS

meson setup --cross-file "$build/cross.ini" --buildtype=release --default-library=shared \
    -Dlibdvdcss=disabled -Denable_docs=false "$build/out" "$build/libdvdread-$VERSION" >/dev/null
ninja -C "$build/out" >/dev/null
dll=$(find "$build/out" -name 'libdvdread-*.dll' | head -1)
[ -n "$dll" ] || { echo "libdvdread DLL not built" >&2; exit 1; }
"$MINGW_PREFIX-strip" --strip-unneeded "$dll"

install -d "$OUTPUT_DIR"
install -m 644 "$dll" "$OUTPUT_DIR/"
install -d "$OUTPUT_DIR/../licenses/libdvdread"
install -m 644 "$build/libdvdread-$VERSION/COPYING" "$OUTPUT_DIR/../licenses/libdvdread/"
echo "libdvdread $VERSION for Windows (libdvdcss loaded at run time) in $OUTPUT_DIR"
