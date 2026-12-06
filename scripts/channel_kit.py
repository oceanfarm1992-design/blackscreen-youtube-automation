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


def ai_visuals_line(model="SDXS"):
    """The disclosure for an upload whose picture came from `model`."""
    return ("\U0001F5BC️ The scene in this video was created with "
            f"{model}, an open-source AI image model, then brought to life by our own "
            "Python animation code — unique to this upload.")


AI_VISUALS_LINE = ai_visuals_line()


def footer(T, ai_music=None, ai_visuals=False):
    """The channel footer. For an ACE-Step upload (ai_music = the layers our
    code added, possibly ""), its music line is replaced by an honest
    disclosure -- the claim must stay true for every single upload. An upload
    with an imagee picture (ai_visuals) also says so."""
    text = T.DESCRIPTION_FOOTER.format(brand=T.BRAND_NAME, tagline=T.BRAND_TAGLINE)
    if ai_music is not None and ai_music is not False:
        line = ai_music_line("" if ai_music is True else ai_music)
        out, n = re.subn(r"\U0001F3B5[^\n]*(\n(?!\n)[^\n]*)*", lambda m: line, text, count=1)
        text = out if n else text + "\n" + line
    if not ai_visuals:
        return text
    return text + "\n" + ai_visuals_line(ai_visuals if isinstance(ai_visuals, str) else "SDXS")


def build_metadata(T, theme, fmt, volume=None, hours=None, ai_music=None, ai_visuals=False):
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
        + footer(T, ai_music, ai_visuals)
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
    p.add_argument("--ai-visuals", nargs="?", const="SDXS", default=None, metavar="MODEL",
                   help="the picture is AI-made (by MODEL, default SDXS): disclose it")
    p.add_argument("--out", default="metadata.json")
    args = p.parse_args()

    ai = args.ai_layers if args.ai_music else None
    meta = build_metadata(T, T.resolve_theme(args.theme), args.format, args.volume, args.hours,
                          ai_music=ai, ai_visuals=args.ai_visuals)
    meta["containsSyntheticMedia"] = bool(args.ai_music or args.ai_visuals)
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


# Weekly cadence (all channels, from WEEKLY_START): ONE feature a week, on a
# channel's own weekday (WEEKLY_OFFSETS, so each day of the week carries one
# channel's long video), and a Short every 2 days after it (days 2, 4, 6) --
# never on the long video's day. Theme order and Vol. numbers carry straight
# on from the earlier cadence, so no title repeats.
WEEKLY_START = date(2026, 12, 1)
WEEK = 7
SHORT_WEEK_DAYS = (2, 4, 6)
WEEKLY_OFFSETS = {"scripts": 0, "sanctuary": 1, "aether": 2, "hearth": 3, "horizon": 4,
                  "manor": 5, "resonance": 6}


# Channels not phone-verified yet: YouTube's API refuses their custom
# thumbnails (403). Their long videos OPEN with the thumbnail instead (a 3 s
# intro fading into the animation -- make_animated_video --intro-image) and the
# doomed thumbnails.set call is skipped. YouTube still picks the frame it shows
# for unverified channels; remove a channel here once it is verified.
UNVERIFIED_CHANNELS = {"sanctuary", "horizon", "manor", "resonance"}
INTRO_SECONDS = 3


def is_verified(ch):
    """Can this channel set custom thumbnails (phone-verified)?"""
    return getattr(ch.T, "PHONE_VERIFIED", ch.slug not in UNVERIFIED_CHANNELS)


def _weekly(d):
    return d >= WEEKLY_START


def _week_offset(T):
    slug = os.path.basename(os.path.dirname(os.path.abspath(T.__file__)))
    return getattr(T, "LONG_WEEKDAY_OFFSET", WEEKLY_OFFSETS.get(slug, 0)) % WEEK


def _week_pos(T, d):
    """Days since this channel's last weekly long video (0 = a long-video day)."""
    return ((d - WEEKLY_START).days - _week_offset(T)) % WEEK


def _old_feature_number(T, d):
    return (_rules_day(d) - _offset(T)) // _every(T)


def is_feature_day(T, d):
    if _weekly(d):
        return _week_pos(T, d) == 0
    return (_rules_day(d) - _offset(T)) % _every(T) == 0


def is_short_day(T, d):
    """Shorts: every day before WEEKLY_START, then days 2/4/6 after the long."""
    return not _weekly(d) or _week_pos(T, d) in SHORT_WEEK_DAYS


def next_feature_day(T, d):
    while not is_feature_day(T, d):
        d += timedelta(days=1)
    return d


def next_short_day(T, d):
    while not is_short_day(T, d):
        d += timedelta(days=1)
    return d


def feature_number(T, d):
    """0-based index of the feature due on (or most recently before) day d."""
    if not _weekly(d):
        return _old_feature_number(T, d)
    issued = _old_feature_number(T, WEEKLY_START - timedelta(days=1)) + 1
    return issued + ((d - WEEKLY_START).days - _week_offset(T)) // WEEK


def short_number(T, d):
    """0-based index of the Short due on (or most recently before) day d."""
    if not _weekly(d):
        return _rules_day(d)
    issued = _rules_day(WEEKLY_START)  # one Short a day until then
    days = (d - WEEKLY_START).days
    in_window = sum(1 for x in range(days + 1)
                    if (x - _week_offset(T)) % WEEK in SHORT_WEEK_DAYS)
    return issued + in_window - 1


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


def nothing_due(T, d, slot):
    """Why scheduled slot 0/1 produces nothing on day d (for the run log)."""
    if slot == 0:
        return (f"No feature on {d}: next one {next_feature_day(T, d)}. Nothing to produce.")
    return f"No Short on {d}: next one {next_short_day(T, d)}. Nothing to produce."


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


def acestep_wanted(T, theme, fmt, env=None):
    """Use ACE-Step for this upload? Only for formats the channel opted in
    (themes.ACESTEP_FORMATS) and only when the workflow has made ACE-Step
    available (ACESTEP_BIN + ACESTEP_MODELS)."""
    env = os.environ if env is None else env
    if fmt not in getattr(T, "ACESTEP_FORMATS", ()):
        return False
    binary, models = env.get("ACESTEP_BIN", ""), env.get("ACESTEP_MODELS", "")
    return bool(binary and os.path.exists(binary) and models and os.path.isdir(models))


def render_ai_music(T, theme, seconds, seed, variant, stem, audio, library_track=None):
    """ACE-Step music blended with layers our own code makes: the theme's
    pitch-free nature bed and, for wellness themes, the exact tones/beats.
    library_track: use that ready-made library track instead of rendering.
    Returns a description of our layers ("" if none) or None on failure."""
    gta = os.path.join(SCRIPTS, "generate_theme_audio.py")
    extra, layers = [], []
    preset = acestep_ambience(T, theme)
    if preset:
        bed = f"{stem}_bed.wav"
        try:
            run([sys.executable, gta, "--theme", preset, "--seconds", str(seconds),
                 "--seed", str(seed), "--out", bed] + variant)
            extra += ["--bed", bed]
            layers.append("nature ambience")
        except subprocess.CalledProcessError:
            print("  ! nature bed failed; AI music without it")
    tone_args = T.synth_args(theme)
    if tone_args:
        tones = f"{stem}_tones.wav"
        try:
            run([sys.executable, gta, "--theme", "none", "--seconds", str(seconds),
                 "--seed", str(seed), "--out", tones] + variant + tone_args)
            extra += ["--tones", tones] + (["--tones-lead"] if theme["synth"] == "none" else [])
            carrier = theme.get("tone") or theme.get("carrier")
            if carrier:
                extra += ["--key-root", key_root_for(str(carrier).split(",")[0])]
            layers.append("exact frequency tones")
        except subprocess.CalledProcessError:
            print("  ! tone layer failed; skipping AI music for this wellness upload")
            return None
    if library_track:  # a ready-made library track: no live ACE-Step render
        cmd = [sys.executable, os.path.join(SCRIPTS, "library_audio.py"), "--mode", "short",
               "--tracks", library_track, "--seconds", str(seconds), "--seed", str(seed),
               "--out", audio] + extra
    else:
        cmd = [sys.executable, os.path.join(SCRIPTS, "acestep_audio.py"),
               "--caption", acestep_caption(T, theme), "--seconds", str(seconds),
               "--seed", str(seed), "--out", audio] + variant + extra
    try:
        run(cmd)
    except subprocess.CalledProcessError:
        return None
    return " and ".join(layers)


LIBRARY_LONG_TRACKS = 8  # library tracks chained into one long video's music bed


def library_tracks(ch, theme, fmt):
    """This theme's AI music library tracks, if the channel uses the library
    for this format (themes.LIBRARY_FORMATS, default both) and it is mounted."""
    import music_library as ML
    if fmt not in getattr(ch.T, "LIBRARY_FORMATS", ("short", "long")):
        return []
    return ML.list_tracks(ML.root(), ch.slug, theme["key"])


def mix_library_into_long(audio, tracks, volume, seed, loop):
    """Lay library tracks under a long video's synth soundscape (in place).
    Returns the disclosure's layer text, or None if it failed (synth kept)."""
    import music_library as ML
    picks = ML.pick_tracks(tracks, LIBRARY_LONG_TRACKS, volume, seed)
    try:
        run([sys.executable, os.path.join(SCRIPTS, "library_audio.py"), "--mode", "long",
             "--tracks"] + picks + ["--seed", str(seed),
                                    "--under", audio, "--out", audio] + (["--loop"] if loop else []))
    except subprocess.CalledProcessError:
        print("  ! library music mix failed; keeping the synth soundscape alone")
        return None
    return "the theme's soundscape"


def _from_bank(bank_key, stem):
    """Copy this upload's ready-made picture (+ depth) out of the picture bank."""
    import picture_bank as PB
    hit = PB.lookup(PB.root(), *bank_key)
    if not hit:
        return None
    picture, depth, meta = hit
    scene = f"{stem}_scene.png"
    shutil.copyfile(picture, scene)
    depth_out = None
    if depth:
        depth_out = f"{stem}_depth.png"
        shutil.copyfile(depth, depth_out)
    model = meta.get("model", PB.MODEL_LABEL)
    print(f"  picture bank: {os.path.basename(picture)} ({model})")
    return scene, depth_out, model


def make_scene(theme_name, topic, width, height, seed, stem, bank_key=None):
    """(scene, depth, model): this upload's AI picture, its depth map and the
    model that made it -- to animate with make_animated_video --image.
    bank_key=(slug, day, fmt): a scheduled upload first takes its picture from
    the picture bank (picture_bank.py); otherwise imagee makes one now.
    (None, None, None) when neither works -- the generative cloud is used."""
    import imagee_client
    if bank_key:
        hit = _from_bank(bank_key, stem)
        if hit:
            return hit
    if not imagee_client.enabled():
        return None, None, None
    prompt = imagee_client.scene_prompt(theme_name, topic)
    scene = imagee_client.generate_scene(prompt, width, height, seed, f"{stem}_scene.png")
    if not scene:
        return None, None, None
    return scene, imagee_client.generate_depth(scene, f"{stem}_depth.png"), "SDXS"


def picture_args(scene, depth):
    """make_animated_video.py flags that animate the imagee picture, if any."""
    return (["--image", scene] if scene else []) + (["--depth", depth] if scene and depth else [])


def montage_args(bank_key, stem, scene):
    """--montage flags for a scheduled Short's extra bank pictures (parts 2..),
    copied next to the upload; [] for long videos or when there are none."""
    if not (scene and bank_key and bank_key[2] == "short"):
        return []
    import picture_bank as PB
    args = []
    for k, (picture, depth) in enumerate(PB.lookup_parts(PB.root(), *bank_key), start=2):
        copy = f"{stem}_scene{k}.png"
        shutil.copyfile(picture, copy)
        spec = copy
        if depth:
            shutil.copyfile(depth, f"{stem}_depth{k}.png")
            spec += f",{stem}_depth{k}.png"
        args += ["--montage", spec]
    if args:
        print(f"  montage: {1 + len(args) // 2} scenes from the picture bank")
    return args


def long_hours_for(T, d):
    """Hours for the feature due on day d if this channel makes hours-long
    features (LONG_HOURS_CYCLE, e.g. (3, 8, 10) -> successive features run 3h,
    8h, 10h, 3h, ...), else None for the standard 14:30 feature."""
    cycle = getattr(T, "LONG_HOURS_CYCLE", ())
    return cycle[feature_number(T, d) % len(cycle)] if cycle else None


def produce_one(ch, theme, fmt, out_dir, seed, run_date, volume=None, hours=None, bank=False):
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
    library = library_tracks(ch, theme, fmt)
    if fmt == "short" and library:
        import music_library as ML
        ai_layers = render_ai_music(T, theme, duration, seed, variant, stem, audio,
                                    ML.pick_track(library, volume, seed))
        engine = "acestep-library" if ai_layers is not None else engine
    if engine == "synth" and acestep_wanted(T, theme, fmt):
        ai_layers = render_ai_music(T, theme, duration, seed, variant, stem, audio)
        if ai_layers is not None:
            engine = "acestep"
        else:
            print("  ! ACE-Step render failed; using the synth for this upload")
    if engine == "synth":
        run([sys.executable, os.path.join(SCRIPTS, "generate_theme_audio.py"),
             "--theme", theme["synth"]] + length +
            ["--seed", str(seed), "--out", audio] + variant + T.synth_args(theme))
        if fmt == "long" and library:
            ai_layers = mix_library_into_long(audio, library, volume, seed, loop=bool(hours))
            engine = "synth+library" if ai_layers is not None else engine
    import watermark  # inaudible proof-of-ownership code in the final audio
    watermark.embed(audio, ch.slug, run_date, fmt, volume, seed, loop=bool(hours))
    bank_key = (ch.slug, run_date, fmt) if bank else None  # scheduled uploads only
    scene, depth, model = make_scene(theme["name"], T.topic_for(key), width, height, seed,
                                     stem, bank_key)
    # Features get their own thumbnail, rendered from this upload's seed (Shorts
    # use a video frame). On an unverified channel it is made first and shown as
    # the video's opening seconds, since YouTube won't take it as a thumbnail.
    thumbnail, intro = None, []
    if fmt == "long":
        label = f"{hours} HOURS" if hours else None
        if not is_verified(ch):
            thumbnail = make_feature_thumbnail(ch, key, thumb, seed, volume, label, scene)
            intro = ["--intro-image", thumbnail, "--intro-seconds", str(INTRO_SECONDS)]
    run([sys.executable, os.path.join(SCRIPTS, "make_animated_video.py"),
         "--audio", audio, "--duration-seconds", str(duration),
         "--width", str(width), "--height", str(height),
         "--color", T.ACCENT_COLORS[key], "--icon", os.path.join(ch.brand, "icon.png"),
         "--topic", T.topic_for(key)] + segment + variant + picture_args(scene, depth) +
        montage_args(bank_key, stem, scene) + intro + ["--seed", str(seed), "--out", video])
    vol = ["--volume", str(volume)] if volume else []
    hrs = ["--hours", str(hours)] if hours else []
    ai = ["--ai-music", "--ai-layers", ai_layers] if engine != "synth" else []
    ai += ["--ai-visuals", model] if scene else []
    run([sys.executable, ch.script("make_metadata.py"),
         "--theme", key, "--format", fmt, "--out", meta] + vol + hrs + ai)
    import production_notes  # what was made for THIS video (true facts), under the first line
    notes_text = production_notes.build(
        theme, fmt, volume, run_date, seed, engine, ai_layers, model, bool(scene),
        production_notes.scene_prompt_for(bank_key, theme["name"], T.topic_for(key)),
        hours=hours, duration=duration, audio_loop_s=LONG_AUDIO_LOOP_SECONDS,
        segment_s=LONG_SEGMENT_SECONDS)
    production_notes.add_to_metadata(meta, notes_text)
    production_notes.add_angle_to_title(meta, production_notes.title_angle(
        production_notes.scene_prompt_for(bank_key, theme["name"], T.topic_for(key)), seed))
    import gpt_copy  # creative text for THIS video (OPEN_AI_API), checked in code
    if not gpt_copy.enrich_metadata(meta, theme, fmt, volume, seed, notes_text):
        import llm_copy  # fallback: optional OpenRouter paragraph (OPENROUTER_API_KEY)
        llm_copy.enrich_metadata(meta, T.BRAND_NAME, theme, fmt, volume, seed)

    if fmt == "long" and thumbnail is None:
        thumbnail = make_feature_thumbnail(ch, key, thumb, seed, volume, label, scene)
    thumbnail_rel = os.path.relpath(thumbnail, ROOT) if thumbnail else None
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
        "scene": os.path.relpath(scene, ROOT) if scene else None,
        "thumbnail_in_video": bool(intro),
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

    def one(theme, fmt, s, volume=None, bank=False):
        return produce_one(ch, theme, fmt, args.out_dir, s, run_date, volume, hours, bank)

    results = []
    if args.slot is not None:
        pick = scheduled_slot(T, run_date, args.slot)
        if pick is None:
            print(nothing_due(T, run_date, args.slot))
            return
        theme, fmt, vol = pick
        print(f"Slot {args.slot} for {run_date}: {theme['key']} {fmt} Vol. {vol}")
        results.append(one(theme, fmt, seed + args.slot, vol, bank=True))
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
SCENE_THUMB_LEVEL = 0.75  # an imagee scene behind the headline, dimmed for contrast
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


SCENE_THUMB_TRIM = 0.04  # cut the picture's outer 4%, as the video's zoom hides it too


def _scene_background(path, rng, jitter):
    """The picture the video animates, edges trimmed (where an AI model's stray
    marks sit) and dimmed so the headline reads."""
    import tempfile

    from PIL import Image, ImageEnhance
    with Image.open(path) as im:
        im = im.convert("RGB")
        dx, dy = int(im.width * SCENE_THUMB_TRIM), int(im.height * SCENE_THUMB_TRIM)
        trimmed = im.crop((dx, dy, im.width - dx, im.height - dy))
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        trimmed.save(tmp.name)
    try:
        base = _photo_background(tmp.name, rng, jitter)
    finally:
        os.remove(tmp.name)
    return ImageEnhance.Brightness(base).enhance(SCENE_THUMB_LEVEL)


def render_thumbnail(T, style, key, out_path, seed=None, volume=None, length_label=None,
                     scene=None):
    """scene: optional imagee picture, used instead of the style's noise/photo
    background. Hand-made art is finished and is never replaced."""
    import numpy as np
    from PIL import Image, ImageDraw
    ch = Channel(T)
    jitter = seed is not None
    rng = np.random.default_rng(seed if jitter else zlib.crc32(key.encode()))

    if key in style.get("hand_made", ()) or key not in style["headlines"]:
        src = os.path.join(ch.thumbs_gen, f"{key}.png")
        if not os.path.exists(src):
            src = os.path.join(ch.brand, "thumbnail_1280x720.png")
        img = Image.open(src).convert("RGB").resize((THUMB_W, THUMB_H))
        img = grade_and_badge(img, volume, style["pill_fill"], rng, length_label) if jitter else img
    else:
        if scene:
            base = _scene_background(scene, rng, jitter)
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
    p.add_argument("--scene", default=None,
                   help="with --theme: the upload's imagee picture, used as the background")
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
        # returns 403 -- never fail the upload over an optional extra. An
        # unverified channel's thumbnail is already the video's opening seconds.
        if man.get("thumbnail") and not is_verified(ch):
            man["thumbnail_status"] = "in-video intro (channel not verified)"
        elif man.get("thumbnail"):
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
        if args.privacy == "public":  # cross-post to the channel's Facebook Page
            import facebook_upload
            man["facebook_status"] = facebook_upload.publish(ch.slug, man, meta, video)
        with open(mpath, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=2)
        print(f"  -> https://youtu.be/{video_id}  (status: {man['status']})")
