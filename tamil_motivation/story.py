"""Story days: the every-third-day slot posts a narrated Tamil short story over
sad piano and strings instead of a song. Pure logic here (bank, music plan);
tamil_app.py runs it on Modal.

The sad music is made fresh for each story with Eleven Music (instrumental,
secret `elevenlabs`): a sparse sad opening, a deeper middle, and a close that
lifts gently towards hope -- the story's own shape. If it can't be made the
story still posts, over the calm library music.
"""
KEYS = ("D minor", "A minor", "E minor", "C minor", "F minor", "G minor", "B minor", "C# minor")
LEADS = ("solo piano", "piano and cello", "piano and violin", "fingerpicked guitar and strings",
         "piano and soft strings", "cello and piano")
MUSIC_SECONDS = 76               # a little more than a story; the video trims it
MUSIC_LUFS = -23                 # louder under the voice than the calm tracks (-27)
REFILL_WHEN_LEFT = 2
REFILL_COUNT = 5
NEGATIVE = ["vocals", "singing", "lyrics", "choir", "drums", "percussion", "electronic beats",
            "dance", "loud", "upbeat"]


def music_plan(seed: int) -> dict:
    """The Eleven Music composition plan for one story: instrumental, sad to hopeful."""
    seed = abs(int(seed))
    key, lead = KEYS[seed % len(KEYS)], LEADS[(seed // 3) % len(LEADS)]
    bpm = 58 + seed % 13
    return {
        "positive_global_styles": [
            "sad, emotional cinematic instrumental", lead, f"{bpm} bpm", key,
            "slow, intimate and tender", "bittersweet, ending with quiet hope", "no vocals"],
        "negative_global_styles": list(NEGATIVE),
        "sections": [
            {"section_name": "Opening", "duration_ms": 26000, "negative_local_styles": [],
             "positive_local_styles": [f"sparse and lonely, {lead}, long quiet notes, very sad"],
             "lines": []},
            {"section_name": "Deepening", "duration_ms": 28000, "negative_local_styles": [],
             "positive_local_styles": ["slowly deeper and more emotional, strings swell gently"],
             "lines": []},
            {"section_name": "Hope", "duration_ms": 22000, "negative_local_styles": [],
             "positive_local_styles": ["lifts gently towards hope, warmer harmony, soft resolve"],
             "lines": []},
        ],
    }


def music_seconds(plan: dict) -> float:
    return sum(s["duration_ms"] for s in plan["sections"]) / 1000


def next_story(bank: list, posted: list):
    done = set(posted)
    return next((s for s in bank if s["id"] not in done), None)


def stories_left(bank: list, posted: list) -> int:
    done = set(posted)
    return sum(1 for s in bank if s["id"] not in done)
