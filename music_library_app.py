#!/usr/bin/env python3
"""Build (or top up) the AI music library on a Modal GPU -- app "blackscreen-music".

ACE-Step 1.5 (acestep.cpp, CUDA build, same pinned commit as CI, the higher-
quality turbo Q8_0 DiT) renders numbered, instrumental tracks for every theme
of every channel into the Modal Volume "blackscreen-music". The production
app mounts that volume read-only and mixes the tracks with our own synth
layers (scripts/music_library.py) -- no per-upload AI music cost or wait.

Spend-capped: one batch is measured first, then only as many tracks are made
as fit in --budget (with a safety margin). Re-running continues each theme's
numbering, so the library grows month by month -- e.g. near the end of a
month, spend whatever free credit is left::

    modal run music_library_app.py --budget 20              # build / top up
    modal run music_library_app.py --budget 1 --measure-only  # one test batch
    modal run music_library_app.py --status                 # count tracks

The app is deployed WITHOUT any schedule, only so the month-end budget
planner (modal_app.budget_planner) can call ``top_up`` from the cloud with the
month's spare credit. Deploying it costs nothing; it only runs when called.
"""
from __future__ import annotations

import json
import logging
import math
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import modal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("music_library")

HERE = Path(__file__).parent
APP_DIR = "/root/app"
# scripts/ on this PC; inside the container the two modules are copied to APP_DIR.
sys.path[:0] = [str(HERE / "scripts"), APP_DIR]
import music_library as ML  # noqa: E402  (paths, seeds, layout)

VOLUME_NAME = "blackscreen-music"
MUSIC_DIR = "/music"

ACESTEP_REPO = "https://github.com/ServeurpersoCom/acestep.cpp"
ACESTEP_REF = "de858d8e1a94f0e1939cf9bdd8ff7d9631953077"
ACESTEP_DIR = "/opt/acestep.cpp"
ACESTEP_MODELS = "/opt/ai-models/acestep15"
ACESTEP_HF_REPO = "Serveurperso/ACE-Step-1.5-GGUF"
ACESTEP_FILES = ("vae-BF16.gguf", "Qwen3-Embedding-0.6B-Q8_0.gguf", ML.LIBRARY_MODEL)

GPU = "L4"
CPU_CORES, MEMORY_GIB = 2.0, 8
# Modal list prices (modal.com/pricing, 2026-11): L4 + CPU core + GiB, per second.
RATE_PER_SECOND = 0.000222 + CPU_CORES * 0.0000131 + MEMORY_GIB * 0.00000222
CONTAINER_OVERHEAD_S = 45   # start-up + model load not seen by the timer inside
SAFETY = 0.85               # spend at most this share of what's left of the budget
BATCH = 4                   # tracks per DiT batch (all the same length)
BATCHES_PER_CONTAINER = 4

_build = (
    f"git clone {ACESTEP_REPO} {ACESTEP_DIR} && cd {ACESTEP_DIR} "
    f"&& git checkout {ACESTEP_REF} && git submodule update --init --recursive "
    f"&& mkdir -p build && cd build "
    # 89 = the L4 only (3x faster to compile). libcuda isn't on the image
    # builder -- the driver arrives with the GPU at run time, so let the linker
    # leave its symbols unresolved (what llama.cpp's CUDA images do).
    f"&& cmake .. -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 -DGGML_NATIVE=OFF "
    f"-DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined -DCMAKE_BUILD_TYPE=Release "
    f"&& cmake --build . --config Release -j $(nproc) --target ace-synth"
)
_models = " && ".join(
    [f"mkdir -p {ACESTEP_MODELS}"]
    + [f"hf download {ACESTEP_HF_REPO} {f} --local-dir {ACESTEP_MODELS}" for f in ACESTEP_FILES]
    + [f"rm -rf {ACESTEP_MODELS}/.cache"]
)

image = (
    modal.Image.from_registry("nvidia/cuda:12.4.1-devel-ubuntu22.04", add_python="3.11")
    .apt_install("git", "cmake", "build-essential", "pkg-config")
    .pip_install("numpy>=1.26,<3", "soundfile>=0.14.0,<1", "huggingface_hub[cli]")
    .run_commands(_build)
    .run_commands(_models)
    .add_local_file(str(HERE / "scripts" / "acestep_audio.py"), f"{APP_DIR}/acestep_audio.py")
    .add_local_file(str(HERE / "scripts" / "music_library.py"), f"{APP_DIR}/music_library.py")
)
volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
app = modal.App("blackscreen-music")


def _render_batch(chunk, tmp):
    """Run one DiT batch; returns [(job, wav path)]."""
    paths = []
    for j, job in enumerate(chunk):
        p = Path(tmp) / f"r{j}.json"
        p.write_text(json.dumps(job["request"]), encoding="utf-8")
        paths.append(str(p))
    subprocess.run([f"{ACESTEP_DIR}/build/ace-synth", "--models", ACESTEP_MODELS,
                    "--request", *paths], check=True)
    return [(job, Path(tmp) / f"r{j}0.wav") for j, job in enumerate(chunk)]


@app.function(image=image, gpu=GPU, cpu=CPU_CORES, memory=MEMORY_GIB * 1024,
              volumes={MUSIC_DIR: volume}, timeout=60 * 60)
def make_tracks(jobs: list[dict]) -> dict:
    """Render jobs ({"path": "aether/void_drone/001", "seconds", "request"}) in
    DiT batches of BATCH; keep the ones that pass the audio check."""
    import acestep_audio as A
    import soundfile as sf

    t0, done, failed = time.time(), [], []
    for i in range(0, len(jobs), BATCH):
        chunk = jobs[i:i + BATCH]
        with tempfile.TemporaryDirectory() as tmp:
            try:
                rendered = _render_batch(chunk, tmp)
            except subprocess.CalledProcessError as e:
                failed += [(job["path"], f"ace-synth exit {e.returncode}") for job in chunk]
                continue
            for job, wav in rendered:
                try:
                    x, sr = sf.read(str(wav), always_2d=True)
                except (OSError, RuntimeError) as e:
                    failed.append((job["path"], f"unreadable: {e}"))
                    continue
                problems = A.check_audio(x, sr, job["seconds"])
                if problems:
                    failed.append((job["path"], "; ".join(problems)))
                    continue
                dest = Path(MUSIC_DIR) / f"{job['path']}.flac"
                dest.parent.mkdir(parents=True, exist_ok=True)
                sf.write(str(dest), x, sr, format="FLAC")
                meta = {**job["request"], "sample_rate": sr, "made": time.strftime("%Y-%m-%d")}
                dest.with_suffix(".json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
                done.append(job["path"])
    volume.commit()
    return {"done": done, "failed": failed, "seconds": time.time() - t0}


# ----------------------------------------------------------------- local side

def _load_channels():
    """{channel folder: themes module}, imported like the tests do."""
    import importlib.util
    mods = {}
    for slug in ML.CHANNEL_DIRS:
        sys.path.insert(0, str(HERE / slug))
        spec = importlib.util.spec_from_file_location(f"{slug}_themes", HERE / slug / "themes.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.path.pop(0)
        mods[slug] = mod
    return mods


def _existing():
    """Counter of tracks per 'slug/theme' already in the volume."""
    have = Counter()
    try:
        entries = volume.listdir("/", recursive=True)
    except Exception:  # noqa: BLE001 -- a brand-new, empty volume
        return have
    for e in entries:
        parts = e.path.strip("/").split("/")
        if len(parts) == 3 and parts[2].endswith(".flac"):
            have[f"{parts[0]}/{parts[1]}"] += 1
    return have


def _request(T, theme, slug, number, seconds):
    import acestep_audio as A
    import channel_kit as K
    key_root = None
    carrier = theme.get("tone") or theme.get("carrier")
    if carrier and T.synth_args(theme):
        key_root = K.key_root_for(str(carrier).split(",")[0])
    seed = ML.track_seed(slug, theme["key"], number)
    # Offset by the seed so the themes' first tracks don't all share one key.
    return A.build_request(K.acestep_caption(T, theme), seconds, seed, variant=number + seed % 12,
                           key_root=key_root, synth_model=ML.LIBRARY_MODEL)


def plan_jobs(count, seconds, have):
    """`count` new jobs, round-robin over every theme so the library grows
    evenly; each theme continues its own numbering after what exists."""
    mods = _load_channels()
    themes = [(slug, T, th) for slug, T in mods.items() for th in T.THEMES]
    nxt = {f"{slug}/{th['key']}": have[f"{slug}/{th['key']}"] + 1 for slug, _, th in themes}
    jobs = []
    while len(jobs) < count:
        for slug, T, th in themes:
            if len(jobs) >= count:
                break
            key = f"{slug}/{th['key']}"
            number = nxt[key]
            nxt[key] += 1
            jobs.append({"path": f"{key}/{ML.track_name(number)}", "seconds": seconds,
                         "request": _request(T, th, slug, number, seconds)})
    return jobs, len(themes)


def _cost(result):
    return (result["seconds"] + CONTAINER_OVERHEAD_S) * RATE_PER_SECOND


def _chunks(jobs, size):
    return [jobs[i:i + size] for i in range(0, len(jobs), size)]


def tracks_that_fit(budget: float, spent: float, per_track: float) -> int:
    """How many more tracks (whole containers of BATCH*BATCHES_PER_CONTAINER)
    fit in what is left of `budget`, with the SAFETY margin."""
    left = (budget - spent) * SAFETY
    size = BATCH * BATCHES_PER_CONTAINER
    per_container = size * per_track + CONTAINER_OVERHEAD_S * RATE_PER_SECOND
    return max(int(math.floor(left / per_container)), 0) * size


def spend(budget: float, seconds: int = ML.TRACK_SECONDS, measure_only: bool = False) -> dict:
    """Measure one batch, then make as many tracks as fit in `budget`."""
    if budget <= 0:
        raise ValueError("budget must be positive")
    have = _existing()
    jobs, n_themes = plan_jobs(BATCH, seconds, have)
    first = make_tracks.remote(jobs)
    spent, made, failed = _cost(first), len(first["done"]), len(first["failed"])
    log.info("measure: %d/%d tracks in %.0fs -> $%.4f", made, len(jobs), first["seconds"], spent)
    for path, why in first["failed"]:
        log.warning("  failed %s: %s", path, why)
    if not made:
        log.warning("the test batch made no usable track -- not spending more")
        return {"made": 0, "rejected": failed, "spent_usd": round(spent, 4)}
    per_track = (first["seconds"] / made) * RATE_PER_SECOND
    log.info("~$%.4f per %ds track on %s", per_track, seconds, GPU)
    n = 0 if measure_only else tracks_that_fit(budget, spent, per_track)
    if n > 0:
        for path in first["done"]:
            have[path.rsplit("/", 1)[0]] += 1
        jobs, _ = plan_jobs(n, seconds, have)
        log.info("making %d more tracks (~%.1f per theme over %d themes)", n, n / n_themes, n_themes)
        size = BATCH * BATCHES_PER_CONTAINER
        for result in make_tracks.map(_chunks(jobs, size), return_exceptions=True):
            if isinstance(result, Exception):
                log.warning("container failed: %s", result)
                continue
            spent += _cost(result)
            made += len(result["done"])
            failed += len(result["failed"])
    log.info("done: %d tracks made, %d rejected, est. spend $%.2f of $%.2f",
             made, failed, spent, budget)
    return {"made": made, "rejected": failed, "spent_usd": round(spent, 4)}


# The month-end budget planner (modal_app.budget_planner) calls this, so the
# library grows from spare credit with every PC switched off. CPU only: it
# plans the tracks and hands the rendering to make_tracks.
planner_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("numpy>=1.26,<3", "soundfile>=0.14.0,<1")
)
for _dir in ML.CHANNEL_DIRS:
    planner_image = planner_image.add_local_dir(
        str(HERE / _dir), f"/root/{_dir}",
        ignore=lambda p: p.suffix not in ("", ".py") or "__pycache__" in p.parts)


@app.function(image=planner_image, volumes={MUSIC_DIR: volume}, timeout=3 * 60 * 60,
              cpu=0.25, memory=1024)
def top_up(budget: float) -> dict:
    """Add as many library tracks as fit in `budget` US dollars."""
    return spend(budget)


@app.local_entrypoint()
def main(budget: float = 20.0, seconds: int = ML.TRACK_SECONDS, measure_only: bool = False,
         status: bool = False) -> None:
    if status:
        have = _existing()
        log.info("library: %d tracks over %d themes", sum(have.values()), len(have))
        for k in sorted(have):
            log.info("  %-40s %d", k, have[k])
        return
    if budget <= 0:
        raise SystemExit("--budget must be positive")
    spend(budget, seconds, measure_only)
