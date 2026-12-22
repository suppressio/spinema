"""Focused checks for the native and Docker dependency decisions."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
INSTALL = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "scripts/uninstall.sh").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def _case_body(script: str, start: str, end: str) -> str:
    return script.split(start, 1)[1].split(end, 1)[0]


def test_native_installer_keeps_runtime_and_removes_python_fuse_packages() -> None:
    assert "packages=(ffmpeg python3 " in INSTALL
    assert "python3-trio" not in INSTALL
    assert "python3-pyfuse3" not in INSTALL
    assert 'case "$SHARE" in samba|both) packages+=(fuse3 samba) ;; esac' in INSTALL


def test_native_installer_dependency_modes() -> None:
    packages = INSTALL.split("packages=(", 1)[1].split(")", 1)[0]
    assert "fuse3" not in packages and "samba" not in packages
    optional = _case_body(INSTALL, 'case "$SHARE" in samba|both)', "esac")
    assert "fuse3 samba" in optional
    assert "python3-pyfuse3" not in optional
    assert "python3-trio" not in optional


TRAY_FILES = ("icons/spinema.png", "spinema-tray", "spinema-tray.desktop")


def test_tray_is_opt_in_on_the_native_install() -> None:
    """#265: --tray adds pystray, Pillow and tkinter; without it no desktop
    library is installed, while the tray's files (command, icon, launcher) are."""
    assert "--tray) TRAY=1; shift ;;" in INSTALL
    base = INSTALL.split("packages=(", 1)[1].split(")", 1)[0]
    assert "pystray" not in base and "python3-tk" not in base
    assert "packages+=(${TRAY:+python3-pystray python3-pil python3-tk})" in INSTALL
    for name in TRAY_FILES:
        assert name in INSTALL, name
    for name in TRAY_FILES:
        assert name in (ROOT / "scripts/update.sh").read_text(encoding="utf-8"), name


def test_installer_tray_hint_follows_the_installed_modules(tmp_path: Path) -> None:
    """#317: the closing tray message comes from the modules really installed,
    not from --tray: update.sh re-runs install.sh without it, and a user whose
    tray works must not be told to install what they have. Looked up with
    find_spec, as spinema-tray does (pystray opens the display on import)."""
    assert "\ntray_hint\n" in INSTALL.replace("\r", "")
    function = _case_body(INSTALL.replace("\r", ""), "tray_hint() {", "\n}")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "python3"
    bash = shutil.which("bash") or "bash"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    hint = "needs:  sudo apt install python3-pystray python3-pil python3-tk"
    menu = 'in the application menu as "Spinema tray"'
    for missing, expected in (("", menu), ("tkinter", hint), ("PIL", hint)):
        lookup = f"*\"find_spec('{missing}')\"*) exit 1 ;;\n" if missing else ""
        stub.write_text(f'#!/bin/sh\ncase "$*" in\n{lookup}esac\nexit 0\n', encoding="utf-8")
        stub.chmod(0o755)
        script = f"tray_hint() {{{function}\n}}\ntray_hint"
        out = subprocess.run([bash, "-c", script], env=env, capture_output=True, text=True,
                             check=True).stdout
        assert expected in out, (missing, out)
        assert (hint in out) is bool(missing), (missing, out)


def test_uninstaller_removes_the_tray_launcher() -> None:
    # the .desktop in the menu would start a command that is gone
    for name in ("spinema-tray", "spinema-tray.desktop"):
        assert name in UNINSTALL, name


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_tray_command_names_the_missing_modules(tmp_path: Path) -> None:
    """Without the Recommends the launcher says what to install, in one line
    instead of a traceback; with them it runs tray.py next to bd3d_fs.py.
    The modules are looked up, never imported: pystray opens the X display as
    soon as it is imported."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # the stand-in says "missing" for pystray and tkinter, "there" for PIL
    stub = bin_dir / "python3"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "    *\"find_spec('PIL')\"*) exit 0 ;;\n"
        "    *\"find_spec('pystray')\"*|*\"find_spec('tkinter')\"*) exit 1 ;;\n"
        "esac\n"
        "exit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    notified = tmp_path / "notify.log"
    (bin_dir / "notify-send").write_text(
        f'#!/bin/sh\necho "$*" >> "{notified}"\n', encoding="utf-8")
    (bin_dir / "notify-send").chmod(0o755)
    shell = shutil.which("sh") or "sh"
    command = ROOT / "scripts/spinema-tray"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run([shell, str(command)], env=env, capture_output=True, text=True,
                            check=False)
    assert result.returncode == 1
    hint = "Debian/Ubuntu: sudo apt install python3-pystray python3-pil python3-tk"
    assert f"spinema-tray needs these Python modules: pystray tkinter\n{hint}\n" == result.stderr
    # no terminal to read it from: a desktop notification (stderr is a pipe here)
    notification = notified.read_text(encoding="utf-8")
    assert f"Spinema tray Missing Python modules: pystray tkinter. {hint}\n" in notification

    # every module there: the tray runs with bin/ first, as the spinema command does
    stub.write_text('#!/bin/sh\ncase "$1" in -c) exit 0 ;; esac\necho "python3 $*"\n',
                    encoding="utf-8")
    stub.chmod(0o755)
    notifications = notified.read_text(encoding="utf-8")
    result = subprocess.run([shell, str(command), "--example"], env=env, capture_output=True,
                            text=True, check=True)
    assert result.stdout.strip() == "python3 /opt/spinema/app/tray.py --example"
    assert notified.read_text(encoding="utf-8") == notifications     # nothing new


def test_uninstaller_does_not_claim_removed_python_packages() -> None:
    assert "python3-pyfuse3" not in UNINSTALL
    assert "python3-trio" not in UNINSTALL
    assert "fuse3 samba" in UNINSTALL


def test_docker_uses_vendored_adapter_and_system_fuse() -> None:
    assert "python3-pyfuse3" not in DOCKERFILE
    assert "python3-trio" not in DOCKERFILE
    assert "ffmpeg python3 fuse3 samba tini" in DOCKERFILE
    assert "COPY src/ /app/" in DOCKERFILE
    assert "COPY --from=version /version /app/version" in DOCKERFILE


def test_docker_heavy_option_is_off_by_default_and_reaches_the_program() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert 'HEAVY: "${HEAVY:-off}"' in compose
    assert '[ "$HEAVY" = "on" ] && set -- "$@" --heavy' in entrypoint
    assert "HEAVY=off" in env.splitlines()      # splitlines: a Windows checkout may use CRLF


def test_dlna_compose_overlay_passes_the_drive_named_by_drive() -> None:
    dlna = (ROOT / "docker-compose.dlna.yml").read_text(encoding="utf-8")
    assert '"${DRIVE:-/dev/null}"' in dlna      # the drive reaches a DLNA-only container
    assert "devices: !reset" not in dlna        # which would drop it


def test_installer_drops_the_old_mount_point_for_every_share_kind() -> None:
    # /srv/bd3d (before #196) must go even with --share dlna, which skips the rest of step 4
    step4 = _case_body(INSTALL, 'step "4/5 FUSE mount point"\n', 'if [ "$SHARE" = dlna ]')
    assert step4.strip() == "drop_old_mount"
    drop = _case_body(INSTALL, "drop_old_mount() {", "\n}")
    assert "mountpoint" not in drop     # says no to a stale FUSE mount, which rmdir cannot remove
    assert "-z /srv/bd3d" in drop and "umount -l /srv/bd3d" in drop


def test_updater_migrates_only_while_the_share_is_on_the_old_mount_point(tmp_path: Path) -> None:
    # update.sh re-runs install.sh while our smb.conf block still shares /srv/bd3d;
    # a folder left behind, or someone else's share on it, must not re-run it on
    # every update (#196)
    update = (ROOT / "scripts/update.sh").read_text(encoding="utf-8")
    assert "[ -e /srv/bd3d ]" not in update
    assert '[ "$share" != dlna ] && old_share_layout' in update
    # no CR: a Windows checkout may use CRLF, which bash would keep in the patterns
    function = _case_body(update.replace("\r", ""), "old_share_layout() {", "\n}")
    # by full path: a bare "bash" can be WSL's on Windows (see test_deb_version)
    bash = shutil.which("bash") or "bash"
    ours = "# >>> spinema >>>\n[{}]\n   path = {}\n   read only = yes\n# <<< spinema <<<\n"
    cases = ((ours.format("Disks", "/srv/bd3d"), True),
             (ours.format("Spinema", "/srv/spinema"), False),
             ("[mine]\n   path = /srv/bd3d\n" + ours.format("Spinema", "/srv/spinema"), False))
    for conf, migrate in cases:
        smb = tmp_path / "smb.conf"
        smb.write_bytes(conf.encode())     # LF line ends on every platform
        script = f'old_share_layout() {{{function}\n}}\nold_share_layout "$1"'
        found = subprocess.run([bash, "-c", script, "test", smb.as_posix()],
                               check=False).returncode == 0
        assert found is migrate, conf


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                    reason="the native install is Linux only, and update.sh refuses root")
def test_updater_runs_the_new_update_sh_after_a_pull_that_changed_it(tmp_path: Path) -> None:
    # bash keeps reading the update.sh it started with, even after `git pull`
    # replaced the file: a migration added to update.sh (like #196's) would only
    # run on the next update. The old script must hand over to the new one.
    def git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                       cwd=cwd, check=True, capture_output=True)

    origin, work, user = tmp_path / "origin.git", tmp_path / "work", tmp_path / "user"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    (work / "scripts").mkdir()
    (work / "scripts" / "update.sh").write_bytes((ROOT / "scripts/update.sh").read_bytes())
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "current")
    git(work, "push", "-q", "origin", "HEAD")
    git(tmp_path, "clone", "-q", str(origin), str(user))
    (work / "scripts" / "update.sh").write_bytes(
        b'#!/usr/bin/env bash\necho "new update.sh ran (rerun=$SPINEMA_UPDATE_RERUN)"\n')
    git(work, "commit", "-q", "-am", "update.sh changed")
    git(work, "push", "-q", "origin", "HEAD")

    result = subprocess.run(["bash", str(user / "scripts" / "update.sh")],
                            capture_output=True, text=True, check=False, timeout=60)
    assert "new update.sh ran (rerun=1)" in result.stdout, result.stdout + result.stderr


def test_every_build_uses_the_edge264_commit_pinned_in_install_sh() -> None:
    # one decoder version for the native install, the .deb and Windows (#105)
    pinned = INSTALL.split("EDGE264_COMMIT=", 1)[1].split("\n", 1)[0].strip()
    deb = (ROOT / "scripts/build-deb.sh").read_text(encoding="utf-8")
    assert f"edge264_commit={pinned}" in deb
    windows = (ROOT / "scripts/build-edge264-windows.sh").read_text(encoding="utf-8")
    assert "EDGE264_COMMIT" in windows and "scripts/install.sh" in windows
    assert pinned not in windows        # read from install.sh, not a third copy


def test_windows_edge264_build_is_portable_and_self_contained() -> None:
    windows = (ROOT / "scripts/build-edge264-windows.sh").read_text(encoding="utf-8")
    assert "OS=windows" in windows
    assert "-posix" in windows          # MinGW with POSIX threads: edge264 uses pthreads
    assert "CFLAGS=-march=x86-64 VARIANTS=x86-64-v2,x86-64-v3,logs" in windows  # as the .deb
    for name in ("edge264mvc.2.dll", "edge264mvc_test.exe", "edge264.commit", "LICENSE_BSD.txt"):
        assert name in windows


def _run_uninstaller(tmp_path: Path, owned: str) -> tuple[str, str]:
    """uninstall.sh with sudo, dpkg and the mount tools replaced by stubs: sudo
    only records what it was asked to run; dpkg -S owns the paths in `owned`."""
    bash = shutil.which("bash")
    if bash is None or sys.platform == "win32":
        pytest.skip("needs a POSIX bash")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    log = tmp_path / "sudo.log"
    for name, body in {
        "sudo": f'echo "$*" >> "{log}"',
        # dpkg -S prints "package: path"; here the package is named after the folder
        "dpkg": 'for p in $OWNED; do [ "$2" = "$p" ] && { echo "${p#/opt/}: $p"; exit 0; }; '
                "done; exit 1",
        "mountpoint": "exit 1",
        "grep": "exit 1",          # no Spinema block in smb.conf
    }.items():
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "OWNED": owned}
    result = subprocess.run([bash, str(ROOT / "scripts/uninstall.sh")], env=env,
                            capture_output=True, text=True, check=True)
    return result.stdout, log.read_text(encoding="utf-8")


def test_uninstaller_leaves_a_folder_the_deb_owns(tmp_path: Path) -> None:
    # #190: rm -rf under dpkg's feet left the package listed with its files gone
    out, sudo = _run_uninstaller(tmp_path, "/opt/spinema")
    removed = next(line for line in sudo.splitlines() if line.startswith("rm "))
    assert "/opt/spinema " not in f"{removed} "
    assert "/opt/bluray3d-xr" in removed
    assert "sudo apt remove spinema" in out


def test_uninstaller_removes_a_script_install(tmp_path: Path) -> None:
    out, sudo = _run_uninstaller(tmp_path, "")
    removed = next(line for line in sudo.splitlines() if line.startswith("rm "))
    assert "/opt/spinema " in f"{removed} " and "/opt/bluray3d-xr" in removed
    assert "apt remove" not in out


# --- macOS (#101) ---------------------------------------------------------------

MACOS_INSTALL = ROOT / "scripts/install-macos.sh"


def test_macos_installer_builds_the_edge264_commit_pinned_in_install_sh() -> None:
    script = MACOS_INSTALL.read_text(encoding="utf-8")
    pinned = INSTALL.split("EDGE264_COMMIT=", 1)[1].split("\n", 1)[0].strip()
    assert pinned not in script         # read from install.sh, not a third copy
    assert "scripts/install.sh" in script and "EDGE264_COMMIT" in script
    assert "CC=clang" in script         # the Command Line Tools' clang, as checked in #98


def test_macos_installer_packages_and_what_it_leaves_out() -> None:
    script = MACOS_INSTALL.read_text(encoding="utf-8")
    formulae = script.split("formulae=(", 1)[1].split(")", 1)[0].split()
    assert set(formulae) == {"ffmpeg", "libbluray", "libaacs", "libbdplus", "libdvdread",
                             "libdvdcss", "python@3.12", "git"}
    assert "--cask macfuse" in script
    run = script.split('step "4/4', 1)[0]           # what it runs; then what it prints
    for absent in ("sudo ", "docker", "LaunchAgents", "launchctl", "pip install"):
        assert absent not in run, absent           # no root, no Docker, no autostart, no pip


@pytest.mark.skipif(sys.platform == "darwin", reason="checks the refusal elsewhere")
def test_macos_installer_refuses_another_system() -> None:
    # by full path: a bare "bash" can be WSL's on Windows (see test_deb_version)
    bash = shutil.which("bash") or "bash"
    done = subprocess.run([bash, str(MACOS_INSTALL)], capture_output=True, text=True,
                          check=False)
    assert done.returncode == 1
    assert "macOS only" in done.stdout + done.stderr
