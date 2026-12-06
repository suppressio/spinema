"""Downloads libdvdcss into Spinema's Windows install, when the user asks for it.

libdvdcss decrypts DVDs protected by CSS. Spinema does not ship it, as the
Debian package does not: the Start menu's "Spinema - get libdvdcss" runs this
script with the installed python\\python.exe, as administrator (the installer's
finish page too, when its box is ticked). It downloads one pinned MSYS2 package,
checks its sha256 and writes only two of its members:

    <install>\\python\\libdvdcss-2.dll       next to python.exe, where libdvdread
                                             finds it: it calls LoadLibraryExA
                                             with no flags, so the standard DLL
                                             search order applies, which starts
                                             from the folder of the executable
    <install>\\licenses\\libdvdcss\\COPYING   like every package that is shipped

    python.exe get-libdvdcss.py [--target DIR] [--yes | --remove]

Standard library only. Exit 0 on success; 1 with one line on stderr otherwise.
"""
import argparse
import contextlib
import hashlib
import http.client
import io
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast

PACKAGE = "mingw-w64-ucrt-x86_64-libdvdcss-1.6.0-1-any.pkg.tar.zst"
URL = f"https://repo.msys2.org/mingw/ucrt64/{PACKAGE}"
SHA256 = "7f1ef10e14db4aa96976689540a6742857f3ca62192d4e7e7748d1ee4629df41"
DLL = "libdvdcss-2.dll"
DLL_MEMBER = f"ucrt64/bin/{DLL}"
COPYING_MEMBER = "ucrt64/share/licenses/libdvdcss/COPYING"
LICENCE = Path("libdvdcss") / "COPYING"   # under licenses


def fetch(url: str) -> bytes:
    """The file at url, whole: the package is 80 KB."""
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 — the pinned https URL
        return response.read()


def verify(data: bytes, sha256: str) -> None:
    """Raise ValueError unless data has the sha256 it is pinned by."""
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise ValueError(f"sha256 mismatch: the package downloaded is {digest}, pinned {sha256}")


def _member(tar: tarfile.TarFile, name: str) -> bytes:
    try:
        file = tar.extractfile(name)
    except KeyError as e:
        raise ValueError(f"the package has no {name}: the pinned package changed") from e
    if file is None:
        raise ValueError(f"{name} is not a file in the package")
    return file.read()


def _write(path: Path, content: bytes) -> None:
    """In one step: a temporary file in the same folder, renamed over the target,
    so libdvdread never finds a half-written DLL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)   # already gone once renamed


def extract(data: bytes, target: Path, licenses: Path) -> None:
    """Write the package's DLL into target and its licence into licenses\\libdvdcss.
    Only the two members are looked at, and where they go comes from here, never
    from the archive: a member called ../evil writes nowhere. Both are read
    before the first is written, so a package lacking one leaves nothing."""
    try:
        with cast("tarfile.TarFile", tarfile.open(fileobj=io.BytesIO(data), mode="r:zst")) as tar:  # pyright: ignore[reportCallIssue, reportArgumentType]  Python 3.14's mode, absent from the 3.12 stubs
            dll = _member(tar, DLL_MEMBER)
            copying = _member(tar, COPYING_MEMBER)
    except tarfile.TarError as e:
        raise ValueError(f"{PACKAGE} is not a tar.zst: {e}") from e
    _write(target / DLL, dll)
    _write(licenses / LICENCE, copying)


def remove(target: Path, licenses: Path) -> None:
    """Delete what extract() wrote; nothing installed is not an error."""
    dll, licence = target / DLL, licenses / LICENCE
    if not dll.exists() and not licence.exists():
        sys.stdout.write("libdvdcss is not installed.\n")
        return
    dll.unlink(missing_ok=True)
    if licence.exists():
        shutil.rmtree(licence.parent)
    sys.stdout.write(f"Removed {dll} and {licence.parent}.\n")


def _announce(target: Path, licenses: Path) -> None:
    sys.stdout.write(f"""
Spinema: get libdvdcss

Encrypted DVDs (CSS) need libdvdcss, which Spinema does not ship. This
downloads it from MSYS2 (repo.msys2.org) only when you say so: the package
  {PACKAGE}
checked against its sha256. It writes
  {target / DLL}   where libdvdread looks for it
  {licenses / LICENCE}
CSS decryption is restricted by law in some countries: whether you may use
libdvdcss is your responsibility, under the laws of yours.
""")


def _confirm(prompt: str) -> bool:
    """input(); a closed stdin (no console behind the window) counts as no."""
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _download() -> bytes:
    try:
        return fetch(URL)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError(
                f"{PACKAGE} is no longer on repo.msys2.org: look there for the current "
                "mingw-w64-ucrt-x86_64-libdvdcss package, or update Spinema") from e
        raise ValueError(f"HTTP {e.code} {e.reason} downloading {URL}") from e
    except (OSError, http.client.HTTPException) as e:
        raise ValueError(f"cannot download {URL}: {e}") from e


def _install(target: Path, licenses: Path, assume_yes: bool) -> None:
    _announce(target, licenses)
    if not assume_yes and not _confirm("Download libdvdcss now? [y/N] "):
        sys.stdout.write("Not downloaded: run this again whenever you want it.\n")
        return
    data = _download()
    verify(data, SHA256)
    extract(data, target, licenses)
    sys.stdout.write(f"{DLL} is in {target}: DVDs encrypted with CSS can be read.\n")


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download libdvdcss for Spinema (the DVDs encrypted with CSS), or remove it."
    )
    parser.add_argument("--target", type=Path, default=Path(sys.executable).parent,
                        help="the folder that gets libdvdcss-2.dll, with the licence next to it: "
                             "by default the folder of this python.exe, where libdvdread looks")
    parser.add_argument("--yes", action="store_true", help="download without asking")
    parser.add_argument("--remove", action="store_true",
                        help="delete libdvdcss-2.dll and its licence")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    target: Path = args.target
    licenses = target.parent / "licenses"
    try:
        if args.remove:
            remove(target, licenses)
        elif sys.version_info < (3, 14):   # tarfile's "r:zst" is Python 3.14's
            sys.stderr.write("this needs Python 3.14: run it with Spinema's python\\python.exe\n")
            return 1
        else:
            _install(target, licenses, args.yes)
    except (ValueError, OSError) as e:
        hint = (" (close Spinema if it is running, and run this as administrator)"
                if isinstance(e, PermissionError) else "")
        sys.stderr.write(f"{e}{hint}\n")
        return 1
    return 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    # started from the Start menu or the installer's finish page, the console
    # window closes with python.exe: keep it open until the result is read
    if sys.stdin.isatty():
        with contextlib.suppress(EOFError):
            input("Press Enter to close. ")
    sys.exit(code)
