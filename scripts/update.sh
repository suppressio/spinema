#!/usr/bin/env bash
# Update a native install (scripts/install.sh) to the latest version of this
# repository: pulls it, then copies the program to /opt/spinema. The system
# setup (packages, Samba share, FUSE) is left alone; when the pinned edge264
# version changed, or nothing is installed yet, it runs install.sh instead.
set -euo pipefail

PREFIX=/opt/spinema
REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)

[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not as root."; exit 1; }

old=$(cat "$PREFIX/app/version" 2>/dev/null || true)
self="$REPO_DIR/scripts/update.sh"
before=$(cksum < "$self")
if git -C "$REPO_DIR" rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
    git -C "$REPO_DIR" pull --ff-only
fi
# bash goes on reading the update.sh it started with, even once the pull has
# replaced the file: run the new one, or what it adds (a migration, #196) would
# wait for the next update. Once only: the second run pulls nothing new
if [ -z "${SPINEMA_UPDATE_RERUN:-}" ] && [ "$(cksum < "$self")" != "$before" ]; then
    echo "update.sh itself changed: running the new one"
    SPINEMA_UPDATE_RERUN=1 exec bash "$self" "$@"
fi
# the release (git tag) of the checkout, e.g. v1.1.0, or v1.1.0-2-gabc1234 two commits later
new=$(git -C "$REPO_DIR" describe --tags --always)

pinned=$(sed -n 's/^EDGE264_COMMIT=//p' "$REPO_DIR/scripts/install.sh")
# keep the --share kind of the existing install (none recorded: install.sh's default)
# (an install from before the rename, bluray3d-xr, still has it under its old prefix)
share=
for file in "$PREFIX/app/share" /opt/bluray3d-xr/app/share; do
    if [ -s "$file" ]; then share=$(head -n 1 "$file"); break; fi
done

# the [spinema] block of smb.conf ($1) still shares /srv/bd3d: an install from
# before the Disks/Spinema rename, whose share only install.sh knows how to migrate.
# smb.conf, not the folder, which may survive install.sh (not empty); only our
# own block, which install.sh rewrites, so a match cannot re-run it on every update
old_share_layout() {
    sed -n '/^# >>> spinema >>>$/,/^# <<< spinema <<<$/p' "$1" 2>/dev/null \
        | grep -E '^[[:space:]]*path[[:space:]]*=[[:space:]]*/srv/bd3d[[:space:]]*$' >/dev/null
}

# --share dlna: install.sh leaves Samba alone, so it could not migrate the share
if [ ! -x "$PREFIX/bin/edge264mvc_test" ] || [ "$(cat "$PREFIX/bin/edge264.commit" 2>/dev/null)" != "$pinned" ] \
        || { [ "$share" != dlna ] && old_share_layout /etc/samba/smb.conf; }; then
    echo "edge264, the installation, or the Samba share's layout needs setting up: running install.sh"
    exec "$REPO_DIR/scripts/install.sh" ${share:+--share "$share"}
fi

# the share tool (#235), which install.sh installs: an install from before it has
# none. Not with --share dlna (no Samba share), nor when a .deb owns the install
# (it ships its own in /usr/sbin). Before the up-to-date exit, so it always lands;
# sudo only when it differs, so an up-to-date run asks for nothing.
if [ "$share" != dlna ] && ! dpkg -S "$PREFIX" >/dev/null 2>&1 \
        && ! cmp -s "$REPO_DIR/scripts/spinema-share" /usr/local/sbin/spinema-share; then
    sudo install -m 755 "$REPO_DIR/scripts/spinema-share" /usr/local/sbin/spinema-share
fi

# the tray's files (#265), which an install from before it lacks: the icon next
# to the loaders, the command and the menu's launcher. Same rule as the share
# tool; compared first, so an up-to-date run asks for no password.
if ! dpkg -S "$PREFIX" >/dev/null 2>&1; then
    for item in "icons/spinema.png 644 $PREFIX/icons/spinema.png" \
                "scripts/spinema-tray 755 /usr/local/bin/spinema-tray" \
                "scripts/spinema-tray.desktop 644 /usr/local/share/applications/spinema-tray.desktop"; do
        read -r source mode destination <<<"$item"
        cmp -s "$REPO_DIR/$source" "$destination" || sudo install -D -m "$mode" "$REPO_DIR/$source" "$destination"
    done
fi

if [ "$old" = "$new" ]; then
    echo "Already up to date ($new)."
    exit 0
fi
sudo install -m 644 "$REPO_DIR"/src/*.py "$PREFIX/app/"
sudo install -D -m 644 -t "$PREFIX/loaders" "$REPO_DIR"/loaders/*.mp4
echo "$new" | sudo tee "$PREFIX/app/version" >/dev/null
echo "Updated from ${old:-an unknown version} to $new:"
# git reads both tags and describe output (v1.0.0-3-gabc1234) as commits
if [ -n "$old" ] && git -C "$REPO_DIR" rev-parse --verify --quiet "$old^{commit}" >/dev/null; then
    git -C "$REPO_DIR" log --oneline "$old..HEAD" | sed 's/^/  /'
fi
if pgrep -f "$PREFIX/app/bd3d_fs.py" >/dev/null; then
    echo "spinema is running: stop it (Ctrl+C) and start it again to use the new version."
fi
