#!/usr/bin/env python3
"""Modal deployment of the multi-channel YouTube production pipeline.

A thin scheduler around the **same** ``produce.py`` / ``publish_queue.py`` the
GitHub workflows ran -- no channel logic is duplicated here.

ONE cron (``dispatcher``, hourly) runs everything, so the workspace stays far
under Modal Starter's 5-cron limit. Each hour it asks channel_kit's calendar
what is due and starts it:
  * a channel's weekly long video  -> ``<channel>_long``  (L4 GPU)
  * a channel's Short (every 2 days) -> ``<channel>_short`` (2 CPU)
  * on the PICTURE_DAY of each month -> ``make_picture_bank`` (L40S): every
    picture for the next PICTURE_DAYS_AHEAD days, FLUX.1 [schnell], one batch.
  * on the second-last day of each month -> ``budget_planner``: spends only the
    month's spare free credit on pictures further ahead + new library music
    (scripts/budget_planner.py), all in the cloud.
Nothing is started on a day with nothing due.

What the images add on top of CI:
  * the AI music library (Volume "blackscreen-music", read-only at /music):
    every upload mixes a numbered library track with our synth layers; no AI
    music is rendered here (filled on demand by music_library_app.py);
  * the picture bank (Volume "blackscreen-pictures", read-only at /pictures):
    each scheduled upload's own FLUX picture + depth map; a missing one is made
    on the spot by the ``imagee`` app (scripts/imagee_client.py);
  * long videos draw the animated picture on the GPU (image_animation_gpu.py)
    and encode with NVENC; any GPU problem falls back to the CPU.

Credentials (Modal secrets):
  * ``yt-client``    YT_CLIENT_ID + YT_CLIENT_SECRET -- the app's ONE OAuth client
  * ``yt-<channel>`` that channel's <PREFIX>_REFRESH_TOKEN (get_refresh_token.py --modal)
  * ``openrouter``   optional OPENROUTER_API_KEY (llm_copy description text)
  * ``watermark-key`` WATERMARK_KEY: private key of the inaudible proof-of-ownership
    audio watermark (scripts/watermark.py new-key; keep its local backup safe)
  * ``huggingface`` (or ``huggingface-secret``)  HF_TOKEN that accepted the
    FLUX.1 [schnell] terms (picture bank)

Deploy -- channels whose secrets exist are picked up automatically::

    modal deploy modal_app.py
    MODAL_CHANNELS=meditated,aether modal deploy modal_app.py   # force a subset
    MODAL_CHANNELS=none modal deploy modal_app.py               # no channels

See MODAL.md. Each run is a fresh container, so ``out/`` only ever holds that
run's asset -- ``publish_queue.py`` uploads exactly that.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import modal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("modal_app")

HERE = Path(__file__).parent
# Where the repo is copied inside the container; subprocesses run there so
# `python <dir>/produce.py` resolves imports and `--out-dir out` is shared.
APP_DIR = "/root/app"

CLIENT_SECRET = "yt-client"
OPENROUTER_SECRET = "openrouter"
WATERMARK_SECRET = "watermark-key"  # WATERMARK_KEY: private audiowmark key
FACEBOOK_SECRET = "Facebook"  # SYSTEM_GENERATED_TOKEN + FB_PAGE_ID_* (Page cross-posts)
# Hugging Face token (HF_TOKEN) for FLUX: either name works -- Modal's template
# names it "huggingface-secret".
HF_SECRETS = ("huggingface", "huggingface-secret")
IMAGEE_APP = "imagee"
MUSIC_VOLUME, MUSIC_DIR = "blackscreen-music", "/music"
PICTURE_VOLUME, PICTURE_DIR = "blackscreen-pictures", "/pictures"
MODEL_CACHE_VOLUME, MODEL_CACHE_DIR = "blackscreen-model-cache", "/cache"

DISPATCH_CRON = "0 * * * *"   # the only cron: hourly, UTC
PICTURE_DAY, PICTURE_HOUR = 24, 3  # monthly picture batch: the 24th, 03:00 UTC
PICTURE_DAYS_AHEAD = 40
PHOTO_HOUR = 15  # daily Facebook photo on each Page (scripts/facebook_photos.py), UTC
# The Tamil motivation channel (tamil_app.py, its own Modal app) is started from
# here too, so it needs no cron of its own. Posting windows (India time, IST =
# UTC+5:30): weekdays 2-4 PM, weekends (Sat/Sun) 9-11 AM. The hourly dispatcher
# runs on the hour UTC, so it starts the Short at 09:00 UTC = 14:30 IST on
# weekdays and 04:00 UTC = 09:30 IST on weekends; voicing + rendering take well
# under an hour, so it posts inside the window.
TAMIL_APP, TAMIL_FUNCTION = "tamil-motivation", "daily"
TAMIL_HOUR_WEEKDAY, TAMIL_HOUR_WEEKEND = 9, 4  # UTC


def tamil_due(now: datetime) -> bool:
    """Is this UTC hour the Tamil Short's start time? Weekday or weekend is
    judged by the date in India."""
    from datetime import timedelta
    india = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    hour = TAMIL_HOUR_WEEKEND if india.weekday() >= 5 else TAMIL_HOUR_WEEKDAY
    return now.astimezone(timezone.utc).hour == hour

# Long videos draw the animated picture on an L4 GPU; if that path fails the
# same container draws on its CPU cores instead (slower, never blocked).
LONG_RESOURCES = {"gpu": "L4", "cpu": 4.0, "memory": 8192}
CPU_LONG_RESOURCES = {"cpu": 8.0, "memory": 16384}  # render_only CPU comparisons
SHORT_RESOURCES = {"cpu": 4.0, "memory": 8192}  # full 1080x1920, 30 fps, HQ x264
SHORT_TIMEOUT_MIN = 30
PICTURE_RESOURCES = {"gpu": "L40S", "cpu": 4.0, "memory": 32768}
# Modal list prices (2026-11) per second of the picture container: L40S + 4
# cores + 32 GiB (~$2.40/h), plus start-up time the timer inside doesn't see.
PICTURE_RATE_PER_S = 0.000542 + 4 * 0.0000131 + 32 * 0.00000222
PICTURE_STARTUP_S = 90
PICTURE_SAFETY = 0.85
# Month-end top-up: pictures for uploads up to this many days ahead.
PICTURE_TOPUP_DAYS_AHEAD = 75
MUSIC_APP, MUSIC_TOPUP_FUNCTION = "blackscreen-music", "top_up"


@dataclass(frozen=True)
class Channel:
    """One channel's entry points, posting hours and credentials."""

    key: str  # -> worker names <key>_long / <key>_short
    directory: str  # holds this channel's produce.py / publish_queue.py
    long_hour: int  # UTC hour its weekly long video starts
    short_hour: int  # UTC hour its Shorts start
    long_timeout_min: int

    @property
    def secret_name(self) -> str:
        return f"yt-{self.key}"


# Posting hours carried over from the publish*.yml crons.
CHANNELS: tuple[Channel, ...] = (
    Channel("meditated", "scripts", 0, 12, 180),
    Channel("sanctuary", "sanctuary", 2, 14, 180),
    Channel("aether", "aether", 5, 17, 330),
    Channel("hearth", "hearth", 7, 19, 330),
    Channel("horizon", "horizon", 9, 21, 180),
    Channel("manor", "manor", 10, 22, 180),
    Channel("resonance", "resonance", 11, 23, 180),
)
CHANNELS_BY_KEY: dict[str, Channel] = {c.key: c for c in CHANNELS}


def _parse_channels(raw: str) -> tuple[Channel, ...]:
    """'all' -> all 7, 'none' -> (), else a comma list of channel keys."""
    if raw.lower() == "all":
        return CHANNELS
    if raw.lower() == "none":
        return ()
    wanted = [k.strip() for k in raw.split(",") if k.strip()]
    unknown = [k for k in wanted if k not in CHANNELS_BY_KEY]
    if unknown:
        raise ValueError(f"MODAL_CHANNELS has unknown channel(s) {unknown}; "
                         f"valid: {list(CHANNELS_BY_KEY)}")
    return tuple(CHANNELS_BY_KEY[k] for k in wanted)


def _local_selection() -> tuple[tuple[Channel, ...], bool, str, bool, bool]:
    """At deploy time: the live channels (unset MODAL_CHANNELS = every channel
    whose secrets exist -- Modal refuses to deploy a missing secret), and
    whether the optional openrouter secret exists, and which Hugging Face
    secret name exists ("" if none)."""
    existing = {s.name for s in modal.Secret.objects.list()}
    raw = os.environ.get("MODAL_CHANNELS", "").strip()
    if raw:
        chosen = _parse_channels(raw)
        needed = {CLIENT_SECRET} | {c.secret_name for c in chosen} if chosen else set()
        missing = sorted(needed - existing)
        if missing:
            raise SystemExit(f"Missing Modal secret(s) {missing}; mint them first (MODAL.md).")
    elif CLIENT_SECRET in existing:
        chosen = tuple(c for c in CHANNELS if c.secret_name in existing)
    else:
        chosen = ()
    hf = next((n for n in HF_SECRETS if n in existing), "")
    return (chosen, OPENROUTER_SECRET in existing, hf, WATERMARK_SECRET in existing,
            FACEBOOK_SECRET in existing)


def _container_selection() -> tuple[tuple[Channel, ...], bool, str, bool, bool]:
    """Inside a container: exactly what was deployed (baked into the image env)."""
    return (_parse_channels(os.environ.get("MODAL_CHANNELS", "none")),
            os.environ.get("MODAL_OPENROUTER") == "1", os.environ.get("MODAL_HF", ""),
            os.environ.get("MODAL_WATERMARK") == "1", os.environ.get("MODAL_FACEBOOK") == "1")


SELECTED, HAS_OPENROUTER, HF_SECRET, HAS_WATERMARK, HAS_FACEBOOK = (
    _local_selection() if modal.is_local() else _container_selection())

app = modal.App("blackscreen-youtube")

# audiowmark (proof-of-ownership audio watermark, scripts/watermark.py): not in
# Debian stable, so built from its pinned, checksum-verified source release.
AUDIOWMARK_URL = ("https://github.com/swesterfeld/audiowmark/releases/download/0.6.5/"
                  "audiowmark-0.6.5.tar.zst")
AUDIOWMARK_SHA256 = "12dd0232e47f29521c91d9d642183b3ca4145be61d353c4dc6d1c6cd7c388a4b"

# Deliberately NO live ACE-Step: daily runs only mix library music tracks.
_base = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-dejavu-core", "fonts-dejavu-extra",
                 "curl", "ca-certificates", "zstd", "build-essential", "pkg-config",
                 "libfftw3-dev", "libsndfile1-dev", "libgcrypt20-dev",
                 "libzita-resampler-dev", "libmpg123-dev")
    .run_commands(
        f"curl -fsSL -o /tmp/awm.tar.zst {AUDIOWMARK_URL}"
        f" && echo '{AUDIOWMARK_SHA256}  /tmp/awm.tar.zst' | sha256sum -c -"
        " && tar --zstd -xf /tmp/awm.tar.zst -C /tmp && cd /tmp/audiowmark-0.6.5"
        " && ./configure && make -j$(nproc) && make install"
        " && rm -rf /tmp/audiowmark-0.6.5 /tmp/awm.tar.zst && audiowmark --help >/dev/null")
    .pip_install_from_requirements(str(HERE / "requirements.txt"))
)


def _finish(img: modal.Image, gpu: bool) -> modal.Image:
    """Shared env + the repo (last, so code changes rebuild only this layer)."""
    return (
        img.env({
            "IMAGEE_APP": IMAGEE_APP,
            "MUSIC_LIBRARY": MUSIC_DIR,
            "PICTURE_BANK": PICTURE_DIR,
            "ANIMATION_DEVICE": "cuda" if gpu else "cpu",
            "HF_HOME": f"{MODEL_CACHE_DIR}/hf",
        })
        .env({
            "MODAL_CHANNELS": ",".join(c.key for c in SELECTED) or "none",
            "MODAL_OPENROUTER": "1" if HAS_OPENROUTER else "0",
            "MODAL_HF": HF_SECRET,
            "MODAL_WATERMARK": "1" if HAS_WATERMARK else "0",
            "MODAL_FACEBOOK": "1" if HAS_FACEBOOK else "0",
        })
        .add_local_dir(
            str(HERE), remote_path=APP_DIR, copy=True,
            ignore=["**/.git/**", "**/__pycache__/**", "out/**", "**/*.pyc", "bench/**",
                    "modal-out/**"],
        )
    )


image = _finish(_base, gpu=False)
gpu_image = _finish(_base.pip_install("torch==2.8.0"), gpu=True)
picture_image = _finish(
    _base.apt_install("tesseract-ocr")  # OCR: reject pictures with text written in
    .pip_install("pytesseract>=0.3.13,<1")
    .pip_install("torch==2.8.0", "diffusers>=0.35,<1", "transformers>=4.56,<5",
                      "accelerate>=1.10,<2", "sentencepiece>=0.2,<1", "protobuf>=7,<8"),
    gpu=True)

music_volume = modal.Volume.from_name(MUSIC_VOLUME, create_if_missing=True)
picture_volume = modal.Volume.from_name(PICTURE_VOLUME, create_if_missing=True)
cache_volume = modal.Volume.from_name(MODEL_CACHE_VOLUME, create_if_missing=True)
VOLUMES = {MUSIC_DIR: music_volume.read_only(), PICTURE_DIR: picture_volume.read_only()}


def _optional_secrets() -> list[modal.Secret]:
    return ([modal.Secret.from_name(OPENROUTER_SECRET)] if HAS_OPENROUTER else []) + (
        [modal.Secret.from_name(WATERMARK_SECRET)] if HAS_WATERMARK else [])


def _channel_secrets(channels: tuple[Channel, ...]) -> list[modal.Secret]:
    return ([modal.Secret.from_name(CLIENT_SECRET)]
            + [modal.Secret.from_name(c.secret_name) for c in channels]
            + _optional_secrets()
            + ([modal.Secret.from_name(FACEBOOK_SECRET)] if HAS_FACEBOOK else []))


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _produce(directory: str, slot: int, run_date: str) -> None:
    """Render one scheduled upload (slot 0 = long, 1 = Short) into out/."""
    log.info("channel=%s slot=%s date=%s: producing", directory, slot, run_date)
    subprocess.run(["python", f"{directory}/produce.py", "--slot", str(slot),
                    "--date", run_date, "--out-dir", "out"], cwd=APP_DIR, check=True)


def _publish(directory: str) -> None:
    log.info("channel=%s: publishing", directory)
    subprocess.run(["python", f"{directory}/publish_queue.py", "--out-dir", "out",
                    "--privacy", "public"], cwd=APP_DIR, check=True)


WORKERS: dict[str, modal.Function] = {}


def _make_worker(channel: Channel, slot: int) -> None:
    """<key>_long / <key>_short: produce + publish one upload for run_date.
    No schedule of its own -- the dispatcher starts it when it is due."""
    is_long = slot == 0
    name = f"{channel.key}_{'long' if is_long else 'short'}"

    def run(run_date: str = "") -> None:
        _produce(channel.directory, slot, run_date or _today())
        _publish(channel.directory)

    run.__name__ = run.__qualname__ = name
    WORKERS[name] = app.function(
        image=gpu_image if is_long else image,
        secrets=_channel_secrets((channel,)),
        volumes=VOLUMES,
        timeout=(channel.long_timeout_min if is_long else SHORT_TIMEOUT_MIN) * 60,
        **(LONG_RESOURCES if is_long else SHORT_RESOURCES),
    )(run)
    globals()[name] = WORKERS[name]


for _channel in SELECTED:
    for _slot in (0, 1):
        _make_worker(_channel, _slot)


def _calendar():
    """channel_kit + every channel's themes module, imported in-container."""
    sys.path.insert(0, f"{APP_DIR}/scripts")
    import channel_kit as K
    import make_picture_bank as MPB
    return K, MPB.load_channels()


@app.function(image=picture_image, secrets=[modal.Secret.from_name(HF_SECRET)] if HF_SECRET else [],
              volumes={PICTURE_DIR: picture_volume, MODEL_CACHE_DIR: cache_volume},
              timeout=3 * 60 * 60, **PICTURE_RESOURCES)
def make_picture_bank(days_ahead: int = PICTURE_DAYS_AHEAD, start: str = "",
                      budget_usd: float = 0.0) -> dict:
    """Every missing picture for uploads in the next `days_ahead` days (FLUX.1
    [schnell] + depth maps), models loaded once. Started monthly by the
    dispatcher; run by hand with `modal run modal_app.py::make_picture_bank`.
    With `budget_usd`, it stops cleanly once about that much is spent."""
    if not os.environ.get("HF_TOKEN"):
        raise SystemExit(f"no HF_TOKEN: create Modal secret {HF_SECRETS[0]!r} (or "
                         f"{HF_SECRETS[1]!r}) holding HF_TOKEN -- see MODAL.md")
    sys.path.insert(0, f"{APP_DIR}/scripts")
    import make_picture_bank as MPB
    first = date.fromisoformat(start) if start else datetime.now(timezone.utc).date()
    max_seconds = picture_seconds_for(budget_usd) if budget_usd > 0 else None
    # Top-ups (with a budget) only fill gaps; the monthly batch also re-checks
    # existing pictures for text/people.
    result = MPB.run(PICTURE_DIR, first, days_ahead, commit=picture_volume.commit, log=log.info,
                     max_seconds=max_seconds, recheck=budget_usd <= 0)
    cache_volume.commit()
    return {**result, "cost_usd": round(picture_cost(result["seconds"]), 4)}


def picture_seconds_for(budget_usd: float) -> float:
    """Working seconds of the picture container that fit in `budget_usd`."""
    return max(budget_usd * PICTURE_SAFETY / PICTURE_RATE_PER_S - PICTURE_STARTUP_S, 0.0)


def picture_cost(seconds: float) -> float:
    return (seconds + PICTURE_STARTUP_S) * PICTURE_RATE_PER_S


def _billing_now() -> tuple[float, list[float]]:
    """(free credit used this month, cost of each of the last 7 full days)."""
    from datetime import timedelta
    ws = modal.Workspace.from_context()
    summary = ws.billing.summary()
    credit_used = -float(summary.adjustments.get("Credits", 0))
    today = datetime.now(timezone.utc).date()
    items = ws.billing.report(start=datetime.combine(today - timedelta(days=7), datetime.min.time()),
                              end=datetime.combine(today, datetime.min.time()), resolution="d")
    per_day: dict[str, float] = {}
    for it in items:
        key = str(_field(it, "interval_start"))[:10]
        per_day[key] = per_day.get(key, 0.0) + float(_field(it, "cost"))
    return credit_used, list(per_day.values())


def _field(item, name):
    return item[name] if isinstance(item, dict) else getattr(item, name)


@app.function(image=image, timeout=4 * 60 * 60, cpu=0.25, memory=1024)
def budget_planner(dry_run: bool = False) -> dict:
    """Month-end top-up with the month's SPARE free credit only (see
    scripts/budget_planner.py): pictures further ahead first, then music."""
    sys.path.insert(0, f"{APP_DIR}/scripts")
    import budget_planner as BP
    credit_used, daily = _billing_now()
    p = BP.plan(credit_used, daily, datetime.now(timezone.utc))
    report = {"credit_used": round(credit_used, 2), "daily_costs": [round(d, 2) for d in daily],
              **{k: round(v, 2) if isinstance(v, float) else v for k, v in vars(p).items()}}
    log.info("budget plan: %s", json.dumps(report))
    if dry_run or p.spare < BP.MIN_SPEND:
        return report
    picture_spent = 0.0
    if HF_SECRET and p.pictures > 0:
        try:
            res = make_picture_bank.remote(PICTURE_TOPUP_DAYS_AHEAD, "", p.pictures)
            picture_spent = res["cost_usd"]
            report["pictures_made"] = res["made"]
        except Exception as e:  # noqa: BLE001 -- music still gets its turn
            log.warning("picture top-up failed: %s", e)
    report["picture_cost"] = round(picture_spent, 2)
    music = BP.music_budget(p, picture_spent)
    if music >= BP.MIN_SPEND:
        try:
            res = modal.Function.from_name(MUSIC_APP, MUSIC_TOPUP_FUNCTION).remote(music)
            report["music"] = res
        except Exception as e:  # noqa: BLE001
            log.warning("music top-up failed: %s", e)
    log.info("budget top-up done: %s", json.dumps(report, default=str))
    return report


if HAS_FACEBOOK:
    @app.function(image=image, secrets=[modal.Secret.from_name(FACEBOOK_SECRET)],
                  volumes={PICTURE_DIR: picture_volume.read_only()}, timeout=10 * 60,
                  cpu=1.0, memory=2048)
    def facebook_photos(day: str = "") -> dict:
        """Today's photo on each channel's Facebook Page, from the picture bank."""
        sys.path.insert(0, f"{APP_DIR}/scripts")
        import facebook_photos as P
        import make_picture_bank as MPB
        when = date.fromisoformat(day) if day else datetime.now(timezone.utc).date()
        return P.run_daily(when, MPB.load_channels(), PICTURE_DIR, log=log.info)


@app.function(image=image, schedule=modal.Cron(DISPATCH_CRON), timeout=5 * 60,
              cpu=0.25, memory=1024)
def dispatcher() -> None:
    """The only cron. Starts whatever channel_kit's calendar says is due this
    UTC hour; does nothing (and starts nothing) otherwise."""
    now = datetime.now(timezone.utc)
    today, hour = now.date(), now.hour
    K, themes = _calendar()
    for ch in SELECTED:
        T = themes[ch.directory]
        if hour == ch.long_hour and K.is_feature_day(T, today):
            log.info("%s: weekly long video due", ch.key)
            WORKERS[f"{ch.key}_long"].spawn(today.isoformat())
        if hour == ch.short_hour and K.is_short_day(T, today):
            log.info("%s: Short due", ch.key)
            WORKERS[f"{ch.key}_short"].spawn(today.isoformat())
    if HAS_FACEBOOK and hour == PHOTO_HOUR:
        log.info("daily Facebook photos")
        facebook_photos.spawn(today.isoformat())
    if HF_SECRET and today.day == PICTURE_DAY and hour == PICTURE_HOUR:
        log.info("monthly picture bank batch")
        make_picture_bank.spawn()
    if tamil_due(now):
        _start_tamil(today)
    import budget_planner as BP  # scripts/ is on the path after _calendar()
    if hour == BP.PLANNER_HOUR and BP.is_planner_day(today):
        log.info("month-end budget planner")
        budget_planner.spawn()


def _start_tamil(today) -> None:
    """Start the Tamil channel's daily Short; a missing/undeployed app never
    disturbs the music channels."""
    try:
        modal.Function.from_name(TAMIL_APP, TAMIL_FUNCTION).spawn(today.isoformat())
        log.info("Tamil motivation Short started")
    except Exception as e:  # noqa: BLE001
        log.warning("Tamil motivation Short not started: %s", e)


def _produce_test_feature(directory: str, hours: int) -> None:
    """One feature now, whatever the day, from its own seed range."""
    seed = int(datetime.now(timezone.utc).timestamp()) % 1_000_000_000
    cmd = ["python", f"{directory}/produce.py", "--longs", "1", "--seed", str(seed),
           "--out-dir", "out"] + (["--hours", str(hours)] if hours else [])
    log.info("channel=%s: test feature%s", directory, f" ({hours}h)" if hours else "")
    subprocess.run(cmd, cwd=APP_DIR, check=True)


def _render_only(channel_key: str, slot: int, test_feature: bool, hours: int) -> dict:
    """Shared body of render_only / render_only_gpu: produce, never publish."""
    import glob
    import time

    channel = CHANNELS_BY_KEY[channel_key]
    t0 = time.time()
    if test_feature:
        _produce_test_feature(channel.directory, hours)
    else:
        _produce(channel.directory, slot, _today())
    took = time.time() - t0
    manifests = [json.loads(Path(m).read_text(encoding="utf-8"))
                 for m in sorted(glob.glob(f"{APP_DIR}/out/*_manifest.json"))]
    files = {}
    for man in manifests:
        keep = [man.get("metadata"), man.get("thumbnail"), man.get("scene")]
        if man.get("format") == "short":
            keep.append(man.get("video"))
        for rel in filter(None, keep):
            files[Path(rel).name] = (Path(APP_DIR) / rel).read_bytes()
    return {"manifests": manifests, "files": files, "seconds": took}


MAX_TIMEOUT_S = max(c.long_timeout_min for c in CHANNELS) * 60


@app.function(image=image, secrets=_optional_secrets(), volumes=VOLUMES, timeout=MAX_TIMEOUT_S,
              **CPU_LONG_RESOURCES)
def render_only(channel_key: str, slot: int, test_feature: bool = False, hours: int = 0) -> dict:
    """Produce on CPU WITHOUT uploading (no YouTube secrets needed)."""
    return _render_only(channel_key, slot, test_feature, hours)


@app.function(image=image, secrets=_optional_secrets(), volumes=VOLUMES,
              timeout=SHORT_TIMEOUT_MIN * 60, **SHORT_RESOURCES)
def render_only_short(channel_key: str, slot: int, test_feature: bool = False,
                      hours: int = 0) -> dict:
    """render_only on exactly the Shorts' production container (timing tests)."""
    return _render_only(channel_key, slot, test_feature, hours)


@app.function(image=gpu_image, secrets=_optional_secrets(), volumes=VOLUMES,
              timeout=MAX_TIMEOUT_S, **LONG_RESOURCES)
def render_only_gpu(channel_key: str, slot: int, test_feature: bool = False,
                    hours: int = 0) -> dict:
    """render_only on the long videos' L4 GPU container."""
    return _render_only(channel_key, slot, test_feature, hours)


@app.function(image=image, secrets=[modal.Secret.from_name(WATERMARK_SECRET)] if HAS_WATERMARK
              else [], timeout=30 * 60, cpu=2.0, memory=4096)
def read_watermark(media: bytes, suffix: str = ".mp4") -> list[dict]:
    """Our proof-of-ownership watermark(s) in a video/audio file (scripts/watermark.py)."""
    import tempfile
    sys.path.insert(0, f"{APP_DIR}/scripts")
    import watermark as W
    if not W.valid_key(os.environ.get(W.KEY_ENV, "")):
        raise SystemExit(f"no Modal secret {WATERMARK_SECRET!r} with {W.KEY_ENV}")
    with tempfile.TemporaryDirectory() as tmp:
        path, key = os.path.join(tmp, "media" + suffix), os.path.join(tmp, "wm.key")
        Path(path).write_bytes(media)
        W.write_key_file(os.environ[W.KEY_ENV], key)
        return W.read(path, key)


if SELECTED:
    @app.function(image=image, secrets=_channel_secrets(SELECTED), timeout=5 * 60)
    def check_logins() -> str:
        """Does each saved login belong to the RIGHT YouTube channel?
        (scripts/check_youtube_auth.py: ~1 API unit per channel, uploads nothing)."""
        done = subprocess.run(["python", "scripts/check_youtube_auth.py"], cwd=APP_DIR,
                              capture_output=True, text=True)
        return done.stdout + done.stderr


def _check_watermark(path: str) -> None:
    """Whose upload is this file? Prints our watermark's decoded upload."""
    found = read_watermark.remote(Path(path).read_bytes(), Path(path).suffix or ".mp4")
    if not found:
        raise SystemExit("No watermark of ours found.")
    for info in found:
        log.info("OURS: channel=%s day=%s format=%s Vol.%s seed=%s", info["channel"],
                 info["day"], info["format"], info["volume"], info["seed"])


@app.local_entrypoint()
def main(channel: str = "meditated", slot: int = 1, upload: bool = False,
         out: str = "modal-out", gpu: bool = False, test_feature: bool = False,
         hours: int = 0, check_watermark: str = "", check_logins_now: bool = False) -> None:
    """One run now: `modal run modal_app.py --channel aether --slot 1`.

    Render-only by default (nothing posted): manifest, metadata, thumbnail,
    picture and (Shorts) video land in ./<out>. --gpu uses the long videos' L4
    container; --test-feature renders one feature regardless of the day
    (--hours N for hours-long channels). --upload starts that channel's real
    worker for today (produce + PUBLIC upload; its secrets must exist).
    --check-watermark FILE reads our proof-of-ownership watermark from a video.
    """
    if check_watermark:
        _check_watermark(check_watermark)
        return
    if check_logins_now:
        if not SELECTED:
            raise SystemExit("no channel logins saved yet")
        print(check_logins.remote())
        return
    if channel not in CHANNELS_BY_KEY:
        raise SystemExit(f"unknown channel {channel!r}; one of {list(CHANNELS_BY_KEY)}")
    if upload:
        name = f"{channel}_{'long' if slot == 0 else 'short'}"
        if name not in WORKERS:
            raise SystemExit(f"channel {channel!r} has no secrets yet; "
                             f"live: {[c.key for c in SELECTED]}")
        WORKERS[name].remote(_today())
        return
    fn = render_only_gpu if gpu else (render_only_short if slot == 1 and not test_feature
                                      else render_only)
    result = fn.remote(channel, slot, test_feature, hours)
    dest = Path(out)
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in result["files"].items():
        (dest / name).write_bytes(data)
    for man in result["manifests"]:
        log.info("rendered: %s", json.dumps(man, ensure_ascii=False))
    log.info("produce took %.0fs on %s; saved %d file(s) to %s", result["seconds"],
             "GPU" if gpu else "CPU", len(result["files"]), dest.resolve())
