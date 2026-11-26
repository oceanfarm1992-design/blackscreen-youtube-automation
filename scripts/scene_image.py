#!/usr/bin/env python3
"""
Unique scene image(s) per upload, which make_animated_video.py then animates
with our own code. Two sources, in this order:

  1. our own image repo, oceanfarm1992-design/imagee (SDXS-512 + Real-ESRGAN
     on the runner's CPU, free) -- when the workflow has set it up
     (IMAGEE_PY + IMAGEE_DIR);
  2. FLUX schnell on Replicate (black-forest-labs/flux-schnell, Apache-2.0,
     ~$0.003 an image) for any picture imagee didn't deliver (REPLICATE_API_KEY).

--shots N makes N pictures of the same place (a long video's story) in one
go; --out and --info then contain "{i}".

The prompt is the theme's scene (themes.SCENE_PROMPTS, else its name and
description) plus this upload's own time of day, light, season and camera
framing, picked from the seed -- so no two uploads ask for the same picture.

The image is checked (size, not blank or blacked out by the safety filter)
and the script exits non-zero on any failure: the caller then keeps the
generated-cloud animation for that upload, so a video is never lost.

Needs imagee (IMAGEE_PY + IMAGEE_DIR) and/or REPLICATE_API_KEY (or
REPLICATE_API_TOKEN) in the environment.

Usage:
    python scripts/scene_image.py --prompt "..." --aspect 9:16 --seed 123 \
        --out scene.png --info scene_info.json
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

MODEL = "black-forest-labs/flux-schnell"
API = f"https://api.replicate.com/v1/models/{MODEL}/predictions"
TIMEOUT = 60

TIMES = ("at dawn with soft mist", "on a quiet grey morning", "in warm late-afternoon light",
         "at golden hour", "at blue hour", "under a moonlit night sky", "at dusk with fading light",
         "on an overcast afternoon")
SEASONS = ("in early spring", "in high summer", "in autumn", "in late autumn", "in a mild winter")
FRAMINGS = ("wide establishing view", "medium view", "view through a window",
            "low-angle view", "close view with shallow depth of field", "view from a sheltered porch")
STYLE = ("photorealistic, cinematic, calm and peaceful, soft natural light, highly detailed, "
         "no people, no animals, no text, no letters, no watermark, no logo")


# A theme that already names a time of day, or implies a season, keeps it.
_HAS_TIME = ("dawn", "morning", "noon", "afternoon", "golden hour", "dusk", "twilight",
             "evening", "night", "moonlit", "sunset", "sunrise", "midnight", "blue hour")
_HAS_SEASON = ("spring", "summer", "autumn", "winter", "snow", "wildflower", "blossom",
               "roses", "meadow")


NO_TEXT = "no people, no animals, no text, no letters, no watermark, no logo"


def build_prompt(scene, seed, variant=None, framings=FRAMINGS, times=TIMES, seasons=SEASONS,
                 style=STYLE, shot=0):
    """The scene plus this upload's own framing, and a time of day and season
    unless the scene already sets them (no 'twilight ... at golden hour').
    A channel can narrow or switch off framings/times/seasons (e.g. space:
    no seasons, no porches) and set its own style (e.g. digital painting).
    shot = 1, 2, ...: another picture of the SAME place for a long video's
    story -- same time and season, the next framing."""
    v = int(variant) if variant is not None else int(seed)
    s = abs(int(seed))
    low = scene.lower()
    has_framing = bool(re.match(r"(close|wide|medium|low-angle)?\s*view\b", low))
    has_time = any(w in low for w in _HAS_TIME) or re.search(r"\b\d{1,2}\s*(am|pm)\b", low)
    parts = [f"{framings[(v * 5 + s + int(shot)) % len(framings)]} of {scene}"
             if framings and not has_framing else scene]
    if times and not has_time:
        parts.append(times[(v * 3 + s // 7) % len(times)])
    if seasons and not any(w in low for w in _HAS_SEASON):
        parts.append(seasons[(v + s // 11) % len(seasons)])
    if NO_TEXT not in style:
        style = f"{style}, {NO_TEXT}"
    return ", ".join(parts + [style])


def _options(value, default):
    """CLI list option: absent -> default, 'none' -> (), else '|'-separated."""
    if value is None:
        return default
    return () if value.strip().lower() == "none" else tuple(x.strip() for x in value.split("|") if x.strip())


IMAGEE_MODEL = "SDXS-512"


def imagee_ready(env=None):
    """The workflow has fetched and installed our imagee repo."""
    env = os.environ if env is None else env
    py, d = env.get("IMAGEE_PY", ""), env.get("IMAGEE_DIR", "")
    return bool(py and os.path.exists(py) and d and os.path.exists(os.path.join(d, "generate.py")))


def imagee_prompt(prompt):
    """SDXS reads only the first ~77 tokens and has no negative prompt, so
    'no people, no text ...' would only waste words (or even add people)."""
    return prompt.replace(", " + NO_TEXT, ", empty and quiet").replace(NO_TEXT, "empty and quiet")


def generate_imagee(prompts, aspect, seed, env=None, timeout=1800):
    """One image (bytes) or None per prompt, from imagee's generate.py --
    one call for all prompts, so the model loads once."""
    env = os.environ if env is None else env
    size = "1920x1080" if aspect == "16:9" else "1080x1920"
    with tempfile.TemporaryDirectory() as out:
        cmd = [env["IMAGEE_PY"], os.path.join(env["IMAGEE_DIR"], "generate.py"),
               "--prompt", json.dumps([imagee_prompt(p) for p in prompts]),
               "--size", size, "--seed", str(int(seed) % 2_147_483_647), "--out", out]
        subprocess.run(cmd, check=True, timeout=timeout)
        with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        found = [None] * len(prompts)
        for row in manifest:
            i = int(row["file"].split("-", 1)[0]) - 1       # files are NNN-KK-slug.png
            if 0 <= i < len(prompts) and found[i] is None:
                with open(os.path.join(out, row["file"]), "rb") as f:
                    found[i] = f.read()
        return found


def _key():
    return (os.environ.get("REPLICATE_API_KEY") or os.environ.get("REPLICATE_API_TOKEN") or "").strip()


def _call(url, key, body=None):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Prefer": "wait=55"},
        method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=TIMEOUT + 10) as r:
        return json.loads(r.read().decode())


def generate(prompt, aspect, seed, key):
    """Image bytes from Replicate (waits for the prediction to finish)."""
    pred = _call(API, key, {"input": {
        "prompt": prompt, "aspect_ratio": aspect, "num_outputs": 1,
        "output_format": "png", "seed": int(seed) % 2_147_483_647, "go_fast": True,
        "megapixels": "1"}})
    deadline = time.time() + 180
    while pred.get("status") not in ("succeeded", "failed", "canceled"):
        if time.time() > deadline:
            raise RuntimeError("prediction timed out")
        time.sleep(2)
        pred = _call(pred["urls"]["get"], key)
    if pred["status"] != "succeeded":
        raise RuntimeError(f"prediction {pred['status']}: {pred.get('error')}")
    out = pred["output"]
    url = out[0] if isinstance(out, list) else out
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return r.read()


def check_image(data, aspect):
    """List of problems (empty = usable)."""
    import numpy as np
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception as e:
        return [f"not an image ({e})"]
    problems = []
    w, h = img.size
    if min(w, h) < 512:
        problems.append(f"too small ({w}x{h})")
    want_portrait = aspect == "9:16"
    if (h > w) != want_portrait:
        problems.append(f"wrong orientation ({w}x{h} for {aspect})")
    a = np.asarray(img, dtype=np.float32)
    if a.mean() < 8:
        problems.append("blank/black image (safety filter?)")
    if a.std() < 6:
        problems.append("flat image with no detail")
    return problems


def make_pictures(prompts, aspect, seeds, env=None):
    """[(bytes, model) or None] per prompt: imagee first, Replicate for the
    rest. Every picture is checked before it counts."""
    env = os.environ if env is None else env
    got = [None] * len(prompts)
    if imagee_ready(env):
        try:
            for i, data in enumerate(generate_imagee(prompts, aspect, seeds[0], env)):
                problems = check_image(data, aspect) if data else ["no image"]
                if problems:
                    print(f"  imagee picture {i + 1} rejected: " + "; ".join(problems))
                else:
                    got[i] = (data, IMAGEE_MODEL)
        except Exception as e:
            print(f"  imagee failed ({e}); trying Replicate")
    key = (env.get("REPLICATE_API_KEY") or env.get("REPLICATE_API_TOKEN") or "").strip()
    for i, prompt in enumerate(prompts):
        if got[i] or not key:
            continue
        try:
            data = generate(prompt, aspect, seeds[i], key)
        except urllib.error.HTTPError as e:
            print(f"  Replicate HTTP {e.code} for picture {i + 1}: {e.read()[:300]!r}")
            continue
        except Exception as e:
            print(f"  Replicate failed for picture {i + 1}: {e}")
            continue
        problems = check_image(data, aspect)
        if problems:
            print(f"  Replicate picture {i + 1} rejected: " + "; ".join(problems))
        else:
            got[i] = (data, "FLUX schnell")
    return got


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--prompt", required=True, help="the theme's scene, e.g. 'a mossy creek'")
    p.add_argument("--framings", default=None, help="'|'-separated, or 'none'")
    p.add_argument("--times", default=None, help="'|'-separated, or 'none'")
    p.add_argument("--seasons", default=None, help="'|'-separated, or 'none'")
    p.add_argument("--style", default=None, help="the channel's image style")
    p.add_argument("--aspect", default="9:16", choices=["9:16", "16:9"])
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--variant", type=int, default=None)
    p.add_argument("--shot", type=int, default=0,
                   help="picture N of the same place (next framing, own seed)")
    p.add_argument("--shots", type=int, default=1,
                   help="make this many pictures of the same place (--out/--info contain '{i}')")
    p.add_argument("--out", required=True)
    p.add_argument("--info", default=None)
    args = p.parse_args()

    if not imagee_ready() and not _key():
        sys.exit("no imagee and no REPLICATE_API_KEY -- keeping the generated-cloud animation")
    if args.shots > 1 and "{i}" not in args.out:
        p.error("--shots needs '{i}' in --out")
    shots = list(range(args.shot, args.shot + args.shots))
    opts = dict(framings=_options(args.framings, FRAMINGS), times=_options(args.times, TIMES),
                seasons=_options(args.seasons, SEASONS), style=args.style or STYLE)
    prompts = [build_prompt(args.prompt, args.seed, args.variant, shot=k, **opts) for k in shots]
    for k, prompt in zip(shots, prompts):
        print(f"Scene prompt {k}: {prompt}")
    got = make_pictures(prompts, args.aspect, [args.seed + 7919 * k for k in shots])
    written = 0
    for k, prompt, res in zip(shots, prompts, got):
        if not res:
            continue
        data, model = res
        out = args.out.replace("{i}", str(k))
        with open(out, "wb") as f:
            f.write(data)
        written += 1
        print(f"Wrote {out} ({model})")
        if args.info:
            with open(args.info.replace("{i}", str(k)), "w", encoding="utf-8") as f:
                json.dump({"model": model, "scene": args.prompt, "prompt": prompt, "shot": k}, f)
    if not written:
        sys.exit("no usable scene image -- keeping the generated-cloud animation")


if __name__ == "__main__":
    main()
