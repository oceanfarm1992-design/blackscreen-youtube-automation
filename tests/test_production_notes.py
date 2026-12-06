"""Per-video 'made for this video' notes: true, specific, different each time."""
import importlib.util
import json
import os
import sys
from datetime import date

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import channel_kit as K  # noqa: E402
import picture_bank as PB  # noqa: E402
import production_notes as N  # noqa: E402


def _themes(folder):
    spec = importlib.util.spec_from_file_location(f"{folder}_t", os.path.join(REPO, folder, "themes.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


RES = _themes("resonance")
THEME = RES.THEMES[0]


def _prompt(vol):
    return PB.prompt_for(THEME, "calm still lake", vol, 1)


def test_picture_details_come_from_the_pictures_own_prompt():
    d = N.picture_details(_prompt(3))
    assert len(d) == 5 and d[-1].startswith("a palette of")
    assert N.picture_details("some other prompt, a, b") == []


def test_notes_state_only_true_facts():
    text = N.build(THEME, "short", 8, date(2026, 12, 7), 123, "acestep-library",
                   "nature ambience and exact frequency tones", "FLUX.1 [schnell]", True, _prompt(8))
    assert "Vol. 8 of Still Water, made on 7 December 2026" in text
    assert "432 Hz tone" in text and "delta binaural beat" in text
    assert "ACE-Step 1.5 AI track" in text and "exact frequency tones" in text
    assert "FLUX.1 [schnell]" in text and "a palette of" in text
    assert "Length:" not in text                              # Shorts: no length line
    synth = N.build(THEME, "short", 8, date(2026, 12, 7), 123, "synth", None, None, False, "")
    assert "ACE-Step" not in synth and "Python synthesizer" in synth
    assert "Visuals: slow animation drawn by our own code" in synth


def test_hours_long_says_it_is_a_loop():
    text = N.build(THEME, "long", 2, date(2026, 12, 7), 5, "synth", None, None, False, "",
                   hours=8, duration=8 * 3600, audio_loop_s=900, segment_s=3600)
    assert "8-hour session built from a 15-minute seamless sound loop" in text
    assert "60-minute animation loop" in text


def test_every_upload_gets_different_notes():
    seen = set()
    for vol in range(1, 9):
        seen.add(N.build(THEME, "short", vol, date(2026, 12, vol), vol * 7, "acestep-library",
                         "nature ambience", "FLUX.1 [schnell]", True, _prompt(vol)))
    assert len(seen) == 8
    assert len({t.split(" ")[1:4].__str__() for t in seen}) >= 1


def test_no_health_or_kids_words():
    for vol in range(1, 30):
        text = N.build(THEME, "long", vol, date(2026, 12, 1), vol, "synth+library",
                       "the theme's soundscape", "SDXS", True, _prompt(vol), hours=3,
                       duration=3 * 3600)
        assert not N.BANNED.search(text), text


def test_notes_go_under_the_first_line_ahead_of_the_shared_text(tmp_path):
    meta = tmp_path / "m.json"
    meta.write_text(json.dumps({"description": "Lead.\n\nTheme text\n\nMore"}))
    assert N.add_to_metadata(str(meta), "NOTES")
    d = json.loads(meta.read_text())["description"]
    assert d.split("\n\n")[:3] == ["Lead.", "NOTES", "Theme text"]
    assert not N.add_to_metadata(str(meta), "")           # nothing known -> untouched


def test_both_producers_add_the_notes_before_the_ai_paragraph():
    for f in ("scripts/channel_kit.py", "scripts/produce.py"):
        src = open(os.path.join(REPO, f), encoding="utf-8").read()
        assert src.index("production_notes.add_to_metadata") < src.index("llm_copy.enrich_metadata"), f
