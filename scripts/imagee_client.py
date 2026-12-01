#!/usr/bin/env python3
"""
Optional: an AI picture for each video, made by the "imagee" Modal app
(one-step SDXS text-to-image + Real-ESRGAN upscale, on CPU -- see
C:\\Calude Apps\\imagee\\modal_app.py).

One scene per upload, at the video's own size (1920x1080 feature, 1080x1920
Short), plus its depth map (imagee's depth_map). make_animated_video.py
--image/--depth then animates the picture itself (scripts/image_animation.py),
and a feature's thumbnail reuses it behind the headline.

Never blocks a video: imagee off (IMAGEE_APP unset), Modal unreachable, a
timeout, a wrong-sized answer -- all just keep the generative-cloud animation
and the usual thumbnail (a failed depth map only flattens the parallax). Set IMAGEE_APP to the deployed app's name ("imagee") to turn it on;
modal_app.py does that for the Modal runs. GitHub Actions and local runs leave
it unset.
"""
import os

APP_ENV = "IMAGEE_APP"
FUNCTION = "generate"
DEPTH_FUNCTION = "depth_map"
SEED_MODULUS = 2 ** 31  # imagee seeds are plain ints; render seeds are 56-bit

# What each theme topic (themes.topic_for) looks like as a scene.
TOPIC_SCENES = {
    "fire": "warm glowing embers and soft candlelight in a dark quiet room",
    "water": "gentle rain and still water reflecting soft light at night",
    "wind": "soft mist drifting through a quiet landscape at dusk",
    "void": "a deep starry night sky with a faint distant nebula",
    "stone": "ancient stone architecture lit by pale moonlight",
    "neutral": "a calm, dark, peaceful landscape at night",
}
STYLE = ("cinematic, moody, dark ambient atmosphere, soft light, deep shadows, "
         "highly detailed, peaceful, empty and quiet")


def enabled(env=None):
    env = os.environ if env is None else env
    return bool(env.get(APP_ENV, "").strip())


def scene_prompt(theme_name, topic):
    """Theme name first (it carries the subject: 'Candlelit Study', 'Night
    Drive'), then the topic's scene and the shared dark-ambient style."""
    scene = TOPIC_SCENES.get(topic, TOPIC_SCENES["neutral"])
    return f"{theme_name}, {scene}, {STYLE}"


def _call_imagee(app, prompt, width, height, seed):
    import modal  # only needed when imagee is on
    fn = modal.Function.from_name(app, FUNCTION)
    return fn.remote(prompt=prompt, size=f"{width}x{height}", seed=int(seed) % SEED_MODULUS)


def _call_depth(app, png):
    import modal
    return modal.Function.from_name(app, DEPTH_FUNCTION).remote(png)


def _check_size(path, width, height):
    from PIL import Image
    with Image.open(path) as img:
        if img.size != (width, height):
            raise ValueError(f"imagee returned {img.size[0]}x{img.size[1]}, "
                             f"wanted {width}x{height}")


def generate_scene(prompt, width, height, seed, out_path, env=None):
    """Write one width x height PNG to out_path and return it, or None when
    imagee is off or anything fails (the caller then renders without it)."""
    env = os.environ if env is None else env
    app = env.get(APP_ENV, "").strip()
    if not app:
        return None
    try:
        result = _call_imagee(app, prompt, width, height, seed)
        first = result["manifest"][0]["file"]
        with open(out_path, "wb") as f:
            f.write(result["files"][first])
        _check_size(out_path, width, height)
    except Exception as e:  # noqa: BLE001 -- an optional extra must never stop an upload
        print(f"  ! imagee scene failed ({type(e).__name__}: {e}); "
              "using the plain animation")
        if os.path.exists(out_path):
            os.remove(out_path)
        return None
    print(f"  imagee scene {width}x{height}: {prompt!r} -> {out_path}")
    return out_path


def generate_depth(scene_path, out_path, env=None):
    """The scene's depth map (grayscale PNG, same size, brighter = nearer) for
    the parallax camera, or None -- the animation then assumes near = bottom."""
    env = os.environ if env is None else env
    app = env.get(APP_ENV, "").strip()
    if not app or not scene_path:
        return None
    try:
        from PIL import Image
        with open(scene_path, "rb") as f:
            png = _call_depth(app, f.read())
        with open(out_path, "wb") as f:
            f.write(png)
        with Image.open(scene_path) as scene, Image.open(out_path) as depth:
            if depth.size != scene.size:
                raise ValueError(f"depth {depth.size} != scene {scene.size}")
    except Exception as e:  # noqa: BLE001 -- optional extra, never blocks a video
        print(f"  ! imagee depth failed ({type(e).__name__}: {e}); "
              "animating without a depth map")
        if os.path.exists(out_path):
            os.remove(out_path)
        return None
    print(f"  imagee depth -> {out_path}")
    return out_path
