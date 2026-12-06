"""The libdvdcss downloader of the Windows installer (#232): what it writes and
what it refuses, with a stand-in for the network. The MSYS2 package is replaced
by a small .tar.zst built here, which needs compression.zstd (Python 3.14): on
an older Python (CI's 3.12) the whole module is skipped."""
import email.message
import hashlib
import importlib
import io
import tarfile
import urllib.error
from pathlib import Path

import pytest

zstd = pytest.importorskip("compression.zstd")

# its name has a hyphen, like the other tools the installer ships: no `import`
getter = importlib.import_module("get-libdvdcss")

DLL_MEMBER = "ucrt64/bin/libdvdcss-2.dll"
COPYING_MEMBER = "ucrt64/share/licenses/libdvdcss/COPYING"
PROMPT = "Download libdvdcss now? [y/N] "
INSTALLED = ["licenses/libdvdcss/COPYING", "python/libdvdcss-2.dll"]


def _package(*, licence: bool = True, extra: str | None = None) -> bytes:
    """A stand-in for the MSYS2 package: the two members (the licence unless
    told otherwise), plus an unwanted one."""
    raw = io.BytesIO()
    members = [(DLL_MEMBER, b"the dll")]
    if licence:
        members.append((COPYING_MEMBER, b"the licence"))
    if extra is not None:
        members.append((extra, b"unwanted"))
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return zstd.compress(raw.getvalue())


def _pinned(monkeypatch: pytest.MonkeyPatch, package: bytes) -> None:
    """fetch() now returns the stand-in, and the pin expects exactly it."""
    def fetch(url: str) -> bytes:
        return package

    monkeypatch.setattr(getter, "fetch", fetch)
    monkeypatch.setattr(getter, "SHA256", hashlib.sha256(package).hexdigest())


def _never(url: str) -> bytes:
    pytest.fail("downloaded")


def _answers(monkeypatch: pytest.MonkeyPatch, answer: str) -> list[str]:
    """input() now returns answer; the list collects the prompts it was asked."""
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


def _python_folder(tmp_path: Path) -> Path:
    """<install>\\python: the --target of the runs below."""
    target = tmp_path / "python"
    target.mkdir()
    return target


def _files(root: Path) -> list[str]:
    return sorted(
        str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()
    )


def test_pinned_package() -> None:
    assert getter.URL == ("https://repo.msys2.org/mingw/ucrt64/"
                          "mingw-w64-ucrt-x86_64-libdvdcss-1.6.0-1-any.pkg.tar.zst")
    assert getter.SHA256 == "7f1ef10e14db4aa96976689540a6742857f3ca62192d4e7e7748d1ee4629df41"


def test_extract_writes_exactly_the_dll_and_the_licence(tmp_path: Path) -> None:
    target = _python_folder(tmp_path)
    getter.extract(_package(extra="ucrt64/lib/libdvdcss.dll.a"), target, tmp_path / "licenses")
    assert _files(tmp_path) == INSTALLED
    assert (target / "libdvdcss-2.dll").read_bytes() == b"the dll"
    assert (tmp_path / "licenses" / "libdvdcss" / "COPYING").read_bytes() == b"the licence"


def test_a_member_named_dotdot_is_never_written(tmp_path: Path) -> None:
    """Where a file goes comes from the script, never from the archive."""
    target = tmp_path / "Spinema" / "python"
    target.mkdir(parents=True)
    getter.extract(_package(extra="../evil"), target, target.parent / "licenses")
    assert not (tmp_path / "evil").exists()
    assert not (target.parent / "evil").exists()
    assert _files(tmp_path) == ["Spinema/" + path for path in INSTALLED]


def test_a_missing_member_writes_nothing(tmp_path: Path) -> None:
    """Both members are read before the first byte is written."""
    target = _python_folder(tmp_path)
    with pytest.raises(ValueError, match="the package has no"):
        getter.extract(_package(licence=False), target, tmp_path / "licenses")
    assert _files(tmp_path) == []


def test_not_a_package_is_a_value_error(tmp_path: Path) -> None:
    target = _python_folder(tmp_path)
    with pytest.raises(ValueError, match=r"not a tar\.zst"):
        getter.extract(b"not a package", target, tmp_path / "licenses")
    assert _files(tmp_path) == []


def test_extract_replaces_an_older_dll_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = _python_folder(tmp_path)
    (target / "libdvdcss-2.dll").write_bytes(b"old")
    getter.extract(_package(), target, tmp_path / "licenses")
    assert (target / "libdvdcss-2.dll").read_bytes() == b"the dll"
    assert [p.name for p in target.iterdir()] == ["libdvdcss-2.dll"]


def test_yes_downloads_without_prompting(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)
    _pinned(monkeypatch, _package())
    prompts = _answers(monkeypatch, "y")
    assert getter.main(["--target", str(target), "--yes"]) == 0
    assert prompts == []
    assert _files(tmp_path) == INSTALLED
    # said before downloading: what it does, and whose responsibility the laws are
    out = capsys.readouterr().out
    assert "repo.msys2.org" in out and "responsibility" in out


def test_asks_first_and_downloads_nothing_on_n(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)
    monkeypatch.setattr(getter, "fetch", _never)
    prompts = _answers(monkeypatch, "n")
    assert getter.main(["--target", str(target)]) == 0
    out = capsys.readouterr().out
    assert prompts == [PROMPT]
    assert "repo.msys2.org" in out        # said first what it would do
    assert "Not downloaded" in out
    assert _files(tmp_path) == []


def test_answer_y_downloads(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _python_folder(tmp_path)
    _pinned(monkeypatch, _package())
    _answers(monkeypatch, "Y")
    assert getter.main(["--target", str(target)]) == 0
    assert _files(tmp_path) == INSTALLED


def test_sha256_mismatch_writes_nothing_and_returns_1(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)

    def other_package(url: str) -> bytes:
        return b"not the package"

    monkeypatch.setattr(getter, "fetch", other_package)   # the pin stays the real one
    assert getter.main(["--target", str(target), "--yes"]) == 1
    assert _files(tmp_path) == []
    assert "sha256" in capsys.readouterr().err


def test_404_says_the_pinned_package_is_gone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)

    def gone(url: str) -> bytes:
        raise urllib.error.HTTPError(url, 404, "Not Found", email.message.Message(), None)

    monkeypatch.setattr(getter, "fetch", gone)
    assert getter.main(["--target", str(target), "--yes"]) == 1
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1   # one line
    assert "no longer on repo.msys2.org" in err
    assert "mingw-w64-ucrt-x86_64-libdvdcss" in err
    assert _files(tmp_path) == []


def test_a_network_failure_is_one_line_on_stderr(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)

    def no_network(url: str) -> bytes:
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(getter, "fetch", no_network)
    assert getter.main(["--target", str(target), "--yes"]) == 1
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "no network" in err
    assert _files(tmp_path) == []


def test_an_unwritable_folder_says_to_run_as_administrator(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    target = _python_folder(tmp_path)

    def denied(*args: object, **kwargs: object) -> tuple[int, str]:
        raise PermissionError("[WinError 5] Access is denied")

    monkeypatch.setattr(getter.tempfile, "mkstemp", denied)
    _pinned(monkeypatch, _package())
    assert getter.main(["--target", str(target), "--yes"]) == 1
    assert "administrator" in capsys.readouterr().err
    assert _files(tmp_path) == []


def test_remove_deletes_the_dll_and_only_its_licence_folder(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _python_folder(tmp_path)
    _pinned(monkeypatch, _package())
    assert getter.main(["--target", str(target), "--yes"]) == 0
    (tmp_path / "licenses" / "spinema-LICENSE.txt").write_text("MIT", encoding="utf-8")
    assert getter.main(["--target", str(target), "--remove"]) == 0
    assert _files(tmp_path) == ["licenses/spinema-LICENSE.txt"]
    assert not (tmp_path / "licenses" / "libdvdcss").exists()
    # nothing left to remove is not an error
    assert getter.main(["--target", str(target), "--remove"]) == 0
