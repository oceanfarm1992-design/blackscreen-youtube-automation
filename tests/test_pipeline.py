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
def scheduled_uploads(T, days, start=None):
    """What the scheduler publishes from RULES_START (or start):
    [(date, slot, theme, fmt, vol)] -- exactly what scheduled_slot picks."""
    out = []
    start = start or K.RULES_START
    for i in range(days):
        d = start + timedelta(days=i)
        for slot in (0, 1):
            pick = K.scheduled_slot(T, d, slot)
            if pick:
                theme, fmt, vol = pick
                out.append((d, slot, theme["key"], fmt, vol))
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
def test_before_weekly_start_a_short_daily_and_a_feature_every_4_days(folder):
    T = THEMES[folder]
    days = (K.WEEKLY_START - K.RULES_START).days
    ups = scheduled_uploads(T, days)
    shorts = [u for u in ups if u[3] == "short"]
    features = [u for u in ups if u[3] == "long"]
    assert len(shorts) == days
    assert {(b[0] - a[0]).days for a, b in zip(features, features[1:])} == {4}


@pytest.mark.parametrize("folder", ALL)
def test_weekly_one_feature_and_three_shorts_never_on_the_feature_day(folder):
    T = THEMES[folder]
    ups = scheduled_uploads(T, 7 * 30, start=K.WEEKLY_START)
    shorts = [u for u in ups if u[3] == "short"]
    features = [u for u in ups if u[3] == "long"]
    assert len(features) == 30 and len(shorts) == 90
    assert {(b[0] - a[0]).days for a, b in zip(features, features[1:])} == {7}
    assert not {u[0] for u in shorts} & {u[0] for u in features}
    for week in range(30):  # every 7-day window holds exactly 1 feature and 3 Shorts
        lo = K.WEEKLY_START + timedelta(days=7 * week)
        inwk = [u for u in ups if lo <= u[0] < lo + timedelta(days=7)]
        assert sorted(u[3] for u in inwk) == ["long", "short", "short", "short"]
    # every theme still gets both formats within a full rotation
    keys = {t["key"] for t in T.THEMES}
    assert {u[2] for u in shorts[:len(keys)]} == keys
    assert {u[2] for u in features[:len(keys)]} == keys


@pytest.mark.parametrize("folder", ALL)
def test_weekly_cadence_continues_the_volumes_without_repeating(folder):
    """The handover to the weekly cadence carries on from the next volume: no
    gap is required, but no (theme, format, volume) may ever come back."""
    T = THEMES[folder]
    before = scheduled_uploads(T, (K.WEEKLY_START - K.RULES_START).days)
    after = scheduled_uploads(T, 70, start=K.WEEKLY_START)
    seen = {(u[2], u[3], u[4]) for u in before}
    for u in after:
        assert (u[2], u[3], u[4]) not in seen, u
        seen.add((u[2], u[3], u[4]))
    last_short = max(K.short_number(T, u[0]) for u in before if u[3] == "short")
    first_short = min(K.short_number(T, u[0]) for u in after if u[3] == "short")
    assert first_short == last_short + 1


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
    # weekly cadence: each channel its own weekday -> exactly one feature a day
    for i in range(28):
        d = K.WEEKLY_START + timedelta(days=i)
        assert sum(K.is_feature_day(THEMES[f], d) for f in ALL) == 1, d
    assert len({THEMES[f].WEEK_FEATURE_DAY for f in ALL}) == len(ALL)
    assert not any(K.is_feature_day(THEMES["aether"], K.RULES_START + timedelta(days=i))
                   and K.is_feature_day(THEMES["hearth"], K.RULES_START + timedelta(days=i))
                   for i in range(60)), "the two hours-long channels should render on different days"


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
        hours = [K.long_hours_for(T, u[0]) for u in scheduled_uploads(T, 60) if u[3] == "long"][:6]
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
# "Made for this video": every description names what was really made for it.

def test_made_for_this_video_line_describes_the_real_render():
    ai = K.making_of(
        {"engine": "acestep", "key": "D minor", "bpm": 64, "mood": "soft and intimate",
         "bed_db": -11.0, "bed_preset": "stream", "tones_lead": False},
        {"topic": "water", "layer": "motes", "glow": True, "color": "15305f", "dim": 1.0})
    assert "ACE-Step 1.5 in D minor at 64 bpm" in ai and "flowing stream" in ai
    assert "11 dB under the music" in ai and "drifting bubbles" in ai and "deep blue" in ai
    assert "wandering soft light" in ai and len(ai) < 450
    tones = K.making_of({"engine": "acestep", "key": "C major", "bpm": 60, "mood": "airy and calm",
                         "carrier": "528", "tones_lead": True}, {})
    assert "exact 528 Hz tones" in tones and "lead" in tones
    synth = K.making_of({"engine": "synth", "transposed": -2, "varispeed": 0.8, "tone": "432",
                         "beat": "delta", "beat_type": "binaural"},
                        {"topic": "void", "layer": "parallax", "color": "4b3f8f", "dim": 0.45,
                         "loop_minutes": 30})
    assert "our own Python synthesizer" in synth and "-2 semitones" in synth
    assert "432 Hz tones and a delta binaural beat" in synth
    assert "kept dim for sleep" in synth and "30-minute loop" in synth
    assert ai != synth != tones
    assert "pipeline" in K.making_of({}, {})                 # nothing recorded: no specific claims


def test_made_for_this_video_goes_above_the_footer(tmp_path):
    import json as _json
    T = THEMES["manor"]
    meta = K.build_metadata(T, T.THEMES[0], "short", 4)
    mp, ap, vp = tmp_path / "m.json", tmp_path / "a.json", tmp_path / "v.json"
    mp.write_text(_json.dumps(meta), encoding="utf-8")
    ap.write_text(_json.dumps({"engine": "synth", "transposed": 3}), encoding="utf-8")
    vp.write_text(_json.dumps({"topic": "water", "layer": "ripples", "color": "3a5a5a"}),
                  encoding="utf-8")
    assert K.add_making_of(str(mp), str(ap), str(vp))
    desc = _json.loads(mp.read_text(encoding="utf-8"))["description"]
    assert desc.index("Made for this video") < desc.index("\n\n— " + T.BRAND_NAME)
    assert not K.add_making_of(str(tmp_path / "missing.json"), str(ap), str(vp))  # never raises


# --------------------------------------------------------------------------- #
# Scene images (FLUX schnell on Replicate), animated by our own code.
import scene_image as SI  # noqa: E402


def test_scene_prompt_is_unique_per_upload_and_safe():
    p1 = SI.build_prompt("a mossy creek", 20261201001, variant=5)
    p2 = SI.build_prompt("a mossy creek", 20261208001, variant=6)
    assert p1 != p2 and "a mossy creek" in p1
    for p in (p1, p2):
        assert "no people" in p and "no text" in p and "no watermark" in p
    framings = {SI.build_prompt("x", 7, v).split(" of ")[0] for v in range(12)}
    assert len(framings) == len(SI.FRAMINGS)                 # every framing gets used
    # no contradictions with what the theme already says
    tw = SI.build_prompt("an old greenhouse at twilight", 9, 3)
    assert not any(t in tw for t in SI.TIMES)
    meadow = SI.build_prompt("a wildflower meadow", 9, 3)
    assert not any(x in meadow for x in SI.SEASONS)


def test_scene_images_are_checked_before_use():
    import io as _io
    from PIL import Image
    def png(w, h, fill=None):
        a = (np.random.default_rng(0).random((h, w, 3)) * 255).astype(np.uint8) if fill is None \
            else np.full((h, w, 3), fill, np.uint8)
        b = _io.BytesIO(); Image.fromarray(a).save(b, "PNG"); return b.getvalue()
    assert SI.check_image(png(768, 1344), "9:16") == []
    assert SI.check_image(png(1344, 768), "9:16")             # wrong orientation
    assert SI.check_image(png(768, 1344, 0), "9:16")          # blacked out by the safety filter
    assert SI.check_image(png(300, 500), "9:16")              # too small
    assert SI.check_image(b"not an image", "9:16")


def test_scene_generation_polls_until_done(monkeypatch):
    calls = []

    def fake_call(url, key, body=None):
        calls.append(url)
        if body is not None:
            return {"status": "starting", "urls": {"get": "https://api/x"}}
        return {"status": "succeeded", "output": ["https://img/x.png"]}

    class Resp:
        def __init__(self, *a, **k): pass
        def read(self): return b"PNGDATA"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(SI, "_call", fake_call)
    monkeypatch.setattr(SI.time, "sleep", lambda s: None)
    monkeypatch.setattr(SI.urllib.request, "urlopen", lambda *a, **k: Resp())
    assert SI.generate("p", "9:16", 1, "k") == b"PNGDATA"
    assert calls == [SI.API, "https://api/x"]


def test_scenes_are_a_manor_shorts_trial_and_need_the_key():
    # testing only for now: no channel uses scenes on scheduled uploads
    for folder in ALL:
        T = THEMES[folder]
        assert getattr(T, "SCENE_FORMATS", ()) == (), folder
        assert not K.scene_wanted(T, "short", {"REPLICATE_API_KEY": "k"})
        assert K.scene_wanted(T, "short", {"REPLICATE_API_KEY": "k", "SCENE_TEST": "true"})
        assert not K.scene_wanted(T, "short", {"SCENE_TEST": "true"})


def test_scene_animation_runs_and_loops_seamlessly(tmp_path):
    from PIL import Image
    from make_animated_video import scene_frame_maker
    img = (np.random.default_rng(3).random((400, 240, 3)) * 255).astype(np.uint8)
    path = tmp_path / "scene.png"
    Image.fromarray(img).save(path)
    for weather in (None, "rain"):
        n, frame, look = scene_frame_maker(10, 108, 192, str(path), "4a6a4a", 77, "water",
                                           periodic=True, variant=2, weather=weather)
        assert frame(0).shape == (192, 108, 3)
        assert (look["layer"] == "rain") == (weather == "rain")
        seam = np.abs(frame(0).astype(int) - frame(n).astype(int)).mean()
        assert seam < 1.0, (weather, seam)


def test_made_for_this_video_names_the_ai_scene():
    line = K.making_of({"engine": "synth"},
                       {"scene": True, "layer": "rain", "topic": "water", "glow": True,
                        "scene_prompt": "a stone cottage garden in gentle rain", "dim": 1.0})
    assert "FLUX schnell, an AI image model" in line and "cottage garden" in line
    assert "animated by our own code" in line and "falling rain" in line


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_every_channel_workflow_passes_the_replicate_key(wf):
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    assert "REPLICATE_API_KEY: ${{ secrets.REPLICATE_API_KEY }}" in text


def test_every_channel_has_a_scene_for_every_theme():
    for folder in ALL:
        T = THEMES[folder]
        assert set(T.SCENE_PROMPTS) == {t["key"] for t in T.THEMES}, folder
        for key, prompt in T.SCENE_PROMPTS.items():
            assert 25 < len(prompt) < 200, (folder, key)
            assert not re.search(r"\d+\s*hz|binaural|solfeggio", prompt, re.I), (folder, key)
        for key, w in getattr(T, "SCENE_WEATHER", {}).items():
            assert key in T.SCENE_PROMPTS and w == "rain"


def test_scene_test_switch_is_for_manual_tests_only():
    T = THEMES["hearth"]                       # not switched on for uploads
    env = {"REPLICATE_API_KEY": "k"}
    assert not K.scene_wanted(T, "short", env)
    assert not K.scene_wanted(T, "long", env)
    assert K.scene_wanted(T, "short", dict(env, SCENE_TEST="true"))
    assert K.scene_wanted(T, "long", dict(env, SCENE_TEST="true"))      # the long-video story
    assert not K.scene_wanted(T, "short", {"SCENE_TEST": "true"})       # still needs the key


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_scenes_test_input_defaults_off(wf):
    import yaml
    doc = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8"))
    on = doc.get("on", doc.get(True))
    assert on["workflow_dispatch"]["inputs"]["scenes"]["default"] == "false"
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    assert "SCENE_TEST: ${{ github.event.inputs.scenes || 'false' }}" in text


# --------------------------------------------------------------------------- #
# No health claims and nothing aimed at babies/children, on any channel, in
# anything that reaches YouTube (titles, descriptions, tags, playlists).
_NO_CLAIMS = re.compile(
    r"\b(heal\w*|cures?|curing|anxiety|anxious|insomnia|stress[- ]relief|relief|relieve\w*|"
    r"cellular|cells?|dna|detox\w*|cleanse\w*|therap\w*|treat(s|ment|ing)?|pain|depress\w*|"
    r"immune|brain\s*waves?|miracle\w*|baby|babies|infants?|newborns?|toddlers?|kids?|children)\b",
    re.I)


@pytest.mark.parametrize("folder", ALL)
def test_no_health_claims_and_nothing_for_babies(folder):
    T = THEMES[folder]
    texts = []
    for t in T.THEMES:
        texts += [t.get(k, "") for k in ("name", "short_title", "long_title", "description")]
        texts += list(t.get("tags", []))
    for pl in getattr(T, "PLAYLISTS", {}).values():
        texts += [pl.get("title", ""), pl.get("description", "")]
    texts += list(getattr(T, "GLOBAL_TAGS", [])) + [getattr(T, "PERFECT_FOR", ""),
                                                   getattr(T, "HOW_TO", ""), getattr(T, "BRAND_TAGLINE", "")]
    bad = [(m.group(0), x[:70]) for x in texts for m in _NO_CLAIMS.finditer(x or "")]
    assert not bad, bad


@pytest.mark.parametrize("folder", ["resonance", "scripts"])
def test_thumbnail_text_has_no_health_claims(folder):
    src = open(os.path.join(ROOT, folder, "make_thumbnails.py"), encoding="utf-8").read()
    assert not _NO_CLAIMS.search(re.sub(r"'[a-z_0-9]+':|\"[a-z_0-9]+\":", "", src.split("def ")[0]))


def test_every_upload_is_not_made_for_kids(fast_upload):
    sent = []

    class Capture(_YouTube):
        def insert(self, **kw):
            sent.append(kw["body"]["status"])
            return self.request
    U.upload_video(Capture(_Request([(None, {"id": "A"})])), "v.mp4", "t", "d", [])
    assert sent[0]["selfDeclaredMadeForKids"] is False


def test_ai_paragraph_rejects_health_and_baby_wording():
    good = ("Let the evening settle around you as soft water moves somewhere close by. "
            "There is nothing left to do now but listen, breathe slowly, and let the "
            "quiet carry you a little further from the day.")
    for extra in (" It brings healing.", " Perfect for anxiety.", " Helps your baby sleep.",
                  " Ideal for insomnia.", " Pure stress relief."):
        assert L.clean(good + extra) is None, extra



def test_scene_prompts_never_contradict_themselves():
    import itertools
    for folder in ALL:
        T = THEMES[folder]
        sys.modules["themes"] = T
        o = K.scene_options(T)
        get = lambda f: o[o.index(f) + 1] if f in o else None
        fr = SI._options(get("--framings"), SI.FRAMINGS)
        ti = SI._options(get("--times"), SI.TIMES)
        se = SI._options(get("--seasons"), SI.SEASONS)
        style = get("--style") or SI.STYLE
        for t, v in itertools.product(T.THEMES, range(4)):
            p = SI.build_prompt(K.scene_prompt(T, t), 20261201000 + v, v, fr, ti, se, style)
            low = p.lower()
            assert low.count(" view") <= 2, p                       # one framing only
            scene = K.scene_prompt(T, t).lower()
            added = [x for x in ti if x.lower() in low and x.lower() not in scene]
            assert len(added) <= 1, p                                # one time of day at most
            if re.search(r"\b(dawn|dusk|twilight|night|moonlit|evening|morning|\d{1,2}\s*am)\b", scene):
                assert not added, p                                  # the scene's own time wins
            if folder == "sanctuary":
                assert not any(x in low for x in ("porch", "window of", "summer", "winter",
                                                   "spring", "autumn", "golden hour")), p
            assert "no text" in low and "no people" in low



@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.endswith(".yml")))
def test_ace_step_is_built_portably(wf):
    """A native build cached on one runner crashed with SIGILL on runners with
    another CPU; every build must be portable (and use the new cache key)."""
    text = open(os.path.join(ROOT, ".github", "workflows", wf), encoding="utf-8").read()
    if "ace-synth" in text and "cmake .." in text:
        assert "-DGGML_NATIVE=OFF" in text, wf
    assert "openblas-v1" not in text, wf


# --------------------------------------------------------------------------- #
# Long videos: AI music suite + AI scene story (test-only for now)

import make_animated_video as MV  # noqa: E402


def test_story_plan_gives_12_shots_from_4_images_for_a_feature():
    shots = MV.story_plan(4, 870, seed=11, topic="water")
    assert len(shots) == 12
    assert abs(sum(s["length"] for s in shots) - 870) < 1e-6
    # every image used 3 ways, each time in another light and with another move
    for img in range(4):
        mine = [s for s in shots if s["image"] == img]
        assert len(mine) == 3
        assert len({s["grade"] for s in mine}) == 3
        assert len({s["move"] for s in mine}) == 3
    # grouped by light, in story order (evening -> night -> dawn)
    order = [MV.STORY_ORDER.index(s["grade"]) for s in shots]
    assert order == sorted(order)


def test_story_hour_loop_has_passes_that_differ():
    shots = MV.story_plan(4, 3600, seed=5, topic="neutral", periodic=True)
    assert len(shots) == 36 and abs(shots[0]["length"] - 100) < 1e-6
    passes = [shots[i * 12:(i + 1) * 12] for i in range(3)]
    combos = [{(s["image"], s["grade"], s["weather"], s["move"], s["flip"]) for s in p}
              for p in passes]
    assert combos[0] != combos[1] != combos[2] != combos[0]
    assert MV.story_plan(4, 3600, seed=5, periodic=True) == MV.story_plan(4, 3600, seed=5,
                                                                         periodic=True)


def test_story_respects_channel_lights_and_rain_themes():
    shots = MV.story_plan(4, 870, seed=3, topic="void", grades=["natural", "deep", "cool", "warm"])
    assert {s["grade"] for s in shots} <= {"natural", "deep", "cool", "warm"}
    assert "rain" not in {s["weather"] for s in shots}
    rainy = MV.story_plan(4, 870, seed=3, topic="water", weather="rain")
    assert sum(s["weather"] == "rain" for s in rainy) >= 4
    fire = MV.story_plan(4, 870, seed=3, topic="fire")
    assert {s["weather"] for s in fire} <= {"motes", "clear"}       # no rain indoors by a fire


def test_every_channel_story_light_exists():
    for folder, T in THEMES.items():
        for g in getattr(T, "STORY_GRADES", ()):
            assert g in MV.GRADES, (folder, g)


def test_story_frames_render_crossfade_and_loop_seamlessly(tmp_path):
    from PIL import Image
    rng = np.random.default_rng(0)
    paths = []
    for i in range(2):
        p = tmp_path / f"s{i}.png"
        Image.fromarray(rng.integers(0, 255, (90, 160, 3), dtype=np.uint8)).save(p)
        paths.append(str(p))
    n, frame, shots = MV.story_frame_maker(12, 64, 36, paths, "7aa86b", 1, "water",
                                           periodic=True, weather="rain")
    assert n == 12 * MV.FPS and len(shots) == 6
    f0, last = frame(0).astype(int), frame(n - 1).astype(int)
    assert f0.shape == (36, 64, 3)
    # the last frame flows into the first: closer to it than to a random frame
    assert np.abs(last - f0).mean() < np.abs(frame(n // 2).astype(int) - f0).mean() + 1


def test_suite_lengths_add_up():
    for seconds, loop in ((870, False), (900, True), (600, True)):
        n = A.suite_pieces(seconds)
        p = A.piece_seconds(seconds, n, loop)
        joined = n * p - (n - 1) * A.SUITE_CROSSFADE - (A.SUITE_CROSSFADE if loop else 0)
        assert abs(joined - seconds) < 1e-6
        assert 100 < p < 160                    # ~2-minute pieces: fast enough on a CPU
    assert A.suite_pieces(870) == 7


def test_suite_pieces_vary_key_mood_and_tempo():
    reqs = [A.piece_request("soft guitar", 130, 77, 4, None, i) for i in range(7)]
    assert len({r["seed"] for r in reqs}) == 7
    assert len({A.piece_mood(77, i) for i in range(7)}) == 7
    keys = {r["keyscale"] for r in reqs}
    assert len(keys) == 2 and A.relative_key(reqs[0]["keyscale"]) == reqs[1]["keyscale"]
    assert all(56 <= r["bpm"] <= 84 for r in reqs) and len({r["bpm"] for r in reqs}) > 2
    assert all(r["lyrics"] == "[Instrumental]" for r in reqs)
    tone = [A.piece_request("x", 130, 77, 4, "C", i)["keyscale"] for i in range(4)]
    assert set(tone) == {"C major", "C minor"}   # stays in the tones' key


def test_relative_keys():
    assert A.relative_key("D major") == "B minor"
    assert A.relative_key("A minor") == "C major"
    assert A.relative_key("E flat major") == "C minor"
    assert A.relative_key("F# minor") == "A major"


def test_suite_join_crossfades_and_loops():
    sr = 1000
    pieces = [np.full((5000, 2), v, np.float32) for v in (0.1, 0.2, 0.3)]
    x = A.join_pieces(pieces, sr, xf=1.0)
    assert len(x) == 3 * 5000 - 2 * 1000
    y = A.join_pieces(pieces, sr, xf=1.0, loop=True)
    assert len(y) == 3 * 5000 - 3 * 1000
    assert abs(y[0, 0] - y[-1, 0]) < 0.01        # the end flows into the start


def test_suite_renders_end_to_end_with_a_stand_in_model(tmp_path):
    import json
    import subprocess
    import soundfile as sf
    fake = tmp_path / "fake-synth"
    fake.write_text(
        "#!" + sys.executable + "\n"
        "import json, sys, os, numpy as np, soundfile as sf\n"
        "rp = sys.argv[sys.argv.index('--request') + 1]\n"
        "req = json.load(open(rp))\n"
        "if req['seed'] % 3 == 2: sys.exit(1)\n"          # some pieces fail
        "n = int(req['duration'] * 8000); t = np.arange(n) / 8000\n"
        "x = 0.3 * np.sin(2 * np.pi * (100 + req['seed'] % 50) * t)\n"
        "sf.write(os.path.join(os.path.dirname(rp), 'request0.wav'), np.stack([x, x], 1), 8000)\n")
    fake.chmod(0o755)
    (tmp_path / "models").mkdir()
    out, info = tmp_path / "suite.wav", tmp_path / "suite.json"
    subprocess.run([sys.executable, os.path.join(SCRIPTS, "acestep_audio.py"), "--bin", str(fake),
                    "--models", str(tmp_path / "models"), "--caption", "soft guitar",
                    "--seconds", "600", "--pieces", "5", "--loop", "--seed", "100",
                    "--variant", "3", "--out", str(out), "--info", str(info)], check=True)
    x, sr = sf.read(out)
    assert abs(len(x) / sr - 600) < 0.01
    meta = json.loads(info.read_text())
    assert meta["engine"] == "acestep" and meta["loop"] and 1 <= meta["pieces"] <= 5


def test_chapters_follow_youtube_rules():
    story = {"segment_seconds": 870, "chapters": [[0, "Dusk"], [290, "Deep night, soft rain"],
                                                  [580, "Misty dawn"]]}
    ch = K.chapter_list(story, 870)
    assert ch[0][0] == 0 and len(ch) >= 3
    assert all(b[0] - a[0] >= 10 for a, b in zip(ch, ch[1:]))
    # a 3-hour video repeats an hour-long story
    hour = {"segment_seconds": 3600, "chapters": [[i * 400, f"L{i % 3}"] for i in range(9)]}
    ch3 = K.chapter_list(hour, 3 * 3600)
    assert len(ch3) == 27 and ch3[-1][0] < 3 * 3600
    ch10 = K.chapter_list(hour, 10 * 3600)
    assert len(ch10) == 10 and ch10[1] == (3600, "Hour 2: L0")   # capped: one per hour
    assert K.chapter_list({"segment_seconds": 870, "chapters": [[0, "Dusk"]]}, 870) == []


def test_chapters_go_into_the_description(tmp_path):
    import json
    meta = tmp_path / "m.json"
    meta.write_text(json.dumps({"title": "t", "description": "Lead.\n\nBody\n\n— Footer"}))
    vinfo = tmp_path / "v_info.json"
    vinfo.write_text(json.dumps({"story": {"segment_seconds": 870, "chapters": [
        [0, "Dusk"], [290, "Deep night, soft rain"], [580, "Misty dawn"]]}}))
    assert K.add_chapters(str(meta), str(vinfo), 870)
    d = json.loads(meta.read_text())["description"]
    assert "00:00 Dusk\n04:50 Deep night, soft rain\n09:40 Misty dawn" in d
    assert d.index("Chapters") < d.index("— Footer")


def test_making_of_describes_the_suite_and_the_story():
    audio = {"engine": "acestep", "pieces": 7, "keys": ["D major", "B minor"],
             "bpm_range": [60, 72], "bed_preset": "ambience_rain", "bed_db": -10, "loop": False}
    video = {"scene": True, "topic": "water", "dim": 1.0, "scene_prompt": "a mossy creek",
             "story": {"images": 4, "shots": 12, "shot_seconds": 72,
                       "lights": ["dusk", "deep night", "misty dawn"], "weather": ["rain", "mist"]}}
    line = K.making_of(audio, video)
    assert "a suite of 7 pieces" in line and "D major and B minor" in line and "60-72 bpm" in line
    assert "soft rain with far-off thunder" in line
    assert "4 scene images" in line and "12 shots" in line and "FLUX schnell" in line
    assert "dusk, deep night and misty dawn" in line and "soft rain and drifting mist" in line
    assert not re.search(r"heal|anxiety|insomnia|baby|kids", line, re.I)


def test_long_test_run_gets_ai_music_only_when_asked(tmp_path):
    T = THEMES["manor"]
    binary = tmp_path / "ace"
    binary.write_text("")
    env = {"ACESTEP_BIN": str(binary), "ACESTEP_MODELS": str(tmp_path)}
    theme = T.THEMES[0]
    assert K.acestep_wanted(T, theme, "short", env)
    assert not K.acestep_wanted(T, theme, "long", env)                # not switched on yet
    assert K.acestep_wanted(T, theme, "long", dict(env, SCENE_TEST="true"))


def test_story_pictures_share_time_and_season_but_not_framing():
    prompts = [SI.build_prompt("a mossy creek", 1234, 5, shot=i) for i in range(4)]
    framings = [p.split(" of a mossy creek")[0] for p in prompts]
    assert len(set(framings)) == 4
    tails = {p.split("a mossy creek, ", 1)[1] for p in prompts}
    assert len(tails) == 1                                            # same time, season, style


def test_scene_thumbnail_background(tmp_path):
    from PIL import Image
    p = tmp_path / "s.png"
    Image.new("RGB", (1344, 768), (200, 180, 160)).save(p)
    bg = K.scene_background(str(p))
    assert bg.size == (K.THUMB_W, K.THUMB_H)
    a = np.asarray(bg, np.float32)
    assert a[-10:, :40].mean() < a[:40, -40:].mean()                  # darker where the text goes
    q = tmp_path / "flat.png"
    Image.new("RGB", (1344, 768), (20, 20, 20)).save(q)
    assert K.best_scene([str(q), str(p)]) in (str(p), str(q))


def test_workflows_allow_time_for_long_ai_runs():
    import yaml
    for wf in os.listdir(os.path.join(ROOT, ".github", "workflows")):
        if not wf.startswith("publish"):
            continue
        y = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", wf)))
        job = y["jobs"]["produce"]
        assert job["timeout-minutes"] >= 240, wf
        art = [s for s in job["steps"] if s.get("name", "").startswith("Keep the rendered")]
        assert art and "_scene*.png" in art[0]["with"]["path"], wf


# --------------------------------------------------------------------------- #
# Scene pictures: our own imagee repo first, Replicate as backup

def _fake_imagee(tmp_path, bad=()):
    """A stand-in for imagee's generate.py with the same CLI and output."""
    d = tmp_path / "imagee"
    d.mkdir()
    (d / "generate.py").write_text(
        "import argparse, json, os\n"
        "import numpy as np\n"
        "from PIL import Image\n"
        "ap = argparse.ArgumentParser()\n"
        "for a in ('--prompt', '--size', '--seed', '--out'): ap.add_argument(a)\n"
        "a = ap.parse_args()\n"
        "w, h = map(int, a.size.split('x'))\n"
        "ps = json.loads(a.prompt); os.makedirs(a.out, exist_ok=True); man = []\n"
        f"bad = {list(bad)!r}\n"
        "for i, p in enumerate(ps):\n"
        "    assert 'no text' not in p\n"
        "    rng = np.random.default_rng(i)\n"
        "    arr = np.zeros((h, w, 3), np.uint8) if i in bad else rng.integers(0, 255, (h, w, 3), dtype=np.uint8)\n"
        "    name = f'{i + 1:03d}-01-x.png'; Image.fromarray(arr).save(os.path.join(a.out, name))\n"
        "    man.append({'file': name, 'prompt': p})\n"
        "json.dump(man, open(os.path.join(a.out, 'manifest.json'), 'w'))\n")
    return {"IMAGEE_PY": sys.executable, "IMAGEE_DIR": str(d)}


def test_imagee_makes_the_pictures_first(tmp_path, monkeypatch):
    env = _fake_imagee(tmp_path)
    called = []
    monkeypatch.setattr(SI, "generate", lambda *a, **k: called.append(a) or b"")
    got = SI.make_pictures(["a creek", "a creek, low view"], "16:9", [1, 2],
                           dict(env, REPLICATE_API_KEY="k"))
    assert [g[1] for g in got] == ["SDXS-512", "SDXS-512"]
    assert not called                                   # Replicate not needed


def test_replicate_fills_in_for_a_failed_imagee_picture(tmp_path, monkeypatch):
    import io
    from PIL import Image
    env = _fake_imagee(tmp_path, bad=(1,))              # picture 2 comes back black
    buf = io.BytesIO()
    Image.fromarray(np.random.default_rng(0).integers(0, 255, (768, 1344, 3), dtype=np.uint8)).save(buf, "PNG")
    asked = []
    monkeypatch.setattr(SI, "generate", lambda p, a, s, k: asked.append(p) or buf.getvalue())
    got = SI.make_pictures(["one", "two"], "16:9", [1, 2], dict(env, REPLICATE_API_KEY="k"))
    assert [g[1] for g in got] == ["SDXS-512", "FLUX schnell"] and asked == ["two"]
    # imagee broken entirely -> Replicate makes both
    broken = dict(env, IMAGEE_DIR=str(tmp_path / "missing"), REPLICATE_API_KEY="k")
    assert [g[1] for g in SI.make_pictures(["a", "b"], "16:9", [1, 2], broken)] == ["FLUX schnell"] * 2
    # neither source -> nothing (the video keeps the generated-cloud animation)
    assert SI.make_pictures(["a"], "16:9", [1], {}) == [None]


def test_imagee_prompt_drops_useless_negatives():
    p = SI.build_prompt("a mossy creek", 5, 2)
    assert SI.NO_TEXT in p and SI.NO_TEXT not in SI.imagee_prompt(p)


def test_scenes_work_with_imagee_alone(tmp_path):
    T = THEMES["manor"]
    env = dict(_fake_imagee(tmp_path), SCENE_TEST="true")
    assert K.scene_wanted(T, "long", env) and K.scene_wanted(T, "short", env)
    assert not K.scene_wanted(T, "long", {"SCENE_TEST": "true"})    # no source at all


def test_scene_image_cli_writes_a_story_set(tmp_path):
    import json
    import subprocess
    env = dict(os.environ, **_fake_imagee(tmp_path))
    env.pop("REPLICATE_API_KEY", None)
    env.pop("REPLICATE_API_TOKEN", None)
    subprocess.run([sys.executable, os.path.join(SCRIPTS, "scene_image.py"), "--prompt",
                    "an old greenhouse among ferns", "--aspect", "16:9", "--shots", "4",
                    "--seed", "9", "--variant", "2", "--out", str(tmp_path / "s{i}.png"),
                    "--info", str(tmp_path / "s{i}_info.json")], check=True, env=env)
    for i in range(4):
        assert (tmp_path / f"s{i}.png").exists()
        assert json.loads((tmp_path / f"s{i}_info.json").read_text())["model"] == "SDXS-512"
    rec = K.scene_record([str(tmp_path / f"s{i}.png") for i in range(4)])
    assert rec == {"scene_prompt": "an old greenhouse among ferns", "scene_models": ["SDXS-512"]}


def test_making_of_names_the_image_model_actually_used():
    video = {"scene": True, "topic": "water", "scene_prompt": "a creek", "layer": "motes",
             "scene_models": ["SDXS-512", "FLUX schnell"]}
    line = K.making_of({}, video)
    assert "SDXS-512, an open AI image model run by our own image workflow" in line
    assert "FLUX schnell" in line
    assert "FLUX" not in K.making_of({}, dict(video, scene_models=["SDXS-512"]))


@pytest.mark.parametrize("wf", sorted(f for f in os.listdir(os.path.join(ROOT, ".github", "workflows"))
                                      if f.startswith("publish")))
def test_workflows_set_up_imagee_before_producing(wf):
    import yaml
    y = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", wf)))
    steps = y["jobs"]["produce"]["steps"]
    names = [s.get("name", "") for s in steps]
    need = names.index("Scenes: needed this run?")
    produce = names.index("Produce video(s) + QC")
    assert need < names.index("imagee: install + test picture") < produce
    folder = re.search(r"scenes_needed.py (\w+)", steps[need]["run"]).group(1)
    assert os.path.exists(os.path.join(ROOT, folder, "themes.py"))
    for s in steps[need + 1:produce]:
        if "imagee" in s.get("name", ""):
            assert s.get("continue-on-error") is True, s["name"]
            assert "steps.scenes.outputs.needed == 'true'" in s["if"]
    assert steps[produce]["env"]["REPLICATE_API_KEY"] == "${{ secrets.REPLICATE_API_KEY }}"


# --------------------------------------------------------------------------- #
# Local runner (no GitHub): same channels, same schedule

def test_local_crontab_matches_the_workflow_schedule():
    import yaml
    wf_dir = os.path.join(ROOT, ".github", "workflows")
    want = set()
    names = {"publish.yml": "main"}
    for wf in os.listdir(wf_dir):
        if not wf.startswith("publish"):
            continue
        ch = names.get(wf, wf[len("publish-"):-len(".yml")])
        y = yaml.safe_load(open(os.path.join(wf_dir, wf)))
        crons = [c["cron"] for c in y[True]["schedule"]]
        for slot, cron in enumerate(crons):
            want.add((cron, ch, slot))
    have = set()
    for line in open(os.path.join(ROOT, "local", "crontab.txt")):
        m = re.match(r"^(\d+)\s+(\d+)\s+\*\s+\*\s+\*\s+bash REPO/local/run.sh (\w+) (\d)", line)
        if m:
            have.add((f"{m.group(1)} {m.group(2)} * * *", m.group(3), int(m.group(4))))
    assert have == want


def test_local_runner_knows_every_channel_and_key():
    run = open(os.path.join(ROOT, "local", "run.sh")).read()
    env = open(os.path.join(ROOT, "local", "env.example")).read()
    for ch in ("aether", "hearth", "horizon", "manor", "resonance", "sanctuary"):
        assert ch in run and f"{ch.upper()}_YT_REFRESH_TOKEN=" in env
    assert "YT_REFRESH_TOKEN=" in env and "YT_CLIENT_ID=" in env
    assert "flock" in run                          # one video at a time
    gi = open(os.path.join(ROOT, ".gitignore")).read()
    assert ".env" in gi and "runs/" in gi


# --------------------------------------------------------------------------- #
# Modal: same timetable, budget guard, no secrets in the image

import modal_schedule as MS  # noqa: E402


def test_modal_schedule_matches_the_local_crontab():
    have = set()
    for line in open(os.path.join(ROOT, "local", "crontab.txt")):
        m = re.match(r"^(\d+)\s+(\d+)\s+\*\s+\*\s+\*\s+bash REPO/local/run.sh (\w+) (\d)", line)
        if m:
            have.add((int(m.group(2)), m.group(3), int(m.group(4))))
    assert set(MS.SCHEDULE) == have and len(MS.SCHEDULE) == 14


def test_modal_dispatcher_starts_one_feature_and_three_shorts_a_day():
    d0 = date(2026, 11, 26)
    for k in range(14):
        d = d0 + timedelta(days=k)
        due = [j for h in range(24) for j in MS.due_jobs(h, d)]
        assert sum(f == "long" for *_, f in due) == 1, d
        assert sum(f == "short" for *_, f in due) == 3, d


def test_modal_budget_guard():
    assert abs(MS.job_cost(3600, 4, 16384) - 0.3165) < 0.001       # ~$0.32/h feature box
    assert MS.job_cost(3600, 0.25, 1024) < 0.02                     # tiny upload box
    assert MS.PAUSE_AT <= MS.FREE_CREDIT + MS.MAX_BILL
    assert MS.budget_allows(100, priority=True)                     # channels never pause
    assert not MS.budget_allows(MS.PAUSE_AT, priority=False)        # other projects do
    assert MS.budget_allows(5, priority=False)


def test_modal_app_never_ships_secrets():
    src = open(os.path.join(ROOT, "modal_app.py")).read()
    ignore = re.search(r"IGNORE = \[(.*?)\]", src, re.S).group(1)
    for pattern in ('".env"', '"client_secret*.json"', '".git"'):
        assert pattern in ignore
    assert 'Secret.from_name("youtube-automation")' in src
    env = open(os.path.join(ROOT, "local", "env.example")).read()
    assert not re.search(r"^\w+=.*#", env, re.M)                   # no inline comments


def test_modal_app_loads():
    pytest.importorskip("modal")
    import importlib
    sys.path.insert(0, ROOT)
    M = importlib.import_module("modal_app")
    assert M.FEATURE["cpu"] >= M.SHORT["cpu"] > M.TINY["cpu"]
