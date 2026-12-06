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


def test_titles_get_the_pictures_own_mood_and_stay_valid():
    titles = set()
    for folder in ("resonance", "manor", "aether", "hearth", "horizon", "sanctuary", "scripts"):
        T = _themes(folder)
        for th in T.THEMES[:3]:
            for vol in range(1, 25):
                for fmt in ("short", "long"):
                    if folder == "scripts":              # the main channel has its own builder
                        import make_metadata as MM
                        base = MM.build_metadata(th, fmt, T.long_hours_for(th["key"]), vol)["title"]
                    else:
                        base = K.build_metadata(T, th, fmt, volume=vol)["title"]
                    new = N.with_angle(base, N.title_angle(PB.prompt_for(th, "calm lake", vol, 1), vol * 977))
                    assert len(new) <= 100, new
                    assert f"Vol. {vol}" in new, new
                    assert (fmt == "short") == new.endswith(" #shorts"), new
                    assert not N.BANNED.search(new), new
                    assert new.split(" Vol. ")[0] == base.split(" Vol. ")[0]       # theme name stays first
                    if fmt == "short" and folder == "resonance":
                        titles.add((th["key"], new))
    assert len(titles) == 3 * 24                      # a distinct title for every Short of a theme
    assert N.with_angle("Plain title", None) == "Plain title"


def test_long_title_swaps_its_generic_tail_for_the_mood_when_full():
    t = "Crown Light Vol. 4 ✨ 14 Minute 963 Hz Crown Chakra Sound Bath for Deep Meditation | Visualizer"
    assert N.with_angle(t, "Gentle Fog & Soft Glow") == (
        "Crown Light Vol. 4 ✨ 14 Minute 963 Hz Crown Chakra Sound Bath for Deep Meditation · Gentle Fog & Soft Glow")[:100] \
        or len(N.with_angle(t, "Gentle Fog & Soft Glow")) <= 100
    out = N.with_angle(t, "Gentle Fog & Soft Glow")
    assert out != t and "Gentle Fog" in out and len(out) <= 100
    assert N.with_angle("x" * 99, "Soft Glow") == "x" * 99      # nothing fits -> untouched


def test_title_angle_comes_only_from_a_known_picture():
    assert N.title_angle("some other prompt", 5) is None
    assert N.title_angle(PB.prompt_for(THEME, "calm lake", 2, 1), 5)
    assert N.title_terms(PB.prompt_for(THEME, "calm lake", 2, 1)).keys() == {"time", "weather", "light"}


def test_both_producers_add_the_title_angle():
    for f in ("scripts/channel_kit.py", "scripts/produce.py"):
        src = open(os.path.join(REPO, f), encoding="utf-8").read()
        assert "production_notes.add_angle_to_title" in src, f
