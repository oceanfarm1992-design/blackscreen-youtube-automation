#!/usr/bin/env python3
"""
The picture bank: every scheduled upload's AI picture, made ahead of time in
one monthly GPU batch (FLUX.1 [schnell] -- modal_app.py make_picture_bank)
and stored in the Modal Volume "blackscreen-pictures" (read-only at
$PICTURE_BANK in production):

    <channel folder>/<YYYY-MM-DD>_<long|short>.png        the picture (1920x1080 / 1080x1920)
    <channel folder>/<YYYY-MM-DD>_<long|short>_depth.png  its depth map
    <channel folder>/<YYYY-MM-DD>_<long|short>.json       prompt, seed, model, fingerprint

The schedule is fixed (channel_kit), so the batch knows every upload's theme
weeks ahead. Each picture gets its own prompt -- the theme plus a view, time,
weather, light and colour mood chosen from the upload's number, so a theme
doesn't repeat a look for months -- and passes a quality check (not too dark,
washed out, flat or blurry) and a uniqueness check (its fingerprint must
differ clearly from every earlier picture of the channel). Each picture is
used by exactly one upload. A missing picture just means that upload makes
its own on the spot (imagee_client).

Nothing here talks to Modal or a GPU.
"""
import json
import os
import re
from datetime import timedelta

import numpy as np

BANK_ENV = "PICTURE_BANK"
MODEL_ID = "black-forest-labs/FLUX.1-schnell"
MODEL_LABEL = "FLUX.1 [schnell]"
SIZES = {"long": (1920, 1080), "short": (1080, 1920)}
# Drawn bigger, then centre-cropped: FLUX puts stray signature/watermark marks
# at the very edges, and the crop cuts them away (multiples of 16 for FLUX).
GEN_SIZES = {"long": (2048, 1152), "short": (1152, 2048)}
MIN_HAMMING = 12      # fingerprints closer than this (of 64 bits) count as a repeat
MAX_ATTEMPTS = 4      # new seeds tried before keeping the best candidate
# Pictures per upload: a Short is a montage of 4 scenes (make_animated_video
# --montage); a long video keeps one calm picture. Part 1 is <day>_<fmt>.png,
# parts 2+ are <day>_<fmt>_p<N>.png.
PARTS = {"short": 4, "long": 1}

VIEWS = ("a wide, sweeping landscape view", "a cozy interior looking out of a window",
         "a quiet close-up scene with soft depth of field", "a view from a hilltop at a distance",
         "a calm view across water", "a sheltered spot under a roof or canopy",
         "a high, peaceful vantage point", "a winding path leading into the distance")
TIMES = ("deep night", "blue hour just after sunset", "late dusk", "moonlit midnight",
         "the hour before dawn", "a dim, overcast evening")
WEATHER = ("light rain", "drifting mist", "a clear, starry sky", "softly falling snow",
           "gentle fog", "the calm after rain, with wet reflections", "a still, windless air")
LIGHTS = ("warm candlelight", "pale silver moonlight", "a glowing lantern", "faint aurora light",
          "distant warm windows", "soft bioluminescent glow", "embers of a dying fire")
PALETTES = ("deep blues and soft silver", "warm amber and dark brown", "muted teal and slate",
            "violet and dusky rose", "emerald and charcoal", "indigo and pale gold")
STYLE = ("cinematic, highly detailed, atmospheric, soft focus falloff, peaceful and calm, "
         "empty of people, without any text, letters or watermark")


def root(env=None):
    env = os.environ if env is None else env
    path = env.get(BANK_ENV, "").strip()
    return path if path and os.path.isdir(path) else None


def stem(bank, slug, day, fmt, part=1):
    suffix = "" if part <= 1 else f"_p{part}"
    return os.path.join(bank, slug, f"{day.isoformat()}_{fmt}{suffix}")


def lookup_parts(bank, slug, day, fmt):
    """[(picture, depth or None)] for the upload's montage parts 2.. that exist."""
    found = []
    for part in range(2, PARTS.get(fmt, 1) + 1):
        hit = lookup(bank, slug, day, fmt, part)
        if hit and not hit[2].get("problems"):  # skip a part kept despite e.g. "too dark"
            found.append(hit[:2])
    return found


def prompt_number(volume, part):
    """Prompt variety index: part 1 keeps the Vol. number; the other montage
    parts step through view/time/weather/light/palette in other places."""
    return int(volume) if part <= 1 else int(volume) * 5 + part * 3


def lookup(bank, slug, day, fmt, part=1):
    """(picture, depth or None, meta dict) for that upload, or None."""
    if not bank:
        return None
    base = stem(bank, slug, day, fmt, part)
    if not os.path.isfile(base + ".png"):
        return None
    meta = {}
    if os.path.isfile(base + ".json"):
        with open(base + ".json", encoding="utf-8") as f:
            meta = json.load(f)
    depth = base + "_depth.png"
    return base + ".png", (depth if os.path.isfile(depth) else None), meta


# Words that aren't a place or thing -- or that make FLUX draw people
# ("relaxing" gave a pair of legs, "romantic love" a couple).
_NOT_A_SCENE = re.compile(r"\d|\bhz\b|\bmusic\b|frequenc|solfeggio|binaural|chakra|\bom\b|"
                          r"\btones?\b|\bbeats?\b|brainwave|\b(delta|theta|alpha|gamma)\b|"
                          r"\bsleep(s|ing)?\b|meditat|heal|relax|\blove\b|romantic|focus|spirit|"
                          r"awaken|"
                          r"intuition|dream|calm\b|\bbody\b|\beyes?\b|\bthird\b|\bdeep\b|"
                          r"\bcrown\b|indian|\bdrones?\b", re.I)  # "Void Drones" drew a quadcopter
PERSON_MODEL = "PekingU/rtdetr_r50vd"  # RT-DETR, Apache-2.0: rejects pictures with people
PERSON_MIN_SCORE = 0.5
PERSON_MIN_AREA = 0.003  # share of the picture; ignores specks far away


_EDGE_WORDS = {"with", "at", "of", "and", "the", "for", "in", "to", "a"}


def scene_subject(theme):
    """The theme name as a lowercase scene, minus words that aren't a place or
    thing: "Candlelit Study" -> "candlelit study", "Waterfall Music" ->
    "waterfall", "Overpass at 3AM" -> "overpass"; None when nothing is left
    ("528 Hz Sleep Music")."""
    words = [w for w in theme["name"].replace("&", "and").split()
             if re.search(r"[A-Za-z]", w) and not re.search(r"\d", w)
             and not _NOT_A_SCENE.search(w)]
    while words and words[0].lower() in _EDGE_WORDS:
        words.pop(0)
    while words and words[-1].lower() in _EDGE_WORDS:
        words.pop()
    subject = " ".join(words).lower()
    return subject if len(subject) >= 4 else None


def people_found(detections, size):
    """Scores of the people an object detector (PERSON_MODEL, transformers
    'object-detection' pipeline output) found in a picture of `size` (w, h)."""
    w, h = size
    found = []
    for d in detections or []:
        if str(d.get("label", "")).lower() != "person" or d.get("score", 0) < PERSON_MIN_SCORE:
            continue
        b = d.get("box", {})
        area = max(0, b.get("xmax", 0) - b.get("xmin", 0)) * max(0, b.get("ymax", 0) - b.get("ymin", 0))
        if area >= PERSON_MIN_AREA * w * h:
            found.append(round(float(d["score"]), 2))
    return found


def text_found(rgb, min_conf=60):
    """Readable words in the picture (FLUX sometimes writes the prompt in):
    Tesseract OCR on a contrast-boosted grey copy, words of 3+ letters/digits
    at >= min_conf. [] when Tesseract isn't installed (only the picture-bank
    image has it)."""
    try:
        import pytesseract
        from PIL import Image, ImageOps
    except ImportError:  # no OCR available: skip the check
        return []
    img = ImageOps.autocontrast(Image.fromarray(rgb).convert("L"), cutoff=1)
    w, h = img.size
    band = max(16, h // 10)
    # The whole picture, plus its top and bottom strips enlarged 3x -- small
    # corner signatures are where FLUX's stray text usually sits.
    views = [img] + [s.resize((s.width * 3, s.height * 3), Image.LANCZOS)
                     for s in (img.crop((0, 0, w, band)), img.crop((0, h - band, w, h)))]
    words = []
    for view in views:
        try:
            data = pytesseract.image_to_data(view, output_type=pytesseract.Output.DICT)
        except Exception:  # noqa: BLE001 -- OCR failure: treat as no text
            continue
        for word, conf in zip(data.get("text", []), data.get("conf", [])):
            clean = re.sub(r"[^A-Za-z0-9]", "", word or "")
            try:
                sure = float(conf) >= min_conf
            except (TypeError, ValueError):
                sure = False
            if len(clean) >= 3 and sure:
                words.append(clean)
    return words


def _pick(options, number, salt):
    return options[(int(number) + salt) % len(options)]


def prompt_for(theme, topic_scene, number, salt):
    """The upload's own prompt. `number` is its Vol. (consecutive uploads of a
    theme differ by 1, so every attribute changes between them); `salt` (per
    theme/format) shifts the lists so themes don't move in lock-step. With
    8/6/7/7/6 options a full combination recurs only every 168 uploads.

    The theme's description is deliberately left out: it describes the SOUND
    ("fingerpicked acoustic guitar...") and made FLUX paint hands holding
    instruments. The name goes in lowercase as a scene ("greenhouse ruins") --
    a capitalised title, above all one with numbers ("528 Hz ..."), is what
    FLUX writes into the picture as text."""
    subject = scene_subject(theme)
    parts = [
        f"a peaceful scene of {subject}" if subject else "a peaceful scene",
        _pick(VIEWS, number, salt), _pick(TIMES, number, salt + 1),
        _pick(WEATHER, number, salt + 2), _pick(LIGHTS, number, salt + 3),
        f"a palette of {_pick(PALETTES, number, salt + 4)}", topic_scene, STYLE,
    ]
    return ", ".join(p for p in parts if p)


def upcoming(channels, start, days):
    """Every scheduled upload in [start, start+days): dicts with slug, day,
    fmt, theme, volume, topic. `channels` = {slug: themes module}."""
    import channel_kit as K
    jobs = []
    for i in range(days):
        d = start + timedelta(days=i)
        for slug, T in channels.items():
            for slot in (0, 1):
                pick = K.scheduled_slot(T, d, slot)
                if pick is None:
                    continue
                theme, fmt, vol = pick
                for part in range(1, PARTS.get(fmt, 1) + 1):
                    jobs.append({"slug": slug, "day": d, "fmt": fmt, "theme": theme,
                                 "volume": vol, "topic": T.topic_for(theme["key"]),
                                 "part": part})
    return jobs


def fingerprint(rgb):
    """64-bit difference hash of an HxWx3 uint8 picture (for near-duplicates)."""
    from PIL import Image
    g = Image.fromarray(rgb).convert("L").resize((9, 8), Image.BILINEAR)
    a = np.asarray(g, dtype=np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a, b):
    return bin(int(a) ^ int(b)).count("1")


def too_similar(fp, others, limit=MIN_HAMMING):
    return any(hamming(fp, o) < limit for o in others)


def quality_problems(rgb):
    """Reasons a picture is unusable ([] = fine): too dark / washed out /
    flat / blurry, judged on a 512px grey copy."""
    from PIL import Image
    g = np.asarray(Image.fromarray(rgb).convert("L").resize((512, 512 * rgb.shape[0] // rgb.shape[1])),
                   dtype=np.float32) / 255.0
    problems = []
    if g.mean() < 0.04:
        problems.append(f"too dark (mean {g.mean():.3f})")
    if g.mean() > 0.80:
        problems.append(f"washed out (mean {g.mean():.3f})")
    if g.std() < 0.035:
        problems.append(f"flat (contrast {g.std():.3f})")
    lap = (g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:])
    if lap.var() < 2e-5:
        problems.append(f"blurry (detail {lap.var():.2e})")
    return problems


def center_crop(img, size):
    """PIL image cropped (centred) to exactly `size` = (w, h)."""
    w, h = size
    left = (img.width - w) // 2
    top = (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))
