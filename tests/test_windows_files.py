"""The Windows file tree (#231): pinned sources, the libraries shipped and not."""
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
BUILD = (ROOT / "scripts/build-windows-files.sh").read_text(encoding="utf-8")
DVDREAD = (ROOT / "scripts/build-libdvdread-windows.sh").read_text(encoding="utf-8")
MANIFEST = (ROOT / "scripts/windows/msys2-packages.txt").read_text(encoding="utf-8")
SHA256 = re.compile(r"[0-9a-f]{64}")


def _packages() -> list[tuple[str, str]]:
    lines = [line.split() for line in MANIFEST.splitlines() if line and not line.startswith("#")]
    return [(name, sha) for name, sha in lines]


def test_every_msys2_package_is_pinned_with_its_sha256() -> None:
    packages = _packages()
    assert packages
    for name, sha in packages:
        assert re.fullmatch(r"mingw-w64-ucrt-x86_64-.+-any\.pkg\.tar\.zst", name), name
        assert SHA256.fullmatch(sha), name


def test_no_libdvdcss_and_no_msys2_libdvdread() -> None:
    """Same line as the .deb: libdvdcss is the user's. MSYS2's libdvdread links it
    directly, so ours is built to load it at run time instead."""
    names = [name for name, _ in _packages()]
    assert not any("dvdcss" in n or "dvdread" in n for n in names)
    assert "-Dlibdvdcss=disabled" in DVDREAD
    assert "libdvdcss and the AACS keys must not be shipped" in BUILD


def test_libdvdread_shares_pythons_c_runtime() -> None:
    """ucrt, like Python: msvcrt's own environment would not see DVDREAD_NOKEYS."""
    assert "c_args = ['-mcrtdll=ucrt']" in DVDREAD


def test_libbluray_finds_libaacs_and_libbdplus_by_the_names_it_loads() -> None:
    """#223: libbluray loads libaacs.dll and libbdplus.dll, MSYS2 ships -0.dll."""
    assert 'cp "$OUT/dll/libaacs-0.dll" "$OUT/dll/libaacs.dll"' in BUILD
    assert 'cp "$OUT/dll/libbdplus-0.dll" "$OUT/dll/libbdplus.dll"' in BUILD


def test_downloads_are_pinned() -> None:
    for name in ("PYTHON_SHA256", "FFMPEG_SHA256"):
        value = re.search(rf"^{name}=(\S+)$", BUILD, re.MULTILINE)
        assert value is not None and SHA256.fullmatch(value.group(1)), name
    assert re.search(r"^SHA256=[0-9a-f]{64}$", DVDREAD, re.MULTILINE)
    assert "sha256sum -c" in BUILD and "sha256sum -c" in DVDREAD


def test_the_tree_is_checked_and_versioned() -> None:
    assert re.search(r"for folder in dll bin python; do\n\s+python3 .*pe_imports\.py", BUILD)
    assert '"$OUT/src/version"' in BUILD
    assert "archive HEAD src loaders" in BUILD


def test_built_binaries_do_not_carry_the_build_time() -> None:
    """Re-running gives the same tree: the PE timestamp comes from the commit."""
    assert "export SOURCE_DATE_EPOCH" in BUILD


# ---- the tray (#266): tkinter, pystray and Pillow next to the embeddable Python ----

def _pin(name: str) -> str:
    """A download's url, as written in the script ($PYPI included)."""
    value = re.search(rf"^{name}=(\S+)$", BUILD, re.MULTILINE)
    assert value, name
    return value.group(1)


def _sha(name: str) -> str:
    value = re.search(rf"^{name}=[0-9a-f]{{64}}$", BUILD, re.MULTILINE)
    assert value, name
    return value.group(0).split("=", 1)[1]


def test_tkinter_comes_from_pythons_own_installer() -> None:
    """The embeddable package has no tkinter: the installer of the same Python
    version carries it as the "Tcl/Tk Support" MSI (verified on the VM for #266:
    Tk 9.0.4 starts). Found by its ProductName, never by position in the exe."""
    installer = _pin("PYTHON_INSTALLER")
    assert "PYTHON_VERSION=3.14.10" in BUILD and "PYTHON_SHA256=" in BUILD
    assert installer == ("https://www.python.org/ftp/python/$PYTHON_VERSION/"
                         "python-$PYTHON_VERSION-amd64.exe")
    assert _sha("PYTHON_INSTALLER_SHA256")
    assert "cabextract" in BUILD and "msiextract" in BUILD and "msiinfo" in BUILD
    assert "grep -q '^ProductName.*Tcl/Tk Support'" in BUILD
    for tool in ("cabextract", "msiinfo", "msiextract"):
        needed = BUILD.split("for command in", 1)[1].split("; do", 1)[0]
        assert tool in needed, tool
    # what the tray's log window needs, flat in python\\ like the embeddable's own extensions
    for file in ("_tkinter.pyd", "tcl90.dll", "tcl9tk90.dll", "libtommath.dll", "zlib1.dll"):
        assert file in BUILD, file
    assert "Lib/tkinter" in BUILD and '"$OUT/tcl"' in BUILD
    assert 'cp -r "$work/tk/tcl/tk9.0" "$OUT/tcl/"' in BUILD     # not the .lib, zip and nmake files


def test_tray_modules_are_pinned_wheels_for_this_python() -> None:
    """pystray, Pillow and six (pystray's one dependency on Windows) from PyPI,
    each wheel pinned by its sha256, unpacked into python\\Lib, which the ._pth
    lists: no pip, nothing outside the install."""
    for name, wheel in (("PILLOW", "pillow-13.0.0-cp314-cp314-win_amd64.whl"),
                        ("PYSTRAY", "pystray-0.19.5-py2.py3-none-any.whl"),
                        ("SIX", "six-1.17.0-py2.py3-none-any.whl")):
        url = _pin(f"{name}_WHEEL")
        assert url.startswith("$PYPI/") and url.endswith("/" + wheel), name
        assert _sha(f"{name}_SHA256"), name
    assert 'unzip -q "$(fetch "$PILLOW_WHEEL" "$PILLOW_SHA256")" -d "$OUT/python/Lib"' in BUILD
    assert '"$stdlib" "." "Lib" "..\\\\src"' in BUILD       # ..\src, as printf writes it
    # Pillow's compiled modules import python314.dll, which is next to python.exe
    assert 'pe_imports.py" "$OUT/python/Lib/PIL" --search "$OUT/python"' in BUILD
    # and their licences ship
    for name in ("pillow", "pystray", "six"):
        assert f'"$OUT/licenses/{name}"' in BUILD, name


def test_the_tree_gets_the_tray_icon() -> None:
    """src/tray_icon.py looks for it next to loaders/."""
    assert "archive HEAD src loaders icons" in BUILD
