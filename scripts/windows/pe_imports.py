"""Checks a Windows file tree for missing DLLs, from Linux (#231).

Reads the import table of every .dll and .exe in the given folders and reports
the DLLs they import that are neither in those folders (or the --search ones)
nor part of Windows. Delay-loaded DLLs are not required: Windows loads them on
first use (ffmpeg delay-loads GPU runtimes that come with the driver). Neither
are the DLLs a library loads by name at run time (LoadLibrary), which no import
table shows: libbluray's libaacs.dll and libbdplus.dll, libdvdread's
libdvdcss-2.dll; build-windows-files.sh checks the shipped ones by name.

    python3 scripts/windows/pe_imports.py <folder>... [--search <folder>...]
    python3 scripts/windows/pe_imports.py --closure <pool folder> <dll>...

--closure prints the given DLLs and every non-Windows DLL they need, found in
the pool folder (an unpacked set of packages), one path per line.

Each call checks one search scope: Windows looks for a DLL in the folder of
the program that loads it, so dll\\, bin\\ and python\\ are checked one by one.
"""
import struct
import sys
from pathlib import Path

# Windows' own DLLs that the shipped binaries import (lower case). A name not
# here and not shipped is reported: add it only for a DLL every supported
# Windows (10 and 11, x64) has.
WINDOWS_DLLS = frozenset({
    "advapi32.dll", "avrt.dll", "bcrypt.dll", "cfgmgr32.dll", "comctl32.dll",
    "comdlg32.dll", "crypt32.dll", "d3d11.dll", "d3d12.dll", "d3d9.dll", "dbghelp.dll",
    "avicap32.dll", "bcryptprimitives.dll", "d2d1.dll", "dnsapi.dll", "dwrite.dll",
    "msimg32.dll", "normaliz.dll", "propsys.dll", "usp10.dll",
    "dwmapi.dll", "dxgi.dll", "gdi32.dll", "gdiplus.dll", "imm32.dll", "iphlpapi.dll",
    "kernel32.dll", "msvcrt.dll", "ncrypt.dll",
    "netapi32.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll", "opengl32.dll",
    "powrprof.dll", "psapi.dll", "rpcrt4.dll", "secur32.dll", "setupapi.dll",
    "shell32.dll", "shlwapi.dll", "ucrtbase.dll", "user32.dll",
    "userenv.dll", "uxtheme.dll", "version.dll", "winmm.dll", "ws2_32.dll",
    "wsock32.dll", "winspool.drv",     # printing: Tk (python.org's tcl9tk90.dll) imports it
})


def _is_windows(name: str) -> bool:
    lower = name.lower()
    # the API sets map to Windows' own DLLs (ucrt and core APIs)
    return lower in WINDOWS_DLLS or lower.startswith("api-ms-win-")


def _bad(path: Path, why: str) -> ValueError:
    return ValueError(f"{path.name}: not a readable PE image ({why})")


def _read_names(path: Path, directory: int, entry_size: int, name_at: int) -> list[str]:
    data = path.read_bytes()
    if data[:2] != b"MZ" or len(data) < 0x40:
        raise _bad(path, "no MZ header")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise _bad(path, "no PE signature")
    try:
        sections, optional_size = struct.unpack_from("<H12xH", data, pe + 6)
        optional = pe + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        if magic not in (0x20B, 0x10B):
            raise _bad(path, f"optional header magic {magic:#x}")
        directories = optional + (112 if magic == 0x20B else 96)
        count = struct.unpack_from("<I", data, directories - 4)[0]
        rva = 0
        if directory < count:
            rva = struct.unpack_from("<I", data, directories + directory * 8)[0]
        table = [struct.unpack_from("<8xIIII", data, optional + optional_size + 40 * i)
                 for i in range(sections)]
        names: list[str] = []
        at = _offset(table, rva) if rva else -1
        while at >= 0 and any(data[at:at + entry_size]):
            start = _offset(table, struct.unpack_from("<I", data, at + name_at)[0])
            names.append(data[start:data.index(b"\0", start)].decode("ascii"))
            at += entry_size
    except (struct.error, ValueError, UnicodeDecodeError) as e:
        raise _bad(path, str(e)) from e
    return names


def _offset(table: list[tuple[int, int, int, int]], rva: int) -> int:
    """File offset of a relative virtual address, from the section table."""
    for size, address, raw_size, raw_offset in table:
        if address <= rva < address + max(size, raw_size):
            if rva - address >= raw_size:   # in the zero-filled tail: not in the file
                break
            return raw_offset + rva - address
    raise ValueError(f"RVA {rva:#x} outside every section")


def imports(path: Path) -> list[str]:
    """The DLLs a PE image needs to load (its import directory)."""
    return _read_names(path, 1, 20, 12)


def _binaries(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() in {".dll", ".exe", ".pyd"})


def missing(folders: list[Path], search: list[Path] | None = None) -> dict[str, list[str]]:
    """{missing DLL: [binaries that import it]} for the binaries in folders,
    resolved against folders, search and Windows."""
    present = {p.name.lower() for f in [*folders, *(search or [])] for p in _binaries(f)}
    result: dict[str, list[str]] = {}
    for folder in folders:
        for binary in _binaries(folder):
            for name in imports(binary):
                if not _is_windows(name) and name.lower() not in present:
                    result.setdefault(name, []).append(binary.name)
    return result


def closure(roots: list[str], pool: Path) -> list[Path]:
    """The roots and every non-Windows DLL they need, transitively, from the
    pool folder, in the order found."""
    files = {p.name.lower(): p for p in _binaries(pool)}
    found: list[Path] = []
    todo = [(name, "") for name in roots]
    while todo:
        name, user = todo.pop(0)
        path = files.get(name.lower())
        if path is None:
            needed_by = user or "the command line"
            raise FileNotFoundError(f"{name} (needed by {needed_by}) not in {pool}")
        if path in found:
            continue
        found.append(path)
        todo += [(n, path.name) for n in imports(path) if not _is_windows(n)]
    return found


def main(argv: list[str]) -> int:
    if argv[:1] == ["--closure"]:
        for path in closure(argv[2:], Path(argv[1])):
            sys.stdout.write(f"{path}\n")
        return 0
    folders: list[Path] = []
    search: list[Path] = []
    target: list[Path] | None = None
    for arg in argv:
        if arg == "--search":
            target = search
            continue
        (folders if target is None else target).append(Path(arg))
    gaps = missing(folders, search)
    for name, users in sorted(gaps.items()):
        sys.stderr.write(f"missing: {name} (needed by {', '.join(users)})\n")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
