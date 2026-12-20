"""Tamil motivational SHORT STORIES, written by GPT (the Tamil channel's writer
model and key) and checked in plain Python before anyone hears them.

A story is a person in a real moment, a hardship told honestly, a low point,
a small turn, and a quiet lesson for the viewer in the last line -- 7-9
spoken lines (about 55 seconds) plus the channel sign-off, which code adds.
Same shape as a script (lines, hook, hashtag), so it is voiced, rendered and
posted by the same code; the music under it is sad piano and strings
(story.py), not the calm library tracks.

story_batch(): new story ideas -> one draft per idea -> GPT corrects its own
draft as a Tamil editor -> problems() rejects anything off the rules (retry,
best draft kept) -> to_entry() adds the sign-off. Failing ideas are skipped,
never posted.
"""
import json
import re
from typing import Callable, Optional

import writer as W

STORY_MIN_LINES, STORY_MAX_LINES = 7, 8
STORY_MIN_CHARS, STORY_MAX_CHARS = 400, 620    # all body lines together: the whole video ~55-64 s
BATCH_SIZE = 5

SYSTEM = (
    "You write very short Tamil motivational STORIES for the YouTube channel "
    "\"உங்கள் இலக்கை நோக்கி\". Each story is spoken aloud in about 55 seconds over sad, "
    "emotional piano music.\n"
    "Rules:\n"
    f"- \"lines\": {STORY_MIN_LINES - 1} to {STORY_MAX_LINES - 1} story lines, each ONE short spoken "
    "sentence (at most about 80 characters) ending with . or ! or ?; the whole story, lesson "
    "included, at most about 580 characters, so keep every line brief.\n"
    "- Shape of the lines: (1) an ordinary adult in one real place and moment, with a concrete "
    "image; (2) their hardship, told honestly and tenderly, not melodramatic; (3) the lowest "
    "moment; (4) one small turn or act of courage.\n"
    "- \"lesson\": a SEPARATE field: one quiet sentence spoken straight to the viewer in the "
    "respectful -ங்கள் form (for example: ... என்பதை நினைவில் வையுங்கள்.). It is added as the "
    "last line.\n"
    "- Mood: sad and tender at first, hopeful at the end.\n"
    "- Simple, warm, everyday spoken Tamil in Tamil script only: no English words, no Latin "
    "letters, no digits (write any number as a Tamil word).\n"
    "- The main character is an adult (a farmer, a mother, an auto driver, a tailor, a "
    "student leaving home, a shopkeeper ...). Not a child; nothing aimed at children.\n"
    "- Original: nothing taken from films, songs, books, scriptures or famous people; no "
    "religion, politics, medical claims or money advice; no violence, self-harm, abuse or "
    "sexual content.\n"
    "- Correct standard Tamil spelling and grammar. Never invent words. Every line must make "
    "sense and follow from the line before.\n"
    "- The hashtag is ONE Tamil word with no spaces.\n"
    "- Do NOT write the channel sign-off; it is added automatically.\n"
    "Answer with JSON only."
)
REVIEW = (
    "You are a careful Tamil editor and storyteller. Check this story line by line: fix every "
    "spelling or grammar mistake, every invented or wrong word, every line whose meaning is "
    "unclear or illogical, anything that sounds unnatural when spoken, and any place the story "
    "loses its sad-then-hopeful shape. Keep the idea, the person and the number of lines; the "
    "\"lesson\" stays a separate sentence to the viewer in the -ங்கள் form. Reply with the "
    'corrected story as JSON: {"lines": [...], "lesson": "...", "hook": "...", "hashtag": "#..."}'
)


def idea_prompt(existing: list, count: int) -> list:
    used = ", ".join(f"{s['theme_ta']} ({s['theme_en']})" for s in existing[-60:])
    user = (f"Story ideas already used (do not repeat or rephrase them): {used or 'none yet'}.\n"
            f"Suggest {count} NEW story ideas: each is one ordinary adult in a hard moment who "
            "finds a little strength (different people, places and troubles; everyday life in "
            'Tamil Nadu, Sri Lanka or among Tamils abroad). Reply as a JSON list: '
            '[{"theme_ta": "...", "theme_en": "..."}, ...] (theme = the person and their trouble, '
            "in a few words).")
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def story_prompt(idea: dict) -> list:
    user = (f"Write ONE new story about: {idea['theme_ta']} ({idea['theme_en']}).\n"
            'Reply as JSON: {"lines": ["...", ...], "lesson": "one sentence to the viewer", '
            '"hook": "short title with one emoji", "hashtag": "#tamilword"}')
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def parse_story(text: str) -> Optional[dict]:
    """The story as a script draft: its lines, then the lesson as the last line."""
    draft = W.parse_script(text)
    if not draft:
        return None
    raw = W._json_part(text, "{", "}")
    try:
        lesson = str(json.loads(raw).get("lesson", "")).strip()
    except (ValueError, AttributeError):
        lesson = ""
    if lesson:
        draft["lines"] = draft["lines"] + [lesson]
    return draft


def _story_json(draft: dict) -> str:
    lines = draft["lines"]
    return json.dumps({"lines": lines[:-1], "lesson": lines[-1], "hook": draft["hook"],
                       "hashtag": draft["hashtag"]}, ensure_ascii=False)


def review_prompt(draft: dict, idea: dict) -> list:
    user = f"Story idea: {idea['theme_ta']} ({idea['theme_en']}).\nStory:\n{_story_json(draft)}"
    return [{"role": "system", "content": REVIEW}, {"role": "user", "content": user}]


def problems(draft: Optional[dict], existing: list) -> list:
    """Everything that makes a story draft unusable; [] means it passes."""
    if not draft:
        return ["not valid JSON"]
    out, lines = [], draft["lines"]
    if not STORY_MIN_LINES <= len(lines) <= STORY_MAX_LINES:
        out.append(f"{len(lines)} lines")
    used = {line for s in existing for line in s["lines"]}
    for i, line in enumerate(lines, 1):
        out += [f"line {i}: {p}" for p in W._line_problems(line)]
        if line in used:
            out.append(f"line {i}: repeats an earlier script or story")
    if len(set(lines)) != len(lines):
        out.append("repeated line")
    if lines and "ங்கள்" not in lines[-1]:
        out.append("the last line must be a lesson spoken to the viewer (respectful -ங்கள் form)")
    total = sum(len(line) for line in lines)
    if not STORY_MIN_CHARS <= total <= STORY_MAX_CHARS:
        out.append(f"{total} characters (too {'short' if total < STORY_MIN_CHARS else 'long'} for ~55 s)")
    hook, tag = draft["hook"], draft["hashtag"]
    if not hook or len(hook) > W.MAX_HOOK_CHARS or W._LATIN.search(hook) or not W._TAMIL.search(hook):
        out.append("bad hook")
    if not re.fullmatch(r"#[஀-௿]+", tag):
        out.append("bad hashtag")
    return out


def _one_story(ask: Callable, idea: dict, existing: list, tries: int):
    """(draft, problems) of the best of up to `tries` written-and-corrected drafts."""
    best = None
    for _ in range(tries):
        first = parse_story(ask(story_prompt(idea)))
        if not first:
            continue
        fixed = parse_story(ask(review_prompt(first, idea))) or first
        probs = problems(fixed, existing)
        if best is None or len(probs) < len(best[1]):
            best = (fixed, probs)
        if not probs:
            break
    return best or (None, ["no usable draft"])


def to_entry(draft: dict, idea: dict, sid: str, approved: str) -> dict:
    entry = W.to_entry(draft, idea, sid, approved)
    entry["kind"] = "story"
    return entry


def next_batch_number(stories: list) -> int:
    nums = [int(m.group(1)) for s in stories if (m := re.match(r"s(\d+)-", s["id"]))]
    return max(nums, default=0) + 1


def story_batch(ask: Callable[[list], str], scripts: list, stories: list, approved: str,
                count: int = BATCH_SIZE, tries: int = 3, log=print) -> list:
    """Up to `count` new stories that pass every check (story entries).
    `scripts` + `stories` are everything already written (no repeats)."""
    existing = list(scripts) + list(stories)
    ideas = []
    for _ in range(tries):
        ideas = W.new_themes(W.parse_themes(ask(idea_prompt(existing, count + 3))), existing)
        if len(ideas) >= count:
            break
    batch = next_batch_number(stories)
    entries = []
    for idea in ideas:                     # a few spare ideas were asked for: use them when one fails
        if len(entries) >= count:
            break
        draft, probs = _one_story(ask, idea, existing, tries)
        if probs:
            log(f"skipped story idea {idea['theme_en']}: {'; '.join(probs)}")
            continue
        entry = to_entry(draft, idea, f"s{batch:02d}-{len(entries) + 1:02d}", approved)
        entries.append(entry)
        existing.append(entry)
    return entries
