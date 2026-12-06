"""A "made for this video" paragraph at the top of every music-channel
description, built only from facts that are true for THAT upload: the day and
Vol. number, the exact tones and beat in the sound, what the music was
(AI track + our own layers, or our own synthesizer), the picture's own view /
hour / weather / light / palette, and (hours-long videos) how the length is
built. Nothing is invented: a fact that isn't known is left out.

The wording rotates with the render seed, so even two videos with the same
facts don't read the same. add_to_metadata() puts the paragraph right under
the description's first line, ahead of the shared theme text.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

OPENERS = ("Made for this video:", "What went into this video:", "Production notes:",
           "How this one was made:", "This upload's recipe:")
EMOJI = "\U0001F39B️"  # control knobs


def _pick(options, seed, salt=0):
    return options[(abs(int(seed)) + salt) % len(options)]


def picture_details(prompt):
    """[view, hour, weather, light, palette] of a picture-bank prompt
    (picture_bank.prompt_for): each is the option from the bank's own lists
    that the prompt contains (some options hold commas, so no splitting)."""
    if not prompt or not prompt.startswith("a peaceful scene"):
        return []
    try:
        import picture_bank as PB
        lists = (PB.VIEWS, PB.TIMES, PB.WEATHER, PB.LIGHTS)
        found = [next((o for o in opts if o and o in prompt), None) for opts in lists]
        pal = next((f"a palette of {o}" for o in PB.PALETTES if f"a palette of {o}" in prompt), None)
    except Exception:  # noqa: BLE001
        return []
    return [x for x in found + [pal] if x]


def scene_prompt_for(bank_key, theme_name, topic):
    """The prompt of the picture this upload used: the bank's record when the
    picture came from the bank, else the live prompt of imagee_client."""
    try:
        import picture_bank as PB
        hit = PB.lookup(PB.root(), *bank_key) if bank_key else None
        if hit and hit[2].get("prompt"):
            return hit[2]["prompt"]
    except Exception:  # noqa: BLE001 -- notes must never block an upload
        pass
    try:
        import imagee_client
        return imagee_client.scene_prompt(theme_name, topic)
    except Exception:  # noqa: BLE001
        return ""


def sound_sentence(theme, engine, ai_layers, seed):
    tone, beat = theme.get("tone"), theme.get("beat")
    bits = []
    if tone:
        bits.append(f"{str(tone).replace(',', ' + ')} Hz tone{'s' if ',' in str(tone) else ''}")
    if beat:
        kind = theme.get("beat_type", "binaural")
        bits.append(f"a {beat} {kind} beat")
    if theme.get("bowl"):
        bits.append("Tibetan singing-bowl strikes")
    exact = (" and ".join(bits)) if bits else ""
    if engine and engine != "synth":
        if ai_layers == "the theme's soundscape":
            layers = " laid over our own synthesized soundscape"
        else:
            layers = f" with {ai_layers} from our own Python audio code" if ai_layers else ""
        music = _pick(("the music is an ACE-Step 1.5 AI track{}",
                       "an ACE-Step 1.5 AI track carries the music{}"), seed).format(layers)
    else:
        music = _pick(("the music is composed by our own Python synthesizer",
                       "everything you hear is composed by our own Python synthesizer"), seed)
    if exact:
        return f"Sound: {exact}; {music}."
    return f"Sound: {music}."


def picture_sentence(details, model, scene_made):
    if not scene_made:
        return "Visuals: slow animation drawn by our own code."
    if details:
        return (f"Picture: a scene made just for this video with {model or 'an AI image model'} — "
                f"{', '.join(details)} — then animated by our own code.")
    return (f"Picture: a scene made just for this video with {model or 'an AI image model'}, "
            "then animated by our own code.")


def structure_sentence(fmt, hours, duration, audio_loop_s, segment_s):
    if fmt == "short":
        return ""
    if hours:
        article = "an" if hours in (8, 11, 18) else "a"
        return (f"Length: {article} {hours}-hour session built from a {round(audio_loop_s / 60)}-minute "
                f"seamless sound loop and a {round(segment_s / 60)}-minute animation loop "
                "— a long, steady bed for sleep or work, not a changing playlist.")
    return f"Length: {round(duration / 60)} minutes of continuous sound."


def build(theme, fmt, volume, run_date, seed, engine, ai_layers, model, scene_made, prompt,
          hours=None, duration=0, audio_loop_s=900, segment_s=3600):
    """The paragraph (one string, 2-4 sentences), or "" if nothing is known."""
    when = f"{run_date:%-d %B %Y}"
    made = (f"Vol. {volume} of {theme['name']}, made on {when}." if volume
            else f"{theme['name']}, made on {when}.")
    parts = [made, sound_sentence(theme, engine, ai_layers, seed),
             picture_sentence(picture_details(prompt), model, scene_made),
             structure_sentence(fmt, hours, duration, audio_loop_s, segment_s)]
    return f"{EMOJI} {_pick(OPENERS, seed)} " + " ".join(p for p in parts if p)


def add_to_metadata(meta_path, text):
    """Insert the paragraph under the description's first line. Never raises."""
    try:
        if not text:
            return False
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        head, sep, rest = meta["description"].partition("\n\n")
        desc = f"{head}\n\n{text}{sep}{rest}" if sep else f"{head}\n\n{text}"
        if len(desc) > 4900:
            return False
        meta["description"], meta["production_notes"] = desc, text
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"  + {text}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  (production notes skipped: {e})")
        return False


# ---- title angle: the picture's own hour / weather / light, in title words ----

TITLE_WORDS = {
    # picture_bank.TIMES
    "deep night": "Deep Night", "blue hour just after sunset": "Blue Hour", "late dusk": "Late Dusk",
    "moonlit midnight": "Moonlit Midnight", "the hour before dawn": "Before Dawn",
    "a dim, overcast evening": "Overcast Evening",
    # picture_bank.WEATHER
    "light rain": "Light Rain", "drifting mist": "Drifting Mist", "a clear, starry sky": "Starry Sky",
    "softly falling snow": "Falling Snow", "gentle fog": "Gentle Fog",
    "the calm after rain, with wet reflections": "After the Rain", "a still, windless air": "Still Air",
    # picture_bank.LIGHTS
    "warm candlelight": "Candlelight", "pale silver moonlight": "Silver Moonlight",
    "a glowing lantern": "Lantern Glow", "faint aurora light": "Aurora Light",
    "distant warm windows": "Warm Windows", "soft bioluminescent glow": "Soft Glow",
    "embers of a dying fire": "Dying Embers",
}
ANGLE_PAIRS = (("time", "light"), ("time", "weather"), ("weather", "light"))


def title_terms(prompt):
    """{"time", "weather", "light"} -> short title words, for what the picture
    prompt (picture_bank.prompt_for) actually contains."""
    if not prompt or not prompt.startswith("a peaceful scene"):
        return {}
    try:
        import picture_bank as PB
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for name, options in (("time", PB.TIMES), ("weather", PB.WEATHER), ("light", PB.LIGHTS)):
        hit = next((o for o in options if o in prompt), None)
        if hit and hit in TITLE_WORDS:
            out[name] = TITLE_WORDS[hit]
    return out


def title_angle(prompt, seed):
    """E.g. 'Before Dawn & Candlelight': two of the picture's three moods,
    which two rotating with the seed. None if the picture's mood is unknown."""
    terms = title_terms(prompt)
    for k in range(len(ANGLE_PAIRS)):
        a, b = ANGLE_PAIRS[(abs(int(seed)) + k) % len(ANGLE_PAIRS)]
        if a in terms and b in terms:
            return f"{terms[a]} & {terms[b]}"
    return next(iter(terms.values()), None)


def with_angle(title, angle, limit=100):
    """The title with ' · angle' just before its '#shorts' / last ' | ' tail
    (keywords stay first). A long title with no room swaps its generic tail
    ('| Visualizer') for the angle; a shorter angle is tried; unchanged if
    nothing fits."""
    if not angle:
        return title
    for text in (angle, angle.split(" & ")[0]):
        if title.endswith(" #shorts"):
            tries = [f"{title[:-len(' #shorts')]} · {text} #shorts"]
        elif " | " in title:
            head, _, tail = title.rpartition(" | ")
            tries = [f"{head} · {text} | {tail}", f"{head} · {text}"]
        else:
            tries = [f"{title} · {text}"]
        for new in tries:
            if len(new) <= limit:
                return new
    return title


def add_angle_to_title(meta_path, angle):
    """Put the angle into the metadata file's title. Never raises."""
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        new = with_angle(meta["title"], angle)
        if new == meta["title"]:
            return False
        meta["title"], meta["title_angle"] = new, angle
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"  + title: {new}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  (title angle skipped: {e})")
        return False


BANNED = re.compile(r"\b(heal|cure|treat|therap|anxiety|insomnia|baby|babies|kids?|children)\w*",
                    re.I)
