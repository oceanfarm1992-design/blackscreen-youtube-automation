"""Checks used on scripts drafted by the open model (tamil_motivation/writer.py)."""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_motivation"))
import writer as W  # noqa: E402

GOOD = {"lines": ["ஒவ்வொரு காலையும், ஒரு புதிய வாய்ப்பு தருகிறது.",
                  "நேற்றைய தவறுகளை, இன்று திருத்திக்கொள்ளலாம்.",
                  "சிறிய அடிகள் கூட, நீண்ட தூரம் கொண்டு செல்லும்.",
                  "இன்றே ஒரு நல்ல பழக்கத்தைத் தொடங்குங்கள்."],
        "hook": "ஒவ்வொரு காலையும் ஒரு வாய்ப்பு 🌅", "hashtag": "#காலை"}


def _existing():
    with open(os.path.join(REPO, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_a_clean_draft_passes_and_gets_the_sign_off():
    assert W.problems(GOOD, _existing()) == []
    e = W.to_entry(GOOD, {"theme_ta": "காலை", "theme_en": "Morning"}, "b03-01", "auto")
    assert e["lines"][-1] == W.SIGN_OFF and len(e["lines"]) == 5


def test_every_script_you_approved_passes_the_checks():
    for s in _existing():
        draft = {"lines": s["lines"][:-1], "hook": s["hook"], "hashtag": s["hashtag"]}
        assert W.problems(draft, []) == [], s["id"]


def test_digits_english_and_banned_words_fail():
    bad = dict(GOOD, lines=GOOD["lines"][:3] + ["தினமும் 10 நிமிடம் walk செய்யுங்கள்."])
    probs = " ".join(W.problems(bad, []))
    assert "digits" in probs and "Latin" in probs
    bad = dict(GOOD, lines=GOOD["lines"][:3] + ["போதை உங்கள் வாழ்க்கையை அழிக்கும்."])
    assert any("banned" in p for p in W.problems(bad, []))


def test_too_few_lines_bad_hashtag_and_repeats_fail():
    ex = _existing()
    copied = dict(GOOD, lines=GOOD["lines"][:3] + [ex[0]["lines"][0]], hashtag="#Morning")
    probs = W.problems(copied, ex)
    assert any("repeats" in p for p in probs) and "bad hashtag" in probs
    assert "3 lines" in W.problems(dict(GOOD, lines=GOOD["lines"][:3]), [])
    assert W.problems(None, []) == ["not valid JSON"]


def test_parsing_skips_thinking_and_strips_a_model_written_sign_off():
    text = ('<think>{"x": 1}</think>\nஇதோ: ' +
            json.dumps(dict(GOOD, lines=GOOD["lines"] + [W.SIGN_OFF]), ensure_ascii=False))
    assert W.parse_script(text)["lines"] == GOOD["lines"]
    assert W.parse_script("no json here") is None


def _fake_model(themes):
    """Stands in for GPT: themes on request, a clean draft per theme -- except
    theme "Bad", which always comes back with digits."""
    calls = []

    def ask(messages):
        calls.append(messages)
        user = messages[-1]["content"]
        if "Suggest" in user:
            return json.dumps(themes, ensure_ascii=False)
        theme = next(t for t in themes if f"{t['theme_ta']} ({t['theme_en']})" in user)
        lines = [f"{theme['theme_ta']} பற்றி ஒரு நல்ல எண்ணம் இதோ {w}." for w in
                 ("ஒன்று", "இரண்டு", "மூன்று", "நான்கு")]
        if theme["theme_en"] == "Bad":
            lines[0] = "தினமும் 5 நிமிடம் போதும்."
        return json.dumps({"lines": lines, "hook": f"{theme['theme_ta']} 🌱",
                           "hashtag": f"#{theme['theme_ta']}"}, ensure_ascii=False)
    return ask, calls


def test_a_batch_is_numbered_on_from_the_last_one_and_skips_failing_themes():
    ex = _existing()
    themes = [{"theme_ta": "காலை", "theme_en": "Morning"}, {"theme_ta": "தவறு", "theme_en": "Bad"},
              {"theme_ta": "மழை", "theme_en": "Rain"}]
    ask, calls = _fake_model(themes)
    logged = []
    entries = W.write_batch(ask, ex, approved="auto-2026-12-17", count=3, log=logged.append)
    n = W.next_batch_number(ex)
    assert [e["id"] for e in entries] == [f"b{n:02d}-01", f"b{n:02d}-02"]
    assert [e["theme_en"] for e in entries] == ["Morning", "Rain"]
    assert all(e["lines"][-1] == W.SIGN_OFF and e["approved"] == "auto-2026-12-17" for e in entries)
    assert logged and "Bad" in logged[0]
    assert all(W.problems({"lines": e["lines"][:-1], "hook": e["hook"],
                           "hashtag": e["hashtag"]}, []) == [] for e in entries)


def test_next_batch_number_follows_the_highest_batch():
    assert W.next_batch_number([{"id": "b01-03"}, {"id": "b02-10"}]) == 3
    assert W.next_batch_number([]) == 1


def test_daily_tops_up_the_bank_and_writes_when_it_runs_out():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    assert "if left <= REFILL_WHEN_LEFT:\n        _refill(day_iso, log)" in src
    assert "if not script:  # ran out" in src
    assert W.WRITER_MODEL == "gpt-6.2-sol"


def test_used_themes_are_dropped():
    ex = _existing()
    themes = [{"theme_ta": ex[0]["theme_ta"], "theme_en": "Something"},
              {"theme_ta": "புதியது", "theme_en": ex[1]["theme_en"].upper()},
              {"theme_ta": "காலை", "theme_en": "Morning"},
              {"theme_ta": "காலை", "theme_en": "Morning"}]
    assert W.new_themes(themes, ex) == [{"theme_ta": "காலை", "theme_en": "Morning"}]
    assert W.parse_themes('[{"theme_ta": "காலை", "theme_en": "Morning"}]') == themes[2:3]
