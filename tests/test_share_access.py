"""The Linux share tool (#235): scripts/spinema-share and where it is wired in.

Switching modes needs root (users, smbpasswd): scripts/deb-install-test.sh runs it
for real in CI. Here: reading the mode, the argument checks, and the wiring.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
TOOL = ROOT / "scripts/spinema-share"
INSTALL = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
POSTINST = (ROOT / "scripts/deb-postinst").read_text(encoding="utf-8")
POSTRM = (ROOT / "scripts/deb-postrm").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "docker/entrypoint.sh").read_text(encoding="utf-8")

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell tool")

GUEST = """[global]
   map to guest = bad user

# >>> spinema >>>
[Spinema]
   path = /srv/spinema
   read only = yes
   guest ok = yes
# <<< spinema <<<
"""
PASSWORD = GUEST.replace("guest ok = yes", "guest ok = no\n   valid users = spinema")


def _run(tmp_path: Path, conf: str | None, *args: str) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "smb.conf"
    if conf is not None:
        path.write_text(conf, encoding="utf-8")
    env = {**os.environ, "SPINEMA_SMB_CONF": str(path)}
    return subprocess.run(
        ["/bin/sh", str(TOOL), *args], capture_output=True, text=True, env=env, check=False
    )


@pytest.mark.parametrize(
    ("conf", "mode"),
    [
        (GUEST, "guest"),
        (PASSWORD, "password"),
        ("[global]\n", "none"),
        (None, "none"),
        # the Docker image's smb.conf has no markers
        ((ROOT / "docker/smb.conf").read_text(encoding="utf-8"), "guest"),
        # "valid users" of another share does not count
        (GUEST + "[other]\n   valid users = bob\n", "guest"),
        (PASSWORD.replace("[Spinema]", "[spinema]"), "password"),
    ],
)
def test_status(tmp_path: Path, conf: str | None, mode: str) -> None:
    result = _run(tmp_path, conf, "status")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{mode}\n"


@pytest.mark.parametrize("args", [(), ("bogus",), ("guest", "--keep"), ("password", "--other")])
def test_usage(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = _run(tmp_path, GUEST, *args)
    assert result.returncode == 2
    assert "Usage: spinema-share" in result.stderr


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a normal user")
def test_switching_needs_root(tmp_path: Path) -> None:
    result = _run(tmp_path, GUEST, "password")
    assert result.returncode == 1
    assert "run it as root" in result.stderr
    assert (tmp_path / "smb.conf").read_text(encoding="utf-8") == GUEST


def test_install_keeps_the_mode_and_never_asks_again() -> None:
    """update.sh may re-run install.sh without --share-access: the mode stays."""
    assert "--share-access" in INSTALL
    assert 'spinema-share" status)' in INSTALL
    assert "spinema-share password --keep" in INSTALL


def test_update_installs_the_tool() -> None:
    """update.sh runs install.sh only when needed: an install from before the tool
    (v1.7) gets it from update.sh, or `sudo spinema-share` is not there (#235)."""
    update = (ROOT / "scripts/update.sh").read_text(encoding="utf-8")
    copy = update.index('scripts/spinema-share" /usr/local/sbin/spinema-share')
    # after the "already up to date" exit would skip it on the next run: before it
    assert copy < update.index('echo "Already up to date')
    block = update[update.rindex("\nif ", 0, copy):copy]
    assert '"$share" != dlna' in block      # no Samba share, no tool (as install.sh)
    assert 'dpkg -S "$PREFIX"' in block     # a .deb ships its own in /usr/sbin


def test_switch_closes_the_open_sessions() -> None:
    """A reload applies to new sessions only: a guest already reading would keep
    reading after the switch to password (seen on a real player, #235)."""
    tool = TOOL.read_text(encoding="utf-8")
    close = tool.index("smbcontrol smbd close-share Spinema")
    assert tool.index("systemctl reload smbd") < close
    assert close < tool.index('echo "spinema-share: [Spinema] is now')


def test_deb_keeps_the_mode_across_postinst() -> None:
    status = POSTINST.index("spinema-share status")
    assert status < POSTINST.index('sed -i "/^${mark_begin}')
    assert "spinema-share password --keep </dev/null" in POSTINST


def test_deb_purge_removes_the_user_before_its_group() -> None:
    assert POSTRM.index("userdel spinema") < POSTRM.index("groupdel spinema")


def test_docker_password_comes_from_the_environment() -> None:
    assert "SMB_ACCESS" in ENTRYPOINT and "SMB_PASSWORD" in ENTRYPOINT
    assert ENTRYPOINT.index("spinema-share") < ENTRYPOINT.index("smbd --foreground")
