"""Tamil + English on one line. Noto Sans Tamil has no Latin letters (they draw
as empty boxes), so each word is drawn with the right font: Tamil words with
Noto Sans Tamil, words with Latin letters or digits ("Subscribe") with Noto
Sans -- both from apt fonts-noto-core. Used for the closing subscribe cards."""
import glob
import re

from PIL import ImageFont

_LATIN = re.compile(r"[A-Za-z0-9]")


def _find(name: str) -> str:
    hits = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
    if not hits:
        raise FileNotFoundError(f"{name} not found: install fonts-noto-core")
    return hits[0]


def fonts(size: int, bold: bool = True) -> tuple:
    """(tamil_font, latin_font) at `size`."""
    tag = "Bold" if bold else "Regular"
    kw = dict(layout_engine=ImageFont.Layout.RAQM)
    return (ImageFont.truetype(_find(f"NotoSansTamil-{tag}.ttf"), size, **kw),
            ImageFont.truetype(_find(f"NotoSans-{tag}.ttf"), size, **kw))


def font_for(word: str, f: tuple):
    return f[1] if _LATIN.search(word) else f[0]


def row_width(words: list, f: tuple) -> float:
    space = f[0].getlength(" ")
    return sum(font_for(w, f).getlength(w) for w in words) + space * max(len(words) - 1, 0)


def wrap(text: str, f: tuple, max_width: int) -> list:
    """Rows (lists of words) no wider than max_width (a single long word stays whole)."""
    rows, row = [], []
    for word in text.split():
        if row and row_width(row + [word], f) > max_width:
            rows.append(row)
            row = [word]
        else:
            row.append(word)
    return rows + [row] if row else rows


def draw_row(draw, words: list, f: tuple, x: float, y: float, **kw) -> None:
    """Draw the row's words left to right from x (kw: fill, stroke_width, ...)."""
    space = f[0].getlength(" ")
    for w in words:
        font = font_for(w, f)
        draw.text((x, y), w, font=font, **kw)
        x += font.getlength(w) + space
