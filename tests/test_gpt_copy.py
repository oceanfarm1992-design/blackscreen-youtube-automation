"""GPT-written description text: prompts, checks, swapping, fallbacks."""
import importlib.util
import json
import os
import sys
from datetime import date

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import channel_kit as K  # noqa: E402
import gpt_copy as G  # noqa: E402
import production_notes as N  # noqa: E402

spec = importlib.util.spec_from_file_location("res_t", os.path.join(REPO, "resonance", "themes.py"))
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)
THEME = T.THEMES[2]

GOOD = {
    "story": ("A low, steady tone settles under a dim, overcast evening while warm candlelight "
              "gathers in the corner of the frame. The sound moves slowly, leaving room for the "
              "air around it, like a lamp left on in a quiet house."),
    "about": "A single grounding tone with a slow pulse beneath it, held steady through the whole clip.",
    "how_to": "Keep the volume low and let it sit in the background, on speakers or headphones.",
    "perfect_for": "Perfect for late evenings, reading, studying, journaling and quiet work.",
}


def _meta(tmp_path, vol=3):
    m = K.build_metadata(T, THEME, "short", volume=vol)
    n = N.build(THEME, "short", vol, date(2026, 12, 7), 9, "synth", None, None, False, "")
    head, sep, rest = m["description"].partition("\n\n")
    m["description"] = f"{head}\n\n{n}{sep}{rest}"
    p = tmp_path / "meta.json"
    p.write_text(json.dumps(m))
    return p, n


def test_good_pieces_replace_the_shared_text(tmp_path):
    p, notes = _meta(tmp_path)
    ok = G.enrich_metadata(str(p), THEME, "short", 3, 9, notes, env={}, ask=lambda m: json.dumps(GOOD))
    assert ok is True
    d = json.loads(p.read_text())["description"]
    paras = d.split("\n\n")
    assert paras[2] == GOOD["story"] and paras[1].startswith("\U0001F39B")      # facts, then story
    assert THEME["description"] not in d                                        # theme text replaced
    assert GOOD["about"] in d and GOOD["perfect_for"] in d
    assert "\U0001F3A7 How to use: Keep the volume low" in d
    assert "#shorts" in d and THEME["name"] in d.split("\n\n")[0] + THEME["name"]  # hashtags/footer kept
    assert "Please note" in d                                                   # disclaimer kept


def test_bad_pieces_are_dropped_and_the_standard_text_stays(tmp_path):
    p, notes = _meta(tmp_path)
    bad = dict(GOOD, story="This track will help you sleep better and calms anxiety for your baby every night, "
                           "so settle in with a hot drink tonight and let the evening unfold slowly around you.",
               perfect_for="Great for everyone.", about="Short.")
    ok = G.enrich_metadata(str(p), THEME, "short", 3, 9, notes, env={}, ask=lambda m: json.dumps(bad))
    d = json.loads(p.read_text())["description"]
    assert ok is False                                        # no story -> OpenRouter fallback runs
    assert THEME["description"] in d                          # standard text kept where GPT failed
    assert "anxiety" not in d.lower() and "baby" not in d.lower()
    assert GOOD["how_to"] in d                                # the one good piece still went in


def test_each_check():
    assert G.problems("story", GOOD["story"]) == []
    assert any("effect claim" in x for x in G.problems("about", "It will help you drift off to a calm place for a while, quietly."))
    assert any("emoji" in x for x in G.problems("how_to", "Keep it low and enjoy it with headphones tonight 🎧 please."))
    assert any("cliché" in x for x in G.problems("story", "Imagine " + GOOD["story"]))
    assert any("AI" in x for x in G.problems("about", "A calm tone made by AI that stays steady and soft through the whole piece."))
    assert any("must start" in x for x in G.problems("perfect_for", "Good for reading, study and quiet evenings at home."))


def test_never_blocks_an_upload(tmp_path):
    p, notes = _meta(tmp_path)
    before = p.read_text()
    assert G.enrich_metadata(str(p), THEME, "short", 3, 9, notes, env={}) is False       # no key
    boom = lambda m: (_ for _ in ()).throw(RuntimeError("API down"))                     # noqa: E731
    assert G.enrich_metadata(str(p), THEME, "short", 3, 9, notes, env={}, ask=boom) is False
    assert G.enrich_metadata(str(p), THEME, "short", 3, 9, notes, env={}, ask=lambda m: "not json") is False
    assert p.read_text() == before


def test_the_prompt_changes_with_every_video_and_holds_the_facts():
    seen = {G.build_prompt(THEME, "short", v, "NOTES-" + str(v), v * 977)[1]["content"] for v in range(1, 13)}
    assert len(seen) == 12
    text = G.build_prompt(THEME, "long", 4, "Vol. 4 made on 7 December 2026", 5)
    assert "Vol. 4 made on 7 December 2026" in text[1]["content"]
    assert "never invent" in text[0]["content"] and "Never mention AI" in text[0]["content"]


def test_both_producers_try_gpt_before_openrouter():
    for f in ("scripts/channel_kit.py", "scripts/produce.py"):
        src = open(os.path.join(REPO, f), encoding="utf-8").read()
        assert src.index("gpt_copy.enrich_metadata") < src.index("llm_copy.enrich_metadata"), f
        assert src.index("production_notes.add_to_metadata") < src.index("gpt_copy.enrich_metadata"), f
