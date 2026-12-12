"""
tray_icon.py — the tray's icon by state (#254): the disc of spinema-assets in
colour while Spinema runs, grey when it is stopped, and a dot for the disc in
the drive (yellow while it is read, green ready, red on an error), and an "!"
badge when the options changed and Spinema needs a restart (#275). One image to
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
ORANGE = (245, 140, 30)
MARK = (16, 10, 28)              # the "!" and the outlines
BADGE = 0.45                     # the "!" badge's size, a share of the icon's


def load() -> Any:  # noqa: ANN401  a PIL image
    image: Any = importlib.import_module("PIL.Image")
    return image.open(ICON).convert("RGBA")


def render(base: Any, state: IconState, pending: bool = False) -> Any:  # noqa: ANN401  PIL images
    """A new image; base is left as it is. pending: the "!" badge, top left."""
    ops: Any = importlib.import_module("PIL.ImageOps")
    draw_module: Any = importlib.import_module("PIL.ImageDraw")
    image = base.copy()
    size = image.size[0]
    outline = max(1, size // 32)
    if state == "stopped":
        image = ops.grayscale(image).convert("RGBA")
        image.putalpha(base.getchannel("A"))
    color = DOTS.get(state)
    if color is not None:
        d = round(size * DOT)
        box = (size - d, size - d, size - 1, size - 1)
        draw_module.Draw(image).ellipse(box, fill=color, outline=MARK, width=outline)
    if pending:
        _badge(draw_module.Draw(image), size, outline)
    return image


def _badge(draw: Any, size: int, outline: int) -> None:  # noqa: ANN401  a PIL ImageDraw
    """An orange disc with a "!" drawn as shapes: no font, the same everywhere."""
    d = round(size * BADGE)
    draw.ellipse((0, 0, d - 1, d - 1), fill=ORANGE, outline=MARK, width=outline)
    half = max(1, round(d * 0.09))
    middle = d // 2
    draw.rectangle((middle - half, round(d * 0.2), middle + half, round(d * 0.6)), fill=MARK)
    draw.ellipse((middle - half, round(d * 0.7), middle + half, round(d * 0.7) + 2 * half),
                 fill=MARK)
