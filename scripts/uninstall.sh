#!/usr/bin/env bash
# Undo scripts/install.sh. apt packages and the user_allow_other line in
# /etc/fuse.conf are left in place (other software may use them).
set -euo pipefail

MARK_BEGIN="# >>> spinema >>>"
MARK_END="# <<< spinema <<<"
BASE=/srv/spinema

# installs from before the rename (bluray3d-xr) leave the same things under the old name
OLD_BEGIN="# >>> bluray3d-xr >>>"
OLD_END="# <<< bluray3d-xr <<<"

# /srv/bd3d: the mount point used before the Disks/Spinema rename, if still left over
for mount in "$BASE/Disks" /srv/bd3d; do
    if mountpoint -q "$mount"; then
        fusermount3 -u "$mount" || sudo umount "$mount"
    fi
done
if grep -qF -e "$MARK_BEGIN" -e "$OLD_BEGIN" /etc/samba/smb.conf; then
    sudo sed -i -e "/^$MARK_BEGIN\$/,/^$MARK_END\$/d" -e "/^$OLD_BEGIN\$/,/^$OLD_END\$/d" /etc/samba/smb.conf
    sudo systemctl restart smbd 2>/dev/null || sudo service smbd restart
    echo "Samba share [Spinema] removed"
fi
# a folder a .deb installed belongs to dpkg: removing it here would leave the
# package listed with its files gone (#190), so apt removes it instead
# the password mode's users (spinema-share), unless the .deb's share uses them
if ! dpkg -s spinema >/dev/null 2>&1; then
    if command -v pdbedit >/dev/null && sudo pdbedit -L 2>/dev/null | cut -d: -f1 | grep -qx spinema; then
        sudo smbpasswd -x spinema >/dev/null
    fi
    if getent passwd spinema >/dev/null; then sudo userdel spinema; fi
fi
remove=(/usr/local/bin/spinema /usr/local/bin/bluray3d-xr /usr/local/sbin/spinema-share
         /usr/local/bin/spinema-tray /usr/local/share/applications/spinema-tray.desktop)
for name in spinema bluray3d-xr; do
    if owner=$(dpkg -S "/opt/$name" 2>/dev/null | cut -d: -f1); then
        echo "/opt/$name belongs to the $owner package: remove it with  sudo apt remove $owner"
    else
        remove+=("/opt/$name")
    fi
done
sudo rm -rf "${remove[@]}"
sudo rmdir "$BASE/Disks" "$BASE" /srv/bd3d 2>/dev/null || true
echo "Removed. Packages left installed: ffmpeg fuse3 samba libbluray libaacs0 libbdplus0 libdvdread"
echo "(remove them with apt if nothing else needs them; with --tray also python3-pystray python3-pil python3-tk)"
echo "A copy of spinema-tray.desktop in ~/.config/autostart is yours to remove."
