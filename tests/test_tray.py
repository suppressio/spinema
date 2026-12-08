"""tray.py's one piece without a display (#266): the installed bin\\ folder
(or bin/) goes first on PATH, as the spinema commands do, since the tray starts
Spinema without going through them. The rest of tray.py needs pystray and a
desktop; what it decides is in tray_model.py (test_tray_model.py)."""
import os
from pathlib import Path

import pytest

import tray


def test_the_install_bin_folder_goes_first_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   ) -> None:
    install = tmp_path / "Spinema"
    (install / "bin").mkdir(parents=True)
    (install / "src").mkdir()
    monkeypatch.setattr(tray, "__file__", str(install / "src" / "tray.py"))
    monkeypatch.setenv("PATH", "/usr/bin")
    tray.bin_first_on_path()  # pyright: ignore[reportAttributeAccessIssue]
    assert os.environ["PATH"] == f"{install / 'bin'}{os.pathsep}/usr/bin"


def test_a_clone_has_no_bin_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "src").mkdir()
    monkeypatch.setattr(tray, "__file__", str(tmp_path / "src" / "tray.py"))
    monkeypatch.setenv("PATH", "/usr/bin")
    tray.bin_first_on_path()  # pyright: ignore[reportAttributeAccessIssue]
    assert os.environ["PATH"] == "/usr/bin"
