"""Tests for the Tamil motivation channel (tamil_motivation/)."""
import json
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_motivation"))
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, os.path.join(REPO, "tamil_songs"))

import narrate as N  # noqa: E402
import publish as P  # noqa: E402
import render as R  # noqa: E402
from datetime import date, timedelta  # noqa: E402


def _scripts():
    with open(os.path.join(REPO, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_one_script_a_day_from_the_start_and_never_a_repeat():
    """Every script day uses the next script; song days (every third day from
    SONG_START) use none; a song day that fell back to a script uses the next
    one. Over a long run no script is skipped and none is used twice."""
    import song_post as SP
    s = _scripts()
    assert P.script_for(s, P.TAMIL_START - timedelta(days=1)) is None
    assert P.script_for(s, P.TAMIL_START)["id"] == "b01-01"
    assert P.script_for(s, SP.SONG_START - timedelta(days=1))["id"] == "b01-06"   # before songs: as before
    fake = [{"id": f"x{i}"} for i in range(500)]
    fallback = [SP.SONG_START + timedelta(days=9)]           # one song day fell back to a script
    used = []
    for k in range(200):
        day = P.TAMIL_START + timedelta(days=k)
        if not SP.is_song_day(day) or day in fallback:
            used.append(P.script_for(fake, day, [d.isoformat() for d in fallback])["id"])
    assert used == [f"x{i}" for i in range(len(used))]       # in order, none skipped or repeated
    songs = [d for d in (P.TAMIL_START + timedelta(days=k) for k in range(30)) if SP.is_song_day(d)]
    assert songs[:3] == [SP.SONG_START, SP.SONG_START + timedelta(3), SP.SONG_START + timedelta(6)]
    n = len(s)
    assert P.scripts_left(s, P.TAMIL_START) == n - 1


def test_metadata_fits_youtube_and_carries_the_ai_disclosure():
    for script in _scripts():
        m = P.metadata(script)
        assert len(m["title"]) <= 100 and m["title"].endswith("#shorts")
        assert "AI" in m["description"] and script["lines"][0] in m["description"]
        assert len(m["description"]) <= 4900
        text = (m["title"] + m["description"] + " ".join(m["tags"])).lower()
        for word in ("sexy", "sensual", "seductive", "nsfw", "erotic"):
            assert word not in text


def test_dispatcher_starts_the_tamil_short_at_its_hour():
    src = open(os.path.join(REPO, "modal_app.py"), encoding="utf-8").read()
    assert 'TAMIL_APP, TAMIL_FUNCTION = "tamil-motivation", "daily"' in src
    assert "if tamil_due(now):" in src


def _tamil_due():
    """modal_app.tamil_due without importing modal_app (which needs Modal)."""
    import ast
    from datetime import datetime, timezone  # noqa: F401  (used by the function)
    src = open(os.path.join(REPO, "modal_app.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    keep = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name == "tamil_due")
            or (isinstance(n, ast.Assign) and any(getattr(t, "elts", None) and
                any(getattr(e, "id", "") == "TAMIL_HOUR_WEEKDAY" for e in t.elts)
                for t in n.targets))]
    ns = {"datetime": datetime, "timezone": timezone}
    exec(compile(ast.Module(body=keep, type_ignores=[]), "modal_app", "exec"), ns)
    return ns["tamil_due"]


def test_tamil_posts_in_the_india_time_windows():
    from datetime import datetime, timedelta, timezone
    due = _tamil_due()
    ist = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2026, 12, 7, tzinfo=timezone.utc)          # a Monday
    for day in range(14):
        starts = [start + timedelta(days=day, hours=h) for h in range(24)]
        hits = [t for t in starts if due(t)]
        assert len(hits) == 1, hits                              # once a day
        local = hits[0].astimezone(ist)
        if local.weekday() >= 5:                                 # Sat/Sun: 9-11 AM
            assert (9, 0) <= (local.hour, local.minute) < (10, 0)
        else:                                                    # weekdays: 2-4 PM
            assert (14, 0) <= (local.hour, local.minute) < (15, 0)

LINE = "நேரம் யாருக்காகவும் காத்திருப்பதில்லை."


def test_words_keeps_tamil_vowel_signs_inside_words():
    assert N.words("நேரம், யாருக்காகவும்!") == ["நேரம்", "யாருக்காகவும்"]


def test_check_line_flags_reference_words_leaking_in_front():
    heard = "தாண்டிய பின்னாதர்க்கு அடிமை நேரம் யார்க்காகும் காத்திருப்பதில்லை."
    check = N.check_line(LINE, heard)
    assert check["leak"] is True
    assert not N.acceptable(check, len(N.words(LINE)))


def test_check_line_flags_a_leak_at_the_end_too():
    script = "தினமும் ஒரு மணி நேரம், உங்கள் இலக்குக்காக ஒதுக்குங்கள்."
    heard = "தினமும் ஒரு மணி நேரம் உங்கள் இலக்குக்காக ஒதுக்குங்கள் அது நமக்கு அடிமை"
    assert N.check_line(script, heard)["leak"] is True


def test_one_misheard_word_is_still_acceptable():
    check = N.check_line(LINE, "நேரம் யாருக்காவும் காத்திருப்பதில்லை.")
    assert check["leak"] is False and check["misses"] == ["யாருக்காகவும்"]
    assert N.acceptable(check, len(N.words(LINE)))


def test_best_take_prefers_no_leak_over_a_higher_score():
    takes = [{"check": {"leak": True, "score": 1.0}}, {"check": {"leak": False, "score": 0.7}}]
    assert N.best_take(takes)["check"]["leak"] is False


def test_timeline_spaces_lines_and_adds_intro_and_outro():
    spans, total = R.timeline([2.0, 3.0])
    assert spans[0] == (R.INTRO, R.INTRO + 2.0)
    assert spans[1][0] == pytest.approx(R.INTRO + 2.0 + R.LINE_GAP)
    assert total == pytest.approx(spans[1][1] + R.OUTRO)


def test_visibility_fades_in_before_the_line_and_out_before_the_next():
    start, nxt = 5.0, 9.0
    assert R.visibility(start - R.LEAD - 0.01, start, nxt) == 0
    assert R.visibility(start + 1.0, start, nxt) == 1
    assert R.visibility(nxt - R.LEAD + 0.01, start, nxt) == 0


def test_voice_track_places_each_line_at_its_start():
    import numpy as np
    sr = 100
    takes = [np.ones(50, np.float32), np.ones(30, np.float32) * 2]
    spans, total = R.timeline([0.5, 0.3])
    track = R.voice_track(takes, spans, total, sr)
    assert track[int(spans[1][0] * sr)] == 2
    assert track[int(spans[0][0] * sr)] == 1


def test_music_is_levelled_audibly_under_the_voice():
    # The first Short's music was ~30 dB under the voice (inaudible): both
    # stems are now levelled, music 8-14 dB under the voice, ducked gently.
    assert 8 <= R.VOICE_LUFS - R.MUSIC_LUFS <= 14
    assert R.DUCK_RATIO <= 3
    graph = R.audio_graph(30.0, True)
    assert f"loudnorm=I={R.MUSIC_LUFS}" in graph and f"loudnorm=I={R.VOICE_LUFS}" in graph
    assert graph.endswith("[a]") and "I=-14" in graph
    assert "[2:a]" not in R.audio_graph(30.0, False)


def test_approved_scripts_end_with_the_channel_sign_off():
    with open(os.path.join(REPO, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        scripts = json.load(fh)
    assert len(scripts) >= 10 and len({s["id"] for s in scripts}) == len(scripts)
    assert len({s["lines"][0] for s in scripts}) == len(scripts)  # no script repeated
    for s in scripts:
        assert s["lines"][-1] == "உங்கள் இலக்கை நோக்கி, தொடர்ந்து செல்லுங்கள்!"
        assert all(not any(ch.isdigit() for ch in line) for line in s["lines"])
