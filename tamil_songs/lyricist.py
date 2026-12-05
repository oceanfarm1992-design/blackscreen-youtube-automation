"""Tamil song lyrics written by GPT (the same OpenAI model and key the Tamil
channel's script writer uses), checked by plain Python before anyone hears them.

write_song(): one theme + a mood -> GPT writes the lyrics in the song's fixed
shape (hum intro, verse, rising pre-chorus, chorus, final chorus that brings
the hook back) -> GPT corrects its own draft as a Tamil editor -> problems()
rejects anything that breaks the rules (retry, best draft kept). The music
style for each mood is fixed here (what the listener liked), never left to GPT.
Songs come out "approved": false -- a person approves them before any credits
are spent.
"""
import json
import re
from typing import Callable, Optional

import songs as S

WRITER_MODEL = "gpt-6.2-sol"      # the Tamil channel's writer model
OPENAI_KEY_ENV = "OPEN_AI_API"    # in the Modal secret "Facebook"
MAX_LINE_CHARS = 30               # short, singable lines (letters, no spaces)
# Words this music model sang badly in tests: avoid them (add more as found).
HARD_WORDS = ("மறக்காதே", "வியர்வை")
BANNED = ("தற்கொலை", "கொலை", "இரத்தம்", "ரத்தம்", "போதை", "ஆயுதம்", "துப்பாக்கி")

# Music style per mood: taken from the songs the listener approved by ear.
MOODS = {
    "sad": {
        "styles": ["melancholic Tamil film melody, fully sung (not spoken)",
                   "emotional male singer with long sustained notes and soft vibrato",
                   "memorable flowing melody with a strong singable chorus",
                   "acoustic guitar, piano, bamboo flute, soft strings",
                   "gentle tabla groove, light bass", "warm, emotional mix", "80 bpm", "A minor"],
        "avoid": ["spoken word", "narration", "talking", "rap", "heavy drums", "loud", "dance"],
        "feel": "sad in the verse, lifting into hope in the chorus",
        "shape": [("Intro Hum", 6, 1), ("Verse", 24, 4), ("Pre-Chorus", 8, 1),
                  ("Chorus", 25, 4), ("Final Chorus", 22, 3)],
    },
    "energetic": {
        "styles": ["high-energy Tamil motivational anthem",
                   "powerful male lead vocals with a group chant",
                   "punchy drums with thavil and parai percussion", "heavy bass",
                   "bright brass and synth stabs", "loud modern mix, stadium energy",
                   "124 bpm", "D minor"],
        "avoid": ["slow ballad", "soft", "lo-fi", "acoustic only"],
        "feel": "fierce, proud and unstoppable",
        "shape": [("Intro Chant", 8, 1), ("Verse", 22, 4), ("Pre-Chorus", 10, 1),
                  ("Chorus", 25, 4), ("Final Chorus", 20, 2)],
    },
}

SYSTEM = (
    "You write original Tamil song lyrics to be sung by an AI singer.\n"
    "Rules:\n"
    "- Tamil script only: no English words, no Latin letters, no digits.\n"
    f"- Short singable lines: at most {MAX_LINE_CHARS} Tamil letters per line, natural "
    "spoken-everyday Tamil words that are easy to sing clearly; end lines in rhyme where "
    "you can (for example -ஏனே / -ஏனே, -ஆதே / -ஆதே).\n"
    "- The first line of the Chorus is the hook: the Final Chorus starts with the same line.\n"
    "- Intro and Pre-Chorus lines are short hums or calls like 'ஆ... ம்ம்ம்...' or "
    "'ஓ... மனமே...'.\n"
    "- Completely original: never copy or echo lines from film songs, poems, scriptures "
    "or famous people; no religion, politics, violence or medical claims.\n"
    f"- Avoid these words (the singer pronounces them badly): {', '.join(HARD_WORDS)}.\n"
    "- Correct Tamil spelling and grammar; never invent words.\n"
    "Answer with JSON only."
)
REVIEW = (
    "You are a careful Tamil lyric editor. Fix every spelling or grammar mistake, every "
    "invented or unclear word, any line that is hard to sing or too long, and anything "
    "that sounds unnatural when sung. Keep the theme, the section names and the number of "
    "lines in each section; keep the hook as the first line of both choruses. Reply with "
    'the corrected song as JSON: {"title": "...", "sections": {"<name>": ["line", ...]}}'
)


def song_prompt(theme_ta: str, theme_en: str, mood: str) -> list:
    m = MOODS[mood]
    shape = ", ".join(f'"{name}": {n} line(s)' for name, _, n in m["shape"])
    user = (f"Theme: {theme_ta} ({theme_en}). Mood: {m['feel']}.\n"
            f"Write the song with exactly these sections and line counts: {shape}.\n"
            'Reply as JSON: {"title": "short Tamil title", "sections": {"<section name>": '
            '["line", ...], ...}}')
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def review_prompt(draft: dict, theme_ta: str, theme_en: str) -> list:
    user = f"Theme: {theme_ta} ({theme_en}).\nSong:\n{json.dumps(draft, ensure_ascii=False)}"
    return [{"role": "system", "content": REVIEW}, {"role": "user", "content": user}]


def parse(text: str) -> Optional[dict]:
    text = (text or "").split("</think>")[-1]
    a, b = text.find("{"), text.rfind("}")
    if a == -1 or b <= a:
        return None
    try:
        d = json.loads(text[a:b + 1])
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("sections"), dict):
        return None
    sections = {str(k): [str(x).strip() for x in v if str(x).strip()]
                for k, v in d["sections"].items() if isinstance(v, list)}
    return {"title": str(d.get("title", "")).strip(), "sections": sections}


def to_song(draft: dict, sid: str, mood: str, theme_en: str) -> dict:
    """The draft in the song-file shape, with this mood's fixed music style."""
    m = MOODS[mood]
    return {"id": sid, "title": draft["title"], "meaning": theme_en, "approved": False,
            "written_by": WRITER_MODEL, "styles": list(m["styles"]), "avoid": list(m["avoid"]),
            "sections": [{"name": name, "seconds": sec, "styles": [],
                          "lines": draft["sections"].get(name, [])}
                         for name, sec, _ in m["shape"]]}


def problems(draft: Optional[dict], mood: str, existing: list = ()) -> list:
    """Everything that makes a draft unusable; [] means it passes."""
    if not draft:
        return ["not valid JSON"]
    out = []
    m = MOODS[mood]
    secs = draft["sections"]
    for name, _, n in m["shape"]:
        lines = secs.get(name, [])
        if len(lines) != n:
            out.append(f"{name}: {len(lines)} lines, wanted {n}")
        for line in lines:
            letters = len(re.sub(r"[^஀-௿]", "", line))
            if re.search(r"[A-Za-z0-9]", line):
                out.append(f"{name}: English letters or digits ({line})")
            if letters > MAX_LINE_CHARS:
                out.append(f"{name}: line too long ({line})")
            if not letters:
                out.append(f"{name}: no Tamil ({line})")
            out += [f"{name}: avoid {w} ({line})" for w in HARD_WORDS if w in line]
            out += [f"{name}: banned word {w}" for w in BANNED if w in line]
    chorus, final = secs.get("Chorus") or [""], secs.get("Final Chorus") or [""]
    if chorus[0] != final[0]:
        out.append("the Final Chorus must start with the hook (first Chorus line)")
    if not draft["title"] or re.search(r"[A-Za-z]", draft["title"]):
        out.append("bad title")
    used = {l for s in existing for sec in s.get("sections", []) for l in sec.get("lines", [])
            if len(re.sub(r"[^஀-௿]", "", l)) > 8}
    for name, lines in secs.items():
        if name in ("Chorus", "Final Chorus", "Verse"):
            out += [f"{name}: repeats an earlier song ({l})" for l in lines if l in used]
    return out


def write_song(ask: Callable, theme_ta: str, theme_en: str, mood: str, sid: str,
               existing: list = (), tries: int = 3):
    """(song, problems): the best of up to `tries` written-and-corrected drafts."""
    best = None
    for _ in range(tries):
        first = parse(ask(song_prompt(theme_ta, theme_en, mood)))
        if not first:
            continue
        fixed = parse(ask(review_prompt(first, theme_ta, theme_en))) or first
        probs = problems(fixed, mood, existing)
        if best is None or len(probs) < len(best[1]):
            best = (fixed, probs)
        if not probs:
            break
    if not best:
        return None, ["no usable draft"]
    song = to_song(best[0], sid, mood, theme_en)
    return song, best[1] + S.problems(dict(song, approved=True))
