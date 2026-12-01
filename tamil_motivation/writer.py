"""Automatic Tamil script writing (OpenAI WRITER_MODEL, chosen by the user on
2026-12-01 after comparing it with GPT-5.5 and Sarvam-M on the same themes).

The model only writes text; prompts, parsing and every check are plain Python
here, tested without any API. write_batch(): new themes -> one draft per theme
-> the model corrects its own draft -> problems() rejects anything that breaks
the channel's rules (retry) -> to_entry() adds the channel sign-off (never left
to the model). tamil_app.refill runs it on Modal when few scripts are left.
"""
import json
import re
from typing import Callable, Optional

WRITER_MODEL = "gpt-6.2-sol"   # $2 / $10 per 1M tokens: ~$0.12 per batch of 10
OPENAI_KEY_ENV = "OPEN_AI_API"  # in the Modal secret "Facebook" (the user's key name)
BATCH_SIZE = 10
SIGN_OFF = "உங்கள் இலக்கை நோக்கி, தொடர்ந்து செல்லுங்கள்!"
MIN_LINES, MAX_LINES = 4, 7         # body lines, before the sign-off
MIN_CHARS, MAX_CHARS = 10, 120       # per spoken line
MAX_HOOK_CHARS = 60
# Words that could get a Short age-restricted or are off-tone for the channel.
BANNED = ("தற்கொலை", "கொலை", "இரத்தம்", "ரத்தம்", "போதை", "ஆயுதம்", "துப்பாக்கி")
_LATIN = re.compile(r"[A-Za-z]")
_TAMIL = re.compile(r"[஀-௿]")

SYSTEM = (
    "You write short Tamil motivational scripts for the YouTube channel "
    "\"உங்கள் இலக்கை நோக்கி\". Each script is spoken aloud in about 30 seconds "
    "over calm music.\n"
    "Rules:\n"
    f"- {MIN_LINES} to {MAX_LINES} lines, each ONE short spoken sentence ending with . or ! or ?\n"
    "- Simple, warm, everyday spoken Tamil in Tamil script only: no English words, "
    "no Latin letters, no digits (write any number as a Tamil word).\n"
    "- Speak to the viewer respectfully (-ங்கள் form); gender-neutral.\n"
    "- Original wording: no quotes from books, films, songs, scriptures or famous people; "
    "no religion, politics, medical claims or money advice beyond simple saving habits.\n"
    "- One clear idea, a concrete everyday image, and end with a gentle action for today.\n"
    "- Correct standard Tamil spelling and grammar; polite imperatives end in -ங்கள் "
    "(வையுங்கள், முன்னேறுங்கள், சொல்லுங்கள்). Never invent words. Every line must make "
    "sense on its own and follow logically from the line before.\n"
    "- The hashtag is ONE Tamil word with no spaces.\n"
    "- Do NOT write the channel sign-off; it is added automatically.\n"
    "Answer with JSON only."
)
REVIEW = (
    "You are a careful Tamil editor. Check this script line by line: fix every spelling "
    "or grammar mistake, every invented or wrong word, every line whose meaning is unclear, "
    "illogical or says the opposite of what is meant, and anything that sounds unnatural "
    "when spoken. Keep the theme, the idea and the number of lines. Reply with the "
    'corrected script as JSON: {"lines": [...], "hook": "...", "hashtag": "#..."}'
)


def _approved(existing: list) -> list:
    return [s for s in existing if s.get("approved", "").startswith("20")] or existing


def _examples(existing: list, k: Optional[int] = None) -> str:
    picks = _approved(existing)[:k] if k else _approved(existing)
    return "\n".join(json.dumps({"theme_ta": s["theme_ta"], "theme_en": s["theme_en"],
                                 "lines": s["lines"][:-1], "hook": s["hook"],
                                 "hashtag": s["hashtag"]}, ensure_ascii=False)
                     for s in picks)


def theme_prompt(existing: list, count: int = 10) -> list:
    used = ", ".join(f"{s['theme_ta']} ({s['theme_en']})" for s in existing)
    user = (f"Themes already used (do not repeat or rephrase them): {used}.\n"
            f"Suggest {count} NEW themes about everyday life, character and habits. "
            'Reply as a JSON list: [{"theme_ta": "...", "theme_en": "..."}, ...]')
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def script_prompt(theme: dict, existing: list) -> list:
    user = (f"Examples of approved scripts (JSON):\n{_examples(existing)}\n\n"
            f"Write ONE new script on the theme {theme['theme_ta']} ({theme['theme_en']}). "
            'Reply as JSON: {"lines": ["...", ...], "hook": "short title with one emoji", '
            '"hashtag": "#tamilword"}')
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def _draft_json(draft: dict) -> str:
    return json.dumps({"lines": draft["lines"], "hook": draft["hook"],
                       "hashtag": draft["hashtag"]}, ensure_ascii=False)


def review_prompt(draft: dict, theme: dict) -> list:
    user = f"Theme: {theme['theme_ta']} ({theme['theme_en']}).\nScript:\n{_draft_json(draft)}"
    return [{"role": "system", "content": REVIEW}, {"role": "user", "content": user}]


def _json_part(text: str, open_ch: str, close_ch: str) -> Optional[str]:
    text = text.split("</think>")[-1]
    a, b = text.find(open_ch), text.rfind(close_ch)
    return text[a:b + 1] if a != -1 and b > a else None


def parse_themes(text: str) -> list:
    raw = _json_part(text, "[", "]")
    try:
        items = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [{"theme_ta": str(t["theme_ta"]).strip(), "theme_en": str(t["theme_en"]).strip()}
            for t in items if isinstance(t, dict) and t.get("theme_ta") and t.get("theme_en")]


def parse_script(text: str) -> Optional[dict]:
    raw = _json_part(text, "{", "}")
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("lines"), list):
        return None
    lines = [str(x).strip() for x in d["lines"] if str(x).strip()]
    if lines and lines[-1] == SIGN_OFF:
        lines = lines[:-1]
    return {"lines": lines, "hook": str(d.get("hook", "")).strip(),
            "hashtag": str(d.get("hashtag", "")).strip()}


def new_themes(themes: list, existing: list) -> list:
    """Drop themes already used (same Tamil or English name) and duplicates."""
    seen = {s["theme_ta"] for s in existing} | {s["theme_en"].lower() for s in existing}
    out = []
    for t in themes:
        keys = {t["theme_ta"], t["theme_en"].lower()}
        if not keys & seen:
            out.append(t)
            seen |= keys
    return out


def _line_problems(line: str) -> list:
    out = []
    if _LATIN.search(line):
        out.append("Latin letters")
    if any(ch.isdigit() for ch in line):
        out.append("digits")
    if not _TAMIL.search(line):
        out.append("no Tamil")
    if not MIN_CHARS <= len(line) <= MAX_CHARS:
        out.append(f"length {len(line)}")
    if not line.endswith((".", "!", "?")):
        out.append("no sentence end")
    out += [f"banned word {w}" for w in BANNED if w in line]
    return out


def problems(draft: Optional[dict], existing: list) -> list:
    """Everything that makes a draft unusable; [] means it passes."""
    if not draft:
        return ["not valid JSON"]
    out = []
    lines = draft["lines"]
    if not MIN_LINES <= len(lines) <= MAX_LINES:
        out.append(f"{len(lines)} lines")
    used = {line for s in existing for line in s["lines"]}
    for i, line in enumerate(lines, 1):
        out += [f"line {i}: {p}" for p in _line_problems(line)]
        if line in used:
            out.append(f"line {i}: repeats an earlier script")
    if len(set(lines)) != len(lines):
        out.append("repeated line")
    hook, tag = draft["hook"], draft["hashtag"]
    if not hook or len(hook) > MAX_HOOK_CHARS or _LATIN.search(hook) or not _TAMIL.search(hook):
        out.append("bad hook")
    if not re.fullmatch(r"#[஀-௿]+", tag):
        out.append("bad hashtag")
    return out


def to_entry(draft: dict, theme: dict, sid: str, approved: str) -> dict:
    return {"id": sid, "theme_ta": theme["theme_ta"], "theme_en": theme["theme_en"],
            "lines": draft["lines"] + [SIGN_OFF], "approved": approved,
            "hook": draft["hook"], "hashtag": draft["hashtag"]}


def next_batch_number(existing: list) -> int:
    nums = [int(m.group(1)) for s in existing if (m := re.match(r"b(\d+)-", s["id"]))]
    return max(nums, default=0) + 1


def _one_script(ask: Callable, theme: dict, existing: list, tries: int):
    """(draft, problems) of the best of up to `tries` written-and-corrected drafts."""
    best = None
    for _ in range(tries):
        first = parse_script(ask(script_prompt(theme, existing)))
        if not first:
            continue
        fixed = parse_script(ask(review_prompt(first, theme))) or first
        probs = problems(fixed, existing)
        if best is None or len(probs) < len(best[1]):
            best = (fixed, probs)
        if not probs:
            break
    return best or (None, ["no usable draft"])


def write_batch(ask: Callable[[list], str], existing: list, approved: str,
                count: int = BATCH_SIZE, tries: int = 3, log=print) -> list:
    """Up to `count` new scripts that pass every check, as scripts.json entries.
    `ask(messages) -> reply text` is the model. A theme whose drafts keep
    failing is skipped (logged), never posted."""
    themes = []
    for _ in range(tries):
        themes = new_themes(parse_themes(ask(theme_prompt(existing, count + 4))), existing)
        if len(themes) >= count:
            break
    batch = next_batch_number(existing)
    entries, seen = [], list(existing)
    for theme in themes[:count]:
        draft, probs = _one_script(ask, theme, seen, tries)
        if probs:
            log(f"skipped theme {theme['theme_en']}: {'; '.join(probs)}")
            continue
        entry = to_entry(draft, theme, f"b{batch:02d}-{len(entries) + 1:02d}", approved)
        entries.append(entry)
        seen.append(entry)
    return entries


def to_markdown(entries: list, title: str, note: str) -> str:
    out = [f"# {title}", "", note, "",
           "Mark each script ✅ (approve), ✏️ (change: write the fix) or ❌ (drop).", "", "---", ""]
    for n, e in enumerate(entries, 1):
        out += [f"## {n}. {e['theme_ta']}: {e['theme_en']}", "",
                f"*Hook:* {e['hook']} · *Hashtag:* {e['hashtag']}", ""]
        out += [f"{i}. {line}" for i, line in enumerate(e["lines"], 1)]
        if e.get("problems"):
            out += ["", f"> ⚠️ failed checks: {'; '.join(e['problems'])}"]
        out.append("")
    return "\n".join(out)
