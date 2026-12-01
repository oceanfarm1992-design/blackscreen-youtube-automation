#!/usr/bin/env python3
"""
Fill the picture bank (scripts/picture_bank.py) for every scheduled upload in
the coming weeks: FLUX.1 [schnell] pictures + Depth Anything V2 Small depth
maps, on one GPU, models loaded once. Runs inside modal_app.make_picture_bank
(monthly, from the dispatcher) -- needs torch, diffusers, transformers and a
Hugging Face token that has accepted the FLUX.1 [schnell] terms (HF_TOKEN).

Idempotent: uploads that already have a picture are skipped, so re-running
only fills gaps.
"""
import hashlib
import importlib.util
import json
import os
import sys
import time
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import imagee_client  # noqa: E402  (topic scenes)
import picture_bank as PB  # noqa: E402

DEPTH_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"  # Apache-2.0 (Base/Large are NC)
STEPS = 4
COMMIT_EVERY = 15
# Real problems (text, people, too dark...) get up to PB.MAX_ATTEMPTS seeds; a
# "too similar" flag alone gets one retry -- on 2026-11-28 it was a false alarm
# every time it was checked by eye, and full retries doubled the batch cost.
SIMILAR_RETRIES = 1


def load_channels():
    """{channel folder: themes module} for the 7 channels."""
    import music_library as ML
    mods = {}
    for slug in ML.CHANNEL_DIRS:
        sys.path.insert(0, os.path.join(ROOT, slug))
        spec = importlib.util.spec_from_file_location(f"{slug}_themes",
                                                      os.path.join(ROOT, slug, "themes.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.path.pop(0)
        mods[slug] = mod
    return mods


def seed_for(slug, day, fmt, attempt, part=1):
    fmt = fmt if part <= 1 else f"{fmt}#{part}"  # part 1 keeps its original seeds
    h = hashlib.sha256(f"picture|{slug}|{day.isoformat()}|{fmt}|{attempt}".encode()).digest()
    return int.from_bytes(h[:6], "big")


def existing_fingerprints(bank, slug):
    d = os.path.join(bank, slug)
    out = []
    if not os.path.isdir(d):
        return out
    for name in os.listdir(d):
        if name.endswith(".json"):
            try:
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    out.append(int(json.load(f)["fingerprint"], 16))
            except (OSError, ValueError, KeyError):
                continue
    return out


def _salt(job):
    return zlib.crc32(f"{job['slug']}|{job['theme']['key']}|{job['fmt']}".encode()) % 997


def content_problems(img, detector):
    """Everything wrong with a candidate picture: quality, text, people."""
    rgb = np.asarray(img)
    problems = PB.quality_problems(rgb)
    words = PB.text_found(rgb)
    if words:
        problems.append(f"text in picture: {' '.join(words[:5])}")
    people = PB.people_found(detector(img), img.size)
    if people:
        problems.append(f"people in picture: {people}")
    return problems


def _best_picture(pipe, torch, detector, job, prompt, others):
    """Try up to MAX_ATTEMPTS seeds; keep the first clean, unique picture (or
    the least-bad one). Returns (PIL image, seed, problems, similar)."""
    gw, gh = PB.GEN_SIZES[job["fmt"]]
    best = None
    for attempt in range(PB.MAX_ATTEMPTS):
        seed = seed_for(job["slug"], job["day"], job["fmt"], attempt, job.get("part", 1))
        img = pipe(prompt, width=gw, height=gh, guidance_scale=0.0, num_inference_steps=STEPS,
                   max_sequence_length=256,
                   generator=torch.Generator("cuda").manual_seed(seed)).images[0]
        img = PB.center_crop(img.convert("RGB"), PB.SIZES[job["fmt"]])
        problems = content_problems(img, detector)
        similar = PB.too_similar(PB.fingerprint(np.asarray(img)), others)
        score = (len(problems), similar)
        if best is None or score < best[0]:
            best = (score, img, seed, problems, similar)
        if not problems and (not similar or attempt >= SIMILAR_RETRIES):
            break  # "similar" alone (often a false alarm on dark scenes): one retry only
    _, img, seed, problems, similar = best
    return img, seed, problems, similar


def _save(bank, job, img, depth_img, meta):
    base = PB.stem(bank, job["slug"], job["day"], job["fmt"], job.get("part", 1))
    os.makedirs(os.path.dirname(base), exist_ok=True)
    img.save(base + ".png", optimize=True)
    depth_img.save(base + "_depth.png", optimize=True)
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)


def _needs_remake(png, detector, log):
    """An existing bank picture with text or people in it gets remade."""
    from PIL import Image
    with Image.open(png) as im:
        problems = [p for p in content_problems(im.convert("RGB"), detector)
                    if p.startswith(("text", "people"))]
    if problems:
        log(f"  {os.path.relpath(png, os.path.dirname(os.path.dirname(png)))}: "
            f"{'; '.join(problems)} -> remaking")
    return bool(problems)


def _todo(bank, start, days, detector, log, recheck=True):
    """Uploads with no picture yet, plus (with `recheck`) existing pictures that
    fail the text/people checks (deleted here so they are made again)."""
    jobs = []
    for j in PB.upcoming(load_channels(), start, days):
        base = PB.stem(bank, j["slug"], j["day"], j["fmt"], j.get("part", 1))
        if os.path.isfile(base + ".png"):
            if not recheck or not _needs_remake(base + ".png", detector, log):
                continue
            for ext in (".png", "_depth.png", ".json"):
                if os.path.exists(base + ext):
                    os.remove(base + ext)
        jobs.append(j)
    return jobs


def run(bank, start, days, commit=lambda: None, log=print, max_seconds=None, recheck=True):
    """Make every missing (or failing) picture for uploads in [start, start+days),
    nearest day first. With `max_seconds`, stop cleanly (between pictures) once
    that much time has been used -- how the month-end top-up keeps to its budget.
    `recheck=False` skips re-checking pictures already in the bank (top-ups)."""
    import torch
    from diffusers import FluxPipeline
    from transformers import pipeline as hf_pipeline

    t0 = time.time()
    detector = hf_pipeline("object-detection", model=PB.PERSON_MODEL, device=0)
    jobs = _todo(bank, start, days, detector, log, recheck)
    log(f"{len(jobs)} picture(s) to make for {start} .. +{days} days")
    if max_seconds is not None and time.time() - t0 > max_seconds:
        log(f"time budget ({max_seconds:.0f}s) used before any picture: stopping")
        jobs = []
    if not jobs:
        commit()
        return {"made": 0, "flagged": 0, "seconds": time.time() - t0}
    pipe = FluxPipeline.from_pretrained(PB.MODEL_ID, torch_dtype=torch.bfloat16).to("cuda")
    depth = hf_pipeline("depth-estimation", model=DEPTH_MODEL, device=0)
    log(f"models loaded in {time.time() - t0:.0f}s")
    prints = {}
    made = flagged = 0
    for n, job in enumerate(jobs, 1):
        if max_seconds is not None and time.time() - t0 > max_seconds:
            log(f"time budget ({max_seconds:.0f}s) used: stopping, {len(jobs) - n + 1} left for later")
            break
        others = prints.setdefault(job["slug"], existing_fingerprints(bank, job["slug"]))
        scene = imagee_client.TOPIC_SCENES.get(job["topic"], imagee_client.TOPIC_SCENES["neutral"])
        prompt = PB.prompt_for(job["theme"], scene,
                               PB.prompt_number(job["volume"], job.get("part", 1)), _salt(job))
        img, seed, problems, similar = _best_picture(pipe, torch, detector, job, prompt, others)
        depth_img = depth(img)["depth"].convert("L").resize(img.size)
        fp = PB.fingerprint(np.asarray(img))
        others.append(fp)
        _save(bank, job, img, depth_img, {
            "model": PB.MODEL_LABEL, "prompt": prompt, "seed": seed, "steps": STEPS,
            "theme": job["theme"]["key"], "volume": job["volume"], "fmt": job["fmt"],
            "part": job.get("part", 1),
            "day": job["day"].isoformat(), "fingerprint": f"{fp:016x}",
            "problems": problems, "similar": similar, "made": time.strftime("%Y-%m-%d")})
        made += 1
        flagged += bool(problems or similar)
        log(f"[{n}/{len(jobs)}] {job['slug']} {job['day']} {job['fmt']} "
            f"#{job.get('part', 1)} {job['theme']['key']}"
            + (f"  ! kept despite: {problems or 'similar'}" if problems or similar else ""))
        if n % COMMIT_EVERY == 0:
            commit()
    commit()
    took = time.time() - t0
    log(f"made {made} picture(s) ({flagged} flagged) in {took:.0f}s")
    return {"made": made, "flagged": flagged, "seconds": took}
