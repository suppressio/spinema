#!/usr/bin/env bash
# Assembles, from Linux, the files the Windows installer (#107) puts in
# C:\Program Files\Spinema (#231). Every download is pinned and checked:
#   python\     Python embeddable package (python.org); its ._pth adds Lib, ..\src.
#               Spinema itself needs the standard library only (mfusepy is vendored).
#               The tray (#266) needs tkinter, pystray and Pillow, which have no
#               place in an embeddable package: tkinter comes from the installer
#               of the same Python version (python.org keeps it in its own MSI,
#               "Tcl/Tk Support"), the two others are wheels from PyPI. All in
#               python\ and python\Lib, unpacked by hand: no pip, no site-packages.
#   src\, loaders\, icons\   the program (the icon where src/tray_icon.py looks)
#   dll\        the disc libraries: libbluray, libaacs, libbdplus and the DLLs they
#               import, from MSYS2 (scripts/windows/msys2-packages.txt); libaacs.dll
#               and libbdplus.dll, the names libbluray loads (#223); libdvdread built
#               without a link to libdvdcss (scripts/build-libdvdread-windows.sh).
#               libdvdcss and the AACS keys are not shipped: the user gets them,
#               as with the .deb
#   bin\        ffmpeg and ffprobe (BtbN's static GPL build), edge264
#               (scripts/build-edge264-windows.sh, or EDGE264_DIR: a build of it,
#               such as the spinema-edge264-windows artifact)
#   licenses\   the licence of everything shipped
# Then checks that no shipped binary imports a DLL that is neither shipped nor
# part of Windows (scripts/windows/pe_imports.py).
#   scripts/build-windows-files.sh [output dir]      default: dist/windows/Spinema
# Downloads are kept in $CACHE (default ~/.cache/spinema-windows). Needs curl,
# unzip, cabextract and msitools (msiinfo, msiextract: the Tcl/Tk MSI), tar with
# zstd, python3, and what the two build scripts need.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
OUT=${1:-"$REPO_DIR/dist/windows/Spinema"}
CACHE=${CACHE:-"${XDG_CACHE_HOME:-$HOME/.cache}/spinema-windows"}

PYTHON_VERSION=3.14.10
PYTHON_SHA256=90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159
# the installer of the same version, for tkinter alone (the embeddable has none)
PYTHON_INSTALLER=https://www.python.org/ftp/python/$PYTHON_VERSION/python-$PYTHON_VERSION-amd64.exe
PYTHON_INSTALLER_SHA256=92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965
# the tray's modules (#266), for this Python: the url ends with the file's own sha256
PYPI=https://files.pythonhosted.org/packages
PILLOW_WHEEL=$PYPI/50/e2/7ad17747517e4c813dca78257d6bb593466f8231baf1384bc98d92745edb/pillow-13.0.0-cp314-cp314-win_amd64.whl
PILLOW_SHA256=f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a
PYSTRAY_WHEEL=$PYPI/5c/64/927a4b9024196a4799eba0180e0ca31568426f258a4a5c90f87a97f51d28/pystray-0.19.5-py2.py3-none-any.whl
PYSTRAY_SHA256=a0c2229d02cf87207297c22d86ffc57c86c227517b038c0d3c59df79295ac617
SIX_WHEEL=$PYPI/b7/ce/149a00dd41f10bc29e5921b496af8b574d8413afcd5e30dfa0ed46c2cc5e/six-1.17.0-py2.py3-none-any.whl
SIX_SHA256=4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274
# BtbN keeps the last build of every month; the daily ones go after about two weeks
FFMPEG_RELEASE=autobuild-2026-11-30-12-45
FFMPEG_NAME=ffmpeg-n9.1-7-gb19b76de55-win64-gpl-9.1
FFMPEG_SHA256=9eed0a1d7afe36f2ecb44c03104a545c62ef87cc017f7d862ea18bffe0204a14
MSYS2_REPO=https://repo.msys2.org/mingw/ucrt64
# what Spinema loads itself (osplatform.py); the rest of dll\ is what they import
MSYS2_ROOTS=(libbluray-4.dll libaacs-0.dll libbdplus-0.dll)

for command in curl unzip cabextract msiinfo msiextract tar zstd python3 sha256sum; do
    command -v "$command" >/dev/null || { echo "Missing tool: $command" >&2; exit 1; }
done

# fetch <url> <sha256>: the file in the cache, downloaded once and always checked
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

# the same tree on every run: binutils' linker writes this time into the PE header
# of what is built here (libdvdread, edge264) instead of the current one
SOURCE_DATE_EPOCH=$(git -c safe.directory='*' -C "$REPO_DIR" log -1 --format=%ct 2>/dev/null || echo 0)
export SOURCE_DATE_EPOCH

mkdir -p "$CACHE"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# the output folder is replaced: refuse one that is not an earlier output
if [ -e "$OUT" ] && [ ! -d "$OUT/python" ]; then
    echo "$OUT exists and is not an earlier output of this script" >&2
    exit 1
fi
rm -rf "$OUT"
mkdir -p "$OUT"/{python,dll,bin,licenses}

echo "Python $PYTHON_VERSION"
python_zip=$(fetch "https://www.python.org/ftp/python/$PYTHON_VERSION/python-$PYTHON_VERSION-embed-amd64.zip" "$PYTHON_SHA256")
unzip -q "$python_zip" -d "$OUT/python"
pth=$(find "$OUT/python" -maxdepth 1 -name 'python3*._pth')
stdlib=$(find "$OUT/python" -maxdepth 1 -name 'python3*.zip' -printf '%f\n')
# the embeddable package takes sys.path from this file alone: the program's folder
# must be in it (no "import site": no site-packages, nothing outside the install)
printf '%s\r\n' "$stdlib" "." "Lib" "..\\src" > "$pth"
install -d "$OUT/licenses/python"
mv "$OUT/python/LICENSE.txt" "$OUT/licenses/python/"

echo "tkinter (Python's own Tcl/Tk)"
# The installer is a bundle of MSIs; each carries its files in a cabinet. Found
# by its name in the Property table, never by position in the bundle.
installer=$(fetch "$PYTHON_INSTALLER" "$PYTHON_INSTALLER_SHA256")
mkdir -p "$work/tk"
cabextract -q -L -d "$work/tk" "$installer"
tk_msi=
for msi in "$work"/tk/a*; do
    if grep -q '^ProductName.*Tcl/Tk Support' <<<"$(msiinfo export "$msi" Property)"; then tk_msi=$msi; break; fi
done
[ -n "$tk_msi" ] || { echo "The Tcl/Tk MSI was not found in $installer" >&2; exit 1; }
msiextract -C "$work/tk" "$tk_msi" >/dev/null
# Flat in python\, where the embeddable keeps its own extensions: Windows looks
# for a DLL next to the program, python.exe. Tk's scripts in ..\tcl, as Python's
# own install has them. No idle, turtle or demos; python.org ships no Tcl/Tk
# licence file with them. Only tk9.0: Tk's scripts (Tcl's are inside tcl90.dll).
install -m 644 "$work"/tk/DLLs/_tkinter.pyd "$work"/tk/DLLs/tcl90.dll \
    "$work"/tk/DLLs/tcl9tk90.dll "$work"/tk/DLLs/libtommath.dll "$work"/tk/DLLs/zlib1.dll "$OUT/python/"
install -D -m 644 -t "$OUT/python/Lib/tkinter" "$work"/tk/Lib/tkinter/*.py
install -d "$OUT/tcl"
cp -R "$work/tk/tcl/tk9.0" "$OUT/tcl/"

echo "pystray, Pillow, six"
# pure unpacking into Lib, on the ._pth: no pip, no site-packages
unzip -q "$(fetch "$PILLOW_WHEEL" "$PILLOW_SHA256")" -d "$OUT/python/Lib"
unzip -q "$(fetch "$PYSTRAY_WHEEL" "$PYSTRAY_SHA256")" -d "$OUT/python/Lib"
unzip -q "$(fetch "$SIX_WHEEL" "$SIX_SHA256")" -d "$OUT/python/Lib"
install -d "$OUT/licenses/pillow" "$OUT/licenses/pystray" "$OUT/licenses/six"
install -m 644 "$OUT"/python/Lib/pillow-*.dist-info/licenses/LICENSE "$OUT/licenses/pillow/"
install -m 644 "$OUT"/python/Lib/pystray-*.dist-info/COPYING* "$OUT/licenses/pystray/"
install -m 644 "$OUT"/python/Lib/six-*.dist-info/LICENSE "$OUT/licenses/six/"

echo "Program"
# the committed files, not the working tree, so that version names what is shipped
git -c safe.directory='*' -C "$REPO_DIR" archive HEAD src loaders icons | tar -x -C "$OUT"
# shown by spinema --version, as install.sh and the .deb write it (any owner: a
# container may run this on a mounted clone)
git -c safe.directory='*' -C "$REPO_DIR" describe --tags --always 2>/dev/null > "$OUT/src/version" \
    || echo unknown > "$OUT/src/version"
cp "$REPO_DIR/LICENSE" "$OUT/licenses/spinema-LICENSE.txt"

echo "MSYS2 libraries"
mkdir -p "$work/msys2"
while read -r name sha; do
    case "$name" in ''|'#'*) continue ;; esac
    package=$(fetch "$MSYS2_REPO/$name" "$sha")
    tar --zstd -xf "$package" -C "$work/msys2" ucrt64
done < "$REPO_DIR/scripts/windows/msys2-packages.txt"
python3 "$REPO_DIR/scripts/windows/pe_imports.py" --closure "$work/msys2/ucrt64/bin" "${MSYS2_ROOTS[@]}" \
    | while read -r dll; do install -m 644 "$dll" "$OUT/dll/"; done
cp -R "$work/msys2/ucrt64/share/licenses/." "$OUT/licenses/"
# some packages keep their licence with the docs only (libbdplus)
for copying in "$work"/msys2/ucrt64/share/doc/*/COPYING*; do
    package=$(basename "$(dirname "$copying")")
    [ -d "$OUT/licenses/$package" ] || install -D -m 644 "$copying" "$OUT/licenses/$package/$(basename "$copying")"
done
# libbluray loads them as libaacs.dll and libbdplus.dll (#223)
cp "$OUT/dll/libaacs-0.dll" "$OUT/dll/libaacs.dll"
cp "$OUT/dll/libbdplus-0.dll" "$OUT/dll/libbdplus.dll"

echo "libdvdread"
bash "$REPO_DIR/scripts/build-libdvdread-windows.sh" "$OUT/dll"

echo "FFmpeg"
ffmpeg_zip=$(fetch "https://github.com/BtbN/FFmpeg-Builds/releases/download/$FFMPEG_RELEASE/$FFMPEG_NAME.zip" "$FFMPEG_SHA256")
unzip -q "$ffmpeg_zip" "$FFMPEG_NAME/bin/ffmpeg.exe" "$FFMPEG_NAME/bin/ffprobe.exe" "$FFMPEG_NAME/LICENSE.txt" -d "$work"
install -m 755 "$work/$FFMPEG_NAME/bin/ffmpeg.exe" "$work/$FFMPEG_NAME/bin/ffprobe.exe" "$OUT/bin/"
install -d "$OUT/licenses/ffmpeg"
install -m 644 "$work/$FFMPEG_NAME/LICENSE.txt" "$OUT/licenses/ffmpeg/"
echo "$FFMPEG_RELEASE/$FFMPEG_NAME" > "$OUT/licenses/ffmpeg/build.txt"

echo "edge264"
edge264=${EDGE264_DIR:-}
if [ -z "$edge264" ]; then
    edge264="$work/edge264"
    bash "$REPO_DIR/scripts/build-edge264-windows.sh" "$edge264"
fi
install -m 755 "$edge264/edge264mvc_test.exe" "$OUT/bin/"
install -m 644 "$edge264/edge264mvc.2.dll" "$OUT/bin/"
install -d "$OUT/licenses/edge264"
install -m 644 "$edge264/LICENSE_BSD.txt" "$edge264/edge264.commit" "$OUT/licenses/edge264/"

echo "Checking imports"
for name in libaacs.dll libbdplus.dll libbluray-4.dll libdvdread-8.dll; do
    [ -f "$OUT/dll/$name" ] || { echo "dll/$name missing" >&2; exit 1; }
done
# each folder on its own: Windows looks for a DLL next to the program that loads it,
# and Spinema adds dll\ to Python's DLL search path (osplatform.py)
for folder in dll bin python; do
    python3 "$REPO_DIR/scripts/windows/pe_imports.py" "$OUT/$folder"
done
# Pillow's compiled modules import python314.dll, which is next to python.exe
python3 "$REPO_DIR/scripts/windows/pe_imports.py" "$OUT/python/Lib/PIL" --search "$OUT/python"
# the user's own, never shipped: libdvdcss and the AACS keys
shipped=$(find "$OUT" \( -iname '*dvdcss*' -o -iname 'KEYDB.cfg' \) -print)
if [ -n "$shipped" ]; then
    echo "libdvdcss and the AACS keys must not be shipped: $shipped" >&2
    exit 1
fi
echo "Windows files in $OUT"
