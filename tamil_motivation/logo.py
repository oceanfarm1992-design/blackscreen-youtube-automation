"""The channel's logo as a small on-screen mark ("digital mark") in every
Tamil video, Shorts and songs: top-right, below the phone's status bar and
clear of the player buttons. logo.png is the circular logo cut out of the
owner's artwork (transparent outside the ring)."""
import os

from PIL import Image

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
SIZE = 170          # px on the 1080-wide frame
OPACITY = 0.92
MARGIN_X, Y = 44, 232


def image(size: int = SIZE, opacity: float = OPACITY) -> Image.Image:
    """The logo as RGBA at `size`, its alpha scaled by `opacity`."""
    im = Image.open(PATH).convert("RGBA").resize((size, size), Image.LANCZOS)
    r, g, b, a = im.split()
    return Image.merge("RGBA", (r, g, b, a.point(lambda v: int(v * opacity))))


def position(frame_width: int, size: int = SIZE) -> tuple:
    """Top-left corner of the mark on a frame `frame_width` wide."""
    return frame_width - MARGIN_X - size, Y
