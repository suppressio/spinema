r"""The one piece of the tray without a display (#266): the installed bin\ folder
(or bin/) goes first on PATH, as the spinema commands do, since the tray starts
Spinema without going through them. The rest of tray.py needs pystray and a
desktop; what it decides is in tray_model.py (test_tray_model.py), except the
drive list read again on every poll (#321), tested on a Tray built without
its __init__."""
import os
from pathlib import Path

import pytest

import osplatform
import tray
import tray_model


def test_the_install_bin_folder_goes_first_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   ) -> None:
    install = tmp_path / "Spinema"
    (install / "bin").mkdir(parents=True)
    (install / "src").mkdir()
    monkeypatch.setattr(tray_model, "__file__", str(install / "src" / "tray_model.py"))
    monkeypatch.setenv("PATH", "/usr/bin")
    tray_model.bin_first_on_path()
    assert os.environ["PATH"] == f"{install / 'bin'}{os.pathsep}/usr/bin"


def test_a_clone_has_no_bin_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "src").mkdir()
    monkeypatch.setattr(tray_model, "__file__", str(tmp_path / "src" / "tray_model.py"))
    monkeypatch.setenv("PATH", "/usr/bin")
    tray_model.bin_first_on_path()
    assert os.environ["PATH"] == "/usr/bin"


class _Controller:
    owned = False
    stuck = False
    started_with = None

    def options_text(self) -> str:
        return ""


class _Window:
    visible = False


class _Icon:
    def __init__(self) -> None:
        self.menu_updates = 0

    def update_menu(self) -> None:
        self.menu_updates += 1


class _StuckController:
    """A Controller stand-in whose process survives terminate and kill (#322)."""

    def __init__(self) -> None:
        self.owned = True
        self.stuck = False
        self.started_with = None

    def options_text(self) -> str:
        return ""


class _TitleIcon(_Icon):
    def __init__(self) -> None:
        super().__init__()
        self.title: str | None = None
        self.icon: object = None


def test_a_drive_plugged_in_after_the_tray_started_is_the_eject_target(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#321: the drive list is read again on every poll, not once at start: a
    USB drive plugged in while Spinema is stopped is what Eject opens, and the
    menu is rebuilt so Eject is enabled."""
    plugged: list[str] = []
    ejected: list[str] = []

    def names(drives: tuple[str, ...]) -> dict[str, str]:
        return {d: d for d in drives}

    def eject(device: str) -> bool:
        ejected.append(device)
        return True

    monkeypatch.setattr(osplatform, "list_drives", lambda: list(plugged))
    monkeypatch.setattr(osplatform, "drive_names", names)
    monkeypatch.setattr(osplatform, "eject", eject)
    t = tray.Tray.__new__(tray.Tray)
    t.read = lambda: tray_model.NOT_RUNNING          # type: ignore[method-assign]
    t.controller, t.window, t.icon = _Controller(), _Window(), _Icon()  # type: ignore[assignment]
    t.status, t.owned, t.shown, t.stuck, t.pending, t.options_text = (
        tray_model.NOT_RUNNING, False, False, False, False, "")
    t.drives, t.names = (), {}
    t.remember = lambda: None                        # type: ignore[method-assign]

    t.eject()
    assert ejected == []                             # no drive yet
    plugged.append("/dev/sr1")
    t.refresh()
    assert t.icon.menu_updates == 1                  # type: ignore[attr-defined]
    t.eject()
    assert ejected == ["/dev/sr1"]
    t.refresh()                                      # nothing changed: no rebuild
    assert t.icon.menu_updates == 1                  # type: ignore[attr-defined]


def test_refresh_tells_when_spinema_is_stuck_and_when_it_exits(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#322: stuck is part of what refresh() compares: the tooltip and the menu
    change when it turns true and when it turns false. When the process exits,
    owned changes too, but the status file still says what it said until it
    goes stale: the tooltip is rewritten all the same."""
    monkeypatch.setattr(osplatform, "list_drives", lambda: ())

    def names(drives: tuple[str, ...]) -> dict[str, str]:
        return {}

    def render(base: object, state: tray_model.IconState, pending: bool = False) -> str:
        return state

    monkeypatch.setattr(osplatform, "drive_names", names)
    monkeypatch.setattr(tray.tray_icon, "render", render)
    t = tray.Tray.__new__(tray.Tray)
    t.t = tray_model.texts("en")
    t.read = lambda: tray_model.NOT_RUNNING          # type: ignore[method-assign]
    controller = _StuckController()
    icon = _TitleIcon()
    t.controller, t.window, t.icon = controller, _Window(), icon  # type: ignore[assignment]
    t.status, t.owned, t.shown, t.stuck, t.pending, t.options_text = (
        tray_model.NOT_RUNNING, True, False, False, False, "")
    t.drives, t.names, t.base = (), {}, None
    t.remember = lambda: None                        # type: ignore[method-assign]

    t.refresh()                                      # nothing changed yet
    assert icon.title is None
    controller.stuck = True                          # Stop gave up on a killed process
    t.refresh()
    assert icon.title == "Spinema - Spinema is not closing: the drive is stuck on a read"
    assert icon.menu_updates == 1
    controller.stuck, controller.owned = False, False   # the process exits at last
    t.refresh()
    assert icon.title == "Spinema - Spinema is not running"
    assert icon.menu_updates == 2
    t.refresh()                                      # nothing changed: no rebuild
    assert icon.menu_updates == 2


def test_the_advanced_options_entry_opens_the_window(tmp_path: Path) -> None:
    """#284: "Advanced options..." opens the window, not the file in an editor."""
    calls: list[str] = []

    class _Controller:
        options = tmp_path / "options.txt"

        def ensure_options(self) -> None:
            calls.append("ensure")

    class _Window:
        def show(self) -> None:
            calls.append("show")

    t = tray.Tray.__new__(tray.Tray)
    t.controller, t.advanced = _Controller(), _Window()  # type: ignore[assignment]
    t.options()
    assert calls == ["ensure", "show"]
    assert not hasattr(tray, "open_file")           # nothing opens the file by hand anymore


def test_choose_does_not_write_over_an_options_file_it_cannot_read(tmp_path: Path) -> None:
    """#284 review, the menu's fault since #275: the file exists but cannot be
    read (None): the entry does not rewrite it with only the changed line,
    losing the user's options."""
    written: list[str] = []

    class _Controller:
        options = tmp_path / "options.txt"

        def ensure_options(self) -> None:
            pass

        def options_text(self) -> str | None:
            return None                          # unreadable: bad encoding, no permission

        def write_options(self, text: str) -> None:
            written.append(text)

    t = tray.Tray.__new__(tray.Tray)
    t.controller = _Controller()                  # type: ignore[assignment]
    t.choose("opt:lookup")
    assert written == []
