"""Song days on the Tamil channel: every SONG_EVERY-th day from SONG_START the
channel posts one energetic motivational song (GPT lyrics, Eleven Music,
lyrics synced on screen) instead of the voiced motivational Short.

Pure logic + the video render; tamil_app.daily calls it on Modal.
Scripts are never skipped or repeated: a script is used on every non-song
day, and on a song day whose song failed its quality check (a fallback day,
recorded in the Volume).
"""
import difflib
import json
import os
import re
import subprocess
from datetime import date, timedelta

import songs as S

SONG_START = date(2026, 12, 7)      # first song day (a Monday)
SONG_EVERY = 3                      # every third day
MOOD = "energetic"
MIN_MATCH = 0.85                    # share of the lyrics heard clearly, else retry
TRIES = 2                           # music attempts before falling back to a script
REFILL_WHEN_LEFT = 2                # write new lyrics when this few songs are left
REFILL_COUNT = 5
YT_CATEGORY = "10"                  # Music
HASHTAGS = ["#TamilMotivation", "#தமிழ்", "#MotivationalSong", "#TamilSong",
            "#உங்கள்இலக்கைநோக்கி", "#shorts"]
TAGS = ["tamil motivational song", "tamil song", "motivation song tamil",
        "tamil motivation", "தமிழ் பாடல்", "தன்னம்பிக்கை பாடல்"]
DISCLOSURE = ("🎵 இசையும் குரலும் AI மூலம் உருவாக்கப்பட்டவை (Eleven Music); பாடல் வரிகள் AI "
              "உதவியுடன் எழுதப்பட்டவை.\nMusic and vocals made with AI (Eleven Music); "
              "lyrics written with AI help.")
# Themes for GPT, in order; each becomes one song (never the same theme twice).
THEMES = [
    "rise again after failure", "your time has come", "never give up on your dream",
    "hard work beats luck", "believe in yourself when no one else does",
    "turn pain into power", "one step every day", "fear is just a wall to break",
    "the fire inside you", "be the hero of your own story", "start today, not tomorrow",
    "sweat today, shine tomorrow", "walk alone if you must", "the world will follow you",
    "small sparks become big flames", "stand tall in the storm", "your effort is your weapon",
    "rise before the sun", "a lion never quits", "victory loves preparation",
]


# What the every-third-day slot posts. Songs ran 2026-12-07..19; from STORY_START it is a
# narrated short story over sad music (the song code stays, switched off).
STORY_START = date(2026, 12, 22)


def slot_kind(day: date) -> str:
    return "story" if day >= STORY_START else "song"


def is_song_day(day: date) -> bool:
    return day >= SONG_START and (day - SONG_START).days % SONG_EVERY == 0


def song_days_before(day: date) -> int:
    """Song days from SONG_START up to (not including) `day`."""
    if day <= SONG_START:
        return 0
    return ((day - SONG_START).days - 1) // SONG_EVERY + 1


def script_index(day: date, start: date, fallback_days=()) -> int:
    """Which script (0-based) a script day posts: one per day since `start`,
    minus the song days, plus song days that fell back to a script."""
    extra = sum(1 for d in fallback_days if date.fromisoformat(str(d)) < day)
    return (day - start).days - song_days_before(day) + extra


# The automatic songs start with the two tested songs the user heard
# (song-01 எழுந்து வா was posted by hand), then GPT's songs.
SEED_FILE = "test_songs.json"
SEED_IDS = ("song-02", "song-03")


def seed_bank(songs_dir: str) -> list:
    """The first song bank: the tested songs in SEED_IDS order."""
    tested = {s["id"]: s for s in load_json(os.path.join(songs_dir, SEED_FILE), [])}
    return [dict(tested[i], approved=True) for i in SEED_IDS if i in tested]


def load_bank(path: str, songs_dir: str) -> list:
    """The song bank from the Volume; the very first time, the seed songs."""
    if os.path.exists(path):
        return load_json(path, [])
    return seed_bank(songs_dir)


def next_song(bank: list, posted: list):
    done = set(posted)
    return next((s for s in bank if s["id"] not in done), None)


def songs_left(bank: list, posted: list) -> int:
    done = set(posted)
    return sum(1 for s in bank if s["id"] not in done)


def next_themes(bank: list, count: int = REFILL_COUNT) -> list:
    used = {s.get("meaning") for s in bank}
    fresh = [t for t in THEMES if t not in used]
    if len(fresh) < count:                      # every theme used once: go round again
        fresh += [f"{t} (a new song)" for t in THEMES if f"{t} (a new song)" not in used]
    return fresh[:count]


def metadata(song: dict) -> dict:
    import publish as P  # tamil_motivation: the channel's shared subscribe line
    lyrics = "\n".join(l for sec in song["sections"] for l in sec["lines"]
                       if sec["name"] not in ("Intro Chant", "Pre-Chorus"))
    title = f"{song['title']} 🔥 | Tamil Motivational Song | உங்கள் இலக்கை நோக்கி #shorts"
    description = (f"{song['title']} 🔥\n\n{lyrics}\n\n"
                   "உங்கள் இலக்கை நோக்கி — இன்று ஒரு உற்சாகப் பாடல். பிடித்திருந்தால் Subscribe "
                   "செய்து, பகிருங்கள். 🙏\n\n" f"{P.SUBSCRIBE_LINE}\n\n" f"{DISCLOSURE}\n\n" + " ".join(HASHTAGS))
    return {"title": title[:100], "description": description[:4900],
            "tags": TAGS + [song.get("meaning", "") + " tamil song"]}


# ---- syncing the lyrics to the singing ------------------------------------

def _norm(t: str) -> str:
    return re.sub(r"[^஀-௿]", "", t)


def align(song: dict, words: list, length: float) -> list:
    """[{line, start, end}] for each lyric line, from speech-to-text word
    timings (in order). Lines that can't be found are left out."""
    words = [w for w in words if w.get("type", "word") == "word"]
    sim = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio()  # noqa: E731
    cur, out = 0, []
    for sec in song["sections"]:
        for line in sec["lines"]:
            lw = [_norm(x) for x in line.split() if _norm(x)]
            if not lw:
                continue
            for i in range(cur, len(words)):
                cand = [_norm(w["text"]) for w in words[i:i + len(lw)]]
                if sum(sim(a, b) for a, b in zip(lw, cand)) / len(lw) >= 0.6:
                    j = min(i + len(lw), len(words)) - 1
                    out.append({"line": line, "start": words[i]["start"],
                                "sung_end": words[j]["end"]})
                    cur = i + len(lw)
                    break
    for a, b in zip(out, out[1:] + [None]):
        nxt = b["start"] if b else length - 0.5
        a["end"] = round(min(nxt - 0.15, a.pop("sung_end") + 4.0), 2)
    return out


def section_timing(song: dict, length: float) -> list:
    """Captions from the planned section lengths, when word timings fail:
    each section's lines spread evenly over that section."""
    out, t = [], 0.0
    for sec in song["sections"]:
        lines = [l for l in sec["lines"] if l.strip()]
        step = sec["seconds"] / max(1, len(lines))
        for i, line in enumerate(lines):
            out.append({"line": line, "start": round(t + i * step, 2),
                        "end": round(min(length - 0.5, t + (i + 1) * step - 0.15), 2)})
        t += sec["seconds"]
    return out


# ---- the video -------------------------------------------------------------

W, H = 1080, 1920
FONT_DIR = "/usr/share/fonts/truetype/noto"


def _glow_text(text, size, cy, fill=(255, 255, 255), glow=(255, 120, 30), width=920):
    import mixed_text as MT  # Tamil and English words, each in a font that has them
    from PIL import Image, ImageDraw, ImageFilter
    f = MT.fonts(size)
    rows = MT.wrap(text, f, width)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lh = int(size * 1.45)
    y0 = cy - lh * len(rows) // 2
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    for i, r in enumerate(rows):
        x, y = (W - MT.row_width(r, f)) / 2, y0 + i * lh
        MT.draw_row(hd, r, f, x, y, fill=glow + (255,), stroke_width=10, stroke_fill=glow + (255,))
        MT.draw_row(d, r, f, x + 4, y + 5, fill=(0, 0, 0, 170))
    out = Image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(18)), img)
    d = ImageDraw.Draw(out)
    for i, r in enumerate(rows):
        MT.draw_row(d, r, f, (W - MT.row_width(r, f)) / 2, y0 + i * lh, fill=fill + (255,),
                    stroke_width=3, stroke_fill=(60, 20, 0, 255))
    return out


def _logo_layer():
    """A transparent frame-size layer with the channel's logo mark in place."""
    import logo as LG
    from PIL import Image
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.alpha_composite(LG.image(), LG.position(W))
    return layer


TITLE_Y = 520          # centre of the song title: below the channel's logo mark
CARD_SECONDS = 5.0     # the subscribe card shows for the last 5 seconds of a song


def _subscribe_card():
    """The closing card: the Tamil subscribe sentence (glowing) and a red SUBSCRIBE button."""
    import publish as P
    from PIL import Image, ImageDraw
    img = _glow_text(P.SUBSCRIBE_TEXT, 52, 1290, glow=(255, 150, 60), width=980)
    d = ImageDraw.Draw(img)
    pw, ph, py = 520, 130, 1510
    d.rounded_rectangle([(W - pw) // 2, py, (W + pw) // 2, py + ph], radius=ph // 2, fill=(225, 35, 45, 255))
    import mixed_text as MT
    font = MT.fonts(56)[1]
    d.text(((W - d.textlength("SUBSCRIBE", font=font)) / 2, py + 30), "SUBSCRIBE", font=font,
           fill=(255, 255, 255, 255))
    return img


def render(audio: str, lines: list, title: str, out: str, workdir: str, seed: int,
           scripts_dir: str, length: float) -> None:
    """Rising-ember background (our make_animated_video, 'fire') + the title,
    the channel name and each lyric line glowing in while it is sung."""
    from PIL import Image
    blank = os.path.join(workdir, "blank.png")
    Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(blank)
    bg = os.path.join(workdir, "bg.mp4")
    subprocess.run(["python", os.path.join(scripts_dir, "make_animated_video.py"), "--audio", audio,
                    "--duration-seconds", f"{length:.2f}", "--width", str(W), "--height", str(H),
                    "--color", "ff6a1a", "--icon", blank, "--topic", "fire", "--seed", str(seed),
                    "--variant", str(seed % 7), "--out", bg], check=True)
    static = Image.alpha_composite(_glow_text(title, 120, TITLE_Y, fill=(255, 214, 120)),
                                   _glow_text("உங்கள் இலக்கை நோக்கி", 46, 1700, glow=(0, 0, 0)))
    static = Image.alpha_composite(static, _logo_layer())
    static.save(os.path.join(workdir, "static.png"))
    t = f"{length + 0.1:.2f}"
    inputs = ["-i", bg, "-loop", "1", "-t", t, "-i", os.path.join(workdir, "static.png")]
    filters = ["[0:v][1:v]overlay=0:0[v0]"]
    for k, o in enumerate(lines):
        png = os.path.join(workdir, f"line{k:02d}.png")
        _glow_text(o["line"], 84, 980).save(png)
        inputs += ["-loop", "1", "-t", t, "-i", png]
        s, e = max(0.0, o["start"] - 0.1), o["end"]
        filters.append(f"[{k + 2}:v]format=rgba,fade=t=in:st={s:.2f}:d=0.25:alpha=1,"
                       f"fade=t=out:st={max(s, e - 0.25):.2f}:d=0.25:alpha=1[l{k}]")
        filters.append(f"[v{k}][l{k}]overlay=0:0:enable='between(t,{s:.2f},{e:.2f})'[v{k + 1}]")
    card = os.path.join(workdir, "subscribe.png")
    _subscribe_card().save(card)
    inputs += ["-loop", "1", "-t", t, "-i", card]
    c = len(lines) + 2
    start = max(0.0, length - CARD_SECONDS)
    filters.append(f"[{c}:v]format=rgba,fade=t=in:st={start:.2f}:d=0.5:alpha=1[card]")
    filters.append(f"[v{len(lines)}][card]overlay=0:0:enable='gte(t,{start:.2f})'[vend]")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y"] + inputs +
                   ["-filter_complex", ";".join(filters), "-map", "[vend]", "-map", "0:a",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
                    "-r", "30", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out],
                   check=True)


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return default


def save_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def song_days(start: date, days: int) -> list:
    return [start + timedelta(d) for d in range(days) if is_song_day(start + timedelta(d))]
