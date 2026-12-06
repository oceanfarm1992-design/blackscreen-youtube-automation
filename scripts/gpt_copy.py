"""Creative, different-every-time description text for the music channels,
written by GPT (the model and key the Tamil channel's writers already use:
secret "Facebook", OPEN_AI_API).

For each upload GPT writes four short pieces from THAT video's own facts
(theme, Vol., the production notes: tones, music, the picture's view / hour /
weather / light): a story paragraph, the theme's description, a "how to use"
line and a "perfect for" line. They replace the shared boilerplate; the
facts paragraph, hashtags and the channel footer (disclosures, disclaimer)
stay as built. Every piece is checked in code -- no health or kids words, no
AI/links/hashtags, no effect promises, sensible length -- and anything that
fails is dropped, leaving the standard text for that piece.

Never blocks an upload: no key, an API error or a bad answer just keeps the
standard text (and llm_copy's optional OpenRouter paragraph still runs).
"""
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import llm_copy  # noqa: E402  (its banned-word list is the shared rule)

API = "https://api.openai.com/v1/chat/completions"
MODEL = "gpt-6.2-sol"
KEY_ENV = "OPEN_AI_API"
TIMEOUT = 90
EMOJI_HOW = "\U0001F3A7"

LIMITS = {"story": (30, 90), "about": (12, 60), "how_to": (8, 40), "perfect_for": (5, 35)}
# Promises about effects ("will help you sleep") are claims we don't make.
_EFFECT = re.compile(r"\bwill (help|make|let)\b|\bhelps? (you|to)\b|\bfall asleep (faster|quickly)\b|"
                     r"\bsleep better\b|\bguarantee|\bscientific|\bclinical|\bdoctor|\bcure", re.I)
_BAD_START = re.compile(r"^(imagine|welcome|are you|do you|looking for)\b", re.I)

VOICES = ("a quiet second-person invitation", "a small scene told in the present tense",
          "a calm, precise observation of the sound", "a short sensory snapshot of the place",
          "an unhurried description as if narrating a photograph",
          "a gentle 'tonight' moment, no clichés")

SYSTEM = (
    "You write the description text for one ambient-music YouTube video. Be creative and specific "
    "-- no two videos should read alike -- but only use the facts you are given: never invent "
    "instruments, places, people, benefits or effects.\n"
    "Rules:\n"
    "- Plain, warm English. No hashtags, no links, no emoji, no calls to subscribe or like.\n"
    "- Never mention AI, models or how it was made (that is stated elsewhere).\n"
    "- No health, medical or healing words; no promises that the audio will make anyone sleep, "
    "relax or feel anything -- describe the sound and the setting, and offer uses softly "
    "('for evenings, reading, study').\n"
    "- Nothing about babies, children or kids.\n"
    "- Do not start with 'Imagine', 'Welcome' or a question.\n"
    "Answer with JSON only."
)


def build_prompt(theme, fmt, volume, notes, seed):
    voice = VOICES[abs(int(seed)) % len(VOICES)]
    angle = llm_copy.ANGLES[(abs(int(seed)) // 7 + (volume or 0)) % len(llm_copy.ANGLES)]
    kind = "a 59-second YouTube Short" if fmt == "short" else "a long ambient video"
    user = (
        f"This is {kind}.\n"
        f"Theme: {theme['name']} -- {theme['description']}\n"
        f"Volume: {volume or 1}\n"
        f"Facts for THIS video (all true): {notes or 'none beyond the theme'}\n\n"
        f"Style for this one: write the story as {voice}; let the mood come from: {angle}.\n"
        "Return JSON with exactly these keys:\n"
        '  "story": 2-3 sentences, 40-70 words, specific to this video\'s facts,\n'
        '  "about": 1-2 sentences describing the sound and setting in fresh words (not copied '
        "from the theme text above),\n"
        '  "how_to": one sentence on how to listen (e.g. volume, headphones or speakers, when), '
        "without starting 'How to use',\n"
        '  "perfect_for": one sentence naming 3-5 everyday uses, starting with "Perfect for".'
    )
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def ask_openai(messages, key):
    req = urllib.request.Request(
        API, data=json.dumps({"model": MODEL, "messages": messages}).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = json.loads(r.read().decode())
    return (data["choices"][0]["message"].get("content") or "")


def parse(text):
    text = (text or "").split("</think>")[-1]
    a, b = text.find("{"), text.rfind("}")
    if a == -1 or b <= a:
        return {}
    try:
        d = json.loads(text[a:b + 1])
    except ValueError:
        return {}
    return {k: " ".join(str(d[k]).split()) for k in LIMITS if isinstance(d.get(k), str) and d[k].strip()}


def problems(key, text):
    """Why a piece can't be used ([] = fine)."""
    out = []
    n = len(text.split())
    lo, hi = LIMITS[key]
    if not lo <= n <= hi:
        out.append(f"{key}: {n} words")
    hit = llm_copy._BANNED.search(text)
    if hit:
        out.append(f"{key}: contains '{hit.group(0)}'")
    if _EFFECT.search(text):
        out.append(f"{key}: effect claim '{_EFFECT.search(text).group(0)}'")
    if re.search(r"[\U0001F000-\U0001FFFF☀-➿]", text):
        out.append(f"{key}: emoji")
    if key == "story" and _BAD_START.match(text):
        out.append("story: cliché opening")
    if text[-1] not in ".!?":
        out.append(f"{key}: not a full sentence")
    if key == "perfect_for" and not text.startswith("Perfect for"):
        out.append("perfect_for: must start 'Perfect for'")
    return out


def usable(pieces):
    """{key: text} of the pieces that pass every check."""
    ok = {}
    for k, v in pieces.items():
        probs = problems(k, v)
        if probs:
            print(f"  (GPT {probs[0]})")
        else:
            ok[k] = v
    return ok


def apply(description, theme, pieces):
    """The description with the passing pieces swapped in for the shared text.
    The story goes right under the facts paragraph (or the first line)."""
    paras = description.split("\n\n")
    out, done = [], set()
    for p in paras:
        if "about" in pieces and p.strip() == theme["description"].strip():
            out.append(pieces["about"]); done.add("about")
        elif "how_to" in pieces and p.startswith(f"{EMOJI_HOW} How to use"):
            out.append(f"{EMOJI_HOW} How to use: {pieces['how_to']}"); done.add("how_to")
        elif "perfect_for" in pieces and p.startswith("Perfect for"):
            out.append(pieces["perfect_for"]); done.add("perfect_for")
        else:
            out.append(p)
    if "story" in pieces:
        at = next((i + 1 for i, p in enumerate(out) if p.startswith("\U0001F39B")), 1)
        out.insert(min(at, len(out)), pieces["story"]); done.add("story")
    return "\n\n".join(out), done


def enrich_metadata(meta_path, theme, fmt, volume, seed, notes="", env=None, ask=None):
    """Swap GPT's creative pieces into the description. True if the story was
    written (then the OpenRouter paragraph isn't needed). Never raises."""
    env = os.environ if env is None else env
    try:
        key = (env.get(KEY_ENV) or "").strip()
        if not key and ask is None:
            print(f"  (description: standard text -- no {KEY_ENV})")
            return False
        messages = build_prompt(theme, fmt, volume, notes, seed)
        raw = ask(messages) if ask else ask_openai(messages, key)
        pieces = usable(parse(raw))
        if not pieces:
            print("  (description: standard text -- GPT gave nothing usable)")
            return False
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        desc, done = apply(meta["description"], theme, pieces)
        if len(desc) > 4900:
            print("  (description: GPT text skipped -- would exceed 5000 chars)")
            return False
        meta["description"], meta["description_gpt"] = desc, sorted(done)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"  + description: GPT wrote {', '.join(sorted(done))}")
        return "story" in done
    except Exception as e:  # noqa: BLE001 -- a description is never worth a lost upload
        print(f"  (description: standard text -- {type(e).__name__}: {e})")
        return False
