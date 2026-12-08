#!/usr/bin/env bash
# Installs the .deb in a clean, throwaway Debian/Ubuntu container (as root),
# checks it and removes it: run by the Debian package workflow.
#   scripts/deb-install-test.sh <package.deb> recommends      the default install
#   scripts/deb-install-test.sh <package.deb> no-recommends   DLNA only, no FUSE/Samba
# No /dev/fuse needed: FUSE is loaded, not mounted. Never run it on a real system.
set -euo pipefail

deb=$(realpath "$1")
mode=$2
app=/opt/spinema/app

control=$(dpkg-deb -f "$deb" Depends Recommends)
echo "$control"
if grep -E 'pyfuse3|trio' <<<"$control"; then echo "former FUSE packages in $deb" >&2; exit 1; fi
grep -qxF 'Recommends: fuse3, samba, python3-pystray, python3-pil, python3-tk' <<<"$control"

installed() { [ "$(dpkg-query -W -f '${db:Status-Status}' "$1" 2>/dev/null)" = installed ]; }

export DEBIAN_FRONTEND=noninteractive
apt-get update
# an install from before the Disks/Spinema rename (#196) left this mount point
mkdir -p /srv/bd3d
case "$mode" in
    recommends) apt-get install -y "$deb" ;;
    no-recommends) apt-get install -y --no-install-recommends "$deb" ;;
    *) echo "unknown mode: $mode" >&2; exit 2 ;;
esac

# the tray (#265): its files are always there, its Python modules only with Recommends
TRAY_PYTHON=(python3-pystray python3-pil python3-tk)
for file in /usr/bin/spinema-tray /opt/spinema/icons/spinema.png /usr/share/applications/spinema-tray.desktop; do
    test -e "$file" || { echo "$file is missing" >&2; exit 1; }
done
grep -qxF 'Exec=spinema-tray' /usr/share/applications/spinema-tray.desktop
command -v spinema-tray >/dev/null

# the FUSE adapter is the vendored mfusepy: the former Python packages stay out
for package in python3-pyfuse3 python3-trio; do
    if installed "$package"; then echo "$package was installed" >&2; exit 1; fi
done
grep -q '^# Permission to use, copy, modify, and distribute this software' "$app/mfusepy.py"

spinema --version
test ! -e /srv/bd3d
# the DLNA path imports no FUSE module
python3 -c "import sys; sys.path.insert(0, '$app'); import bd3d_fs"

# the Samba block of the release before #196: postinst must replace it, every time
old_share() {
    sed -i '/^# >>> spinema >>>$/,/^# <<< spinema <<<$/d' /etc/samba/smb.conf
    cat >> /etc/samba/smb.conf <<'OLD'

# >>> spinema >>>
[Disks]
   path = /srv/bd3d
   comment = Blu-ray and DVD, played on the fly
   read only = yes
   guest ok = yes
   browseable = yes
# <<< spinema <<<
OLD
    mkdir -p /srv/bd3d
}

if [ "$mode" = recommends ]; then
    testparm -s | grep -q '^\[Spinema\]$'
    old_share
    dpkg-reconfigure spinema
    dpkg-reconfigure spinema
    test ! -e /srv/bd3d
    testparm -s | grep -q '^\[Spinema\]$'
    if testparm -s | grep -q '^\[Disks\]$'; then echo "old [Disks] share left" >&2; exit 1; fi
    [ "$(grep -cxF '# >>> spinema >>>' /etc/samba/smb.conf)" = 1 ]
    testparm -s --section-name Spinema --parameter-name path | grep -qx /srv/spinema
    # share access (#235): guest by default, password kept across a reconfigure
    [ "$(spinema-share status)" = guest ]
    echo test-password | spinema-share password
    dpkg-reconfigure spinema
    [ "$(spinema-share status)" = password ]
    testparm -s --section-name Spinema --parameter-name 'valid users' | grep -qx spinema
    [ "$(grep -cxF '# >>> spinema >>>' /etc/samba/smb.conf)" = 1 ]
    pdbedit -L | grep -q '^spinema:'
    # the Samba user gone (Samba reinstalled): the share stays closed, never guest
    smbpasswd -x spinema
    dpkg-reconfigure spinema
    [ "$(spinema-share status)" = password ]
    spinema-share guest
    if pdbedit -L | grep -q '^spinema:'; then echo "Samba user left in guest mode" >&2; exit 1; fi
    echo test-password | spinema-share password
    grep -qxF user_allow_other /etc/fuse.conf
    # loads libfuse3 through mfusepy and builds the adapter, without mounting
    python3 - "$app" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import fuse_fs
from tree import Tree
assert fuse_fs._FUSE_LIBRARY is not None and "fuse3" in fuse_fs._FUSE_LIBRARY, fuse_fs._FUSE_LIBRARY
libfuse = fuse_fs.mfusepy._libfuse
assert libfuse._name == fuse_fs._FUSE_LIBRARY, libfuse._name
assert libfuse.fuse_version() >= 300, libfuse.fuse_version()
fuse_fs.Bd3dFS(Tree())
print("FUSE adapter loaded:", fuse_fs._FUSE_LIBRARY, libfuse.fuse_version())
PY
    # the tray imports and draws its icon from the installed file
    for package in "${TRAY_PYTHON[@]}"; do
        installed "$package" || { echo "$package is not installed" >&2; exit 1; }
    done
    python3 - "$app" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import importlib.util
import tkinter  # noqa: F401
import PIL.Image  # noqa: F401
import tray, tray_icon
# pystray opens the X display as soon as it is imported: here it is only found
assert importlib.util.find_spec("pystray") is not None
image = tray_icon.load()
assert tray_icon.ICON.is_file() and tray_icon.render(image, "ready").size == image.size
print("tray icon:", tray_icon.ICON, image.size)
PY
    # with every module there the command gets past its check and fails further
    # on, in tray.py, for want of a display (none here)
    out=$(spinema-tray 2>&1 || true)
    case "$out" in *Traceback*) ;; *) echo "spinema-tray did not reach tray.py: $out" >&2; exit 1 ;; esac
    if grep -q 'needs these Python modules' <<<"$out"; then echo "$out" >&2; exit 1; fi
else
    for package in fuse3 samba python3-pyfuse3 python3-trio "${TRAY_PYTHON[@]}"; do
        if installed "$package"; then echo "$package was installed" >&2; exit 1; fi
    done
    # the command says what to install instead of a traceback
    if spinema-tray >/dev/null 2>&1; then echo "spinema-tray ran without its modules" >&2; exit 1; fi
    hint=$(spinema-tray 2>&1 || true)
    grep -qx 'Debian/Ubuntu: sudo apt install python3-pystray python3-pil python3-tk' <<<"$hint"
    test ! -e /etc/fuse.conf
    # without libfuse3 the FUSE module fails with ImportError, which bd3d_fs
    # turns into a clear message for --share samba/both
    python3 - "$app" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
try:
    import fuse_fs  # noqa: F401
except ImportError as e:
    print("FUSE not available, as expected:", e)
else:
    raise SystemExit("fuse_fs imported without fuse3")
PY
fi

apt-get remove -y spinema
# "! cmd" does not trip set -e: fail explicitly
if grep -qsF '# >>> spinema >>>' /etc/samba/smb.conf; then exit 1; fi
test ! -e /srv/spinema
test ! -e /srv/bd3d
if [ "$mode" = recommends ]; then
    grep -qxF user_allow_other /etc/fuse.conf
fi
apt-get purge -y spinema
if getent group spinema; then exit 1; fi
if getent passwd spinema; then exit 1; fi
echo "install test passed: $mode"
