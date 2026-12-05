"""Tamil songs with Eleven Music (ElevenLabs) -- the logic, free of Modal so it
can be tested anywhere. tamil_songs_app.py runs it on Modal with the
`elevenlabs` secret.

A song = original Tamil lyrics in sections (verse / chorus ...), each with its
own length, plus a style. Nothing is generated until the song file says
"approved": true -- the lyrics are checked by a person first.
After generation, ElevenLabs speech-to-text (Scribe, Tamil) writes down what
was actually sung and we compare it with the lyrics.
"""
import difflib
import json
import re

API = "https://api.elevenlabs.io/v1"
MUSIC_MODEL = "music_v1"
STT_MODEL = "scribe_v1"
CHECK_PIECE_SECONDS = 10      # lyric check in short pieces (no transcriber loops)
CREDITS_PER_MINUTE = 900          # Eleven Music in the app (ElevenLabs pricing page)
KEY_NAMES = ("ELEVENLABS_API_KEY", "ELEVENLAPS_API", "ELEVENLABS_API", "XI_API_KEY",
             "ELEVENLABS_KEY")
# Never imitate a real singer, composer or film song (Content ID, rights).
BANNED_STYLE = re.compile(r"\b(in the style of|like|sounds like|cover of|remix of)\b", re.I)
SECTION_MS = (3000, 120000)


def api_key(env):
    """The ElevenLabs key from whichever name the Modal secret uses."""
    for name in KEY_NAMES:
        if env.get(name, "").strip():
            return env[name].strip()
    for name, value in env.items():           # any other ELEVEN... name
        if name.upper().startswith("ELEVEN") and value.strip():
            return value.strip()
    raise KeyError(f"no ElevenLabs key in the secret (looked for {', '.join(KEY_NAMES)})")


def problems(song):
    """What is wrong with a song entry (empty = ready)."""
    out = []
    if not song.get("approved"):
        out.append("not approved yet (set \"approved\": true after checking the lyrics)")
    sections = song.get("sections") or []
    if not sections:
        out.append("no sections")
    for s in sections:
        ms = int(s.get("seconds", 0) * 1000)
        if not SECTION_MS[0] <= ms <= SECTION_MS[1]:
            out.append(f"section {s.get('name')}: length must be 3-120 seconds")
        for line in s.get("lines", []):
            if re.search(r"[A-Za-z0-9]", line):
                out.append(f"section {s.get('name')}: only Tamil words in lyrics ({line!r})")
    for style in song.get("styles", []):
        if BANNED_STYLE.search(style):
            out.append(f"style {style!r}: no 'in the style of / like' (no imitating artists)")
    return out


def seconds(song):
    return sum(s["seconds"] for s in song["sections"])


def credits(songs):
    """Estimated credits for generating these songs (plus a little for the check)."""
    return round(sum(seconds(s) for s in songs) / 60 * CREDITS_PER_MINUTE)


# Pronunciation test (same chorus three ways, checked by Tamil speech-to-text):
# as before 90% (it even sang "Victory" for வெற்றி), these diction styles 98%,
# lyrics in English letters 91% (worst on ழ). So: Tamil script + these, always.
DICTION = ["native Tamil singer with clear, careful Tamil pronunciation, every word distinct",
           "dry, upfront lead vocal, little reverb"]
NO_DICTION = ["English vocals", "English words", "slurred words", "explicit"]


def composition_plan(song):
    """The Eleven Music composition plan: global styles + timed sections."""
    return {
        "positive_global_styles": list(song["styles"]) + DICTION + ["Tamil lyrics, sung in Tamil"],
        "negative_global_styles": list(song.get("avoid", [])) + NO_DICTION,
        "sections": [{"section_name": s["name"],
                      "positive_local_styles": list(s.get("styles", [])),
                      "negative_local_styles": [],
                      "duration_ms": int(s["seconds"] * 1000),
                      "lines": list(s.get("lines", []))} for s in song["sections"]],
    }


def lyrics_text(song):
    return " ".join(line for s in song["sections"] for line in s.get("lines", []))


def _norm(text):
    """Tamil letters only (no spaces, punctuation or Latin), for comparing."""
    return "".join(ch for ch in text if "஀" <= ch <= "௿")


def lyric_match(expected, heard):
    """0..1: how much of the written lyrics was actually sung (character level)."""
    a, b = _norm(expected), _norm(heard)
    if not a:
        return 0.0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return round(sum(m.size for m in sm.get_matching_blocks()) / len(a), 3)


def looks_stuck(heard):
    """Speech-to-text sometimes loops on a held vowel over music and writes
    the same word hundreds of times ("ஓ ஓ ஓ ..."). Then the check says
    nothing about the lyrics: a person has to listen."""
    words = re.findall(r"[\u0b80-\u0bff]+", heard or "")
    if len(words) < 20:
        return False
    top = max(words.count(w) for w in set(words))
    return top / len(words) > 0.5


def verdict(score):
    return ("clear" if score >= 0.75 else "partly clear" if score >= 0.5
            else "unclear -- listen carefully")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
