"""Song days on the Tamil channel: schedule, bank, captions, metadata."""
import os
import sys
from datetime import date, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_songs"))
sys.path.insert(0, os.path.join(REPO, "tamil_motivation"))
import song_post as SP  # noqa: E402
import songs as S  # noqa: E402

SONG = S.load(os.path.join(REPO, "tamil_songs", "test_songs.json"))[0]


def test_every_third_day_from_the_start():
    days = SP.song_days(date(2026, 12, 1), 30)
    assert days[0] == SP.SONG_START == date(2026, 12, 7)
    assert all((b - a).days == 3 for a, b in zip(days, days[1:]))
    assert not SP.is_song_day(SP.SONG_START - timedelta(3))
    assert SP.song_days_before(SP.SONG_START) == 0
    assert SP.song_days_before(SP.SONG_START + timedelta(1)) == 1
    assert SP.song_days_before(SP.SONG_START + timedelta(3)) == 1
    assert SP.song_days_before(SP.SONG_START + timedelta(4)) == 2


def test_bank_order_and_themes():
    bank = [{"id": "a", "meaning": SP.THEMES[0]}, {"id": "b", "meaning": SP.THEMES[1]}]
    assert SP.next_song(bank, [])["id"] == "a"
    assert SP.next_song(bank, ["a"])["id"] == "b"
    assert SP.next_song(bank, ["a", "b"]) is None
    assert SP.songs_left(bank, ["a"]) == 1
    themes = SP.next_themes(bank, 3)
    assert SP.THEMES[0] not in themes and len(themes) == 3
    many = [{"id": str(i), "meaning": t} for i, t in enumerate(SP.THEMES)]
    assert len(SP.next_themes(many, 5)) == 5                # goes round again, no repeats


def test_metadata_discloses_ai_and_fits():
    m = SP.metadata(SONG)
    assert len(m["title"]) <= 100 and m["title"].endswith("#shorts")
    assert "Eleven Music" in m["description"] and "AI" in m["description"]
    assert SONG["sections"][1]["lines"][0] in m["description"]
    assert len(m["description"]) <= 4900


def test_captions_follow_the_singing():
    lines = [l for sec in SONG["sections"] for l in sec["lines"]]
    words, t = [], 1.0
    for line in lines:                                   # fake word timings, 0.5 s a word
        for w in line.split():
            words.append({"text": w, "start": t, "end": t + 0.4, "type": "word"})
            t += 0.5
        t += 1.0
    out = SP.align(SONG, words, 85.0)
    assert [o["line"] for o in out] == lines
    assert all(a["start"] < a["end"] <= b["start"] for a, b in zip(out, out[1:]))
    assert out[-1]["end"] <= 84.5
    plan = SP.section_timing(SONG, 85.0)
    assert len(plan) == len(lines) and plan[0]["start"] == 0.0
    assert all(p["start"] < p["end"] for p in plan)


def test_song_day_wiring_in_the_app():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    assert "SP.is_song_day(day)" in src and 'Secret.from_name("elevenlabs")' in src
    assert "fallback_days" in src and "SONG_DAYS_DONE" in src
    assert 'f"{APP_DIR}/tamil_songs"' in src
    wf = open(os.path.join(REPO, ".github", "workflows", "deploy-modal.yml")).read()
    assert "modal deploy tamil_app.py" in wf


def test_automatic_songs_start_with_the_two_tested_songs(tmp_path):
    bank = SP.load_bank(str(tmp_path / "songs_bank.json"), os.path.join(REPO, "tamil_songs"))
    assert [s["id"] for s in bank] == ["song-02", "song-03"]       # song-01 was posted by hand
    assert all(s["approved"] for s in bank)
    assert SP.next_song(bank, [])["title"] == "நீயே நாயகன்"
    SP.save_json(str(tmp_path / "songs_bank.json"), bank[:1])
    assert len(SP.load_bank(str(tmp_path / "songs_bank.json"), os.path.join(REPO, "tamil_songs"))) == 1


def test_every_tamil_description_asks_to_subscribe():
    import publish as P
    assert "If you are not subscribed to us, you will miss our daily motivation in Tamil." in P.SUBSCRIBE_LINE
    assert "Subscribe" in P.SUBSCRIBE_LINE
    assert P.SUBSCRIBE_LINE in SP.metadata(SONG)["description"]
    script = {"lines": ["நேரம் யாருக்காகவும் காத்திருப்பதில்லை.", P.SIGN_OFF] if hasattr(P, "SIGN_OFF") else ["x."],
              "hook": "ஒரு தலைப்பு 🔑", "hashtag": "#நேரம்", "theme_en": "time"}
    assert P.SUBSCRIBE_LINE in P.metadata(script)["description"]


def test_end_cards_draw_english_and_tamil_with_fonts_that_have_the_letters():
    import mixed_text as MT
    import render as R
    import publish as P
    f = MT.fonts(50)
    assert MT.font_for("Subscribe", f) is f[1] and MT.font_for("செய்யவில்லை", f) is f[0]
    assert R.SUBSCRIBE_TEXT == P.SUBSCRIBE_TEXT                       # one wording everywhere
    assert "Subscribe" in P.SUBSCRIBE_TEXT and P.SUBSCRIBE_TEXT in P.SUBSCRIBE_LINE
    rows = MT.wrap(P.SUBSCRIBE_TEXT, MT.fonts(58), 900)
    assert all(MT.row_width(r, MT.fonts(58)) <= 900 for r in rows) and 2 <= len(rows) <= 5
    prem, alpha = R.subscribe_card()
    assert alpha.max() > 0.9 and alpha.shape[0] > 300 and prem.shape[:2] == alpha.shape
    assert R.OUTRO >= R.CARD_SECONDS + R.LAST_LINE_HOLD                # time for the card to be read
    card = SP._subscribe_card()
    assert card.size == (SP.W, SP.H) and card.getchannel("A").getbbox() is not None
    box = card.getchannel("A").getbbox()
    assert box[1] > 1000 and box[3] < 1700                              # below the lyric, above the channel name


def test_every_tamil_video_carries_the_channel_logo_mark():
    import logo as LG
    from PIL import Image
    im = Image.open(LG.PATH)
    assert im.mode == "RGBA" and im.size[0] == im.size[1] >= 400
    assert im.getpixel((2, 2))[3] == 0 and im.getpixel((im.width // 2, im.height // 2))[3] == 255   # round, clear corners
    mark = LG.image()
    assert mark.size == (LG.SIZE, LG.SIZE) and max(mark.getchannel("A").getdata()) <= int(255 * LG.OPACITY) + 1
    x, y = LG.position(SP.W)
    assert x + LG.SIZE <= SP.W - 20 and 150 < y and y + LG.SIZE < 600           # on screen, below the status bar
    layer = SP._logo_layer()
    assert layer.size == (SP.W, SP.H) and layer.getchannel("A").getbbox()[0] >= x - 1
    import render as R
    prem, alpha = R.logo_sprite()
    assert alpha.shape == (LG.SIZE, LG.SIZE) and alpha.max() > 0.9
    # the song title is drawn below the mark, never under it
    assert SP.TITLE_Y - 87 > y + LG.SIZE
