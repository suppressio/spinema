"""
tray_icon.py — the tray's icon by state (#254): the disc of spinema-assets in
colour while Spinema runs, grey when it is stopped, and a dot for the disc in
the drive (yellow while it is read, green ready, red on an error). One image to
keep in step with the loader; the states are drawn here, at run time.

Pillow has no type information: its images are Any.
"""
import importlib
from pathlib import Path
from typing import Any

from tray_model import IconState

ICON = Path(__file__).resolve().parent.parent / "icons" / "spinema.png"

YELLOW = (240, 190, 40)
GREEN = (60, 200, 90)
RED = (220, 60, 60)
DOTS: dict[IconState, tuple[int, int, int]] = {"busy": YELLOW, "ready": GREEN, "error": RED}
DOT = 0.38                       # the dot's size, a share of the icon's


def load() -> Any:  # noqa: ANN401  a PIL image
    image: Any = importlib.import_module("PIL.Image")
    return image.open(ICON).convert("RGBA")


def render(base: Any, state: IconState) -> Any:  # noqa: ANN401  PIL images
    """A new image; base is left as it is."""
    ops: Any = importlib.import_module("PIL.ImageOps")
    draw_module: Any = importlib.import_module("PIL.ImageDraw")
    image = base.copy()
    if state == "stopped":
        grey = ops.grayscale(image).convert("RGBA")
        grey.putalpha(image.getchannel("A"))
        return grey
    color = DOTS.get(state)
    if color is not None:
        size = image.size[0]
        d = round(size * DOT)
        box = (size - d, size - d, size - 1, size - 1)
        outline = max(1, size // 32)
        draw_module.Draw(image).ellipse(box, fill=color, outline=(16, 10, 28), width=outline)
    return image
