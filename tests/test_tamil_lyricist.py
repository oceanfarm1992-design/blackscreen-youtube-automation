"""GPT lyric writer: prompts, parsing and every check, tested without any API."""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_songs"))
import lyricist as L  # noqa: E402
import songs as S  # noqa: E402

GOOD = {"title": "தாயின் காத்திருப்பு",
        "sections": {"Intro Hum": ["ஆ... ம்ம்ம்..."],
                     "Verse": ["வாசல் பார்த்து நின்றாளே", "வழியை எண்ணி இருந்தாளே",
                               "கடிதம் ஒன்று வந்ததே", "கண்ணீர் துடைத்து சிரித்தாளே"],
                     "Pre-Chorus": ["ஓ... அம்மா..."],
                     "Chorus": ["வருவேன் அம்மா வருவேன்", "வாழ்வை மாற்றி வருவேன்",
                                "தூரம் எல்லாம் குறையும்", "துயரம் எல்லாம் மறையும்"],
                     "Final Chorus": ["வருவேன் அம்மா வருவேன்", "வாழ்வை மாற்றி வருவேன்",
                                      "ஓ... அம்மா..."]}}


def test_a_good_draft_becomes_a_song_waiting_for_approval():
    calls = []

    def ask(messages):
        calls.append(messages)
        return "Here it is: " + json.dumps(GOOD, ensure_ascii=False)

    song, probs = L.write_song(ask, "அம்மா", "mother waiting", "sad", "gpt-01")
    assert probs == [], probs
    assert len(calls) == 2                                   # draft, then the editor pass
    assert song["approved"] is False and song["written_by"] == L.WRITER_MODEL
    assert song["styles"] == L.MOODS["sad"]["styles"]        # music style fixed, not GPT's
    assert [s["seconds"] for s in song["sections"]] == [6, 24, 8, 25, 22]
    assert S.problems(dict(song, approved=True)) == []


def test_bad_drafts_are_caught():
    bad = json.loads(json.dumps(GOOD, ensure_ascii=False))
    bad["sections"]["Verse"][0] = "Hello வாசல் 2026"
    bad["sections"]["Chorus"][1] = "நான் உன்னை மறக்காதே என்று சொல்லி கொண்டு காலமெல்லாம் காத்திருப்பேன்"
    bad["sections"]["Final Chorus"][0] = "வேறு வரி"
    found = " ".join(L.problems(bad, "sad"))
    assert "English letters" in found and "too long" in found and "hook" in found
    assert "avoid மறக்காதே" in found


def test_no_copying_earlier_songs_and_retries():
    earlier = [L.to_song(GOOD, "gpt-01", "sad", "x")]
    assert any("repeats" in p for p in L.problems(GOOD, "sad", earlier))
    answers = iter(["not json", "{}", json.dumps(GOOD, ensure_ascii=False),
                    json.dumps(GOOD, ensure_ascii=False)])
    song, probs = L.write_song(lambda m: next(answers), "அம்மா", "mother", "sad", "gpt-02")
    assert song and probs == []


def test_prompt_rules():
    msgs = L.song_prompt("அம்மா", "mother", "energetic")
    text = msgs[0]["content"] + msgs[1]["content"]
    assert "no English words" in text and "original" in text.lower()
    assert '"Intro Chant": 1 line(s)' in msgs[1]["content"]
    assert all(w in msgs[0]["content"] for w in L.HARD_WORDS)
