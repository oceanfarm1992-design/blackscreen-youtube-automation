"""Tamil songs (Eleven Music): approval gate, plan, credits, lyric check."""
import copy
import re
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_songs"))
import songs as S  # noqa: E402

SONGS = S.load(os.path.join(REPO, "tamil_songs", "test_songs.json"))


def test_nothing_is_made_before_approval():
    for song in SONGS:
        assert any("not approved" in p for p in S.problems(dict(song, approved=False)))
        ok = dict(song, approved=True)
        assert S.problems(ok) == [], (song["id"], S.problems(ok))


def test_lyrics_are_tamil_only_and_styles_never_imitate():
    bad = copy.deepcopy(SONGS[0])
    bad["approved"] = True
    bad["sections"][0]["lines"].append("feel the music 2026")
    bad["styles"].append("in the style of a famous singer")
    found = " ".join(S.problems(bad))
    assert "only Tamil" in found and "imitating" in found


def test_songs_are_short_and_cheap():
    for song in SONGS:
        assert 60 <= S.seconds(song) <= 120
    total = sum(S.seconds(s) for s in SONGS)
    assert S.credits(SONGS) == round(total / 60 * 900) <= 4500   # 3 short songs, ~4k credits


def test_composition_plan_shape():
    plan = S.composition_plan(SONGS[0])
    assert "Tamil lyrics, sung in Tamil" in plan["positive_global_styles"]
    assert "English vocals" in plan["negative_global_styles"]
    assert any("clear, careful Tamil pronunciation" in x for x in plan["positive_global_styles"])
    assert "slurred words" in plan["negative_global_styles"]
    assert [s["duration_ms"] for s in plan["sections"]] == [8000, 22000, 10000, 25000, 20000]
    assert all(s["lines"] for s in plan["sections"])
    json.dumps(plan, ensure_ascii=False)                       # serialisable


def test_lyric_match():
    text = S.lyrics_text(SONGS[0])
    assert S.lyric_match(text, text) == 1.0
    assert S.lyric_match(text, "Hello world 123") == 0.0
    half = text[: len(text) // 2]
    assert 0.3 < S.lyric_match(text, half) < 0.7
    assert S.verdict(0.9) == "clear" and S.verdict(0.2).startswith("unclear")


def test_api_key_from_any_eleven_name():
    assert S.api_key({"ELEVENLAPS_API": " k1 "}) == "k1"
    assert S.api_key({"ELEVENLABS_API_KEY": "k2"}) == "k2"
    assert S.api_key({"ELEVEN_SOMETHING": "k3"}) == "k3"
    try:
        S.api_key({"OTHER": "x"})
        raise AssertionError("should have failed")
    except KeyError:
        pass


def test_songs_carry_the_reference_energy():
    """Same ENERGY as the user's reference songs (110-130 bpm, loud, bass-heavy,
    minor key) -- never their melodies, lyrics or names."""
    for song in SONGS:
        styles = " ".join(song["styles"]).lower()
        bpm = int(re.search(r"(\d+) bpm", styles).group(1))
        assert 110 <= bpm <= 130, song["id"]
        assert "minor" in styles and "bass" in styles
        assert "slow ballad" in song["avoid"]


SAD = S.load(os.path.join(REPO, "tamil_songs", "sad_songs.json"))


def test_sad_songs_are_sung_songs_not_stories():
    """Sad but motivational, and a SONG: short rhyming lines, a repeated hook,
    held notes, 'sung, not spoken' -- the first version came out like a
    story read aloud (long prose lines, voice almost alone)."""
    for song in SAD:
        assert S.problems(dict(song, approved=True)) == [], song["id"]
        styles = " ".join(song["styles"]).lower()
        bpm = int(re.search(r"(\d+) bpm", styles).group(1))
        assert 70 <= bpm <= 90, song["id"]
        assert "not spoken" in styles and "sustained" in styles and "singable chorus" in styles
        assert {"spoken word", "narration"} <= set(song["avoid"])
        lines = [l for sec in song["sections"] for l in sec["lines"]]
        assert max(len(l.replace(" ", "")) for l in lines) <= 30, "short, singable lines"
        chorus = next(sec for sec in song["sections"] if sec["name"] == "Chorus")["lines"]
        final = next(sec for sec in song["sections"] if sec["name"] == "Final Chorus")["lines"]
        assert chorus[0] == final[0], "the hook comes back"
        assert 80 <= S.seconds(song) <= 100
    assert S.credits(SAD) <= 4500


def test_stuck_transcript_is_not_called_unclear():
    assert S.looks_stuck("[இசை] " + "ஓ " * 300)
    assert not S.looks_stuck(S.lyrics_text(SONGS[0]))
    assert not S.looks_stuck("")
