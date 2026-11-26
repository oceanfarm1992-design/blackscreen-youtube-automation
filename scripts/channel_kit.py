#!/usr/bin/env python3
"""
Shared pipeline for the animated channels: Aether & Ash, Sanctuary of Sci,
Hearth & Quill, The Static Horizon, Aether Resonance, Moss & Manor.

Each channel folder holds only its DATA -- themes.py (rotation, SEO copy,
colors, topics, HOW_TO) and make_thumbnails.py (thumbnail style) -- plus
thin entry points (produce.py, make_metadata.py, publish_queue.py) that hand
their themes module to the functions here. Rendering, metadata, QC and
upload logic live once, in this file, so a fix reaches all six channels.

A channel's asset folder (assets/<folder>/) and refresh-token secret
(<FOLDER>_YT_REFRESH_TOKEN) are derived from its folder name, e.g. hearth/ ->
assets/hearth/, HEARTH_YT_REFRESH_TOKEN. Every channel shares the app's ONE
OAuth client (YT_CLIENT_ID / YT_CLIENT_SECRET): one Cloud project per API client.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import zlib
from datetime import date, timedelta

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPTS)

SHORT_SECONDS = 59
CATEGORY_MUSIC = "10"

# Hours-long features, for channels whose themes.py sets LONG_HOURS_CYCLE
# (only phone-verified channels: unverified ones can't upload over 15 min).
# A fresh, seamlessly loopable LONG_SEGMENT_SECONDS of animation and a
# LONG_AUDIO_LOOP_SECONDS seamless audio loop are rendered per video, then
# looped out to the full length.
LONG_SEGMENT_SECONDS = 3600
LONG_AUDIO_LOOP_SECONDS = 900
# Long videos with AI scenes: this many FLUX pictures of the same place, each
# turned into 3 shots by our own code (make_animated_video.py story mode).
STORY_IMAGES = 4
# Stop composing new pieces of a long video's ACE-Step suite after this long,
# so the render and upload still fit the workflow's time limit.
ACE_SUITE_DEADLINE_MINUTES = 100
# YouTube counts the combined length of all tags against a 500-char cap (and
# adds quotes around multi-word tags). Pack to a safe 480.
TAG_CHAR_LIMIT = 480


def render_seed(T, seed):
    """The seed a channel actually renders with: the schedule's seed mixed
    with the channel's name. Every channel uses the same date-based seeds, so
    without this two channels sharing a music preset (e.g. 'sleeping') would
    render byte-identical audio on the same day. Deterministic, 56-bit."""
    import hashlib
    h = hashlib.sha256(f"{T.BRAND_NAME}|{int(seed)}".encode()).digest()
    return int.from_bytes(h[:7], "big")


def utf8_stdout():
    """Windows consoles default to cp1252 and choke on emoji in titles."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class Channel:
    """Paths and names derived from a channel's themes module location."""

    def __init__(self, T):
        self.T = T
        self.dir = os.path.dirname(os.path.abspath(T.__file__))
        self.slug = os.path.basename(self.dir)
        self.brand = os.path.join(ROOT, "assets", self.slug, "branding")
        self.thumbs_gen = os.path.join(ROOT, "assets", self.slug, "thumbnails", "gen")
        self.secret_prefix = f"{self.slug.upper()}_YT"

    def script(self, name):
        return os.path.join(self.dir, name)


# --------------------------------------------------------------------------- #
# Metadata

def pack_tags(T, theme, fmt):
    """Theme-specific tags first, then the shared niche pool, deduped, filled
    up to the tag-character budget."""
    pool = list(theme["tags"]) + T.GLOBAL_TAGS
    if fmt == "short":
        pool = ["shorts", "short video"] + pool
    tags, seen, used = [], set(), 0
    for t in pool:
        t = t.strip()
        key = t.lower()
        if not t or key in seen:
            continue
        cost = len(t) + (2 if " " in t else 0) + 1  # quotes for phrases + comma
        if used + cost > TAG_CHAR_LIMIT:
            continue
        tags.append(t)
        seen.add(key)
        used += cost
    return tags


def with_volume(title, volume):
    """Add 'Vol. N' just before the title's emoji ('Creek Hollow Vol. 3 🏞️ ...'),
    so every repeat of a theme gets a distinct title instead of a duplicate."""
    if not volume:
        return title
    tag = f" Vol. {volume}"
    for i, ch in enumerate(title):
        if i and title[i - 1] == " " and ord(ch) > 0x2500:  # first emoji/symbol
            return title[:i - 1] + tag + title[i - 1:]
    if title.endswith(" #shorts"):
        return title[:-len(" #shorts")] + tag + " #shorts"
    return title + tag


def fit_title(title, limit=100):
    """YouTube hard-caps titles at 100 chars. Trim the trailing descriptor at a
    word boundary, keeping a Short's closing '#shorts'."""
    if len(title) <= limit:
        return title
    tail = " #shorts" if title.endswith(" #shorts") else ""
    head = title[:len(title) - len(tail)]
    room = limit - len(tail)
    cut = head[:room]
    if head[room] != " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" |-&,") + tail


def ai_music_line(layers=""):
    """The description's music line for an ACE-Step upload, naming the parts
    our own Python code made (e.g. "nature ambience and exact frequency tones")."""
    base = ("\U0001F3B5 The music in this video was made with ACE-Step 1.5, an open-source "
            "AI music model")
    if layers:
        return base + (f", combined with {layers} generated by our own Python audio code "
                       "— the blend is unique to this upload.")
    return base + ", arranged and mastered by our own Python pipeline — unique to this upload."


def footer(T, ai_music=None):
    """The channel footer. For an ACE-Step upload (ai_music = the layers our
    code added, possibly ""), its music line is replaced by an honest
    disclosure -- the claim must stay true for every single upload."""
    text = T.DESCRIPTION_FOOTER.format(brand=T.BRAND_NAME, tagline=T.BRAND_TAGLINE)
    if ai_music is None or ai_music is False:
        return text
    line = ai_music_line("" if ai_music is True else ai_music)
    out, n = re.subn(r"\U0001F3B5[^\n]*(\n(?!\n)[^\n]*)*", lambda m: line, text, count=1)
    return out if n else text + "\n" + line


def build_metadata(T, theme, fmt, volume=None, hours=None, ai_music=None):
    title = theme["short_title"] if fmt == "short" else theme["long_title"]
    if fmt == "long" and hours:
        title = title.replace("14 Minute", f"{hours} Hours")
    title = fit_title(with_volume(title, volume))

    name = f"{theme['name']} (Vol. {volume})" if volume else theme["name"]
    if fmt == "short":
        lead, visual_line = name, ""
    elif hours:
        lead = f"{hours} Hours of {name}"
        # The hour of animation repeats, so don't claim "never a loop" here.
        visual_line = " Paired with a slow, generative ambient animation, rendered fresh for this video."
    else:
        lead = f"{T.FEATURE_SECONDS // 60} Minutes of {name}"
        visual_line = (" Paired with a slow, generative ambient animation — unique every "
                       "time, never a static loop.")
    hashtags = " ".join("#" + t.replace(" ", "") for t in theme["tags"][:3])
    if fmt == "short":
        hashtags += " #shorts"
    description = (
        f"{lead}.{visual_line}\n\n"
        f"{theme['description']}\n\n"
        f"\U0001F3A7 How to use: play at a low, comfortable volume to {T.HOW_TO}.\n\n"
        f"Perfect for {T.PERFECT_FOR}.\n\n"
        f"{hashtags}"
        + footer(T, ai_music)
    )
    return {
        "theme": theme["key"],
        "format": fmt,
        "title": title,
        "description": description,
        "tags": pack_tags(T, theme, fmt),
        "categoryId": CATEGORY_MUSIC,
        "privacyStatus": "public",  # informational; publish_queue --privacy decides
    }


def metadata_main(T):
    utf8_stdout()
    p = argparse.ArgumentParser(description=f"Build SEO metadata for a {T.BRAND_NAME} video.")
    p.add_argument("--theme", default="auto", help="theme key or 'auto' for date rotation")
    p.add_argument("--format", required=True, choices=["short", "long"])
    p.add_argument("--volume", type=int, default=None,
                   help="repeat number of this theme; adds 'Vol. N' to the title")
    p.add_argument("--hours", type=int, default=None, help="hours-long feature length")
    p.add_argument("--ai-music", action="store_true",
                   help="the music was made with ACE-Step: disclose it in the description")
    p.add_argument("--ai-layers", default="",
                   help="what our own code added to the AI music, for the disclosure")
    p.add_argument("--ai-visual", action="store_true",
                   help="the video's scene image was AI-generated: flag synthetic media")
    p.add_argument("--out", default="metadata.json")
    args = p.parse_args()

    ai = args.ai_layers if args.ai_music else None
    meta = build_metadata(T, T.resolve_theme(args.theme), args.format, args.volume, args.hours,
                          ai_music=ai)
    meta["containsSyntheticMedia"] = bool(args.ai_music or args.ai_visual)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"Wrote {args.out}")
    print(f"  theme : {meta['theme']} ({args.format})")
    print(f"  title : {meta['title']}")
    print(f"  tags  : {len(meta['tags'])} tags")


# --------------------------------------------------------------------------- #
# Production

def run(cmd):
    print("+", " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True)


def volume_for(T, d, count, pos):
    """Legacy (pre-RULES_START) rotation: 1-based count of how many times this
    rotation position's theme had come up since ANCHOR."""
    return max(1, ((d - T.ANCHOR).days * count + pos) // len(T.THEMES) + 1)


# --------------------------------------------------------------------------- #
# Publishing cadence (all channels, from RULES_START):
#   * one Short EVERY day, cycling through every theme in order
#   * one feature EVERY FEATURE_EVERY_DAYS days, cycling through every theme
#     on its own counter (so every theme gets both formats)
# Feature days are staggered per channel (FEATURE_DAY_OFFSET in themes.py) so
# the channels don't all post long videos on the same day. Volume numbers
# continue above anything the earlier one-feature-a-day rotation used, so a
# new title can never repeat an old one.

RULES_START = date(2026, 11, 1)
FEATURE_EVERY_DAYS = 4


def _rules_day(d):
    return (d - RULES_START).days


def _every(T):
    return getattr(T, "FEATURE_EVERY_DAYS", FEATURE_EVERY_DAYS)


def _offset(T):
    return getattr(T, "FEATURE_DAY_OFFSET", 0) % _every(T)


def _volume_base(T):
    """Highest volume the legacy daily rotation issued, through RULES_START."""
    days = (RULES_START - T.ANCHOR).days
    return max(0, (days * T.DAILY_COUNT + T.DAILY_COUNT - 1) // len(T.THEMES) + 1)


# --------------------------------------------------------------------------- #
# Weekly cadence (from WEEKLY_START): less volume while the channels go through
# YouTube's monetization review, which looks for mass-produced uploads.
#   * one feature a week per channel, on its own weekday (WEEK_FEATURE_DAY in
#     themes.py, 0-6 relative to WEEKLY_START): one long video a day overall
#   * three Shorts a week, 2, 4 and 6 days after the feature -- never on it
# Both keep counting from where the old cadence stopped, so volume numbers
# continue and no title can repeat across the handover. Days before
# WEEKLY_START (a late-starting run for an earlier day) keep the old cadence.
WEEKLY_START = date(2026, 11, 16)  # a Monday
SHORT_WEEK_DAYS = (2, 4, 6)        # days after the channel's feature day


def _week_day(T, d):
    """0 = this channel's feature day, 1..6 the days after it."""
    return ((d - WEEKLY_START).days - getattr(T, "WEEK_FEATURE_DAY", 0)) % 7


def _weekly_count(T, d, days):
    """How many days in [WEEKLY_START, d] fall on `days` (week-days)."""
    n = (d - WEEKLY_START).days + 1
    if n <= 0:
        return 0
    full, rest = divmod(n, 7)
    first = _week_day(T, WEEKLY_START)
    return full * len(days) + sum(1 for i in range(rest) if (first + i) % 7 in days)


def is_feature_day(T, d):
    if d >= WEEKLY_START:
        return _week_day(T, d) == 0
    return (_rules_day(d) - _offset(T)) % _every(T) == 0


def is_short_day(T, d):
    return d < WEEKLY_START or _week_day(T, d) in SHORT_WEEK_DAYS


def next_feature_day(T, d):
    while not is_feature_day(T, d):
        d += timedelta(days=1)
    return d


def next_short_day(T, d):
    while not is_short_day(T, d):
        d += timedelta(days=1)
    return d


def _old_feature_number(T, d):
    return (_rules_day(d) - _offset(T)) // _every(T)


def feature_number(T, d):
    """0-based index of the feature due on (or most recently before) day d."""
    if d < WEEKLY_START:
        return _old_feature_number(T, d)
    base = _old_feature_number(T, WEEKLY_START - timedelta(days=1)) + 1
    return base + _weekly_count(T, d, (0,)) - 1


def short_number(T, d):
    """0-based index of the Short due on (or most recently before) day d."""
    if d < WEEKLY_START:
        return _rules_day(d)
    return _rules_day(WEEKLY_START) + _weekly_count(T, d, SHORT_WEEK_DAYS) - 1


def short_at(T, n):
    """The n-th daily Short since RULES_START: (theme, volume)."""
    L = len(T.THEMES)
    return T.THEMES[n % L], _volume_base(T) + n // L + 1


def feature_at(T, k):
    """The k-th feature since RULES_START: (theme, volume)."""
    L = len(T.THEMES)
    return T.THEMES[k % L], _volume_base(T) + k // L + 1


def short_for(T, d):
    return short_at(T, short_number(T, d))


def feature_for(T, d):
    return feature_at(T, feature_number(T, d))


def no_upload_message(T, d, slot):
    if slot == 0:
        rule = ("one feature a week" if d >= WEEKLY_START
                else f"a feature every {_every(T)} days until {WEEKLY_START}")
        return f"No feature on {d}: {rule} (next: {next_feature_day(T, d)}). Nothing to produce."
    return (f"No Short on {d}: three Shorts a week "
            f"(next: {next_short_day(T, d)}). Nothing to produce.")


def scheduled_slot(T, d, slot):
    """(theme, fmt, volume) for scheduled slot 0 (feature) / 1 (Short) on day
    d, or None if slot 0 falls on a non-feature day. Days before RULES_START
    -- a late-starting run for an earlier day -- keep the old daily rotation
    so they can't duplicate a title the new cadence will use."""
    if d < RULES_START:
        selection = T.daily_selection(d, count=T.DAILY_COUNT)
        pos = slot % len(selection)
        fmt = "long" if slot < T.LONGS_PER_DAY else "short"
        return selection[pos], fmt, volume_for(T, d, T.DAILY_COUNT, pos)
    if slot == 0:
        if not is_feature_day(T, d):
            return None
        theme, vol = feature_for(T, d)
        return theme, "long", vol
    if not is_short_day(T, d):
        return None
    theme, vol = short_for(T, d)
    return theme, "short", vol


def ffprobe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nk=1:nw=1", path],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def ffprobe_resolution(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def qc(T, fmt, video_path, target_sec=None):
    dur = ffprobe_duration(video_path)
    res = ffprobe_resolution(video_path)
    problems = []
    if fmt == "short":
        if abs(dur - SHORT_SECONDS) > 1.0:
            problems.append(f"Short duration {dur:.1f}s is not ~{SHORT_SECONDS}s")
        if res != "1080x1920":
            problems.append(f"Short resolution {res} is not 1080x1920 (vertical)")
    else:
        target = target_sec or T.FEATURE_SECONDS
        if abs(dur - target) > max(5.0, 0.003 * target):
            problems.append(f"Feature duration {dur:.1f}s is not ~{target}s")
        if res != "1920x1080":
            problems.append(f"Feature resolution {res} is not 1920x1080")
    return {"duration_sec": round(dur, 2), "resolution": res, "problems": problems}


# Nature bed under the AI music when a theme names none: pitch-free presets
# only (generate_theme_audio.AMBIENCE), chosen by the theme's visual topic.
TOPIC_AMBIENCE = {"water": "ambience_rain", "wind": "wind", "stone": "ambience_drips",
                  "fire": "fireplace", "void": "ambience_air", "neutral": "ambience_air"}

# Nearest note to each wellness carrier, so the AI music is in tune with it.
_NOTES = ("C", "C#", "D", "E flat", "E", "F", "F#", "G", "A flat", "A", "B flat", "B")


def key_root_for(hz):
    import math
    return _NOTES[int(round(12 * math.log2(float(hz) / 261.6256))) % 12]


def acestep_caption(T, theme):
    """What the theme's music should sound like: the channel's hand-written
    caption if it has one, else its style + the theme's own description."""
    explicit = getattr(T, "ACESTEP_CAPTIONS", {}).get(theme["key"])
    if explicit:
        return explicit
    desc = re.split(r"\s[—-]\s|\.\s", theme.get("description", ""))[0].strip()
    style = getattr(T, "ACESTEP_STYLE", "calm ambient")
    return f"{style}, {theme['name']}, {desc[:180]}".strip(", ")


def acestep_ambience(T, theme):
    """Our own nature bed for under the AI music, or None. Frequency-only
    themes (synth 'none') get none: their exact tones are our layer."""
    explicit = getattr(T, "ACESTEP_AMBIENCE", {})
    if theme["key"] in explicit:
        return explicit[theme["key"]]
    if theme["synth"] == "none":
        return None
    import generate_theme_audio as G
    if theme["synth"] in G.AMBIENCE:
        return theme["synth"]
    if hasattr(T, "ACESTEP_BED_DEFAULT"):  # e.g. space: no wind, rain or fire
        return T.ACESTEP_BED_DEFAULT
    return TOPIC_AMBIENCE.get(T.topic_for(theme["key"]), "ambience_air")


# --------------------------------------------------------------------------- #
# "Made for this video": every description names what was actually made for
# that upload -- the music's key and tempo, our own sound layers, and the
# animation -- read from what each step recorded (its --info JSON). Unique per
# upload, true, and the plain account of the process a reviewer looks for.

BED_WORDS = {
    "ambience_rain": "soft rain with far-off thunder",
    "ambience_drips": "slow drips echoing in stone",
    "ambience_meadow": "a light breeze and birdsong",
    "ambience_wind_thunder": "soft wind and distant thunder",
    "ambience_air": "dark, slowly swelling room air",
    "ambience_night": "night air and crickets",
    "stream": "a flowing stream with small bubbles",
    "wind": "wind through trees",
    "rain_drops": "gentle rain drops",
    "thunderstorm": "rain and rolling thunder",
    "ocean": "ocean waves",
    "fireplace": "a crackling fireplace",
    "brown_noise": "brown noise",
    "white_noise": "white noise",
    "pink_noise": "pink noise",
}
_MOTES = {"fire": "rising embers", "water": "drifting bubbles", "wind": "blown seeds",
          "void": "twinkling stars", "stone": "settling dust", "neutral": "drifting motes of light"}
_LAYERS = {"bands": "slow bands of light", "ripples": "spreading ripples",
           "parallax": "a veil of mist drifting across", "rain": "falling rain"}


def info_path(media_path):
    return os.path.splitext(media_path)[0] + "_info.json"


def _read_info(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _merge_info(path, **extra):
    info = _read_info(path)
    info.update({k: v for k, v in extra.items() if v is not None})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(info, f)


def color_name(hex_color):
    import colorsys
    r, g, b = (int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    if s < 0.12:
        return "grey" if l > 0.25 else "charcoal"
    names = ((15, "red"), (40, "amber"), (65, "gold"), (90, "olive"), (150, "green"),
             (190, "teal"), (230, "blue"), (260, "indigo"), (290, "violet"),
             (330, "magenta"), (361, "rose"))
    deg = h * 360
    hue = next(n for limit, n in names if deg < limit)
    return ("deep " if l < 0.3 else "soft " if l > 0.6 else "") + hue


def making_of(audio, video):
    """The 'Made for this video' line from the recorded audio/video info."""
    if audio.get("engine") == "acestep" and (audio.get("pieces") or 1) > 1:
        lo, hi = audio.get("bpm_range") or (audio.get("bpm"), audio.get("bpm"))
        music = (f"music by ACE-Step 1.5: a suite of {audio['pieces']} pieces composed for "
                 f"this video in {' and '.join(audio.get('keys') or [audio.get('key')])} "
                 f"({lo}-{hi} bpm), joined with slow crossfades"
                 + (" into a seamless loop" if audio.get("loop") else ""))
        if audio.get("bed_preset") and audio.get("bed_db") is not None:
            music += (f", mixed with {BED_WORDS.get(audio['bed_preset'], 'nature ambience')} "
                      f"from our own Python sound engine, {abs(audio['bed_db']):.0f} dB under "
                      "the music")
        if audio.get("carrier"):
            music += (f"; the exact {audio['carrier']} Hz tones are generated by our own code"
                      + (" and lead, with the music beneath them" if audio.get("tones_lead")
                         else " and sit softly underneath"))
    elif audio.get("engine") == "acestep":
        music = (f"music by ACE-Step 1.5 in {audio.get('key')} at {audio.get('bpm')} bpm "
                 f"({audio.get('mood')})")
        if audio.get("bed_preset") and audio.get("bed_db") is not None:
            music += (f", mixed with {BED_WORDS.get(audio['bed_preset'], 'nature ambience')} "
                      f"from our own Python sound engine, {abs(audio['bed_db']):.0f} dB under "
                      "the music")
        if audio.get("carrier"):
            music += (f"; the exact {audio['carrier']} Hz tones are generated by our own code"
                      + (" and lead, with the music beneath them" if audio.get("tones_lead")
                         else " and sit softly underneath"))
    elif not audio:
        music = "music arranged by our own Python pipeline"
    else:
        music = "music composed by our own Python synthesizer"
        bits = []
        if audio.get("transposed"):
            bits.append(f"moved {audio['transposed']:+d} semitones")
        if audio.get("varispeed"):
            bits.append(f"tape speed {audio['varispeed']:+.1f} semitones")
        if bits:
            music += " (" + ", ".join(bits) + ")"
        if audio.get("tone"):
            music += f", with exact {audio['tone']} Hz tones"
            if audio.get("beat"):
                music += f" and a {audio['beat']} {audio.get('beat_type') or 'binaural'} beat"
    if video and video.get("story"):
        st = video["story"]
        lights = st.get("lights") or []
        weather = [{"rain": "soft rain", "mist": "drifting mist",
                    "motes": _MOTES.get(video.get("topic"), _MOTES["neutral"])}.get(w, w)
                   for w in st.get("weather") or []]
        visual = (f"visuals: {st['images']} scene images made just for this video with "
                  f"{_models_text(video)} ({video.get('scene_prompt', 'a calm landscape')}), "
                  f"turned by our own code into {st['shots']} shots of about "
                  f"{st['shot_seconds']} seconds, each with its own camera move and light")
        if lights:
            visual += f" ({_and(lights)})"
        if weather:
            visual += f", with {_and(weather)}"
        if (video.get("dim") or 1) < 1:
            visual += ", kept dim for sleep"
        if video.get("loop_minutes"):
            visual += f", as a seamless {video['loop_minutes']}-minute loop"
    elif video and video.get("scene"):
        layer = video.get("layer")
        words = _MOTES.get(video.get("topic"), _MOTES["neutral"]) if layer == "motes" else \
            _LAYERS.get(layer, "slow light")
        visual = (f"visuals: a scene image made just for this video with {_models_text(video)} "
                  f"({video.get('scene_prompt', 'a calm landscape')}), animated by "
                  f"our own code with a slow camera drift and {words}")
        if video.get("glow"):
            visual += " and a wandering warm light"
        if (video.get("dim") or 1) < 1:
            visual += ", kept dim for sleep"
    elif video:
        layer = video.get("layer")
        words = _MOTES.get(video.get("topic"), _MOTES["neutral"]) if layer == "motes" else \
            _LAYERS.get(layer, "slow light")
        visual = f"visuals: {words} over a {color_name(video.get('color', '808080'))} cloud"
        if video.get("glow"):
            visual += " with a wandering soft light"
        if (video.get("dim") or 1) < 1:
            visual += ", kept dim for sleep"
        visual += ", rendered by our own code"
        if video.get("loop_minutes"):
            visual += f" as a seamless {video['loop_minutes']}-minute loop"
    else:
        visual = "visuals rendered by our own code"
    return f"\U0001F39B️ Made for this video: {music}; {visual}."


def _and(words):
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _timestamp(seconds, hours):
    s = int(round(seconds))
    return (f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if hours
            else f"{s // 60:02d}:{s % 60:02d}")


MAX_CHAPTERS = 30


def chapter_list(story, duration):
    """[(seconds, label)] over the whole video: the story's chapters, repeated
    for every loop of a looped segment. Too many (a 10-hour video) -> one
    chapter per loop. Follows YouTube's rules: starts at 0, 3+ chapters, each
    at least 10 seconds."""
    seg = float(story.get("segment_seconds") or duration)
    base = [(float(t), label) for t, label in story.get("chapters") or []]
    if not base or seg <= 0:
        return []
    out = []
    loops = max(1, int(-(-duration // seg)))
    for k in range(loops):
        for t, label in base:
            t += k * seg
            if t < duration - 10 and (not out or out[-1][1] != label):
                out.append((t, label))
    if len(out) > MAX_CHAPTERS:
        out = [(k * seg, f"Hour {k * seg / 3600 + 1:g}: {base[0][1]}" if seg == 3600
                else f"Part {k + 1}: {base[0][1]}") for k in range(loops)
               if k * seg < duration - 10]
    return out if len(out) >= 3 else []


def add_chapters(meta_path, video_info_path, duration):
    """Clickable YouTube chapters (one per light/weather of the story) just
    above the channel footer. Never raises."""
    try:
        story = _read_info(video_info_path).get("story")
        chapters = chapter_list(story, duration) if story else []
        if not chapters:
            return False
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        hours = duration >= 3600
        block = "\u23F1\uFE0F Chapters\n" + "\n".join(
            f"{_timestamp(t, hours)} {label}" for t, label in chapters)
        desc = meta["description"]
        cut = desc.rfind("\n\n— ")
        desc = (desc[:cut] + "\n\n" + block + desc[cut:]) if cut >= 0 else desc + "\n\n" + block
        if len(desc) > 4700:
            print("  (chapters skipped: the description would be too long)")
            return False
        meta["description"], meta["chapters"] = desc, [[t, label] for t, label in chapters]
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"  + {len(chapters)} chapters")
        return True
    except Exception as e:
        print(f"  (chapters skipped: {e})")
        return False


def add_making_of(meta_path, audio_info_path, video_info_path):
    """Insert the 'Made for this video' line just above the channel footer.
    Never raises: a missing record just leaves the description as it was."""
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        line = making_of(_read_info(audio_info_path), _read_info(video_info_path))
        desc = meta["description"]
        cut = desc.rfind("\n\n— ")
        desc = (desc[:cut] + "\n\n" + line + desc[cut:]) if cut >= 0 else desc + "\n\n" + line
        if len(desc) > 4900:
            return False
        meta["description"], meta["making_of"] = desc, line
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"  + {line}")
        return True
    except Exception as e:
        print(f"  (made-for-this-video line skipped: {e})")
        return False


def ai_test(env=None):
    """A manual test run with the workflow's "scenes" input set to true: try
    the AI scenes (Shorts and features) and the AI music suite (features) on
    channels that haven't switched them on for real uploads yet."""
    env = os.environ if env is None else env
    return env.get("SCENE_TEST", "").lower() == "true"


def scenes_planned(T, env=None):
    """Will any upload of this channel want scene images on this run?"""
    return bool(getattr(T, "SCENE_FORMATS", ())) or ai_test(env)


def scene_wanted(T, fmt, env=None):
    """Use generated scene images for this upload? Only when a picture source
    is ready (our imagee repo, or a Replicate key as backup), and only for
    formats the channel opted in (themes.SCENE_FORMATS) -- or on a manual
    test run (ai_test)."""
    import scene_image
    env = os.environ if env is None else env
    source = scene_image.imagee_ready(env) or env.get("REPLICATE_API_KEY") or \
        env.get("REPLICATE_API_TOKEN")
    return bool(source) and (fmt in getattr(T, "SCENE_FORMATS", ()) or ai_test(env))


def scene_prompt(T, theme):
    explicit = getattr(T, "SCENE_PROMPTS", {}).get(theme["key"])
    if explicit:
        return explicit
    desc = re.split(r"\s[—-]\s|\.\s", theme.get("description", ""))[0].strip()
    return f"{theme['name']}: {desc[:160]}"


def scene_options(T):
    """The channel's own scene framings / times / seasons / style for
    scene_image.py (an empty tuple switches one off, e.g. no seasons in space)."""
    args = []
    for name, flag in (("SCENE_FRAMINGS", "--framings"), ("SCENE_TIMES", "--times"),
                       ("SCENE_SEASONS", "--seasons")):
        if hasattr(T, name):
            vals = getattr(T, name)
            args += [flag, "|".join(vals) if vals else "none"]
    if hasattr(T, "SCENE_STYLE"):
        args += ["--style", T.SCENE_STYLE]
    return args


def render_scene(T, theme, fmt, seed, variant, stem):
    """Generate this upload's scene image; returns make_animated_video args
    (["--scene", png, maybe "--weather", "rain"]) or [] to keep the cloud."""
    png = f"{stem}_scene.png"
    try:
        run([sys.executable, os.path.join(SCRIPTS, "scene_image.py"),
             "--prompt", scene_prompt(T, theme), "--aspect", "9:16" if fmt == "short" else "16:9",
             "--seed", str(seed), "--out", png, "--info", info_path(png)]
            + variant + scene_options(T))
    except subprocess.CalledProcessError:
        print("  ! scene image failed; keeping the generated-cloud animation")
        return []
    weather = getattr(T, "SCENE_WEATHER", {}).get(theme["key"])
    return ["--scene", png] + (["--weather", weather] if weather else [])


def render_story(T, theme, seed, variant, stem, count=STORY_IMAGES):
    """A long video's pictures: `count` FLUX images of the same place (same
    time and season, different framings). Returns (make_animated_video args,
    image paths); ([], []) keeps the generated-cloud animation (fewer than 2
    pictures came back)."""
    try:
        run([sys.executable, os.path.join(SCRIPTS, "scene_image.py"),
             "--prompt", scene_prompt(T, theme), "--aspect", "16:9", "--shots", str(count),
             "--seed", str(seed), "--out", f"{stem}_scene{{i}}.png",
             "--info", f"{stem}_scene{{i}}_info.json"] + variant + scene_options(T))
    except subprocess.CalledProcessError:
        print("  ! scene images failed")
    pngs = [f"{stem}_scene{i}.png" for i in range(count) if os.path.exists(f"{stem}_scene{i}.png")]
    if len(pngs) < 2:
        print("  ! not enough scene images; keeping the generated-cloud animation")
        return [], []
    weather = getattr(T, "SCENE_WEATHER", {}).get(theme["key"])
    args = ["--scenes"] + pngs + (["--weather", weather] if weather else [])
    if getattr(T, "STORY_GRADES", None):
        args += ["--grades", "|".join(T.STORY_GRADES)]
    return args, pngs


def scene_record(paths):
    """What the video's info should say about its pictures: the scene and
    which image model(s) actually made them."""
    infos = [_read_info(info_path(p)) for p in paths]
    models = list(dict.fromkeys(i.get("model") for i in infos if i.get("model")))
    return {"scene_prompt": next((i.get("scene") for i in infos if i.get("scene")), None),
            "scene_models": models or None}


MODEL_WORDS = {"FLUX schnell": "FLUX schnell, an AI image model",
               "SDXS-512": "SDXS-512, an open AI image model run by our own image workflow"}


def _models_text(video):
    models = video.get("scene_models") or ["FLUX schnell"]
    return _and([MODEL_WORDS.get(m, m) for m in models])


def best_scene(paths):
    """The picture that makes the best thumbnail: detailed (contrast) and
    neither too dark nor washed out."""
    import numpy as np
    from PIL import Image
    best, score = None, -1.0
    for p in paths:
        try:
            a = np.asarray(Image.open(p).convert("L").resize((320, 180)), np.float32) / 255
        except Exception:
            continue
        sc = float(a.std()) * (1.0 - abs(float(a.mean()) - 0.42))
        if sc > score:
            best, score = p, sc
    return best


def acestep_wanted(T, theme, fmt, env=None):
    """Use ACE-Step for this upload? Only for formats the channel opted in
    (themes.ACESTEP_FORMATS) and only when the workflow has made ACE-Step
    available (ACESTEP_BIN + ACESTEP_MODELS)."""
    env = os.environ if env is None else env
    if fmt not in getattr(T, "ACESTEP_FORMATS", ()) and not (fmt == "long" and ai_test(env)):
        return False
    binary, models = env.get("ACESTEP_BIN", ""), env.get("ACESTEP_MODELS", "")
    return bool(binary and os.path.exists(binary) and models and os.path.isdir(models))


def render_ai_music(T, theme, seconds, seed, variant, stem, audio, loop=False):
    """ACE-Step music blended with layers our own code makes: the theme's
    pitch-free nature bed and, for wellness themes, the exact tones/beats.
    Long videos get a suite of ~2-minute pieces (loop=True: a seamless loop
    for hours-long videos). Returns a description of our layers ("" if none)
    or None on failure."""
    gta = os.path.join(SCRIPTS, "generate_theme_audio.py")
    extra, layers = [], []
    length = ["--loop-seconds" if loop else "--seconds", str(seconds)]
    suite = []
    if seconds > 2 * 130:
        import acestep_audio
        suite = ["--pieces", str(acestep_audio.suite_pieces(seconds)),
                 "--deadline-minutes", str(ACE_SUITE_DEADLINE_MINUTES)] + (["--loop"] if loop else [])
    preset = acestep_ambience(T, theme)
    if preset:
        bed = f"{stem}_bed.wav"
        try:
            run([sys.executable, gta, "--theme", preset] + length +
                ["--seed", str(seed), "--out", bed] + variant)
            extra += ["--bed", bed]
            layers.append("nature ambience")
        except subprocess.CalledProcessError:
            print("  ! nature bed failed; AI music without it")
    tone_args = T.synth_args(theme)
    if tone_args:
        tones = f"{stem}_tones.wav"
        try:
            run([sys.executable, gta, "--theme", "none"] + length +
                ["--seed", str(seed), "--out", tones] + variant + tone_args)
            extra += ["--tones", tones] + (["--tones-lead"] if theme["synth"] == "none" else [])
            carrier = theme.get("tone") or theme.get("carrier")
            if carrier:
                extra += ["--key-root", key_root_for(str(carrier).split(",")[0])]
            layers.append("exact frequency tones")
        except subprocess.CalledProcessError:
            print("  ! tone layer failed; skipping AI music for this wellness upload")
            return None
    try:
        run([sys.executable, os.path.join(SCRIPTS, "acestep_audio.py"),
             "--caption", acestep_caption(T, theme), "--seconds", str(seconds),
             "--seed", str(seed), "--out", audio, "--info", info_path(audio)]
            + variant + extra + suite)
    except subprocess.CalledProcessError:
        return None
    _merge_info(info_path(audio), bed_preset=preset if "--bed" in extra else None,
                carrier=(theme.get("tone") if tone_args else None))
    return " and ".join(layers)


def long_hours_for(T, d):
    """Hours for the feature due on day d if this channel makes hours-long
    features (LONG_HOURS_CYCLE, e.g. (3, 8, 10) -> successive features run 3h,
    8h, 10h, 3h, ...), else None for the standard 14:30 feature."""
    cycle = getattr(T, "LONG_HOURS_CYCLE", ())
    return cycle[feature_number(T, d) % len(cycle)] if cycle else None


def produce_one(ch, theme, fmt, out_dir, seed, run_date, volume=None, hours=None):
    T = ch.T
    key = theme["key"]
    seed = render_seed(T, seed)
    variant = ["--variant", str(volume)] if volume else []
    hours = hours if fmt == "long" else None
    if fmt == "short":
        duration = SHORT_SECONDS
    else:
        duration = hours * 3600 if hours else T.FEATURE_SECONDS
    width, height = (1080, 1920) if fmt == "short" else (1920, 1080)

    stem = os.path.join(out_dir, f"{key}_{fmt}")
    audio = f"{stem}_audio.wav"
    video = f"{stem}.mp4"
    thumb = f"{stem}_thumb.png"
    meta = f"{stem}_meta.json"

    # Hours-long: a seamless audio loop and a seamless hour of animation,
    # both fresh for this video, looped out to the full length.
    length = (["--loop-seconds", str(LONG_AUDIO_LOOP_SECONDS)] if hours
              else ["--seconds", str(duration)])
    segment = ["--segment-seconds", str(LONG_SEGMENT_SECONDS)] if hours else []
    engine, ai_layers = "synth", None
    if acestep_wanted(T, theme, fmt):
        ai_layers = render_ai_music(T, theme, LONG_AUDIO_LOOP_SECONDS if hours else duration,
                                    seed, variant, stem, audio, loop=bool(hours))
        if ai_layers is not None:
            engine = "acestep"
        else:
            print("  ! ACE-Step render failed; using the synth for this upload")
    if engine == "synth":
        run([sys.executable, os.path.join(SCRIPTS, "generate_theme_audio.py"),
             "--theme", theme["synth"]] + length +
            ["--seed", str(seed), "--out", audio, "--info", info_path(audio)]
            + variant + T.synth_args(theme))
    scene, story = [], []
    if scene_wanted(T, fmt):
        if fmt == "long":
            scene, story = render_story(T, theme, seed, variant, stem)
        else:
            scene = render_scene(T, theme, fmt, seed, variant, stem)
    run([sys.executable, os.path.join(SCRIPTS, "make_animated_video.py"),
         "--audio", audio, "--duration-seconds", str(duration),
         "--width", str(width), "--height", str(height),
         "--color", T.ACCENT_COLORS[key], "--icon", os.path.join(ch.brand, "icon.png"),
         "--topic", T.topic_for(key)] + segment + variant + scene +
        ["--seed", str(seed), "--out", video, "--info", info_path(video)])
    if scene:
        _merge_info(info_path(video), **scene_record(story or [scene[1]]))
    vol = ["--volume", str(volume)] if volume else []
    hrs = ["--hours", str(hours)] if hours else []
    ai = ["--ai-music", "--ai-layers", ai_layers] if engine == "acestep" else []
    ai += ["--ai-visual"] if scene else []
    run([sys.executable, ch.script("make_metadata.py"),
         "--theme", key, "--format", fmt, "--out", meta] + vol + hrs + ai)
    add_chapters(meta, info_path(video), duration)
    add_making_of(meta, info_path(audio), info_path(video))
    import llm_copy  # optional unique opening paragraph (OPENROUTER_API_KEY)
    llm_copy.enrich_metadata(meta, T.BRAND_NAME, theme, fmt, volume, seed)

    # Features get their own thumbnail, rendered from this upload's seed. Shorts
    # use an auto-selected video frame -- skip the custom thumbnail to save quota.
    if fmt == "long":
        label = f"{hours} HOURS" if hours else None
        thumbnail_rel = os.path.relpath(
            make_feature_thumbnail(ch, key, thumb, seed, volume, label,
                                   scene=best_scene(story) if story else None), ROOT)
    else:
        thumbnail_rel = None
    report = qc(T, fmt, video, duration)

    manifest = {
        "date": run_date.isoformat(),
        "theme": key,
        "theme_name": theme["name"],
        "format": fmt,
        "video": os.path.relpath(video, ROOT),
        "thumbnail": thumbnail_rel,
        "metadata": os.path.relpath(meta, ROOT),
        "music_engine": engine,
        "visual_engine": ("flux-story" if story else "flux-scene" if scene else "procedural"),
        "qc": report,
        "status": "queued" if not report["problems"] else "qc_failed",
    }
    with open(f"{stem}_manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    tag = "OK" if not report["problems"] else "QC FAILED"
    print(f"[{tag}] {key} {fmt}: {report['resolution']} {report['duration_sec']}s -> {video}")
    for pr in report["problems"]:
        print("   ! " + pr)
    return manifest


def produce_main(T):
    utf8_stdout()
    ch = Channel(T)
    p = argparse.ArgumentParser(
        description=f"Render, describe and QC {T.BRAND_NAME} video(s). Uploading is "
                    "a separate step (publish_queue.py).")
    p.add_argument("--theme", default="auto", help="theme key or 'auto' for date rotation")
    p.add_argument("--format", choices=["short", "long", "both"],
                   help="with --theme: which format(s) to render")
    p.add_argument("--daily", action="store_true",
                   help="produce the day's Short, plus the feature on feature days")
    p.add_argument("--shorts", type=int, default=0,
                   help="test batch: produce Shorts for the first N of the day's themes")
    p.add_argument("--longs", type=int, default=0,
                   help="test batch: produce features for the first M of the day's themes")
    p.add_argument("--slot", type=int, default=None,
                   help="produce ONE scheduled video: 0 = the feature (only on feature "
                        "days -- otherwise exits without producing), 1 = the daily Short")
    p.add_argument("--seed", type=int, default=None,
                   help="default: the run date's seed block (YYYYMMDD*1000)")
    p.add_argument("--date", default=None,
                   help="YYYY-MM-DD this run is FOR (default: today). The scheduler "
                        "passes the day the cron was scheduled for, because GitHub "
                        "often starts crons hours late -- sometimes past midnight.")
    p.add_argument("--hours", type=int, default=None,
                   help="override the feature length in hours (channels with "
                        "LONG_HOURS_CYCLE only -- i.e. phone-verified channels)")
    p.add_argument("--out-dir", default="out")
    args = p.parse_args()

    if (not args.daily and not args.format and not (args.shorts or args.longs)
            and args.slot is None):
        p.error("give --daily, --format, --slot, or --shorts/--longs")
    if args.hours and not getattr(T, "LONG_HOURS_CYCLE", ()):
        p.error(f"{T.BRAND_NAME} has no LONG_HOURS_CYCLE: YouTube rejects uploads over "
                "15 minutes until the channel is phone-verified")

    run_date = date.fromisoformat(args.date) if args.date else date.today()
    # Each day owns a block of 1000 seeds (slot/batch offsets stay inside it), so
    # one day's Short (date+1) can never reuse the next day's feature seed.
    seed = args.seed if args.seed is not None else int(run_date.strftime("%Y%m%d")) * 1000
    hours = args.hours or long_hours_for(T, run_date)
    os.makedirs(args.out_dir, exist_ok=True)

    def one(theme, fmt, s, volume=None):
        return produce_one(ch, theme, fmt, args.out_dir, s, run_date, volume, hours)

    results = []
    if args.slot is not None:
        pick = scheduled_slot(T, run_date, args.slot)
        if pick is None:
            print(no_upload_message(T, run_date, args.slot))
            return
        theme, fmt, vol = pick
        print(f"Slot {args.slot} for {run_date}: {theme['key']} {fmt} Vol. {vol}")
        results.append(one(theme, fmt, seed + args.slot, vol))
    elif args.shorts or args.longs:
        k, n = feature_number(T, run_date), short_number(T, run_date)
        for i in range(args.longs):
            theme, vol = feature_at(T, k + i)
            results.append(one(theme, "long", seed + i * 10, vol))
        for i in range(args.shorts):
            theme, vol = short_at(T, n + i)
            results.append(one(theme, "short", seed + i * 10 + 1, vol))
    elif args.daily:
        if is_feature_day(T, run_date):
            theme, vol = feature_for(T, run_date)
            results.append(one(theme, "long", seed, vol))
        if is_short_day(T, run_date):
            theme, vol = short_for(T, run_date)
            results.append(one(theme, "short", seed + 1, vol))
    else:
        theme = T.resolve_theme(args.theme, run_date)
        formats = ["short", "long"] if args.format == "both" else [args.format]
        results = [one(theme, f, seed + i) for i, f in enumerate(formats)]

    failed = [r for r in results if r["status"] != "queued"]
    if failed:
        print(f"\n{len(failed)} of {len(results)} asset(s) failed QC.")
        sys.exit(1)
    print(f"\nAll {len(results)} asset(s) queued.")


# --------------------------------------------------------------------------- #
# Thumbnails
#
# A channel's make_thumbnails.py holds only a STYLE dict:
#   background   "noise" (the video's own noise engine) or a repo-relative photo
#   headlines    {theme_key: [line1, line2]}  -- themes rendered from scratch
#   hand_made    {theme_key, ...}  -- finished art in thumbnails/gen/, never redrawn
#   glow         optional {theme_key: (r, g, b)}; default = the theme's accent color
#   glow_strength, pill_fill, text_fill, font_sizes (line1, line2), min_font
#
# With a per-upload seed, every feature gets its own thumbnail: a fresh noise
# background (or a new crop of the photo), a moved glow, and a "VOL. N"
# badge -- so no two uploads of a theme ever share a thumbnail. Without a seed
# (local regeneration of the committed fallbacks) output is stable per theme.

THUMB_W, THUMB_H = 1280, 720
THUMB_MARGIN_X = 62
THUMB_MAX_TEXT_W = 660
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\impact.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",  # fonts-dejavu-extra
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",           # fonts-dejavu-core
]


def load_font(size):
    from PIL import ImageFont
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    # PIL's default bitmap font is tiny and would ruin the thumbnail; failing
    # here makes produce fall back to the committed per-theme thumbnail.
    raise RuntimeError("no TrueType font found for thumbnail text")


def _fit_font(draw, text, start, min_size):
    size = start
    while size > min_size:
        f = load_font(size)
        if draw.textlength(text, font=f) <= THUMB_MAX_TEXT_W:
            return f
        size -= 2
    return load_font(min_size)


def _glow(img, color, strength, rng, jitter):
    """Soft radial accent glow behind the headline area (screen-blended)."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    x0, y0, x1, y1 = -220, 60, 700, 660
    if jitter:
        dx, dy = rng.integers(-90, 91), rng.integers(-70, 71)
        grow = rng.uniform(0.88, 1.12)
        cx, cy = (x0 + x1) / 2 + dx, (y0 + y1) / 2 + dy
        hw, hh = (x1 - x0) / 2 * grow, (y1 - y0) / 2 * grow
        x0, y0, x1, y1 = cx - hw, cy - hh, cx + hw, cy + hh
        strength *= rng.uniform(0.85, 1.15)
    layer = Image.new("RGB", (THUMB_W, THUMB_H), (0, 0, 0))
    ImageDraw.Draw(layer).ellipse(
        [x0, y0, x1, y1], fill=tuple(min(255, int(c * strength)) for c in color))
    return ImageChops.screen(img, layer.filter(ImageFilter.GaussianBlur(170)))


def _photo_background(path, rng, jitter):
    """The style's photo, resized; per-upload, a fresh zoomed crop of it."""
    from PIL import Image
    img = Image.open(path).convert("RGB").resize((THUMB_W, THUMB_H))
    if not jitter:
        return img
    zoom = rng.uniform(1.0, 1.12)
    cw, chh = int(THUMB_W / zoom), int(THUMB_H / zoom)
    left = int(rng.integers(0, THUMB_W - cw + 1))
    top = int(rng.integers(0, THUMB_H - chh + 1))
    return img.crop((left, top, left + cw, top + chh)).resize((THUMB_W, THUMB_H))


def _noise_background(T, key, rng):
    """A still from the same engine (and topic texture) the video uses."""
    import numpy as np
    from PIL import Image
    from make_animated_video import TOPIC_PROFILES, _channel_gain, _noise_field
    prof = TOPIC_PROFILES.get(T.topic_for(key), TOPIC_PROFILES["neutral"])
    field = _noise_field(THUMB_W, THUMB_H, rng, tilt=prof["tilt"], blur_frac=prof["blur_frac"])
    gains = np.array(_channel_gain(T.ACCENT_COLORS[key]), dtype=np.float32)
    rgb = np.clip(field[:, :, None] * gains[None, None, :] * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(rgb)  # uint8 HxWx3 -> RGB


def _pill(draw, x, y, label, fill, size=40):
    font = load_font(size)
    tw = draw.textlength(label, font=font)
    h = int(size * 1.55)
    draw.rounded_rectangle([x, y, x + tw + 60, y + h], radius=h // 2, fill=fill)
    draw.text((x + 30, y + int(size * 0.25)), label, font=font, fill=(255, 255, 255))


def grade_and_badge(img, volume, fill, rng, length_label=None):
    """For finished art we must not redraw: a slight per-upload color grade
    (so the file differs) plus a 'VOL. N' badge in the bottom-left corner."""
    from PIL import ImageDraw, ImageEnhance
    img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.95, 1.05))
    img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.96, 1.06))
    img = ImageEnhance.Color(img).enhance(rng.uniform(0.92, 1.08))
    parts = [x for x in (length_label, f"VOL. {volume}" if volume else None) if x]
    if parts:
        _pill(ImageDraw.Draw(img), 40, THUMB_H - 40 - 62, " · ".join(parts), fill)
    return img


def scene_background(path):
    """A long video's best scene picture as the thumbnail background: cover-
    cropped to 1280x720, darkened towards the bottom-left where the text goes."""
    import numpy as np
    from PIL import Image
    img = Image.open(path).convert("RGB")
    k = max(THUMB_W / img.width, THUMB_H / img.height)
    img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
    left, top = (img.width - THUMB_W) // 2, (img.height - THUMB_H) // 2
    a = np.asarray(img.crop((left, top, left + THUMB_W, top + THUMB_H)), np.float32)
    yy, xx = np.mgrid[0:THUMB_H, 0:THUMB_W].astype(np.float32)
    shade = 1.0 - 0.5 * np.clip((yy / THUMB_H) * 0.7 + (1 - xx / THUMB_W) * 0.5 - 0.3, 0, 1)
    return Image.fromarray(np.clip(a * shade[:, :, None], 0, 255).astype(np.uint8))


def render_thumbnail(T, style, key, out_path, seed=None, volume=None, length_label=None,
                     scene=None):
    import numpy as np
    from PIL import Image, ImageDraw
    ch = Channel(T)
    jitter = seed is not None
    rng = np.random.default_rng(seed if jitter else zlib.crc32(key.encode()))

    if scene and (key in style.get("hand_made", ()) or key not in style["headlines"]):
        img = grade_and_badge(scene_background(scene), volume, style["pill_fill"], rng,
                              length_label)
    elif key in style.get("hand_made", ()) or key not in style["headlines"]:
        src = os.path.join(ch.thumbs_gen, f"{key}.png")
        if not os.path.exists(src):
            src = os.path.join(ch.brand, "thumbnail_1280x720.png")
        img = Image.open(src).convert("RGB").resize((THUMB_W, THUMB_H))
        img = grade_and_badge(img, volume, style["pill_fill"], rng, length_label) if jitter else img
    else:
        if scene:
            base = scene_background(scene)
        elif style["background"] == "noise":
            base = _noise_background(T, key, rng)
        else:
            base = _photo_background(os.path.join(ROOT, style["background"]), rng, jitter)
        from make_animated_video import _channel_gain
        accent = style.get("glow", {}).get(key) or tuple(
            int(c * 255) for c in _channel_gain(T.ACCENT_COLORS[key]))
        img = _glow(base, accent, style["glow_strength"], rng, jitter)
        draw = ImageDraw.Draw(img)
        lines = style["headlines"][key]
        f1 = _fit_font(draw, lines[0], style["font_sizes"][0], style["min_font"])
        f2 = _fit_font(draw, lines[1], style["font_sizes"][1], style["min_font"])
        y = 430
        for text, font in ((lines[0], f1), (lines[1], f2)):
            draw.text((THUMB_MARGIN_X, y), text, font=font, fill=style["text_fill"],
                      stroke_width=6, stroke_fill=(0, 0, 0))
            y += draw.textbbox((0, 0), text, font=font)[3] + 14
        length = length_label or f"{T.FEATURE_SECONDS // 60} MIN"
        label = f"{length} · VOL. {volume}" if volume else length
        _pill(draw, THUMB_MARGIN_X, y + 12, label, style["pill_fill"])

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    img.save(out_path, "PNG", optimize=True)
    return out_path


def thumbnails_main(T, style):
    """Per-upload mode (--theme/--out, used by produce) or local regeneration
    of the committed fallback thumbnails in assets/<channel>/thumbnails/gen/."""
    utf8_stdout()
    ch = Channel(T)
    p = argparse.ArgumentParser(description=f"{T.BRAND_NAME} feature thumbnails (1280x720).")
    p.add_argument("--theme", default=None, help="render ONE thumbnail for this theme")
    p.add_argument("--out", default=None, help="with --theme: output PNG path")
    p.add_argument("--seed", type=int, default=None, help="per-upload variation seed")
    p.add_argument("--volume", type=int, default=None, help="adds 'VOL. N' to the badge")
    p.add_argument("--length-label", default=None, help="badge length text, e.g. '10 HOURS'")
    p.add_argument("--scene", default=None, help="the video's own scene picture as background")
    p.add_argument("--all", action="store_true", help="regenerate every committed fallback")
    p.add_argument("--themes", default=None, help="comma-separated keys to regenerate")
    args = p.parse_args()

    if args.theme:
        out = args.out or os.path.join(ch.thumbs_gen, f"{args.theme}.png")
        render_thumbnail(T, style, args.theme, out, args.seed, args.volume, args.length_label,
                         args.scene)
        print(f"Wrote {out}")
        return

    keys = [k for k in style["headlines"] if k not in style.get("hand_made", ())]
    if args.themes:
        keys = [k.strip() for k in args.themes.split(",") if k.strip() in keys]
    elif not args.all:
        keys = [k for k in keys if not os.path.exists(os.path.join(ch.thumbs_gen, f"{k}.png"))]
    for k in keys:
        path = render_thumbnail(T, style, k, os.path.join(ch.thumbs_gen, f"{k}.png"))
        print(f"  {k:26s} -> {os.path.relpath(path, ROOT)}")
    print(f"Done: {len(keys)} thumbnail(s).")


def make_feature_thumbnail(ch, key, out_path, seed, volume, length_label=None, scene=None):
    """Render this upload's own thumbnail; if that fails for any reason (fonts,
    missing art), fall back to the committed per-theme one so the upload is
    never blocked over an optional extra."""
    cmd = [sys.executable, ch.script("make_thumbnails.py"), "--theme", key,
           "--out", out_path, "--seed", str(seed)]
    if volume:
        cmd += ["--volume", str(volume)]
    if length_label:
        cmd += ["--length-label", length_label]
    if scene:
        cmd += ["--scene", scene]
    print("+", " ".join(cmd))
    if subprocess.run(cmd).returncode == 0 and os.path.exists(out_path):
        return out_path
    print("  ! per-upload thumbnail failed; using the committed one")
    gen = os.path.join(ch.thumbs_gen, f"{key}.png")
    shutil.copyfile(gen if os.path.exists(gen)
                    else os.path.join(ch.brand, "thumbnail_1280x720.png"), out_path)
    return out_path


# --------------------------------------------------------------------------- #
# Publishing

def publish_main(T):
    utf8_stdout()
    import upload_youtube as U  # google client libs are only needed here

    ch = Channel(T)
    p = argparse.ArgumentParser(
        description=f"Upload every queued {T.BRAND_NAME} asset in --out-dir to YouTube. "
                    f"Needs YT_CLIENT_ID / YT_CLIENT_SECRET (the app's one OAuth client) "
                    f"and {ch.secret_prefix}_REFRESH_TOKEN.")
    p.add_argument("--out-dir", default="out")
    p.add_argument("--privacy", default="public", choices=["private", "unlisted", "public"])
    args = p.parse_args()

    manifests = sorted(glob.glob(os.path.join(args.out_dir, "*_manifest.json")))
    if not manifests:
        print(f"No manifests found in {args.out_dir}; nothing to publish.")
        return

    youtube = U.get_service(ch.secret_prefix)
    playlist_ids = {}  # title -> id, resolved once per run
    # A title already on the channel (e.g. a manual run of a day the schedule
    # also covers) is skipped, so the channel never shows the same video twice.
    existing = U.recent_upload_titles(youtube)

    def add_long_to_playlist(man, video_id):
        pl = T.playlist_for(man["theme"])
        if not pl:
            man["playlist_status"] = "skipped"
            return
        try:
            if pl["title"] not in playlist_ids:
                playlist_ids[pl["title"]] = U.find_or_create_playlist(
                    youtube, pl["title"], pl["description"])
            U.add_to_playlist(youtube, playlist_ids[pl["title"]], video_id)
            man["playlist_status"] = pl["title"]
            print(f"  + playlist: {pl['title']}")
        except Exception as e:
            man["playlist_status"] = "failed"
            print(f"  ! playlist add skipped (token may lack the 'youtube' scope): {e}")

    for mpath in manifests:
        man = json.load(open(mpath, encoding="utf-8"))
        if man.get("status") != "queued":
            print(f"Skipping {os.path.basename(mpath)} (status={man.get('status')})")
            continue

        meta = json.load(open(os.path.join(ROOT, man["metadata"]), encoding="utf-8"))
        video = os.path.join(ROOT, man["video"])

        if U.is_duplicate_title(existing, meta["title"]):
            print(f"Skipping {man['theme']} {man['format']}: '{meta['title']}' is already "
                  "on the channel")
            man["status"] = "skipped_duplicate"
            with open(mpath, "w", encoding="utf-8") as f:
                json.dump(man, f, ensure_ascii=False, indent=2)
            continue

        print(f"Uploading {man['theme']} {man['format']} as {args.privacy}: {meta['title']}")
        video_id = U.upload_video(
            youtube, video, meta["title"], meta["description"], meta.get("tags", []),
            category_id=meta.get("categoryId", CATEGORY_MUSIC), privacy=args.privacy,
            synthetic=bool(meta.get("containsSyntheticMedia")),
        )
        if existing is not None:
            existing.add(U._norm_title(meta["title"]))
        # Custom thumbnails need a phone-verified channel; without it the API
        # returns 403 -- never fail the upload over an optional extra.
        if man.get("thumbnail"):
            try:
                U.set_thumbnail(youtube, video_id, os.path.join(ROOT, man["thumbnail"]))
                man["thumbnail_status"] = "set"
            except Exception as e:
                man["thumbnail_status"] = "skipped"
                print(f"  ! custom thumbnail not set (needs a verified channel): {e}")
        else:
            man["thumbnail_status"] = "none"

        if man["format"] == "long":
            add_long_to_playlist(man, video_id)

        man["video_id"] = video_id
        man["status"] = f"uploaded_{args.privacy}"
        with open(mpath, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=2)
        print(f"  -> https://youtu.be/{video_id}  (status: {man['status']})")
