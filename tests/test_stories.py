"""Story days: GPT story writer checks, sad-music plan, bank, schedule, wiring."""
import json
import os
import sys
from datetime import date, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in ("tamil_motivation", "tamil_songs", "scripts"):
    sys.path.insert(0, os.path.join(REPO, p))
import publish as P  # noqa: E402
import render as R  # noqa: E402
import song_post as SP  # noqa: E402
import story as ST  # noqa: E402
import story_writer as SW  # noqa: E402
import writer as W  # noqa: E402

LINES = [
    "காலை நான்கு மணிக்கே முருகன் தன் ஆட்டோவை எடுத்துக் கிளம்பினான்.",
    "நேற்றைய மழையில் அவன் வீட்டுக் கூரை முழுவதும் ஒழுகியது.",
    "வாடகை கொடுக்க வேண்டிய நாள் நெருங்கியது, கையில் காசு இல்லை.",
    "அன்று முழுவதும் ஒரு சவாரியும் கிடைக்காமல் சாலையோரம் அமர்ந்து அழுதான்.",
    "அப்போது ஒரு வயதான அம்மா மெதுவாக வந்து, மருத்துவமனைக்குப் போக வேண்டும் என்றார்.",
    "பணம் கிடைக்காது என்று தெரிந்தும், அவன் அவரை கவனமாக அழைத்துச் சென்றான்.",
    "திரும்பியபோது, அந்த அம்மாவின் மகன் அவன் கையைப் பிடித்து நன்றி சொன்னார்.",
    "நம்பிக்கையோடு செய்த ஒரு நல்ல செயல் இருட்டிலும் வழி காட்டும் என்பதை நினைவில் வையுங்கள்.",
]
GOOD = {"lines": LINES, "hook": "முருகனின் ஆட்டோ 🛺", "hashtag": "#நம்பிக்கை"}


def as_reply(lines, hook="முருகனின் ஆட்டோ 🛺", tag="#நம்பிக்கை"):
    """What GPT answers: the story lines, and the lesson as its own field."""
    return json.dumps({"lines": lines[:-1], "lesson": lines[-1], "hook": hook, "hashtag": tag},
                      ensure_ascii=False)


def test_a_good_story_passes_and_gets_the_sign_off():
    assert SW.problems(GOOD, []) == [], SW.problems(GOOD, [])
    assert 400 <= sum(map(len, LINES)) <= 620
    e = SW.to_entry(GOOD, {"theme_ta": "ஆட்டோ ஓட்டுநர்", "theme_en": "auto driver"}, "s01-01", "auto-2026-12-21")
    assert e["kind"] == "story" and e["lines"][-1] == W.SIGN_OFF and e["lines"][:-1] == LINES


def test_bad_stories_are_caught():
    short = dict(GOOD, lines=LINES[:4])
    assert any("lines" in p for p in SW.problems(short, []))
    english = dict(GOOD, lines=LINES[:-1] + ["Never give up, my friend."])
    assert any("Latin" in p for p in SW.problems(english, []))
    banned = dict(GOOD, lines=LINES[:-1] + ["அவன் தற்கொலை செய்ய நினைத்தான்."])
    assert any("banned word" in p for p in SW.problems(banned, []))
    assert any("repeats" in p for p in SW.problems(GOOD, [{"lines": LINES}]))
    long = dict(GOOD, lines=[l * 2 for l in LINES])
    assert any("too long" in p or "length" in p for p in SW.problems(long, []))
    no_lesson = dict(GOOD, lines=LINES[:-1] + ["அவன் மீண்டும் தன் ஆட்டோவை எடுத்துக் கொண்டு சாலையில் கிளம்பினான்."])
    assert any("lesson spoken to the viewer" in p for p in SW.problems(no_lesson, []))


def test_story_batch_writes_checks_and_skips_bad_ideas():
    ideas = json.dumps([{"theme_ta": f"ஆள் {i}", "theme_en": f"person {i}"} for i in range(8)])
    calls = {"n": 0}

    def ask(messages):
        text = messages[1]["content"]
        if "Suggest" in text:
            return ideas
        calls["n"] += 1
        if "person 1" in text:                              # this idea always comes out unusable
            return json.dumps({"lines": ["Hello."], "lesson": "Bye.", "hook": "x", "hashtag": "#x"}, ensure_ascii=False)
        n = int(text.split("person ")[1].split(")")[0])
        word = ["அன்று", "இன்று", "அப்போது", "பிறகு", "மெதுவாக", "திடீரென", "அமைதியாக", "கடைசியாக"][n]
        return as_reply([f"{word} {l}" for l in LINES])

    out = SW.story_batch(ask, [], [], "auto-test", count=4, log=lambda *_: None)
    assert len(out) == 4 and [e["id"] for e in out] == ["s01-01", "s01-02", "s01-03", "s01-04"]
    assert all(e["kind"] == "story" for e in out)
    assert SW.next_batch_number(out) == 2


def test_the_prompt_asks_for_a_sad_then_hopeful_adult_story():
    text = SW.SYSTEM
    assert "sad" in text and "hopeful" in text and "adult" in text and "Not a child" in text
    assert "no English words" in text and "sign-off" in text


def test_sad_music_plan_is_instrumental_and_varies():
    plans = [ST.music_plan(d) for d in range(12)]
    for p in plans:
        assert "no vocals" in p["positive_global_styles"] and "vocals" in p["negative_global_styles"]
        assert [s["section_name"] for s in p["sections"]] == ["Opening", "Deepening", "Hope"]
        assert all(s["lines"] == [] and s["duration_ms"] >= 3000 for s in p["sections"])
        assert ST.music_seconds(p) == ST.MUSIC_SECONDS
    assert len({json.dumps(p) for p in plans}) >= 6          # different key / lead / tempo
    assert ST.MUSIC_LUFS > R.MUSIC_LUFS                        # louder than the calm tracks


def test_the_story_slot_starts_on_the_next_slot_day_and_keeps_the_rhythm():
    assert SP.slot_kind(date(2026, 12, 19)) == "song" and SP.slot_kind(SP.STORY_START) == "story"
    assert SP.is_song_day(SP.STORY_START)                      # 22 December is a slot day
    days = [SP.STORY_START + timedelta(3 * k) for k in range(5)]
    assert all(SP.is_song_day(d) and SP.slot_kind(d) == "story" for d in days)


def test_bank_order():
    bank = [{"id": "s01-01"}, {"id": "s01-02"}, {"id": "s01-03"}]
    assert ST.next_story(bank, [])["id"] == "s01-01" and ST.next_story(bank, ["s01-01"])["id"] == "s01-02"
    assert ST.stories_left(bank, ["s01-01"]) == 2 and ST.next_story(bank, [x["id"] for x in bank]) is None


def test_story_metadata_and_music_level():
    e = SW.to_entry(GOOD, {"theme_ta": "ஆட்டோ", "theme_en": "auto driver"}, "s01-01", "auto")
    m = P.metadata(e)
    assert m["title"].endswith(" | Tamil Motivational Story #shorts") and len(m["title"]) <= 100
    assert "tamil short story" in m["tags"] and LINES[0] in m["description"]
    assert P.SUBSCRIBE_LINE in m["description"]
    plain = P.metadata({"lines": ["x."], "hook": "h", "hashtag": "#h", "theme_en": "t"})
    assert plain["title"].endswith("| Tamil Motivation #shorts")      # scripts unchanged
    quiet, loud = R.audio_graph(60, True), R.audio_graph(60, True, ST.MUSIC_LUFS)
    assert f"loudnorm=I={R.MUSIC_LUFS}" in quiet and f"loudnorm=I={ST.MUSIC_LUFS}" in loud


def test_story_wiring_in_the_app():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    assert 'SP.slot_kind(day)' in src and "_story_day(day, log)" in src and "refill_stories" in src
    assert "STORY_DAYS_DONE" in src and "already posted today" in src      # a retry never posts twice
    assert "def story_test" in src and 'privacy="private"' in src           # a private review copy
    body = src[src.index("def _story_day"):src.index("def refill_songs")]
    assert body.index("P.upload_youtube(out, meta, log=log)") < body.index("P.upload_facebook(out, meta)")
    assert "library music" in body                                          # sad music failing never loses the story


def test_story_tools_are_wired_into_the_workflow():
    wf = open(os.path.join(REPO, ".github", "workflows", "modal-tools.yml")).read()
    for needle in ("tools/run-story-preview", "tools/run-story-test", "story_preview", "story_test",
                   "refill_stories", "--force"):
        assert needle in wf, needle


def test_the_lesson_is_its_own_field_added_as_the_last_line():
    d = SW.parse_story(as_reply(LINES))
    assert d["lines"] == LINES
    assert json.loads(SW._story_json(d))["lesson"] == LINES[-1]
    no_lesson = json.dumps({"lines": LINES[:-1], "hook": "x 🛺", "hashtag": "#x"}, ensure_ascii=False)
    assert SW.parse_story(no_lesson)["lines"] == LINES[:-1]          # then the lesson check rejects it
    assert any("lesson" in p for p in SW.problems(SW.parse_story(no_lesson), []))
    assert '"lesson"' in SW.SYSTEM and '"lesson"' in SW.story_prompt({"theme_ta": "x", "theme_en": "y"})[1]["content"]


def test_a_review_copy_made_public_by_hand_can_be_marked_posted():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    body = src[src.index("def story_mark_posted"):src.index("def story_test")]
    assert "STORIES_POSTED" in body and "unknown story" in body and "ST.next_story" in body
    wf = open(os.path.join(REPO, ".github", "workflows", "modal-tools.yml")).read()
    assert "tools/mark-story-posted" in wf and "story_mark_posted" in wf
