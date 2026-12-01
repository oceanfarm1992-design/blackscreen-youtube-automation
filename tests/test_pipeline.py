"""
Guards for the guarantees every channel relies on: each upload is unique
(theme + volume, render seed, thumbnail), titles fit YouTube's limits, every
theme is fully configured, schedules map to slots, and uploads retry
transient failures. Run: python -m pytest -q
"""
import importlib.util
import os
import re
import sys
from datetime import date, timedelta

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import channel_kit as K  # noqa: E402
import generate_theme_audio as G  # noqa: E402
import upload_youtube as U  # noqa: E402
from make_animated_video import TOPIC_PROFILES  # noqa: E402

ANIMATED = ["aether", "sanctuary", "hearth", "horizon", "resonance", "manor"]
ALL = ["scripts"] + ANIMATED


def load(folder, module, alias=None):
    """Import <folder>/<module>.py under a unique name (every channel has its
    own 'themes' module, so plain imports would collide)."""
    spec = importlib.util.spec_from_file_location(
        alias or f"{folder}_{module}", os.path.join(ROOT, folder, f"{module}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


THEMES = {f: load(f, "themes") for f in ALL}


def volume_for(folder, d, count, pos):
    T = THEMES[folder]
    return K.volume_for(T, d, count, pos)


def titles(folder, theme, fmt, volume):
    T = THEMES[folder]
    if folder == "scripts":
        sys.modules["themes"] = T
        meta = load("scripts", "make_metadata", "scripts_meta")
        return meta.build_metadata(theme, fmt, 10, volume)["title"]
    return K.build_metadata(T, theme, fmt, volume)["title"]


# --------------------------------------------------------------------------- #
def scheduled_uploads(T, days):
    """What the scheduler publishes from RULES_START: [(date, slot, theme, fmt, vol)]."""
    out = []
    for i in range(days):
        d = K.RULES_START + timedelta(days=i)
        if K.is_feature_day(T, d):
            theme, vol = K.feature_for(T, d)
            out.append((d, 0, theme["key"], "long", vol))
        if K.is_short_day(T, d):
            theme, vol = K.short_for(T, d)
            out.append((d, 1, theme["key"], "short", vol))
    return out


@pytest.mark.parametrize("folder", ALL)
def test_two_years_of_uploads_are_all_unique(folder):
    T = THEMES[folder]
    seen_titles, seen_seeds = set(), set()
    for d, slot, key, fmt, vol in scheduled_uploads(T, 730):
        seed = int(d.strftime("%Y%m%d")) * 1000 + slot  # produce.py's seed for a slot
        assert (key, fmt, vol) not in seen_titles, f"duplicate upload {key} {fmt} Vol. {vol} on {d}"
        assert seed not in seen_seeds, f"seed {seed} reused on {d}"
        seen_titles.add((key, fmt, vol))
        seen_seeds.add(seed)


@pytest.mark.parametrize("folder", ALL)
def test_november_daily_cadence_is_unchanged(folder):
    """Before WEEKLY_START: a Short every day, a feature every 4 days."""
    T = THEMES[folder]
    days = (K.WEEKLY_START - K.RULES_START).days
    ups = scheduled_uploads(T, days)
    shorts = [u for u in ups if u[3] == "short"]
    features = [u for u in ups if u[3] == "long"]
    assert len(shorts) == days
    assert {(b[0] - a[0]).days for a, b in zip(features, features[1:])} == {4}


@pytest.mark.parametrize("folder", ALL)
def test_weekly_long_and_a_short_every_two_days(folder):
    """From WEEKLY_START: one feature a week, Shorts 2/4/6 days after it, never
    on the feature's day; themes still cycle through the whole rotation."""
    T = THEMES[folder]
    start = (K.WEEKLY_START - K.RULES_START).days
    weeks = 30
    ups = [u for u in scheduled_uploads(T, start + 7 * weeks) if u[0] >= K.WEEKLY_START]
    shorts = [u for u in ups if u[3] == "short"]
    features = [u for u in ups if u[3] == "long"]
    assert len(features) == weeks and len(shorts) == 3 * weeks
    assert {(b[0] - a[0]).days for a, b in zip(features, features[1:])} == {7}
    assert {(b[0] - a[0]).days for a, b in zip(shorts, shorts[1:])} <= {2, 3}
    assert not ({u[0] for u in shorts} & {u[0] for u in features})  # never the same day
    L = len(T.THEMES)
    assert {u[2] for u in shorts[:L]} == {t["key"] for t in T.THEMES}
    assert {u[2] for u in features[:L]} == {t["key"] for t in T.THEMES}


def test_each_weekday_carries_one_channels_long_video():
    first = {}
    for folder in ALL:
        T = THEMES[folder]
        d = K.next_feature_day(T, K.WEEKLY_START)
        first[folder] = (d - K.WEEKLY_START).days
    assert sorted(first.values()) == list(range(7))


@pytest.mark.parametrize("folder", ALL)
def test_new_volumes_continue_above_the_old_rotation(folder):
    """Vol. numbers from the new cadence start above every Vol. the old
    one-feature-a-day rotation used, so no new title can repeat an old one."""
    T = THEMES[folder]
    old_max = max(K.volume_for(T, K.RULES_START, T.DAILY_COUNT, pos) for pos in range(T.DAILY_COUNT))
    assert min(u[4] for u in scheduled_uploads(T, 60)) > old_max


@pytest.mark.parametrize("folder", ALL)
def test_late_runs_for_old_days_never_collide_with_new_cadence(folder):
    """A run scheduled for a day before RULES_START can start after the switch
    (GitHub runs crons hours late); it must keep the old rotation and still
    never repeat a title the new cadence uses."""
    T = THEMES[folder]
    seen = set()
    for i in range(-10, 90):
        d = K.RULES_START + timedelta(days=i)
        for slot in (0, 1):
            pick = K.scheduled_slot(T, d, slot)
            if pick is None:
                continue
            theme, fmt, vol = pick
            key = (theme["key"], fmt, vol)
            assert key not in seen, f"{d} slot {slot}: duplicate {key}"
            seen.add(key)


def test_feature_days_are_staggered_across_channels():
    on_day = [sum(K.is_feature_day(THEMES[f], K.RULES_START + timedelta(days=i)) for f in ALL)
              for i in range(4)]
    assert sorted(on_day) == [1, 2, 2, 2], on_day
    assert not any(K.is_feature_day(THEMES["aether"], K.RULES_START + timedelta(days=i))
                   and K.is_feature_day(THEMES["hearth"], K.RULES_START + timedelta(days=i))
                   for i in range(8)), "the two hours-long channels should render on different days"


@pytest.mark.parametrize("folder", ALL)
def test_titles_fit_and_carry_volume(folder):
    for theme in THEMES[folder].THEMES:
        for fmt in ("long", "short"):
            seen = set()
            for vol in (1, 2, 99, 365):
                t = titles(folder, theme, fmt, vol)
                assert len(t) <= 100, t
                assert f"Vol. {vol}" in t, t
                assert fmt != "short" or t.endswith("#shorts"), t
                seen.add(t)
            assert len(seen) == 4, f"{theme['key']} {fmt}: volumes don't change the title"


def test_fit_title_trims_at_a_word_boundary():
    long = "Rain Sounds Vol. 3 🌧️ " + "word " * 30 + "#shorts"
    t = K.fit_title(long.strip())
    assert len(t) <= 100 and t.endswith(" #shorts")
    assert t[:-len(" #shorts")].split()[-1] == "word"


@pytest.mark.parametrize("folder", ANIMATED)
def test_every_theme_is_fully_configured(folder):
    T = THEMES[folder]
    style = load(folder, "make_thumbnails").STYLE
    for theme in T.THEMES:
        k = theme["key"]
        assert re.fullmatch(r"[0-9a-fA-F]{6}", T.ACCENT_COLORS[k]), k
        assert T.topic_for(k) in TOPIC_PROFILES, k
        assert theme["synth"] == "none" or theme["synth"] in G.SYNTHS, k
        assert k in style["headlines"] or k in style["hand_made"], f"{k}: no thumbnail"
    keys = {t["key"] for t in T.THEMES}
    for pl in T.PLAYLISTS.values():
        assert set(pl["themes"]) <= keys, pl["title"]
    assert T.HOW_TO and not T.HOW_TO.endswith(".")


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_every_cron_maps_to_a_slot(wf):
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    crons = re.findall(r'- cron: "([^"]+)"', text)
    slots = dict(re.findall(r'"([^"]+)"\)\s+echo "slot=(\d+)"', text))
    assert crons and set(crons) == set(slots), f"{wf}: cron/slot mismatch"
    assert sorted(int(s) for s in slots.values()) == list(range(len(crons)))
    assert "--date \"$RUN_DATE\"" in text and "MANUAL_SEED" in text


@pytest.mark.parametrize("folder", ANIMATED)
def test_two_uploads_of_a_theme_get_different_thumbnails(folder, tmp_path):
    try:
        K.load_font(40)
    except RuntimeError:
        pytest.skip("no TrueType font installed")
    from PIL import Image, ImageChops
    T = THEMES[folder]
    style = load(folder, "make_thumbnails").STYLE
    key = T.THEMES[0]["key"]
    a = K.render_thumbnail(T, style, key, str(tmp_path / "a.png"), seed=20261020000, volume=3)
    b = K.render_thumbnail(T, style, key, str(tmp_path / "b.png"), seed=20261025000, volume=4)
    ia, ib = Image.open(a), Image.open(b)
    assert ia.size == ib.size == (1280, 720)
    assert ImageChops.difference(ia.convert("RGB"), ib.convert("RGB")).getbbox() is not None


def test_failed_thumbnail_falls_back_to_committed_art(tmp_path, monkeypatch):
    class Failed:
        returncode = 1
    monkeypatch.setattr(K.subprocess, "run", lambda *a, **k: Failed())
    T = THEMES["hearth"]
    out = str(tmp_path / "t.png")
    K.make_feature_thumbnail(K.Channel(T), T.THEMES[0]["key"], out, 1, 1)
    committed = os.path.join(ROOT, "assets", "hearth", "thumbnails", "gen", f"{T.THEMES[0]['key']}.png")
    assert open(out, "rb").read() == open(committed, "rb").read()


@pytest.mark.parametrize("folder", ANIMATED)
def test_description_names_the_volume(folder):
    T = THEMES[folder]
    meta = K.build_metadata(T, T.THEMES[0], "long", 5)
    assert f"{T.THEMES[0]['name']} (Vol. 5)" in meta["description"].splitlines()[0]


def test_verified_channels_rotate_3_8_10_hours():
    for folder in ANIMATED:
        T = THEMES[folder]
        hours = [K.long_hours_for(T, u[0]) for u in scheduled_uploads(T, 24) if u[3] == "long"]
        if folder in ("aether", "hearth"):
            assert hours == [3, 8, 10, 3, 8, 10]
        else:
            assert hours == [None] * 6, f"{folder} isn't phone-verified: must stay under 15 min"


@pytest.mark.parametrize("folder", ["aether", "hearth"])
def test_hours_long_metadata(folder):
    T = THEMES[folder]
    for theme in T.THEMES:
        meta = K.build_metadata(T, theme, "long", 4, hours=10)
        assert "10 Hours" in meta["title"] and "14 Minute" not in meta["title"]
        assert len(meta["title"]) <= 100 and "Vol. 4" in meta["title"]
        assert meta["description"].startswith(f"10 Hours of {theme['name']} (Vol. 4)")
        assert "never a static loop" not in meta["description"]  # the hour repeats


@pytest.mark.parametrize("topic", sorted(TOPIC_PROFILES))
def test_loop_segment_path_is_seamless(topic):
    from make_animated_video import _pan_path
    n = 18 * 60
    dx, dy = _pan_path(n, 60, 200, 120, np.random.default_rng(4), TOPIC_PROFILES[topic], periodic=True)
    step = max(np.abs(np.diff(dx)).max(), np.abs(np.diff(dy)).max())
    seam = max(abs(int(dx[0]) - int(dx[-1])), abs(int(dy[0]) - int(dy[-1])))
    assert seam <= step + 1, f"{topic}: loop seam jumps {seam}px (normal step {step}px)"


def test_loop_flicker_period_divides_the_segment():
    from make_animated_video import loop_period
    for period in (7.0, 55.0, 90.0, 240.0, 300.0, 420.0):
        p = loop_period(period, 3600)
        assert abs(3600 / p - round(3600 / p)) < 1e-9 and abs(p - period) / period < 0.1


def test_backfill_parses_durations_and_titles():
    B = load("scripts", "backfill_thumbnails")
    assert B.iso_seconds("PT14M30S") == 870
    assert B.iso_seconds("PT59S") == 59
    assert B.iso_seconds("PT10H") == 36000
    for folder in ANIMATED:
        T = THEMES[folder]
        for theme in T.THEMES:
            for vol in (None, 4):
                title = K.build_metadata(T, theme, "long", vol)["title"]
                assert B.theme_for_title(T, title)["key"] == theme["key"], title


# --------------------------------------------------------------------------- #
class _Resp(dict):
    def __init__(self, status):
        super().__init__(status=str(status))
        self.status, self.reason = status, "x"


class _Request:
    def __init__(self, script):
        self.script = list(script)

    def next_chunk(self):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class _YouTube:
    def __init__(self, request):
        self.request = request

    def videos(self):
        return self

    def insert(self, **_):
        return self.request


@pytest.fixture
def fast_upload(monkeypatch):
    monkeypatch.setattr(U.time, "sleep", lambda s: None)
    monkeypatch.setattr(U, "MediaFileUpload", lambda *a, **k: None)


def test_upload_retries_transient_errors(fast_upload):
    from googleapiclient.errors import HttpError
    req = _Request([HttpError(_Resp(503), b""), ConnectionResetError(), (None, {"id": "V1"})])
    assert U.upload_video(_YouTube(req), "v.mp4", "t", "d", []) == "V1"


def test_upload_does_not_retry_quota_or_auth_errors(fast_upload):
    from googleapiclient.errors import HttpError
    req = _Request([HttpError(_Resp(403), b"quota"), (None, {"id": "never"})])
    with pytest.raises(HttpError):
        U.upload_video(_YouTube(req), "v.mp4", "t", "d", [])


def test_upload_gives_up_after_max_retries(fast_upload):
    from googleapiclient.errors import HttpError
    req = _Request([HttpError(_Resp(500), b"")] * (U.MAX_RETRIES + 1))
    with pytest.raises(RuntimeError):
        U.upload_video(_YouTube(req), "v.mp4", "t", "d", [])


def test_noise_field_is_seed_unique():
    from make_animated_video import _noise_field
    a = _noise_field(64, 36, np.random.default_rng(1))
    b = _noise_field(64, 36, np.random.default_rng(2))
    assert not np.allclose(a, b)


# --------------------------------------------------------------------------- #
# Visual variety: every upload has its own look, not just a reshuffled cloud.

@pytest.mark.parametrize("topic", sorted(TOPIC_PROFILES))
def test_every_look_loops_seamlessly(topic):
    """Hours-long features loop an animated segment: the frame after the last
    must match the first for every layer, or the loop point would jump."""
    from make_animated_video import TOPIC_LAYERS, frame_maker
    for v in range(len(TOPIC_LAYERS[topic])):
        n, frame, look = frame_maker(20, 160, 90, "4a6a4a", 20261104000 + v, topic,
                                     periodic=True, variant=v)
        seam = np.abs(frame(0).astype(int) - frame(n).astype(int)).mean()
        assert seam < 0.5, f"{topic}/{look['layer']}: loop seam differs by {seam:.2f}"


def color_of(T, key):
    return T.ACCENT_COLORS[key] if hasattr(T, "ACCENT_COLORS") else T.accent_for(key)


@pytest.mark.parametrize("folder", ALL)
def test_consecutive_uploads_of_a_theme_never_share_a_layer(folder):
    """The animated layer cycles with the Vol. number, so when a theme comes
    round again (in either format) it never looks like its last upload."""
    from make_animated_video import pick_look
    T = THEMES[folder]
    last = {}
    for d, slot, key, fmt, vol in scheduled_uploads(T, 730):
        seed = K.render_seed(T, int(d.strftime("%Y%m%d")) * 1000 + slot)
        layer = pick_look(seed, T.topic_for(key), vol)["layer"]
        assert last.get((key, fmt)) != layer, f"{key} {fmt} Vol. {vol} repeats layer {layer}"
        last[(key, fmt)] = layer


@pytest.mark.parametrize("folder", ALL)
def test_two_uploads_of_a_theme_look_clearly_different(folder):
    """Not just different pixels: the same moment of two consecutive uploads
    of a theme should differ visibly -- by more than 15% of the picture's own
    brightness, so dark themes and the dim main channel are judged fairly."""
    from make_animated_video import frame_maker
    T = THEMES[folder]
    for theme in T.THEMES:
        key = theme["key"]
        frames = []
        for vol, seed in ((7, 20261105000), (8, 20261115000)):
            dim = getattr(T, "VISUAL_DIM", 1.0)
            n, frame, _ = frame_maker(10, 192, 108, color_of(T, key), K.render_seed(T, seed),
                                      T.topic_for(key), variant=vol, dim=dim)
            frames.append(frame(90).astype(int))
        rel = np.abs(frames[0] - frames[1]).mean() / (np.mean(frames) + 1e-9)
        assert rel > 0.15, f"{folder}/{key}: consecutive uploads differ by only {rel:.0%}"


# --------------------------------------------------------------------------- #
# Duplicate guard: a title already on the channel is never uploaded again.

class _Exec:
    def __init__(self, result):
        self.result = result

    def execute(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Channel:
    """Fake client: channels().list -> uploads playlist; playlistItems pages."""
    def __init__(self, pages, channels=None):
        self.pages, self.channels_result = list(pages), channels

    def channels(self):
        return self

    def playlistItems(self):
        return self

    def list(self, **kw):
        if "mine" in kw:
            return _Exec(self.channels_result or
                         {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
        return _Exec(self.pages.pop(0))

    def list_next(self, req, res):
        return _Exec(self.pages.pop(0)) if self.pages else None


def _page(*titles):
    return {"items": [{"snippet": {"title": t}} for t in titles]}


def test_duplicate_titles_are_detected_across_pages():
    yt = _Channel([_page("Creek Hollow Vol. 6 #shorts"), _page("Creek  Hollow Vol. 7 #Shorts")])
    existing = U.recent_upload_titles(yt)
    assert U.is_duplicate_title(existing, "Creek Hollow Vol. 7 #shorts")
    assert not U.is_duplicate_title(existing, "Creek Hollow Vol. 8 #shorts")


def test_duplicate_check_never_blocks_an_upload_when_it_cannot_read():
    """Upload-only tokens get a 403 on channels.list: the check must fail open."""
    from googleapiclient.errors import HttpError
    yt = _Channel([], channels=HttpError(_Resp(403), b"insufficientPermissions"))
    existing = U.recent_upload_titles(yt)
    assert existing is None
    assert not U.is_duplicate_title(existing, "anything")


# --------------------------------------------------------------------------- #
# Every video on every channel is its own render, and its music is its own.

def test_render_seeds_are_unique_across_all_channels():
    """Channels share date-based schedule seeds (and some share a music
    preset); the per-channel render seed keeps every render distinct."""
    seen = {}
    for folder in ALL:
        T = THEMES[folder]
        for d, slot, key, fmt, vol in scheduled_uploads(T, 730):
            s = K.render_seed(T, int(d.strftime("%Y%m%d")) * 1000 + slot)
            assert s not in seen, f"{folder} {d} reuses the render seed of {seen[s]}"
            seen[s] = (folder, d)


def test_main_channel_is_no_longer_sold_as_a_black_screen():
    T = THEMES["scripts"]
    for theme in T.THEMES:
        for fmt in ("short", "long"):
            meta_title = titles("scripts", theme, fmt, 3)
            assert "black" not in meta_title.lower(), meta_title
        assert not any("black" in t.lower() for t in theme["tags"]), theme["key"]
        assert "black" not in theme["description"].lower(), theme["key"]
        assert T.topic_for(theme["key"]) in TOPIC_PROFILES
        assert re.fullmatch(r"[0-9a-f]{6}", T.accent_for(theme["key"]))


def test_consecutive_uploads_never_share_a_key_or_tape_speed():
    n = len(G._TRANSPOSE_SEMITONES)
    for vol in range(1, 200):
        assert (vol * 3) % n != ((vol + 1) * 3) % n  # key index, as main() sets it
        a = G.varispeed_semitones(np.random.default_rng(vol), vol)
        b = G.varispeed_semitones(np.random.default_rng(vol + 1), vol + 1)
        assert abs(a - b) > 0.2, (vol, a, b)


def test_varispeed_keeps_the_length_and_shifts_the_pitch():
    sr = G.SR
    tone = lambda m: np.sin(2 * np.pi * 440.0 * np.arange(m) / sr)
    out = G.varispeed(tone, sr * 2, 2.0)  # +2 semitones
    assert len(out) == sr * 2
    f = np.fft.rfftfreq(len(out), 1 / sr)[np.argmax(np.abs(np.fft.rfft(out)))]
    assert abs(f - 440.0 * 2 ** (2 / 12)) < 1.0, f


def _render_audio(tmp_path, name, *args):
    import subprocess
    import soundfile as sf
    out = tmp_path / f"{name}.wav"
    subprocess.run([sys.executable, os.path.join(SCRIPTS, "generate_theme_audio.py"),
                    "--seconds", "6", "--out", str(out)] + [str(a) for a in args],
                   check=True, capture_output=True)
    return sf.read(str(out))[0]


@pytest.mark.parametrize("synth_args", [
    ["--theme", "creek_hollow"],
    ["--theme", "sleeping", "--tone", "528", "--beat", "delta", "--beat-type", "binaural"],
])
def test_two_uploads_of_a_theme_have_different_music(tmp_path, synth_args):
    a = _render_audio(tmp_path, "a", "--seed", 11, "--variant", 4, *synth_args)
    b = _render_audio(tmp_path, "b", "--seed", 12, "--variant", 5, *synth_args)
    corr = abs(np.corrcoef(a[:, 0], b[:, 0])[0, 1])
    assert corr < 0.5, f"consecutive uploads correlate {corr:.2f}"


def test_frequency_tracks_vary_but_keep_their_exact_tone(tmp_path):
    """Pure-frequency tracks get a seed-varied texture under the tone; the
    carrier itself must still dominate and stay exactly on frequency."""
    args = ["--theme", "none", "--tone", "963", "--tone-soft", "--tone-gain", "0.14"]
    a = _render_audio(tmp_path, "a", "--seed", 21, "--variant", 1, *args)
    b = _render_audio(tmp_path, "b", "--seed", 22, "--variant", 2, *args)
    for x in (a, b):
        spec = np.abs(np.fft.rfft(x.mean(1))) ** 2
        f = np.fft.rfftfreq(len(x), 1 / G.SR)
        assert abs(f[np.argmax(spec)] - 963.0) < 0.5
        assert spec[(f > 958) & (f < 968)].sum() / spec.sum() > 0.6
    # the texture under the tone differs between uploads
    def texture(x):
        spec = np.abs(np.fft.rfft(x.mean(1)))
        f = np.fft.rfftfreq(len(x), 1 / G.SR)
        spec[(f > 900) & (f < 1030)] = 0
        return spec / np.linalg.norm(spec)
    assert texture(a) @ texture(b) < 0.9


# --------------------------------------------------------------------------- #
# Optional OpenRouter description paragraph: free models only, validated,
# and never able to block a video.
import llm_copy as L  # noqa: E402


def test_only_free_text_models_are_used_best_first():
    models = [
        {"id": "openai/gpt-5", "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
        {"id": "some/tiny-model:free", "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "meta-llama/llama-3.3-70b-instruct:free", "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "x/image-gen:free", "pricing": {"prompt": "0", "completion": "0"},
         "architecture": {"output_modalities": ["image"]}},
    ]
    assert L.free_models(models) == ["meta-llama/llama-3.3-70b-instruct:free", "some/tiny-model:free"]
    # coding / embedding / tiny models are skipped: they write poor descriptions
    skip = [{"id": i, "pricing": {"prompt": "0", "completion": "0"}} for i in (
        "cohere/north-mini-code:free", "qwen/qwen3-coder:free", "x/text-embed:free",
        "meta-llama/llama-3.2-1b-instruct:free", "qwen/qwen2.5-vl-72b:free")]
    # free music models (google/lyria-*) are not text writers either
    skip.append({"id": "google/lyria-3-pro-preview", "pricing": {"prompt": "0", "completion": "0"},
                 "architecture": {"output_modalities": ["text", "audio"]}})
    assert L.free_models(skip) == []


def test_model_text_is_validated():
    good = ("Let the evening settle around you as soft water moves somewhere close by. "
            "There is nothing left to do now but listen, breathe slowly, and let the "
            "quiet carry you a little further from the day.")
    assert L.clean(f'"{good}"') == good
    assert L.clean("<think>plan</think> " + good) == good
    assert L.clean(good + " Visit https://x.y") is None          # links
    assert L.clean(good + " #sleep") is None                     # hashtags
    assert L.clean(good + " This music cures insomnia.") is None  # health claims
    assert L.clean(good + " Written by AI.") is None
    assert L.clean("Too short.") is None
    # common wrappers around a good answer are removed, and rejections say why
    assert L.clean("Here is the opening paragraph:\n\n" + good) == good
    assert L.clean("<think>draft ideas</think>\n" + good + "\n\nWord count: 52") == good
    assert L.validate(good + " Visit www.x.com.")[1] == "contains 'www.'"
    assert L.validate("")[1] == "empty answer"


def test_description_falls_back_when_openrouter_is_unavailable(tmp_path, monkeypatch):
    meta = tmp_path / "m.json"
    meta.write_text('{"title": "T", "description": "Lead.\\n\\nBody"}', encoding="utf-8")
    original = meta.read_text(encoding="utf-8")
    theme = THEMES["manor"].THEMES[0]
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert L.enrich_metadata(str(meta), "B", theme, "short", 3, 1) is False
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    def boom(*a, **k):
        raise OSError("network down")
    monkeypatch.setattr(L, "_request", boom)
    assert L.enrich_metadata(str(meta), "B", theme, "short", 3, 1) is False
    assert meta.read_text(encoding="utf-8") == original


def test_description_gets_the_paragraph_after_its_first_line(tmp_path, monkeypatch):
    import json as _json
    para = ("Let the evening settle around you as soft water moves somewhere close by. "
            "There is nothing left to do now but listen, breathe slowly, and let the "
            "quiet carry you a little further from the day.")
    calls = []

    def fake(path, key, body=None):
        calls.append(path)
        if path == "/models":
            return {"data": [{"id": "a/m:free", "pricing": {"prompt": "0", "completion": "0"}}]}
        return {"choices": [{"message": {"content": para}}]}
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr(L, "_request", fake)
    meta = tmp_path / "m.json"
    meta.write_text(_json.dumps({"title": "T", "description": "Lead.\n\nBody"}), encoding="utf-8")
    assert L.enrich_metadata(str(meta), "B", THEMES["manor"].THEMES[0], "long", 3, 1)
    out = _json.loads(meta.read_text(encoding="utf-8"))
    assert out["description"] == f"Lead.\n\n{para}\n\nBody"
    assert out["description_ai_model"] == "a/m:free"
    assert calls == ["/models", "/chat/completions"]


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_every_channel_workflow_passes_the_openrouter_key(wf):
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    assert "OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}" in text


def test_ai_music_benchmark_is_manual_and_has_no_youtube_access():
    """The CPU music-model benchmark is a listening test: run by hand only,
    no YouTube secrets, read-only token, nothing published."""
    import yaml
    path = os.path.join(ROOT, ".github", "workflows", "benchmark-ai-music.yml")
    text = open(path, encoding="utf-8").read()
    wf = yaml.safe_load(text)
    triggers = wf.get("on", wf.get(True))
    assert list(triggers) == ["workflow_dispatch"]
    assert wf["permissions"] == {"contents": "read"}
    assert "_YT_" not in text and "YT_REFRESH" not in text and "upload_youtube" not in text


# --------------------------------------------------------------------------- #
# ACE-Step 1.5 trial (Moss & Manor Shorts): AI music with a synth fallback,
# disclosed in the description and flagged as synthetic media.
import acestep_audio as A  # noqa: E402


def test_ai_music_is_on_for_shorts_on_every_channel():
    import generate_theme_audio as G2
    for folder in ALL:
        T = THEMES[folder]
        assert T.ACESTEP_FORMATS == ("short",), folder         # features stay with the synth
        for theme in T.THEMES:
            cap = K.acestep_caption(T, theme)
            assert 20 < len(cap) < 400, (folder, theme["key"], cap)
            bed = K.acestep_ambience(T, theme)
            assert bed is None or bed in G2.AMBIENCE, (folder, theme["key"], bed)
            if theme["synth"] == "none":
                assert bed is None                                # the exact tone is our layer
    T = THEMES["manor"]
    assert set(T.ACESTEP_CAPTIONS) == {t["key"] for t in T.THEMES}


def test_acestep_is_used_only_when_ready(tmp_path):
    T = THEMES["manor"]
    theme = T.THEMES[0]
    binary = tmp_path / "ace-synth"
    binary.write_text("")
    ready = {"ACESTEP_BIN": str(binary), "ACESTEP_MODELS": str(tmp_path)}
    assert K.acestep_wanted(T, theme, "short", ready)
    assert not K.acestep_wanted(T, theme, "long", ready)            # features stay synth
    assert not K.acestep_wanted(T, theme, "short", {})              # workflow didn't enable it
    assert not K.acestep_wanted(T, theme, "short", {"ACESTEP_BIN": "/nope", "ACESTEP_MODELS": str(tmp_path)})
    assert K.acestep_wanted(THEMES["aether"], THEMES["aether"].THEMES[0], "short", ready)
    assert not K.acestep_wanted(THEMES["aether"], THEMES["aether"].THEMES[0], "long", ready)


def test_acestep_request_is_instrumental_and_varies_per_upload():
    reqs = [A.build_request("creek, guitar", 59, K.render_seed(THEMES["manor"], 20261105000 + i), v)
            for i, v in enumerate(range(1, 30))]
    for r in reqs:
        assert r["lyrics"] == "[Instrumental]" and r["duration"] == 59.0
        assert r["synth_model"].endswith(".gguf") and 58 <= r["bpm"] <= 80
    keys = [r["keyscale"] for r in reqs]
    assert all(a != b for a, b in zip(keys, keys[1:]))              # consecutive Vols: new key
    assert len(set(keys[:12])) == 12                                # every key before a repeat
    assert len({r["seed"] for r in reqs}) == len(reqs)


def test_acestep_renders_are_checked_before_use():
    sr = 48000
    t = np.arange(59 * sr) / sr
    good = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, axis=1)
    assert A.check_audio(good, sr, 59) == []
    assert A.check_audio(good[: 30 * sr], sr, 59)                   # too short
    assert A.check_audio(good * 0, sr, 59)                          # silent
    assert A.check_audio(np.clip(good * 20, -1, 1), sr, 59)         # clipped
    out = A.finish(good, sr, 59)
    assert len(out) == 59 * sr and abs(np.max(np.abs(out)) - 0.9) < 1e-6


def test_ai_music_is_disclosed_and_flagged():
    T = THEMES["manor"]
    theme = T.THEMES[3]
    plain = K.build_metadata(T, theme, "short", 5)["description"]
    ai = K.build_metadata(T, theme, "short", 5, ai_music=True)["description"]
    assert "no AI generation" in plain and "ACE-Step" not in plain
    assert "no AI generation" not in ai and "AI music model" in ai and "ACE-Step 1.5" in ai
    assert "our own Python pipeline" in ai                            # no layers named -> honest
    layered = K.build_metadata(T, theme, "short", 5, ai_music="nature ambience")["description"]
    assert "combined with nature ambience generated by our own Python audio code" in layered


def test_upload_sets_synthetic_media_only_when_asked(fast_upload):
    sent = []

    class Capture(_YouTube):
        def insert(self, **kw):
            sent.append(kw["body"]["status"])
            return self.request
    U.upload_video(Capture(_Request([(None, {"id": "A"})])), "v.mp4", "t", "d", [], synthetic=True)
    U.upload_video(Capture(_Request([(None, {"id": "B"})])), "v.mp4", "t", "d", [])
    assert sent[0].get("containsSyntheticMedia") is True
    assert "containsSyntheticMedia" not in sent[1]


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_ace_step_steps_cannot_fail_any_channel_run(wf):
    import yaml
    doc = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8"))
    steps = next(iter(doc["jobs"].values()))["steps"]
    ace = [s for s in steps if str(s.get("name", "")).startswith("ACE-Step")]
    assert len(ace) >= 6, wf
    for s in ace:
        assert s.get("continue-on-error") is True, s["name"]
        assert "slot != '0'" in s.get("if", ""), s["name"]           # never on the feature slot
    names = [s.get("name", "") for s in steps]
    assert names.index("Produce video(s) + QC") > max(names.index(s["name"]) for s in ace)
    assert "Keep the rendered videos (test runs with upload=false)" in names


def test_manor_ai_music_gets_our_own_pitch_free_nature_bed():
    T = THEMES["manor"]
    assert set(T.ACESTEP_AMBIENCE) == {t["key"] for t in T.THEMES}
    for preset in T.ACESTEP_AMBIENCE.values():
        assert preset in G.AMBIENCE and preset in G.SYNTHS, preset
    for preset in ("ambience_rain", "ambience_drips", "ambience_meadow", "ambience_wind_thunder"):
        x = G.SYNTHS[preset](G.SR * 15, np.random.default_rng(1))  # > longest event (thunder 7 s)
        assert np.isfinite(x).all() and np.sqrt(np.mean(x ** 2)) > 0.01, preset


def test_bed_sits_under_the_music_at_a_per_upload_level():
    sr = 48000
    t = np.arange(20 * sr) / sr
    music = np.stack([0.3 * np.sin(2 * np.pi * 196 * t)] * 2, axis=1)
    bed = np.random.default_rng(0).normal(0, 0.2, (int(20 * 44100), 2))
    levels = set()
    for seed in (101, 202, 303, 404):
        out = A.mix_with_bed(music, sr, bed, 44100, seed)
        assert out.shape == music.shape
        added = out - music
        rel_db = 20 * np.log10(np.sqrt(np.mean(added ** 2)) / np.sqrt(np.mean(music ** 2)))
        assert abs(rel_db - A.bed_level_db(seed)) < 3.0, (seed, rel_db)
        assert -14 <= A.bed_level_db(seed) <= -7
        levels.add(A.bed_level_db(seed))
    assert len(levels) > 1


def test_ai_disclosure_mentions_our_own_ambience():
    T = THEMES["manor"]
    ai = K.build_metadata(T, T.THEMES[0], "short", 2, ai_music="nature ambience")["description"]
    assert "ACE-Step 1.5" in ai and "our own Python audio code" in ai and "no AI generation" not in ai
    # every channel's footer gets the disclosure in place of its own music line
    for folder in ANIMATED:
        f = K.footer(THEMES[folder], "nature ambience")
        assert f.count("\U0001F3B5") == 1 and "ACE-Step 1.5" in f and "composed algorithmically" not in f
    main = load("scripts", "make_metadata", "scripts_meta_ai")
    sys.modules["themes"] = THEMES["scripts"]
    m = main.build_metadata(THEMES["scripts"].THEMES[0], "short", 10, 3, ai_music="nature ambience")
    assert "ACE-Step 1.5" in m["description"] and "with the help of AI" not in m["description"]
    plain = main.build_metadata(THEMES["scripts"].THEMES[0], "short", 10, 3)
    assert "ACE-Step" not in plain["description"]



def test_wellness_tones_stay_exact_and_the_music_is_in_their_key():
    assert K.key_root_for(528) == "C" and K.key_root_for(432) == "A" and K.key_root_for(741) == "F#"
    sr = 48000
    t = np.arange(10 * sr) / sr
    music = np.stack([0.3 * np.sin(2 * np.pi * 330 * t)] * 2, axis=1)
    tone = np.stack([0.1 * np.sin(2 * np.pi * 528 * np.arange(10 * 44100) / 44100)] * 2, axis=1)
    lead = A.mix_tones(music, sr, tone, 44100, lead=True)
    spec = np.abs(np.fft.rfft(lead[:, 0]))
    f = np.fft.rfftfreq(len(lead), 1 / sr)
    assert abs(f[np.argmax(spec)] - 528) < 0.5                      # the tone leads, exactly
    under = A.mix_tones(music, sr, tone, 44100, lead=False)
    assert abs(f[np.argmax(np.abs(np.fft.rfft(under[:, 0])))] - 330) < 0.5
    r = A.build_request("x", 59, 1234, variant=4, key_root="C")
    assert r["keyscale"] == "C major" and A.build_request("x", 59, 1234, 5, "C")["keyscale"] == "C minor"


# --------------------------------------------------------------------------- #
# YouTube API policy: one Google Cloud project per API client. This repo is one
# client publishing to several channels, so every channel must use the same
# OAuth client; only the refresh token differs. Several projects "acting as
# one" (e.g. a second project for quota) got HEARTHYT restricted.

def test_every_channel_uses_the_one_shared_oauth_client(monkeypatch):
    seen = []

    class FakeCreds:
        def __init__(self, **kw):
            seen.append(kw)
    monkeypatch.setattr(U, "Credentials", FakeCreds)
    monkeypatch.setattr(U, "build", lambda *a, **k: "svc")
    monkeypatch.setenv("YT_CLIENT_ID", "shared-id")
    monkeypatch.setenv("YT_CLIENT_SECRET", "shared-secret")
    for prefix in ("YT", "HEARTH_YT", "MANOR_YT"):
        monkeypatch.setenv(f"{prefix}_REFRESH_TOKEN", f"tok-{prefix}")
        if prefix != "YT":  # a leftover per-channel client must be ignored
            monkeypatch.setenv(f"{prefix}_CLIENT_ID", f"OTHER-PROJECT-{prefix}")
        U.get_service(prefix)
    assert {c["client_id"] for c in seen} == {"shared-id"}
    assert {c["client_secret"] for c in seen} == {"shared-secret"}
    assert [c["refresh_token"] for c in seen] == ["tok-YT", "tok-HEARTH_YT", "tok-MANOR_YT"]


@pytest.mark.parametrize("wf", sorted(os.listdir(os.path.join(ROOT, ".github", "workflows"))))
def test_no_workflow_uses_a_second_cloud_project(wf):
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    assert not re.search(r"secrets\.[A-Z_]+_YT_CLIENT_(ID|SECRET)", text), wf
    assert "YT_SHORTS" not in text, wf
    if re.search(r"secrets\.[A-Z_]*REFRESH_TOKEN", text):
        assert "secrets.YT_CLIENT_ID" in text and "secrets.YT_CLIENT_SECRET" in text, wf


def test_main_channel_publishes_through_one_project():
    src = open(os.path.join(SCRIPTS, "publish_queue.py"), encoding="utf-8").read()
    assert "YT_SHORTS" not in src and 'get_service("YT")' in src


def test_sign_in_check_spots_the_wrong_channel(monkeypatch):
    C = load("scripts", "check_youtube_auth")
    assert C.names_match("Hearth & Quill", "Hearth and Quill")
    assert C.names_match("The Static Horizon", "The Static Horizon - Lofi")
    assert not C.names_match("Moss & Manor", "Meditated Sleeping")
    assert set(C.CHANNELS) == {"YT", "HEARTH_YT", "AETHER_YT", "SANCTUARY_YT", "HORIZON_YT",
                               "RESONANCE_YT", "MANOR_YT"}

    class Svc:
        def __init__(self, title):
            self.title = title

        def channels(self):
            return self

        def list(self, **_):
            return self

        def execute(self):
            return {"items": [{"id": "UC1", "snippet": {"title": self.title}}]}
    monkeypatch.setenv("MANOR_YT_REFRESH_TOKEN", "t")
    monkeypatch.setattr(U, "get_service", lambda prefix: Svc("Meditated Sleeping"))
    assert C.check("MANOR_YT", "Moss & Manor")[0] == "WRONG CHANNEL"
    monkeypatch.setattr(U, "get_service", lambda prefix: Svc("Moss & Manor"))
    assert C.check("MANOR_YT", "Moss & Manor")[0] == "OK"
    monkeypatch.delenv("MANOR_YT_REFRESH_TOKEN")
    assert C.check("MANOR_YT", "Moss & Manor")[0] == "MISSING"


# --------------------------------------------------------------------------- #
# imagee: optional AI pictures, animated (scripts/imagee_client.py)

import imagee_client as I  # noqa: E402


def test_imagee_is_off_unless_the_app_is_named(tmp_path):
    out = str(tmp_path / "s.png")
    assert not I.enabled({})
    assert I.generate_scene("x", 64, 64, 1, out, env={}) is None
    assert not os.path.exists(out)


def test_imagee_scene_is_written_at_the_asked_size(tmp_path, monkeypatch):
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 36)).save(buf, "PNG")
    calls = []

    def fake(app, prompt, w, h, seed):
        calls.append((app, w, h))
        return {"manifest": [{"file": "a.png"}], "files": {"a.png": buf.getvalue()}}
    monkeypatch.setattr(I, "_call_imagee", fake)
    out = str(tmp_path / "s.png")
    assert I.generate_scene("x", 64, 36, 2 ** 50, out, env={"IMAGEE_APP": "imagee"}) == out
    assert calls == [("imagee", 64, 36)]
    assert Image.open(out).size == (64, 36)


@pytest.mark.parametrize("answer", ["boom", "wrong size"])
def test_imagee_failure_never_blocks_the_video(tmp_path, monkeypatch, answer):
    import io

    from PIL import Image

    def fake(*_):
        if answer == "boom":
            raise ConnectionError("modal unreachable")
        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, "PNG")
        return {"manifest": [{"file": "a.png"}], "files": {"a.png": buf.getvalue()}}
    monkeypatch.setattr(I, "_call_imagee", fake)
    out = str(tmp_path / "s.png")
    assert I.generate_scene("x", 64, 36, 1, out, env={"IMAGEE_APP": "imagee"}) is None
    assert not os.path.exists(out)


def test_scene_prompt_carries_theme_and_topic():
    p = I.scene_prompt("Candlelit Study", "fire")
    assert p.startswith("Candlelit Study, ") and "candlelight" in p
    assert I.scene_prompt("X", "unknown-topic") == I.scene_prompt("X", "neutral")


def test_picture_frames_skip_the_cloud_colour_grade():
    from make_animated_video import build_ffmpeg_command
    cloud = build_ffmpeg_command("a.wav", 60, 1920, 1080, "o.mp4", 800, 450, "i.png")
    pic = build_ffmpeg_command("a.wav", 60, 1920, 1080, "o.mp4", 960, 540, "i.png",
                               image_mode=True)
    g_cloud, g_pic = (c[c.index("-filter_complex") + 1] for c in (cloud, pic))
    assert "eq=saturation" in g_cloud and "eq=" not in g_pic
    assert "vignette" in g_pic and "scale=1920:1080" in g_pic


def _scene_files(tmp_path, w=96, h=54):
    """A small synthetic 'picture' (sky over a bright horizon) + its depth map."""
    from PIL import Image
    y = np.linspace(0, 1, h)[:, None, None]
    x = np.linspace(0, 1, w)[None, :, None]
    rgb = np.clip(np.concatenate([40 + 120 * x + 0 * y, 50 + 60 * y + 0 * x,
                                  90 + 100 * (1 - y) + 0 * x], axis=2), 0, 255)
    rgb[h // 2 - 2:h // 2 + 2, w // 3:w // 2] = 250  # a light to flicker
    pic, depth = tmp_path / "pic.png", tmp_path / "depth.png"
    Image.fromarray(rgb.astype(np.uint8)).save(pic)
    Image.fromarray((np.repeat(y[:, :, 0], w, axis=1) * 255).astype(np.uint8)).save(depth)
    return str(pic), str(depth)


@pytest.mark.parametrize("topic", sorted(TOPIC_PROFILES))
def test_picture_animation_moves_and_loops_seamlessly(tmp_path, topic):
    from image_animation import image_frame_maker
    pic, depth = _scene_files(tmp_path)
    n, frame, look = image_frame_maker(pic, depth, 20, 96, 54, 7, topic, periodic=True)
    assert look["mode"] == "image" and look["depth"]
    f0, mid = frame(0), frame(n // 3)
    assert f0.shape == (54, 96, 3) and f0.dtype == np.uint8
    assert np.abs(f0.astype(int) - mid.astype(int)).mean() > 0.5  # the picture moves
    assert np.abs(f0.astype(int) - frame(n).astype(int)).max() <= 1  # loops with no jump


def test_picture_animation_differs_per_seed_and_works_without_depth(tmp_path):
    from image_animation import image_frame_maker
    pic, depth = _scene_files(tmp_path)
    a = image_frame_maker(pic, depth, 10, 96, 54, 1, "wind")[1](60)
    b = image_frame_maker(pic, depth, 10, 96, 54, 2, "wind")[1](60)
    assert np.abs(a.astype(int) - b.astype(int)).mean() > 0.5
    n, frame, look = image_frame_maker(pic, None, 10, 96, 54, 1, "wind")
    assert not look["depth"] and frame(30).shape == (54, 96, 3)
    dim = image_frame_maker(pic, depth, 10, 96, 54, 1, "wind", dim=0.45)[1](60)
    assert dim.mean() < a.mean() * 0.6


def test_depth_map_is_fetched_for_the_scene(tmp_path, monkeypatch):
    import io

    from PIL import Image
    pic, _ = _scene_files(tmp_path)
    buf = io.BytesIO()
    Image.new("L", (96, 54), 128).save(buf, "PNG")
    monkeypatch.setattr(I, "_call_depth", lambda app, png: buf.getvalue())
    out = str(tmp_path / "d.png")
    assert I.generate_depth(pic, out, env={"IMAGEE_APP": "imagee"}) == out
    assert I.generate_depth(pic, out, env={}) is None
    bad = io.BytesIO()
    Image.new("L", (10, 10)).save(bad, "PNG")
    monkeypatch.setattr(I, "_call_depth", lambda app, png: bad.getvalue())
    assert I.generate_depth(pic, out, env={"IMAGEE_APP": "imagee"}) is None


def test_picture_args_only_animate_a_real_scene():
    assert K.picture_args(None, None) == []
    assert K.picture_args(None, "d.png") == []
    assert K.picture_args("s.png", None) == ["--image", "s.png"]
    assert K.picture_args("s.png", "d.png") == ["--image", "s.png", "--depth", "d.png"]


@pytest.mark.parametrize("folder", ALL)
def test_ai_picture_is_disclosed(folder):
    T = THEMES[folder]
    assert K.AI_VISUALS_LINE not in K.footer(T)
    assert K.footer(T, None, True).endswith(K.AI_VISUALS_LINE)
    both = K.footer(T, "nature ambience", True)
    assert "ACE-Step" in both and K.AI_VISUALS_LINE in both


def test_thumbnail_uses_the_scene_behind_the_headline(tmp_path):
    try:
        K.load_font(40)
    except RuntimeError:
        pytest.skip("no TrueType font installed")
    from PIL import Image, ImageChops
    T = THEMES["horizon"]
    style = load("horizon", "make_thumbnails").STYLE
    key = next(k for k in style["headlines"] if k not in style.get("hand_made", ()))
    scene = str(tmp_path / "scene.png")
    Image.new("RGB", (1920, 1080), (40, 120, 200)).save(scene)
    a = K.render_thumbnail(T, style, key, str(tmp_path / "a.png"), seed=5, volume=2)
    b = K.render_thumbnail(T, style, key, str(tmp_path / "b.png"), seed=5, volume=2, scene=scene)
    assert Image.open(b).size == (1280, 720)
    assert ImageChops.difference(Image.open(a).convert("RGB"),
                                 Image.open(b).convert("RGB")).getbbox() is not None


# --------------------------------------------------------------------------- #
# AI music library (scripts/music_library.py, scripts/library_audio.py)

import music_library as ML  # noqa: E402


def _tone(seconds, sr=8000, hz=220.0, channels=2):
    t = np.arange(int(seconds * sr)) / sr
    x = 0.3 * np.sin(2 * np.pi * hz * t)[:, None]
    return np.repeat(x, channels, axis=1).astype(np.float32)


def test_library_picks_walk_the_tracks_by_volume():
    tracks = [f"{i:03d}.flac" for i in range(1, 6)]
    assert [ML.pick_track(tracks, v) for v in (1, 2, 5, 6)] == [
        "001.flac", "002.flac", "005.flac", "001.flac"]
    assert ML.pick_track([], 3) is None
    assert ML.pick_tracks(tracks, 3, volume=5) == ["005.flac", "001.flac", "002.flac"]
    assert ML.pick_tracks(tracks, 9, volume=1) == tracks  # never more than exist
    assert ML.track_seed("aether", "void_drone", 1) == ML.track_seed("aether", "void_drone", 1)
    assert ML.track_seed("aether", "void_drone", 1) != ML.track_seed("aether", "void_drone", 2)
    assert ML.track_name(7) == "007"


def test_seamless_chain_has_exact_length_and_no_seam():
    sr = 8000
    clips = [_tone(20, sr, 220), _tone(25, sr, 330), _tone(18, sr, 275)]
    loop = ML.seamless_chain(clips, sr, 61.5, crossfade=2.0)
    assert loop.shape == (int(61.5 * sr), 2)
    step = np.abs(np.diff(loop[:, 0])).max()
    wrap = abs(float(loop[0, 0] - loop[-1, 0]))
    assert wrap <= step * 1.5  # the end runs into the start like any other sample


def test_short_window_is_deterministic_and_exact():
    x = _tone(120)
    a, b = ML.short_window(x, 8000, 59, 123), ML.short_window(x, 8000, 59, 123)
    assert len(a) == 59 * 8000 and np.array_equal(a, b)
    assert len(ML.short_window(_tone(30), 8000, 59, 1)) == 30 * 8000


def test_library_audio_mixes_a_short_and_a_seamless_long(tmp_path):
    import subprocess

    import soundfile as sf
    sr = 8000
    for i, hz in enumerate((220, 330, 247), 1):
        sf.write(tmp_path / f"{i:03d}.flac", _tone(40, sr, hz), sr, format="FLAC")
    tracks = [str(tmp_path / f"{i:03d}.flac") for i in (1, 2, 3)]
    script = os.path.join(SCRIPTS, "library_audio.py")
    short = tmp_path / "short.wav"
    subprocess.run([sys.executable, script, "--mode", "short", "--tracks", tracks[0],
                    "--seconds", "20", "--seed", "5", "--out", str(short)], check=True)
    x, xsr = sf.read(short)
    assert xsr == sr and abs(len(x) / sr - 20) < 0.01
    under = tmp_path / "under.wav"
    sf.write(under, _tone(90, sr, 110), sr)
    long = tmp_path / "long.wav"
    subprocess.run([sys.executable, script, "--mode", "long", "--tracks", *tracks,
                    "--seed", "5", "--under", str(under), "--loop", "--out", str(long)], check=True)
    y, ysr = sf.read(long)
    assert ysr == sr and len(y) == 90 * sr
    assert abs(float(np.max(np.abs(y))) - 0.9) < 0.01  # normalised, no fades on a loop
    bad = subprocess.run([sys.executable, script, "--mode", "long", "--tracks", tracks[0],
                          "--seed", "1", "--out", str(long)])
    assert bad.returncode != 0  # no --under


def test_library_tracks_need_the_mounted_library(tmp_path, monkeypatch):
    T = THEMES["hearth"]
    key = T.THEMES[0]["key"]
    ch = K.Channel(T)
    monkeypatch.delenv(ML.LIBRARY_ENV, raising=False)
    assert K.library_tracks(ch, T.THEMES[0], "short") == []
    d = tmp_path / "hearth" / key
    d.mkdir(parents=True)
    for n in ("002", "001"):
        (d / f"{n}.flac").write_bytes(b"x")
    (d / "001.json").write_text("{}")
    monkeypatch.setenv(ML.LIBRARY_ENV, str(tmp_path))
    got = K.library_tracks(ch, T.THEMES[0], "long")
    assert [os.path.basename(p) for p in got] == ["001.flac", "002.flac"]
    monkeypatch.setattr(T, "LIBRARY_FORMATS", ("short",), raising=False)
    assert K.library_tracks(ch, T.THEMES[0], "long") == []


def test_music_library_plan_spreads_over_themes_and_continues_numbering():
    pytest.importorskip("modal")
    from collections import Counter
    spec = importlib.util.spec_from_file_location("mla", os.path.join(ROOT, "music_library_app.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    have = Counter({"aether/void_drone": 3})
    jobs, n_themes = app.plan_jobs(n_themes_total := 94 + 5, 120, have)
    assert n_themes == 94 and len(jobs) == n_themes_total
    paths = [j["path"] for j in jobs]
    assert len(set(p.rsplit("/", 1)[0] for p in paths)) == 94  # every theme got one
    assert "aether/void_drone/004" in paths  # numbering continues after 003
    req = jobs[0]["request"]
    assert req["synth_model"] == ML.LIBRARY_MODEL and req["duration"] == 120


# --------------------------------------------------------------------------- #
# GPU drawing of the picture animation (scripts/image_animation_gpu.py)

def test_torch_animator_matches_the_opencv_frames(tmp_path):
    pytest.importorskip("torch")
    from image_animation import image_frame_maker
    pic, depth = _scene_files(tmp_path)
    for topic in ("water", "fire", "void"):
        n, cpu, _ = image_frame_maker(pic, depth, 12, 96, 54, 3, topic, periodic=True)
        _, tor, look = image_frame_maker(pic, depth, 12, 96, 54, 3, topic, periodic=True,
                                         device="cpu")
        assert look["device"] == "cpu"
        for i in (0, 41, 150, n):
            diff = np.abs(cpu(i).astype(int) - tor(i).astype(int))
            assert diff.max() <= 6 and diff.mean() < 1.0  # interpolation rounding only


def test_render_plans_fall_back_to_cpu(monkeypatch):
    import make_animated_video as M
    monkeypatch.delenv("ANIMATION_DEVICE", raising=False)
    assert M.render_plans("pic.png") == [(None, "x264")]
    monkeypatch.setenv("ANIMATION_DEVICE", "cuda")
    import image_animation_gpu as G
    monkeypatch.setattr(G, "cuda_ready", lambda: False)
    assert M.render_plans("pic.png") == [(None, "x264")]
    monkeypatch.setattr(G, "cuda_ready", lambda: True)
    monkeypatch.setattr(M, "nvenc_available", lambda: True)
    assert M.render_plans("pic.png") == [("cuda", "nvenc"), ("cuda", "x264"), (None, "x264")]
    assert M.render_plans(None) == [(None, "x264")]  # the cloud never goes to the GPU


def test_render_any_tries_the_next_plan(monkeypatch):
    import make_animated_video as M
    calls = []

    def fake_render(device=None, encoder="x264", **kw):
        calls.append((device, encoder))
        if device == "cuda":
            raise RuntimeError("CUDA error: out of memory")
    monkeypatch.setattr(M, "render", fake_render)
    assert M.render_any([("cuda", "nvenc"), (None, "x264")], out="o.mp4") == (None, "x264")
    assert calls == [("cuda", "nvenc"), (None, "x264")]
    monkeypatch.setattr(M, "render", lambda **kw: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        M.render_any([(None, "x264")], out="o.mp4")


def test_encoder_args_are_used():
    from make_animated_video import build_ffmpeg_command
    cmd = build_ffmpeg_command("a.wav", 60, 1920, 1080, "o.mp4", 1920, 1080, "i.png",
                               image_mode=True, encoder="nvenc")
    assert "h264_nvenc" in cmd and "libx264" not in cmd
    assert "libx264" in build_ffmpeg_command(None, 60, 1920, 1080, "o.mp4", 960, 540, "i.png")


# --------------------------------------------------------------------------- #
# Picture bank (scripts/picture_bank.py): monthly FLUX batch, one per upload

import picture_bank as PB  # noqa: E402


def test_consecutive_uploads_of_a_theme_get_different_prompts():
    theme = THEMES["hearth"].THEMES[0]
    prompts = [PB.prompt_for(theme, "warm candlelight", vol, 17) for vol in range(1, 30)]
    assert len(set(prompts)) == len(prompts)
    a, b = prompts[0].split(", "), prompts[1].split(", ")
    changed = sum(x != y for x, y in zip(a, b))
    assert changed >= 5  # view, time, weather, light, palette all move
    assert prompts[0].startswith(f"a peaceful scene of {PB.scene_subject(theme)}")
    assert "without any text" in prompts[0]


def test_upcoming_lists_every_scheduled_upload():
    channels = {f: THEMES[f] for f in ALL}
    jobs = [j for j in PB.upcoming(channels, K.WEEKLY_START, 14) if j["part"] == 1]  # uploads
    longs = [j for j in jobs if j["fmt"] == "long"]
    shorts = [j for j in jobs if j["fmt"] == "short"]
    assert len(longs) == 14 and len(shorts) == 7 * 6  # 7 channels x (2 longs, 6 Shorts)
    for f in ALL:
        assert {j["day"] for j in longs if j["slug"] == f}.isdisjoint(
            {j["day"] for j in shorts if j["slug"] == f})


def test_quality_check_rejects_dark_flat_and_blurry():
    rng = np.random.default_rng(0)
    good = (rng.random((270, 480, 3)) * 200 + 20).astype(np.uint8)
    assert PB.quality_problems(good) == []
    assert any("dark" in p for p in PB.quality_problems(np.full((270, 480, 3), 3, np.uint8)))
    assert any("washed" in p for p in PB.quality_problems(np.full((270, 480, 3), 250, np.uint8)))
    flat = np.full((270, 480, 3), 90, np.uint8)
    assert any("flat" in p for p in PB.quality_problems(flat))


def test_fingerprint_spots_near_duplicates():
    rng = np.random.default_rng(1)
    a = (rng.random((108, 192, 3)) * 255).astype(np.uint8)
    b = np.clip(a.astype(int) + 6, 0, 255).astype(np.uint8)  # same picture, a bit brighter
    c = (rng.random((108, 192, 3)) * 255).astype(np.uint8)
    fa, fb, fc = PB.fingerprint(a), PB.fingerprint(b), PB.fingerprint(c)
    assert PB.too_similar(fb, [fa]) and not PB.too_similar(fc, [fa])


def test_scheduled_upload_takes_its_bank_picture(tmp_path, monkeypatch):
    from PIL import Image
    day = K.WEEKLY_START
    base = tmp_path / "hearth"
    base.mkdir()
    Image.new("RGB", (64, 36), (20, 40, 80)).save(base / f"{day.isoformat()}_long.png")
    Image.new("L", (64, 36), 128).save(base / f"{day.isoformat()}_long_depth.png")
    (base / f"{day.isoformat()}_long.json").write_text('{"model": "FLUX.1 [schnell]"}')
    monkeypatch.setenv(PB.BANK_ENV, str(tmp_path))
    monkeypatch.delenv("IMAGEE_APP", raising=False)
    stem = str(tmp_path / "out_long")
    scene, depth, model = K.make_scene("X", "fire", 64, 36, 1, stem, ("hearth", day, "long"))
    assert model == "FLUX.1 [schnell]" and os.path.isfile(scene) and os.path.isfile(depth)
    # a day with no bank picture and imagee off: nothing (the cloud is used)
    assert K.make_scene("X", "fire", 64, 36, 1, stem, ("hearth", day, "short")) == (None, None, None)
    assert "FLUX.1 [schnell]" in K.footer(THEMES["hearth"], None, "FLUX.1 [schnell]")


def test_picture_prompts_never_carry_titles_flux_would_write_as_text():
    assert PB.scene_subject({"name": "528 Hz Sleep Music"}) is None
    assert PB.scene_subject({"name": "Waterfall Music"}) == "waterfall"
    assert PB.scene_subject({"name": "Overpass at 3AM"}) == "overpass"
    assert PB.scene_subject({"name": "Sleeper Drift"}) == "sleeper drift"
    assert PB.scene_subject({"name": "Soft Rain & Water Drops"}) == "soft rain and water drops"
    for folder in ALL:
        for theme in THEMES[folder].THEMES:
            p = PB.prompt_for(theme, "a calm scene", 3, 5)
            head = p.split(", ")[0]
            assert not re.search(r"\d|\bHz\b", head), (folder, head)
            assert head == head.lower()  # no capitalised title for FLUX to letter


def test_text_check_finds_nothing_in_a_blank_picture():
    # [] both when Tesseract is missing (skips the check) and when it sees no text
    assert PB.text_found(np.zeros((64, 64, 3), np.uint8)) == []


# --------------------------------------------------------------------------- #
# Proof-of-ownership audio watermark (scripts/watermark.py)

import watermark as W  # noqa: E402


def test_watermark_message_round_trips_and_rejects_others():
    msg = W.payload("hearth", K.WEEKLY_START, "short", 9, 52791523862217511)
    assert len(msg) == 32
    info = W.decode(msg)
    assert info == {"channel": "hearth", "day": K.WEEKLY_START.isoformat(), "format": "short",
                    "volume": 9, "seed": 52791523862217511}
    assert W.decode("0123456789abcdef0011223344556677") is None  # someone else's / noise
    bad = msg[:-2] + ("00" if msg[-2:] != "00" else "01")
    assert W.decode(bad) is None  # checksum
    assert W.valid_key("a" * 32) and not W.valid_key("xyz") and not W.valid_key("")


def test_loop_watermark_leaves_the_seam_untouched():
    sr = 8000
    t = np.arange(sr * 30) / sr
    original = np.repeat((0.3 * np.sin(2 * np.pi * 110 * t))[:, None], 2, axis=1).astype(np.float32)
    marked = original + 0.01
    out = W._blend_edges(original, marked, sr)
    edge = int(W.LOOP_EDGE_SECONDS * sr)
    assert np.array_equal(out[:edge], original[:edge])
    assert np.array_equal(out[-edge:], original[-edge:])
    mid = len(out) // 2
    assert np.allclose(out[mid], marked[mid])


def test_watermark_never_blocks_an_upload(tmp_path):
    import soundfile as sf
    wav = tmp_path / "a.wav"
    sf.write(wav, np.zeros((8000, 2), np.float32), 8000)
    before = wav.read_bytes()
    assert W.embed(str(wav), "hearth", K.WEEKLY_START, "short", 1, 1, env={}) is False
    assert wav.read_bytes() == before


def test_picture_prompts_avoid_words_that_draw_people():
    for name in ("432 Hz Relaxing Music", "Romantic Love Music", "Sleeping Music",
                 "528 741 963 Hz Body & Spirit", "Indian Sleep Music", "40 Hz Gamma Focus"):
        assert PB.scene_subject({"name": name}) is None, name
    assert PB.scene_subject({"name": "Sleeper Drift"}) == "sleeper drift"
    assert PB.scene_subject({"name": "852 Hz Third Eye"}) is None


def test_people_check_ignores_far_specks_and_other_objects():
    size = (1920, 1080)
    near = {"label": "person", "score": 0.8, "box": {"xmin": 100, "ymin": 100, "xmax": 400, "ymax": 900}}
    speck = {"label": "person", "score": 0.9, "box": {"xmin": 10, "ymin": 10, "xmax": 20, "ymax": 30}}
    unsure = dict(near, score=0.2)
    lamp = dict(near, label="lamp")
    assert PB.people_found([near], size) == [0.8]
    assert PB.people_found([speck, unsure, lamp], size) == []


def test_unverified_channels_open_with_their_thumbnail():
    from make_animated_video import build_ffmpeg_command, prefinished_ffmpeg_command
    for cmd in (build_ffmpeg_command("a.wav", 870, 1920, 1080, "o.mp4", 960, 540, "i.png",
                                     image_mode=True, intro=("t.png", 3.0)),
                prefinished_ffmpeg_command("a.wav", 870, 1920, 1080, "o.mp4", "nvenc",
                                           intro=("t.png", 3.0))):
        i = cmd.index("t.png")
        assert cmd[i - 7:i] == ["-loop", "1", "-framerate", "18", "-t", "3", "-i"]
        graph = cmd[cmd.index("-filter_complex") + 1]
        assert "fade=t=out:st=2:d=1:alpha=1" in graph and "eof_action=pass" in graph
        assert "[vout]" in cmd
    assert "-filter_complex" not in prefinished_ffmpeg_command("a.wav", 9, 64, 36, "o", "x264")
    assert {f for f in ALL if not K.is_verified(K.Channel(THEMES[f]))} == {
        "sanctuary", "horizon", "manor", "resonance"}


def test_shorts_get_a_cinematic_camera_and_both_paths_agree(tmp_path):
    from image_animation import image_frame_maker
    pic, depth = _scene_files(tmp_path)
    n, calm, look_calm = image_frame_maker(pic, depth, 20, 54, 96, 5, "wind")
    n, cine, look_cine = image_frame_maker(pic, depth, 20, 54, 96, 5, "wind", cinematic=True)
    assert look_calm["camera"] == "calm" and look_cine["camera"] == "cinematic"
    # the push-in + glide moves the picture much more over the clip than the calm drift
    move = lambda f: np.abs(f(0).astype(int) - f(n - 1).astype(int)).mean()
    assert move(cine) > move(calm)
    # a looped segment never gets the one-way move (it must end where it began)
    _, loop, look_loop = image_frame_maker(pic, depth, 20, 54, 96, 5, "wind", periodic=True,
                                           cinematic=True)
    assert look_loop["camera"] == "calm"
    if importlib.util.find_spec("torch"):
        _, tor, _ = image_frame_maker(pic, depth, 20, 54, 96, 5, "wind", cinematic=True,
                                      device="cpu")
        assert np.abs(cine(200).astype(int) - tor(200).astype(int)).mean() < 1.0


# --------------------------------------------------------------------------- #
# Montage Shorts: 4 bank pictures per Short, crossfaded

def test_montage_splits_the_short_and_crossfades(tmp_path):
    from image_animation import MONTAGE_CROSSFADE, montage_frame_maker
    from make_animated_video import FPS
    from PIL import Image
    pics = []
    for i, colour in enumerate(((200, 40, 40), (40, 200, 40), (40, 40, 200), (200, 200, 40))):
        p, d = tmp_path / f"p{i}.png", tmp_path / f"d{i}.png"
        Image.new("RGB", (54, 96), colour).save(p)
        Image.new("L", (54, 96), 128).save(d)
        pics.append((str(p), str(d)))
    n, frame, look = montage_frame_maker(pics, 20, 54, 96, 7, "void", cinematic=True)
    assert n == 20 * FPS and look["mode"] == "image-montage" and look["scenes"] == 4
    mid = lambda i: frame(int((i * 5 + 2.5) * FPS)).astype(int).mean(axis=(0, 1))
    reds, greens = mid(0), mid(1)
    assert reds[0] > reds[1] and greens[1] > greens[0]  # scene 1 red, scene 2 green
    edge = frame(int(5 * FPS)).astype(int).mean(axis=(0, 1))  # mid-crossfade 1 -> 2
    assert abs(edge[0] - edge[1]) < abs(reds[0] - reds[1])
    assert MONTAGE_CROSSFADE > 0


def test_bank_lists_four_pictures_per_short_and_one_per_long():
    jobs = PB.upcoming({"hearth": THEMES["hearth"]}, K.WEEKLY_START, 7)
    shorts = [j for j in jobs if j["fmt"] == "short"]
    longs = [j for j in jobs if j["fmt"] == "long"]
    assert sorted({j["part"] for j in shorts}) == [1, 2, 3, 4] and len(shorts) == 3 * 4
    assert [j["part"] for j in longs] == [1]
    assert PB.stem("/b", "hearth", K.WEEKLY_START, "short", 3).endswith("_short_p3")
    assert PB.prompt_number(9, 1) == 9 and len({PB.prompt_number(9, p) for p in (1, 2, 3, 4)}) == 4


def test_montage_flags_come_from_the_bank(tmp_path, monkeypatch):
    from PIL import Image
    day = K.WEEKLY_START
    base = tmp_path / "hearth"
    base.mkdir()
    for suffix in ("", "_p2", "_p3"):
        Image.new("RGB", (8, 8)).save(base / f"{day.isoformat()}_short{suffix}.png")
        Image.new("L", (8, 8)).save(base / f"{day.isoformat()}_short{suffix}_depth.png")
    monkeypatch.setenv(PB.BANK_ENV, str(tmp_path))
    stem = str(tmp_path / "up")
    args = K.montage_args(("hearth", day, "short"), stem, "scene.png")
    assert args == ["--montage", f"{stem}_scene2.png,{stem}_depth2.png",
                    "--montage", f"{stem}_scene3.png,{stem}_depth3.png"]
    assert K.montage_args(("hearth", day, "long"), stem, "scene.png") == []
    assert K.montage_args(("hearth", day, "short"), stem, None) == []


def test_montage_skips_parts_kept_despite_problems(tmp_path):
    from PIL import Image
    day = K.WEEKLY_START
    base = tmp_path / "sanctuary"
    base.mkdir()
    for suffix, problems in (("_p2", []), ("_p3", ["too dark (mean 0.005)"]), ("_p4", [])):
        Image.new("RGB", (8, 8)).save(base / f"{day.isoformat()}_short{suffix}.png")
        (base / f"{day.isoformat()}_short{suffix}.json").write_text(
            '{"problems": %s}' % str(problems).replace("'", '"'))
    parts = PB.lookup_parts(str(tmp_path), "sanctuary", day, "short")
    assert [os.path.basename(p) for p, _ in parts] == [
        f"{day.isoformat()}_short_p2.png", f"{day.isoformat()}_short_p4.png"]


def test_shorts_render_full_size_at_30fps_with_the_hq_encoder(tmp_path, monkeypatch):
    import subprocess as sp

    import make_animated_video as M
    import soundfile as sf
    from PIL import Image
    pic = tmp_path / "pic.png"
    Image.new("RGB", (64, 112), (30, 60, 120)).save(pic)
    wav = tmp_path / "a.wav"
    sf.write(wav, np.zeros((8000, 2), np.float32), 8000)
    seen = {}
    real_popen = sp.Popen

    def spy(cmd, *a, **k):
        seen["cmd"] = cmd
        return real_popen(cmd, *a, **k)
    monkeypatch.setattr(M.subprocess, "Popen", spy)
    out = tmp_path / "short.mp4"
    M.render(str(wav), 1.0, 64, 112, "4aa3ff", str(pic), "void", 1, str(out), image=str(pic))
    cmd = seen["cmd"]
    assert cmd[cmd.index("-s") + 1] == "64x112"  # drawn at full size, not half
    assert cmd[cmd.index("-r") + 1] == str(M.SHORT_FPS) == "30"
    assert "-crf" in cmd and cmd[cmd.index("-crf") + 1] == "19"
    rate = sp.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                   "stream=r_frame_rate", "-of", "csv=p=0", str(out)],
                  capture_output=True, text=True).stdout.strip()
    assert rate == "30/1"


# --------------------------------------------------------------------------- #
# Facebook Page cross-posting (scripts/facebook_upload.py)

import facebook_upload as FB  # noqa: E402


class _FakeResp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data


class _FakeRequests:
    """Records calls; answers like the Graph API's Reels / chunked-video flows."""

    def __init__(self, size):
        self.calls, self.size = [], size

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        return _FakeResp({"access_token": "PAGE-TOKEN"})

    def post(self, url, data=None, files=None, headers=None, timeout=None):
        if hasattr(data, "read"):
            data = {"<file>": len(data.read())}
        self.calls.append(("POST", url, dict(data or {}), headers))
        phase = (data or {}).get("upload_phase")
        if url.endswith("/video_reels") and phase == "start":
            return _FakeResp({"video_id": "R1", "upload_url": "https://rupload/R1"})
        if url.endswith("/videos") and phase == "start":
            return _FakeResp({"upload_session_id": "S", "video_id": "V1",
                              "start_offset": "0", "end_offset": str(self.size // 2)})
        if url.endswith("/videos") and phase == "transfer":
            # first chunk asks for the rest; the second says the upload is complete
            nxt = self.size if int(data["start_offset"]) > 0 else self.size // 2
            return _FakeResp({"start_offset": str(nxt), "end_offset": str(self.size)})
        return _FakeResp({"success": True})


def test_facebook_reel_and_long_video_flows(tmp_path, monkeypatch):
    import sys as _sys
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 1000)
    env = {FB.TOKEN_ENV: "SYS", "FB_PAGE_ID_HEATH_QUILL": "123"}
    meta = {"title": "Candlelit Study Vol. 3 #shorts", "description": "Calm. #shorts"}
    fake = _FakeRequests(1000)
    monkeypatch.setitem(_sys.modules, "requests", fake)
    status = FB.publish("hearth", {"format": "short", "qc": {"duration_sec": 59}}, meta,
                        str(video), env)
    assert status == "reel R1"
    finish = [c for c in fake.calls if c[0] == "POST" and c[2].get("upload_phase") == "finish"][0]
    assert finish[2]["video_state"] == "PUBLISHED" and "#shorts" not in finish[2]["description"]
    assert finish[2]["access_token"] == "PAGE-TOKEN"  # the Page's token, not the system one
    fake = _FakeRequests(1000)
    monkeypatch.setitem(_sys.modules, "requests", fake)
    long_meta = {"title": "Candlelit Study 3 Hours", "description": "Long."}
    status = FB.publish("hearth", {"format": "long", "qc": {"duration_sec": 3 * 3600}},
                        long_meta, str(video), env)
    assert status == "video V1"
    assert [c[2].get("upload_phase") for c in fake.calls if c[0] == "POST"][0] == "start"


def test_facebook_skips_what_it_should_and_never_raises(tmp_path, monkeypatch):
    import sys as _sys
    env = {FB.TOKEN_ENV: "SYS", "FB_PAGE_ID_MOSS": "9"}
    long10 = {"format": "long", "qc": {"duration_sec": 10 * 3600}}
    assert FB.publish("scripts", long10, {}, "v", env) == "no Facebook Page for this channel"
    assert FB.publish("sanctuary", long10, {}, "v", env) == "no Facebook Page for this channel"
    assert "over Facebook's 4 h limit" in FB.publish("manor", long10, {}, "v", env)
    assert FB.publish("manor", long10, {}, "v", {"FB_PAGE_ID_MOSS": "9"}).startswith("skipped")

    class Broken:
        def get(self, *a, **k):
            return _FakeResp({"error": {"message": "token revoked"}}, 400)
    monkeypatch.setitem(_sys.modules, "requests", Broken())
    short = {"format": "short", "qc": {"duration_sec": 59}}
    assert FB.publish("manor", short, {"title": "t"}, "v", env).startswith("failed")


# --------------------------------------------------------------------------- #
# Daily Facebook photos (scripts/facebook_photos.py)

import facebook_photos as FP  # noqa: E402


def test_daily_photo_picks_a_different_bank_picture_every_day(tmp_path):
    from PIL import Image
    T = THEMES["hearth"]
    start = K.next_feature_day(T, K.WEEKLY_START)
    d = tmp_path / "hearth"
    d.mkdir()
    for i in range(-7, 7):  # the week before too: a quiet day looks back to its last Short
        day = start + timedelta(days=i)
        for fmt, parts in (("long", 1), ("short", 4)):
            for part in range(1, parts + 1):
                base = PB.stem(str(tmp_path), "hearth", day, fmt, part)
                Image.new("RGB", (16, 16)).save(base + ".png")
    picks = [FP.photo_for(str(tmp_path), K, T, "hearth", start + timedelta(days=i))
             for i in range(7)]
    names = [os.path.basename(p[0]) for p in picks]
    assert all(picks) and len(set(names)) == 7  # one distinct picture each day
    assert names[0].endswith("_long.png")  # the long video's day
    assert names[1].endswith("_short_p4.png")  # quiet day after it: a Short's scene 4


def test_photo_caption_has_safe_hashtags_and_the_ai_note():
    for folder in ALL:
        T = THEMES[folder]
        for theme in T.THEMES:
            text = FP.caption(T, theme, {"model": "FLUX.1 [schnell]"})
            tags = [w for w in text.split() if w.startswith("#")]
            assert 3 <= len(tags) <= 11 and tags[-1] == "#AIart"
            assert not FP.BANNED.search(" ".join(tags))
            assert "AI-generated scene" in text and T.BRAND_NAME in text


def test_photo_is_edge_trimmed_jpeg(tmp_path):
    from PIL import Image
    p = tmp_path / "p.png"
    Image.new("RGB", (1000, 500), (10, 20, 30)).save(p)
    import io as _io
    im = Image.open(_io.BytesIO(FP.jpeg_bytes(str(p))))
    assert im.format == "JPEG" and im.size == (920, 460)
