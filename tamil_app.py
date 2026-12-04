"""உங்கள் இலக்கை நோக்கி -- the Tamil motivation channel on Modal (app "tamil-motivation").

One Short a day: an approved script (tamil_motivation/scripts.json) voiced in
the user's own voice (IndicF5, every line checked by Whisper), over the
picture of one of that day's music Shorts with its AI music lowered under the
voice, posted publicly to YouTube (secret yt-tamil) and as a Facebook Reel.

`daily` is started by blackscreen-youtube's dispatcher (no cron of its own) at
14:30 India time on weekdays and 09:30 on weekends (modal_app.tamil_due). When REFILL_WHEN_LEFT or fewer scripts are left, `refill`
has GPT-6.2-sol (tamil_motivation/writer.py) write the next batch of 10; they
are checked automatically and kept in the Volume `tamil-scripts`
(auto_scripts.json, plus a readable batch_NN.md). Test without posting:

    modal run tamil_app.py --script-id b01-01 --day 2026-12-01 --out test.mp4

The user's voice reference lives only in the private Volume `tamil-voice`.
"""
import json
import os
import sys
from datetime import date

import modal

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = "/root/app"
PICTURE_DIR, MUSIC_DIR, VOICE_DIR = "/pictures", "/music", "/voice"
AUTO_DIR = "/auto"
AUTO_FILE = f"{AUTO_DIR}/auto_scripts.json"
REFILL_WHEN_LEFT = 3  # write the next batch when this many scripts (or fewer) are left
# Calm channels first; the bank keeps one picture per scheduled Short.
PICTURE_ORDER = ("scripts", "aether", "hearth", "manor", "sanctuary", "horizon", "resonance")

app = modal.App("tamil-motivation")
voice_volume = modal.Volume.from_name("tamil-voice")
pictures = modal.Volume.from_name("blackscreen-pictures").read_only()
music = modal.Volume.from_name("blackscreen-music").read_only()
auto_volume = modal.Volume.from_name("tamil-scripts", create_if_missing=True)
HF =[modal.Secret.from_name("huggingface-secret")]


def _code(img: modal.Image) -> modal.Image:
    return (img.env({"PYTHONPATH": f"{APP_DIR}:{APP_DIR}/scripts:{APP_DIR}/tamil_motivation"})
            .add_local_dir(os.path.join(HERE, "scripts"), f"{APP_DIR}/scripts",
                           ignore=["**/__pycache__/**"])
            .add_local_dir(os.path.join(HERE, "tamil_motivation"), f"{APP_DIR}/tamil_motivation",
                           ignore=["**/__pycache__/**"]))


# IndicF5 needs these exact pins (newer transformers/torchaudio/numpy break it).
voice_image = _code(
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("git", "ffmpeg")
    .pip_install("git+https://github.com/ai4bharat/IndicF5.git", "soundfile", "librosa")
    .pip_install("pyarrow>=15,<18", "datasets>=3,<3.6", "numpy<2", "transformers==4.49.0",
                 "accelerate<1.5", "torch==2.6.0", "torchaudio==2.6.0")
    .env({"HF_HOME": f"{VOICE_DIR}/hf"}))

# Tamil text shaping: libraqm + Noto Sans Tamil.
render_image = _code(
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-noto-core", "libraqm0", "libfribidi0")
    .pip_install("numpy<3", "soundfile", "opencv-python-headless>=4.10,<5", "Pillow>=11,<14",
                 "google-auth>=2.62.0,<3", "google-auth-oauthlib>=1.5.0,<2",
                 "google-api-python-client>=2.201.0,<3", "requests>=2.32,<3"))
PUBLISH_SECRETS = [modal.Secret.from_name(n) for n in ("yt-client", "yt-tamil", "Facebook")]
writer_image = _code(modal.Image.debian_slim(python_version="3.11").pip_install("openai>=1.40,<3"))


@app.function(image=voice_image, secrets=HF, volumes={VOICE_DIR: voice_volume}, gpu="L4",
              cpu=2.0, memory=16384, timeout=1800)
def narrate(lines: list) -> list:
    """One checked take per line: {"audio", "check", "takes"} (audio at 24 kHz)."""
    from narrate import Narrator
    takes = Narrator().voice(lines)
    voice_volume.commit()  # keeps the downloaded model weights cached
    return takes


def pick_picture(bank: str, day: date):
    """(slug, picture, depth, meta) of the calmest channel with a Short that day."""
    import picture_bank as PB
    for slug in PICTURE_ORDER:
        hit = PB.lookup(bank, slug, day, "short", 1)
        if hit and not hit[2].get("problems"):
            return slug, hit[0], hit[1], hit[2]
    raise RuntimeError(f"no usable Short picture in the bank for {day}")


def pick_music(library: str, slug: str, theme: str, day: date):
    import music_library as ML
    return ML.pick_track(ML.list_tracks(library, slug, theme), seed=day.toordinal())


def _make(script: dict, day: date, out: str) -> dict:
    """Voice (GPU call) + render (this container) -> `out`; a report dict."""
    import render
    slug, picture, depth, meta = pick_picture(PICTURE_DIR, day)
    track = pick_music(MUSIC_DIR, slug, meta.get("theme", ""), day)
    takes = narrate.remote(script["lines"])
    info = render.render(picture, depth, script["lines"], [t["audio"] for t in takes],
                         24000, track, out, seed=day.toordinal())
    return {"picture": f"{slug}/{os.path.basename(picture)}",
            "music": track and os.path.relpath(track, MUSIC_DIR), **info,
            "checks": [dict(t["check"], takes=t["takes"]) for t in takes]}


def _read_auto() -> list:
    try:
        with open(AUTO_FILE, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return []
    return json.loads(text) if text.strip() else []


def _load_scripts() -> list:
    """Your approved scripts (repo), then the automatically written ones (Volume)."""
    with open(os.path.join(APP_DIR, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        approved = json.load(fh)
    auto_volume.reload()
    return approved + _read_auto()


@app.function(image=writer_image, secrets=[modal.Secret.from_name("Facebook")],
              volumes={AUTO_DIR: auto_volume}, cpu=0.25, timeout=1800)
def refill(day_iso: str, force: bool = False) -> dict:
    """Write the next batch if REFILL_WHEN_LEFT or fewer scripts are left on
    `day_iso` (or `force`). Safe to call twice: it re-checks first."""
    import publish as P
    import writer as W
    from openai import OpenAI
    scripts = _load_scripts()
    left = P.scripts_left(scripts, date.fromisoformat(day_iso))
    if left > REFILL_WHEN_LEFT and not force:
        return {"status": "not needed", "left": left}
    client = OpenAI(api_key=os.environ[W.OPENAI_KEY_ENV].strip())
    usage = {"input": 0, "output": 0}

    def ask(messages: list) -> str:
        r = client.chat.completions.create(model=W.WRITER_MODEL, messages=messages)
        usage["input"] += r.usage.prompt_tokens
        usage["output"] += r.usage.completion_tokens
        return r.choices[0].message.content or ""

    entries = W.write_batch(ask, scripts, approved=f"auto-{day_iso}")
    if entries:
        merged = _read_auto() + entries
        tmp = AUTO_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, AUTO_FILE)  # never leaves a half-written file
        batch = entries[0]["id"].split("-")[0]
        with open(f"{AUTO_DIR}/batch_{batch}.md", "w", encoding="utf-8") as fh:
            fh.write(W.to_markdown(entries, f"உங்கள் இலக்கை நோக்கி: {batch} (written by {W.WRITER_MODEL})",
                                   f"Written and checked automatically on {day_iso}."))
        auto_volume.commit()
    return {"status": "written", "added": [e["id"] for e in entries], "left_before": left,
            "usage": usage}


@app.function(image=render_image, volumes={PICTURE_DIR: pictures, MUSIC_DIR: music},
              cpu=4.0, memory=8192, timeout=1800)
def make_short(script: dict, day_iso: str) -> dict:
    """A test video, returned instead of posted."""
    out = f"/tmp/{script['id']}.mp4"
    report = _make(script, date.fromisoformat(day_iso), out)
    with open(out, "rb") as fh:
        return {"video": fh.read(), **report}


def _refill(day_iso: str, log) -> None:
    """Ask `refill` for the next batch; a failure is logged and retried tomorrow."""
    try:
        log(f"refill: {refill.remote(day_iso)}")
    except Exception as e:  # never let script writing break the day's post
        log(f"refill failed ({type(e).__name__}: {e}); will try again tomorrow")


@app.function(image=render_image, secrets=PUBLISH_SECRETS,
              volumes={PICTURE_DIR: pictures, MUSIC_DIR: music, AUTO_DIR: auto_volume},
              cpu=4.0, memory=8192, timeout=3600)
def daily(day_iso: str) -> dict:
    """The day's Short: make it, post it to YouTube, then as a Facebook Reel.
    Then top up the script bank when it is running low."""
    import logging

    import publish as P
    log = logging.getLogger("tamil").info
    logging.basicConfig(level=logging.INFO)
    day = date.fromisoformat(day_iso)
    scripts = _load_scripts()
    script = P.script_for(scripts, day)
    if not script:  # ran out (e.g. earlier refills failed): write now, then post
        _refill(day_iso, log)
        scripts = _load_scripts()
        script = P.script_for(scripts, day)
    if not script:
        log(f"{day}: no script left and none could be written -- nothing posted")
        return {"day": day_iso, "status": "no script"}
    out = f"/tmp/{script['id']}.mp4"
    report = _make(script, day, out)
    meta = P.metadata(script)
    video_id = P.upload_youtube(out, meta, log=log)
    fb = P.upload_facebook(out, meta) if video_id else "skipped: not uploaded to YouTube"
    left = P.scripts_left(scripts, day)
    log(f"{day}: {script['id']} -> https://youtu.be/{video_id} | facebook {fb} | "
        f"{left} script(s) left")
    if left <= REFILL_WHEN_LEFT:
        _refill(day_iso, log)
    return {"day": day_iso, "script": script["id"], "youtube": video_id, "facebook": fb,
            "scripts_left": left, **report}


@app.local_entrypoint()
def main(script_id: str = "b01-01", day: str = "", out: str = "tamil_test.mp4"):
    with open(os.path.join(HERE, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        script = next(s for s in json.load(fh) if s["id"] == script_id)
    res = make_short.remote(script, day or date.today().isoformat())
    with open(out, "wb") as fh:
        fh.write(res.pop("video"))
    with open(out + ".json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    sys.stdout.write(f"wrote {out} ({res['seconds']} s, picture {res['picture']})\n")
