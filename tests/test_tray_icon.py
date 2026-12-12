"""The tray icon by state (#254): the disc in colour, grey when Spinema is
stopped, a dot for the disc in the drive."""
from pathlib import Path
from typing import Any

import pytest

Image: Any = pytest.importorskip("PIL.Image")

import tray_icon  # noqa: E402  only with Pillow

ICON = Path(__file__).parent.parent / "icons" / "spinema.png"


def _base() -> Any:  # noqa: ANN401  a PIL image
    return Image.open(ICON).convert("RGBA")


def _dot_pixel(image: Any) -> tuple[int, int, int, int]:  # noqa: ANN401
    size = image.size[0]
    return image.getpixel((round(size * 0.8), round(size * 0.8)))


def test_the_icon_is_shipped() -> None:
    assert ICON.exists()
    assert ICON.with_suffix(".ico").exists()


def test_running_without_a_disc_is_the_plain_icon() -> None:
    assert tray_icon.render(_base(), "idle").tobytes() == _base().tobytes()


def test_stopped_is_grey() -> None:
    image = tray_icon.render(_base(), "stopped")
    raw = image.tobytes()
    opaque = [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4) if raw[i + 3] == 255]
    assert opaque
    assert all(r == g == b for r, g, b, _a in opaque)
    # the transparent parts stay transparent
    assert image.getchannel("A").tobytes() == _base().getchannel("A").tobytes()


@pytest.mark.parametrize(("state", "color"), [("busy", tray_icon.YELLOW),
                                              ("ready", tray_icon.GREEN),
                                              ("error", tray_icon.RED)])
def test_a_dot_for_the_disc(state: str, color: tuple[int, int, int]) -> None:
    assert _dot_pixel(tray_icon.render(_base(), state))[:3] == color  # pyright: ignore[reportArgumentType]


def test_the_base_is_not_changed() -> None:
    base = _base()
    before = base.tobytes()
    tray_icon.render(base, "ready")
    tray_icon.render(base, "stopped")
    assert base.tobytes() == before


def test_a_mark_when_a_restart_is_needed() -> None:
    """#275: the options changed, the running Spinema does not have them yet: an
    orange "!" as tall as the icon, on its left, over any state."""
    size = _base().size[0]
    x = round(size * tray_icon.MARK_WIDTH / 2)
    bar, dot = (x, round(size * 0.3)), (x, size - round(size * tray_icon.MARK_WIDTH / 2))
    for state in ("idle", "ready", "stopped"):
        image = tray_icon.render(_base(), state, pending=True)  # pyright: ignore[reportArgumentType]
        assert image.getpixel(bar)[:3] == tray_icon.ORANGE
        assert image.getpixel(dot)[:3] == tray_icon.ORANGE
    # the disc's dot is still there
    assert _dot_pixel(tray_icon.render(_base(), "ready", pending=True))[:3] == tray_icon.GREEN
    assert tray_icon.render(_base(), "idle", pending=False).tobytes() == _base().tobytes()
