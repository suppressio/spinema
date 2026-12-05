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
