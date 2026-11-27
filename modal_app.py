"""
The 7 YouTube channels on Modal (modal.com) -- what the GitHub workflows did,
billed by the second. One hourly cron (the dispatcher) starts each day's
videos on the old timetable (UTC); every video renders in its own container
and is then uploaded from a tiny one.

    modal run modal_app.py::setup              # once: download the AI models
    modal run modal_app.py --channel manor --slot 1                 # test, no upload
    modal run modal_app.py --channel manor --long --scenes          # test a feature with AI scenes
    modal deploy modal_app.py                  # switch the schedule on

Keys come from the Modal secret "youtube-automation" (see local/env.example):
    modal secret create youtube-automation --from-dotenv .env

Cost: see scripts/modal_schedule.py -- usage is recorded per job and other
projects pause before the monthly cap; the channels always run.
"""
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

import modal

REPO = "/repo"
RUNS = "/runs"
MODELS = "/models"
ACE_COMMIT = "de858d8e1a94f0e1939cf9bdd8ff7d9631953077"
ACE_FILES = ("vae-BF16.gguf", "Qwen3-Embedding-0.6B-Q8_0.gguf", "acestep-v15-turbo-Q4_K_M.gguf")
HERE = os.path.dirname(os.path.abspath(__file__))
IMAGEE_LOCAL = os.environ.get("IMAGEE_SRC", os.path.join(os.path.dirname(HERE), "imagee"))

sys.path.insert(0, os.path.join(HERE, "scripts"))
import modal_schedule as S  # noqa: E402

IGNORE = [".git", ".venv", "runs", "out", "out_test", "**/__pycache__", "**/*.mp4", "**/*.wav",
          ".env", "client_secret*.json", "**/*.bundle"]

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg", "fonts-dejavu-core", "fonts-dejavu-extra", "git", "cmake",
                 "build-essential", "libopenblas-dev", "curl")
    .pip_install_from_requirements(os.path.join(HERE, "requirements.txt"))
    .pip_install("huggingface_hub")
    # ACE-Step 1.5 (acestep.cpp, MIT), portable build: Modal's CPUs vary.
    .run_commands(
        "git clone https://github.com/ServeurpersoCom/acestep.cpp /opt/acestep.cpp",
        f"cd /opt/acestep.cpp && git checkout {ACE_COMMIT} && git submodule update --init --recursive",
        "cmake -S /opt/acestep.cpp -B /opt/acestep.cpp/build -DGGML_NATIVE=OFF -DGGML_BLAS=ON "
        "-DGGML_BLAS_VENDOR=OpenBLAS -DCMAKE_BUILD_TYPE=Release",
        "cmake --build /opt/acestep.cpp/build --config Release -j 8 --target ace-synth",
    )
    # imagee's own Python stack (CPU torch), apart from ours.
    .run_commands(
        "python -m venv /opt/imagee-venv",
        "/opt/imagee-venv/bin/pip install --extra-index-url https://download.pytorch.org/whl/cpu "
        "torch torchvision spandrel diffusers transformers accelerate safetensors",
    )
    .env({"HF_HOME": f"{MODELS}/hf", "PYTHONUNBUFFERED": "1"})
)
if os.path.exists(os.path.join(IMAGEE_LOCAL, "generate.py")):
    image = image.add_local_dir(IMAGEE_LOCAL, "/opt/imagee", ignore=[".git"])
image = image.add_local_dir(HERE, REPO, ignore=IGNORE)

app = modal.App("youtube-channels", image=image)
models = modal.Volume.from_name("ai-models", create_if_missing=True)
runs = modal.Volume.from_name("yt-runs", create_if_missing=True)
usage = modal.Dict.from_name("yt-usage", create_if_missing=True)
secret = modal.Secret.from_name("youtube-automation")

SHORT = dict(cpu=2.0, memory=6144)       # a 59 s Short (with ACE-Step music)
FEATURE = dict(cpu=4.0, memory=16384)    # 14:30 to 12 h features
TINY = dict(cpu=0.25, memory=1024)       # dispatcher and uploads


def _record(seconds, res, what, gpu=None):
    month = S.month_key()
    cost = S.job_cost(seconds, res["cpu"], res["memory"], gpu)
    try:
        total = usage.get(month, 0.0) + cost
        usage[month] = total
        print(f"[usage] {what}: ${cost:.3f} -- this month so far ~${total:.2f} "
              f"(free ${S.FREE_CREDIT:.0f}, cap +${S.MAX_BILL:.0f})")
    except Exception as e:                    # never fail a video over bookkeeping
        print(f"[usage] not recorded: {e}")


def _env(channel_dir, scene_test):
    env = dict(os.environ)
    m = f"{MODELS}/acestep15"
    if os.path.exists("/opt/acestep.cpp/build/ace-synth") and all(
            os.path.exists(f"{m}/{f}") for f in ACE_FILES):
        env.update(ACESTEP_BIN="/opt/acestep.cpp/build/ace-synth", ACESTEP_MODELS=m)
    else:
        print("! ACE-Step models missing (run setup) -- music from the synth this time")
    if scene_test:
        env["SCENE_TEST"] = "true"
    # the generator keeps its upscaler under ~/.cache/upscaler: keep it in the volume
    os.makedirs(f"{MODELS}/upscaler", exist_ok=True)
    cache = os.path.expanduser("~/.cache")
    os.makedirs(cache, exist_ok=True)
    if not os.path.exists(f"{cache}/upscaler"):
        os.symlink(f"{MODELS}/upscaler", f"{cache}/upscaler")
    if os.path.exists("/opt/imagee/generate.py"):
        need = subprocess.run([sys.executable, f"{REPO}/scripts/scenes_needed.py", channel_dir],
                              env=env, capture_output=True, text=True).stdout.strip()
        if need == "true":
            env.update(IMAGEE_PY="/opt/imagee-venv/bin/python", IMAGEE_DIR="/opt/imagee")
    return env


def _produce(channel, slot, run_date, upload, privacy, scene_test, extra, res):
    start = time.time()
    folder = S.CHANNEL_DIRS[channel]
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    out = f"{RUNS}/{channel}-{run_date}-slot{slot}-{stamp}"
    os.makedirs(out, exist_ok=True)
    args = extra or ["--slot", str(slot), "--date", run_date]
    cmd = [sys.executable, f"{REPO}/{folder}/produce.py"] + args + ["--out-dir", out]
    print("+", " ".join(cmd))
    status = subprocess.run(cmd, cwd=REPO, env=_env(folder, scene_test)).returncode
    runs.commit()
    _record(time.time() - start, res, f"{channel} slot {slot} render")
    queued = [f for f in os.listdir(out) if f.endswith("_manifest.json")]
    if status == 0 and queued and upload:
        upload_video.spawn(channel, out, privacy)
    elif queued and not upload:
        print(f"Not uploading (test): the files are in the 'yt-runs' volume at {out}")
        print(f"  modal volume get yt-runs {out[len(RUNS) + 1:]} .")
    if status != 0:
        raise RuntimeError(f"produce.py failed ({status}) -- see the log above")
    return out


@app.function(**SHORT, volumes={MODELS: models, RUNS: runs}, secrets=[secret], timeout=3600,
              retries=1)
def produce_short(channel, slot, run_date, upload=True, privacy="public", scene_test=False,
                  extra=None):
    return _produce(channel, slot, run_date, upload, privacy, scene_test, extra, SHORT)


@app.function(**FEATURE, volumes={MODELS: models, RUNS: runs}, secrets=[secret],
              timeout=8 * 3600, retries=1)
def produce_feature(channel, slot, run_date, upload=True, privacy="public", scene_test=False,
                    extra=None):
    return _produce(channel, slot, run_date, upload, privacy, scene_test, extra, FEATURE)


@app.function(**TINY, volumes={RUNS: runs}, secrets=[secret], timeout=3 * 3600, retries=2)
def upload_video(channel, out, privacy="public"):
    """Upload from a tiny container (a 10-hour video uploads for minutes;
    no need to pay for 4 idle cores). The duplicate-title check makes a
    retry safe."""
    start = time.time()
    runs.reload()
    folder = S.CHANNEL_DIRS[channel]
    subprocess.run([sys.executable, f"{REPO}/{folder}/publish_queue.py", "--out-dir", out,
                    "--privacy", privacy], cwd=REPO, check=True)
    runs.commit()
    _record(time.time() - start, TINY, f"{channel} upload")


@app.function(**TINY, volumes={RUNS: runs}, secrets=[secret], timeout=600,
              schedule=modal.Cron("0 * * * *"))
def dispatcher():
    """Every hour: start the videos due now (same timetable as before, UTC)."""
    now = datetime.now(timezone.utc)
    run_date = now.date()
    for channel, slot, theme, fmt in S.due_jobs(now.hour, run_date):
        spent = usage.get(S.month_key(run_date), 0.0)
        if not S.budget_allows(spent, priority=True):      # channels are priority
            print(f"budget: skipping {channel}")
            continue
        fn = produce_feature if fmt == "long" else produce_short
        print(f"{now:%H:%M} UTC: {channel} slot {slot} -- {theme} {fmt}")
        fn.spawn(channel, slot, run_date.isoformat())
    if now.hour == 3:                                       # keep 3 days of runs
        cutoff = time.time() - 3 * 86400
        for name in os.listdir(RUNS):
            path = os.path.join(RUNS, name)
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                subprocess.run(["rm", "-rf", path])
        runs.commit()
    _record(60, TINY, "dispatcher")


@app.function(cpu=2.0, memory=8192, volumes={MODELS: models}, timeout=3600)
def setup():
    """Once: download the ACE-Step models and warm up imagee's models into
    the 'ai-models' volume, then check that both work."""
    from huggingface_hub import hf_hub_download
    os.makedirs(f"{MODELS}/acestep15", exist_ok=True)
    for f in ACE_FILES:
        if not os.path.exists(f"{MODELS}/acestep15/{f}"):
            hf_hub_download("Serveurperso/ACE-Step-1.5-GGUF", f, local_dir=f"{MODELS}/acestep15")
    print("ACE-Step models:", sorted(os.listdir(f"{MODELS}/acestep15")))
    if os.path.exists("/opt/imagee/generate.py"):
        _env("scripts", True)                                # upscaler cache link
        subprocess.run(["/opt/imagee-venv/bin/python", "/opt/imagee/generate.py", "--prompt",
                        "a quiet green valley", "--size", "1920x1080", "--seed", "1",
                        "--out", "/tmp/imagee-test"], check=True)
        print("imagee works")
    models.commit()


@app.local_entrypoint()
def main(channel: str = "manor", slot: int = 1, long: bool = False, short: bool = False,
         scenes: bool = False, upload: bool = False, privacy: str = "private"):
    """A test run: today's scheduled video (--slot), or a test feature/Short
    regardless of the schedule (--long / --short). No upload unless --upload."""
    run_date = datetime.now(timezone.utc).date().isoformat()
    extra = None
    if long or short:
        seed = int(time.time()) % 1_000_000_000
        extra = ["--longs", "1" if long else "0", "--shorts", "1" if short else "0",
                 "--seed", str(seed)]
    fn = produce_feature if (long or (slot == 0 and not short)) else produce_short
    out = fn.remote(channel, 0 if long else slot, run_date, upload, privacy, scenes, extra)
    print("Done:", out)
