"""The .deb's dependencies (scripts/build-deb.sh) against what src/ imports:
the package installs src/*.py as they are, so every import must be the
standard library, another src/ module or a package the control file names.
The built package itself is installed and checked by scripts/deb-install-test.sh."""
import ast
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _control_field(name: str) -> list[str]:
    script = (ROOT / "scripts" / "build-deb.sh").read_text(encoding="utf-8")
    match = re.search(rf"^{name}: (.*)$", script, re.MULTILINE)
    assert match, name
    return [p.strip() for p in match.group(1).split(",")]


def _imported_modules() -> set[str]:
    modules: set[str] = set()
    for path in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                modules.add(node.module.split(".")[0])
    return modules


def test_former_fuse_packages_are_gone() -> None:
    fields = _control_field("Depends") + _control_field("Recommends")
    assert not [p for p in fields if "pyfuse3" in p or "trio" in p]


def test_fuse_and_samba_stay_optional() -> None:
    # --share dlna needs neither: a --no-install-recommends install stays usable
    assert _control_field("Recommends")[:2] == ["fuse3", "samba"]
    assert not [p for p in _control_field("Depends") if "fuse" in p or "samba" in p]


def test_tray_is_shipped_but_its_modules_stay_optional() -> None:
    """#265: the tray's files are always there; pystray, Pillow and tkinter are
    Recommends, so a headless --no-install-recommends install pulls no desktop
    library."""
    assert _control_field("Recommends")[2:] == ["python3-pystray", "python3-pil", "python3-tk"]
    assert not [p for p in _control_field("Depends") if "python3-" in p]
    script = (ROOT / "scripts/build-deb.sh").read_text(encoding="utf-8")
    for target in ("/opt/spinema/icons", "/usr/bin/spinema-tray",
                   "/usr/share/applications/spinema-tray.desktop"):
        assert target in script, target
    desktop = (ROOT / "scripts/spinema-tray.desktop").read_text(encoding="utf-8").splitlines()
    # autostart is opt-in: the user copies this launcher into ~/.config/autostart
    assert "Exec=spinema-tray" in desktop
    assert "Icon=/opt/spinema/icons/spinema.png" in desktop
    # GNOME on Wayland takes a window's icon from its launcher's WM class (#284):
    # the tray's windows are className "Spinema"
    assert "StartupWMClass=Spinema" in desktop


def test_src_imports_only_stdlib_and_own_modules() -> None:
    own = {path.stem for path in SRC.glob("*.py")}
    # _winreg: mfusepy's Python 2 name for winreg, tried first on Windows only
    allowed = own | set(sys.stdlib_module_names) | {"__future__", "_winreg"}
    third_party = _imported_modules() - allowed
    assert third_party == set()


def test_vendored_mfusepy_keeps_its_license() -> None:
    # ISC: the notice must travel with every copy, and the package installs the file as is
    head = (SRC / "mfusepy.py").read_text(encoding="utf-8")[:1000]
    assert "Copyright (c) 2008 Giorgos Verigakis" in head
    assert "Permission to use, copy, modify, and distribute this software" in head


def test_suggests_libdvd_pkg() -> None:
    """libdvdcss stays out of the package (#237): Debian's libdvd-pkg builds it
    on the user's machine, as the README and install.sh say."""
    assert _control_field("Suggests") == ["libdvd-pkg"]
    assert not [p for p in _control_field("Depends") if "dvdcss" in p]


def _dvdcss_hint(tmp_path: Path, ldconfig_lists: str) -> str:
    """Runs postinst's libdvdcss hint with a stand-in ldconfig."""
    postinst = (ROOT / "scripts" / "deb-postinst").read_text(encoding="utf-8")
    block = postinst.split("# libdvdcss hint: begin", 1)[1].split("# libdvdcss hint: end", 1)[0]
    (tmp_path / "ldconfig").write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(ldconfig_lists)}\n")
    (tmp_path / "ldconfig").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    shell = shutil.which("sh")
    assert shell is not None
    run = subprocess.run([shell, "-ec", block], env=env, capture_output=True, text=True,
                         check=True)
    return run.stdout + run.stderr


def test_the_hint_runs_before_the_samba_part_can_end_postinst() -> None:
    postinst = (ROOT / "scripts" / "deb-postinst").read_text(encoding="utf-8")
    assert postinst.index("# libdvdcss hint: begin") < postinst.index("command -v smbd")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_postinst_still_tells_when_only_an_i386_libdvdcss_is_there(tmp_path: Path) -> None:
    out = _dvdcss_hint(tmp_path, "libdvdcss.so.2 (libc6) => /usr/lib/i386-linux-gnu/libdvdcss.so.2")
    assert "libdvd-pkg" in out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_postinst_tells_how_to_get_libdvdcss_when_missing(tmp_path: Path) -> None:
    out = _dvdcss_hint(tmp_path, "libdvdread.so.8 (libc6,x86-64) => /usr/lib/libdvdread.so.8")
    assert "sudo apt install libdvd-pkg && sudo dpkg-reconfigure libdvd-pkg" in out
    assert "contrib" in out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_postinst_says_nothing_when_libdvdcss_is_there(tmp_path: Path) -> None:
    out = _dvdcss_hint(tmp_path, "libdvdcss.so.2 (libc6,x86-64) => /usr/lib/libdvdcss.so.2")
    assert out == ""
