#!/usr/bin/env python3
"""
Animate ONE still picture -- the upload's imagee scene -- into a unique,
loopable clip, on CPU. Used by make_animated_video.py --image.

Everything that moves comes out of the picture itself:
  * depth map (imagee's depth_map, Depth Anything V2) -> a slow 2.5D camera:
    near things slide against far things (parallax) while the view breathes
    in and out;
  * its bright areas -> lights that breathe, flicker (fire) or twinkle (void);
  * its own colours -> the mist drifting through the far distance and the
    particles floating over it (embers, bubbles, seeds, stars, dust);
  * the theme's topic -> how all of that moves (water ripples, wind sways,
    fire flickers, void barely stirs).
The seed (and the Vol. number) varies the camera path, speeds and strengths,
so even two uploads of one picture would not move alike.

periodic=True snaps every motion to whole cycles over the clip, so an
hour-long segment loops back-to-back without a visible jump.

Frames are rendered at the internal size (make_animated_video upscales them)
with OpenCV's remap: one warp of the picture per frame, ~20-40 ms at 960x540.
"""
import cv2
import numpy as np
from PIL import Image

from make_animated_video import FPS, _cycles, _Motes, _periodic_noise

BASE_ZOOM = 1.06  # crop in a little so the camera never shows the picture's edge
# Shorts (vertical, not looped): a cinematic camera move over the whole clip --
# push-in of 12-18% and a glide of 2.5-3.5% of the frame (plus depth parallax).
CINEMATIC_PUSH = (0.12, 0.18)
CINEMATIC_GLIDE = (0.025, 0.035)

# How the picture moves, per topic. parallax/zoom are fractions of the frame;
# cam_hz/zoom_hz are camera rates; sway/ripple are px at the internal size;
# light_* drive the bright areas; mist is the fog layer's strength.
MOTION = {
    "neutral": dict(parallax=0.020, zoom=0.030, cam_hz=1 / 80, zoom_hz=1 / 110, sway=0.8,
                    ripple=0.0, light_amp=0.07, light_hz=(0.05, 0.11), mist=0.10, motes=0.6),
    "fire": dict(parallax=0.012, zoom=0.020, cam_hz=1 / 110, zoom_hz=1 / 140, sway=0.5,
                 ripple=0.0, light_amp=0.18, light_hz=(0.7, 1.6), mist=0.05, motes=0.9),
    "water": dict(parallax=0.018, zoom=0.025, cam_hz=1 / 90, zoom_hz=1 / 120, sway=0.6,
                  ripple=1.3, light_amp=0.09, light_hz=(0.15, 0.4), mist=0.12, motes=0.45),
    "wind": dict(parallax=0.022, zoom=0.025, cam_hz=1 / 70, zoom_hz=1 / 100, sway=1.8,
                 ripple=0.0, light_amp=0.06, light_hz=(0.08, 0.2), mist=0.16, motes=0.7),
    "void": dict(parallax=0.010, zoom=0.035, cam_hz=1 / 140, zoom_hz=1 / 160, sway=0.3,
                 ripple=0.0, light_amp=0.14, light_hz=(0.2, 0.9), mist=0.07, motes=0.9),
    "stone": dict(parallax=0.016, zoom=0.025, cam_hz=1 / 100, zoom_hz=1 / 130, sway=0.4,
                  ripple=0.0, light_amp=0.05, light_hz=(0.03, 0.08), mist=0.13, motes=0.5),
}


def _smoothstep(x, a, b):
    t = np.clip((x - a) / max(b - a, 1e-6), 0, 1)
    return t * t * (3 - 2 * t)


def _load(path, iw, ih, mode):
    with Image.open(path) as img:
        return np.asarray(img.convert(mode).resize((iw, ih), Image.LANCZOS))


def load_picture(picture_path, depth_path, iw, ih):
    """(rgb uint8 HxWx3, depth float32 HxW 0..1, brighter = nearer). With no
    depth map, assume a landscape: far at the top, near at the bottom."""
    rgb = _load(picture_path, iw, ih, "RGB")
    if depth_path:
        depth = _load(depth_path, iw, ih, "L").astype(np.float32) / 255.0
        depth = cv2.GaussianBlur(depth, (0, 0), max(1.0, iw / 400))  # soften edge tearing
    else:
        depth = np.repeat(np.linspace(0.0, 1.0, ih, dtype=np.float32)[:, None], iw, axis=1)
    return rgb, depth


def picture_colors(rgb):
    """(mist tint, particle colour) as 0..255 floats, taken from the picture:
    its overall mid-tone colour, and the colour of its brightest areas."""
    px = rgb.reshape(-1, 3).astype(np.float32)
    lum = px @ np.array([0.299, 0.587, 0.114], np.float32)
    mid = px[(lum > np.percentile(lum, 30)) & (lum < np.percentile(lum, 80))]
    top = px[lum >= np.percentile(lum, 98)]
    mist = mid.mean(axis=0) if len(mid) else px.mean(axis=0)
    glow = top.mean(axis=0) if len(top) else px.max(axis=0)
    mist = mist + (255 - mist) * 0.45  # lighter than the scene, still its hue
    glow = glow + (255 - glow) * 0.30
    return mist.astype(np.float32), glow.astype(np.float32)


class _Scroll:
    """A tileable texture scrolled at a fixed velocity (whole laps per clip
    when periodic, so it ends where it began)."""

    def __init__(self, tex, speed, angle, D, periodic):
        self.H, self.W = tex.shape
        self.tex = np.tile(tex, (2, 2))
        self.vx = _cycles(np.cos(angle) * speed / self.W, D, periodic) * self.W
        self.vy = _cycles(np.sin(angle) * speed / self.H, D, periodic) * self.H
        if periodic and self.vx == 0 and self.vy == 0:
            self.vx = self.W / D

    def __call__(self, t):
        ox = int(round(self.vx * t)) % self.W
        oy = int(round(self.vy * t)) % self.H
        return self.tex[oy:oy + self.H, ox:ox + self.W]


def _wave(rng, hz_range, D, periodic, n=3):
    """Sum of a few slow sines in -1..1 (whole cycles over the clip if periodic)."""
    freqs = [_cycles(f, D, periodic, 1) for f in rng.uniform(*hz_range, n)]
    phases = rng.uniform(0, 2 * np.pi, n)
    weights = rng.uniform(0.5, 1.0, n)
    weights /= weights.sum()

    def at(t):
        return float(sum(w * np.sin(2 * np.pi * f * t + p) for f, p, w in zip(freqs, phases, weights)))
    return at


def pick_motion(seed, topic, variant=None):
    """This render's motion settings: the topic's, each scaled per seed."""
    rng = np.random.default_rng([abs(int(seed)) % (2 ** 63), 31337, int(variant or 0)])
    base = MOTION.get(topic, MOTION["neutral"])
    m = {k: (v * float(rng.uniform(0.8, 1.2)) if isinstance(v, float) else v)
         for k, v in base.items()}
    m["topic"] = topic if topic in MOTION else "neutral"
    return m, rng


class _PictureAnimator:
    """frame at time t -> HxWx3 uint8. All per-frame work is OpenCV calls on
    precomputed float32 planes (NumPy 3-channel broadcasting is ~5x slower)."""

    def __init__(self, picture_path, depth_path, D, iw, ih, seed, topic, periodic, variant, dim,
                 cinematic=False):
        self.m, rng = pick_motion(seed, topic, variant)
        self.dim = float(dim)
        rgb, depth = load_picture(picture_path, depth_path, iw, ih)
        self.rgb = np.ascontiguousarray(rgb)
        self._setup_camera(rng, depth, D, iw, ih, periodic)
        # sway/ripple amounts are tuned in pixels at a 960 px frame: scale them
        # so a full-size (1080/1920 px) render moves the same, relatively.
        self.px_scale = max(iw, ih) / 960.0
        self.sway_px = float(self.m["sway"]) * self.px_scale
        self._setup_life(rng, D, iw, ih, periodic)
        self._setup_light(rng, rgb, D, iw, ih, periodic)
        self._setup_layers(rng, rgb, depth, D, iw, ih, periodic)
        self.D = float(D)
        self._setup_cinematic(rng, iw, ih, cinematic and not periodic)

    def _setup_camera(self, rng, depth, D, iw, ih, periodic):
        """Parallax drift (near pixels move most) + a breathing zoom."""
        m = self.m
        self.gx, self.gy = np.meshgrid(np.arange(iw, dtype=np.float32),
                                       np.arange(ih, dtype=np.float32))
        self.cx, self.cy = (iw - 1) / 2.0, (ih - 1) / 2.0
        self.par = np.ascontiguousarray(depth - np.percentile(depth, 35), np.float32)
        self.fx = _cycles(m["cam_hz"] * rng.uniform(0.8, 1.25), D, periodic, 1)
        self.fy = _cycles(m["cam_hz"] * rng.uniform(0.5, 0.9), D, periodic, 1)
        self.fz = _cycles(m["zoom_hz"], D, periodic, 1)
        self.px, self.py, self.pz = (float(v) for v in rng.uniform(0, 2 * np.pi, 3))
        self.amp_x, self.amp_y = m["parallax"] * iw, m["parallax"] * 0.45 * ih

    def _setup_life(self, rng, D, iw, ih, periodic):
        """A slow haze/sway flow everywhere; ripples on the lower water."""
        self.flow = [_Scroll(_periodic_noise(iw, ih, rng, tilt=1.4, sigma_frac=0.05) * 2 - 1,
                             rng.uniform(2, 6), rng.uniform(0, 2 * np.pi), D, periodic)
                     for _ in range(2)]
        self.ripple = None
        if self.m["ripple"]:
            lam = rng.uniform(0.015, 0.03) * ih
            water = _smoothstep(self.gy / ih, 0.55, 0.8) * self.m["ripple"] * self.px_scale
            phase = 2 * np.pi * self.gy / lam + rng.uniform(0, 2 * np.pi)
            # sin(A - B) = sin A cos B - cos A sin B: two scaled adds per frame
            self.ripple = (np.ascontiguousarray(water * np.sin(phase), np.float32),
                           np.ascontiguousarray(water * np.cos(phase), np.float32),
                           _cycles(rng.uniform(0.25, 0.5), D, periodic, 1))

    def _setup_light(self, rng, rgb, D, iw, ih, periodic):
        """The picture's bright areas breathe / flicker / twinkle."""
        lum = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32) / 255.0
        lo, hi = np.percentile(lum, 82), np.percentile(lum, 99.5)
        mask = cv2.GaussianBlur(_smoothstep(lum, lo, hi).astype(np.float32), (0, 0),
                                max(1.0, iw / 300))
        self.highlight = (np.clip(mask, 0, 1) * 255).astype(np.uint8)
        self.light_tex = _Scroll(_periodic_noise(iw, ih, rng, tilt=1.2, sigma_frac=0.08) * 2 - 1,
                                 rng.uniform(4, 12) * (3 if self.m["topic"] == "fire" else 1),
                                 rng.uniform(0, 2 * np.pi), D, periodic)
        self.light_wave = _wave(rng, self.m["light_hz"], D, periodic)
        self.breath = _wave(rng, (0.01, 0.03), D, periodic, 2)

    def _setup_layers(self, rng, rgb, depth, D, iw, ih, periodic):
        """Mist in the distance and particles on top, in the picture's colours."""
        mist_rgb, glow_rgb = picture_colors(rgb)
        tex = _periodic_noise(iw, ih, rng, tilt=rng.uniform(1.3, 2.0),
                              sigma_frac=rng.uniform(0.02, 0.04))
        tex = (np.clip((tex - 0.4) / 0.6, 0, 1) ** 1.5).astype(np.float32)
        self.mist = _Scroll(tex, rng.uniform(3, 9), rng.uniform(0, 2 * np.pi), D, periodic)
        far = ((1.0 - depth) ** 1.5).astype(np.float32)
        self.mist_k = cv2.merge([far * np.float32(self.m["mist"] * c * self.dim) for c in mist_rgb])
        self.motes = _Motes(iw, ih, rng, self.m["topic"], D, periodic)
        self.mote_rgb = tuple(float(c * self.m["motes"] * self.dim) for c in glow_rgb) + (0.0,)

    def camera(self, t):
        """(inv zoom, parallax x, parallax y, frame shift x, frame shift y) at t.
        Calm: a breathing zoom + small drift (loop-safe). Cinematic (Shorts):
        also a slow push-in and a glide across the picture over the whole
        clip -- near things sliding past far ones, like a moving camera."""
        two_pi = 2 * np.pi
        s = BASE_ZOOM * (1 + self.m["zoom"] * (0.5 - 0.5 * np.cos(two_pi * self.fz * t + self.pz)))
        ox = float(self.amp_x * np.sin(two_pi * self.fx * t + self.px))
        oy = float(self.amp_y * np.sin(two_pi * self.fy * t + self.py))
        shift_x = shift_y = 0.0
        if self.cinematic:
            ease = 0.5 - 0.5 * np.cos(np.pi * min(t / self.D, 1.0))  # 0 -> 1, soft ends
            s *= 1 + self.push * ease
            travel = ease - 0.5
            ox += self.travel_x * travel
            oy += self.travel_y * travel
            shift_x, shift_y = self.glide_x * travel, self.glide_y * travel
        return float(1.0 / s), ox, oy, float(shift_x), float(shift_y)

    def _setup_cinematic(self, rng, iw, ih, cinematic):
        """Shorts' camera move: push-in amount and glide direction per seed."""
        self.cinematic = bool(cinematic)
        angle = rng.uniform(0, 2 * np.pi)
        self.push = float(rng.uniform(*CINEMATIC_PUSH))
        glide = float(rng.uniform(*CINEMATIC_GLIDE))
        self.glide_x, self.glide_y = glide * iw * np.cos(angle), glide * 0.6 * ih * np.sin(angle)
        self.travel_x, self.travel_y = 1.4 * self.glide_x, 1.4 * self.glide_y  # depth parallax

    def _maps(self, t):
        two_pi = 2 * np.pi
        inv, ox, oy, shift_x, shift_y = self.camera(t)
        # cx + (gx - cx)/s + par*ox + shift  ==  gx*inv + par*ox + cx*(1 - inv) + shift
        map_x = cv2.addWeighted(self.gx, inv, self.par, ox, self.cx * (1 - inv) + shift_x)
        map_y = cv2.addWeighted(self.gy, inv, self.par, oy, self.cy * (1 - inv) + shift_y)
        sway = self.sway_px
        map_x = cv2.scaleAdd(np.ascontiguousarray(self.flow[0](t)), sway, map_x)
        map_y = cv2.scaleAdd(np.ascontiguousarray(self.flow[1](t)), sway, map_y)
        if self.ripple is not None:
            w_sin, w_cos, f_r = self.ripple
            b = two_pi * f_r * t
            map_x = cv2.scaleAdd(w_sin, float(np.cos(b)), map_x)
            map_x = cv2.scaleAdd(w_cos, float(-np.sin(b)), map_x)
        return map_x, map_y

    def __call__(self, t):
        map_x, map_y = self._maps(t)
        border = cv2.BORDER_REFLECT101
        rgb = cv2.remap(self.rgb, map_x, map_y, cv2.INTER_LINEAR, borderMode=border)
        lit = cv2.remap(self.highlight, map_x, map_y, cv2.INTER_LINEAR, borderMode=border)
        # gain = (1 + breath + lit * amp * (0.6 tex + 0.4 wave)) * dim
        tex = np.ascontiguousarray(self.light_tex(t))
        flick = cv2.addWeighted(tex, 0.6, tex, 0.0, float(0.4 * self.light_wave(t)))
        gain = cv2.multiply(lit.astype(np.float32), flick,
                            scale=float(self.m["light_amp"] / 255.0 * self.dim))
        gain = cv2.add(gain, float((1.0 + 0.025 * self.breath(t)) * self.dim))
        out = cv2.multiply(rgb.astype(np.float32), cv2.cvtColor(gain, cv2.COLOR_GRAY2RGB))
        mist = cv2.cvtColor(np.ascontiguousarray(self.mist(t)), cv2.COLOR_GRAY2RGB)
        out = cv2.add(out, cv2.multiply(mist, self.mist_k))
        motes = cv2.cvtColor(np.ascontiguousarray(self.motes(t)), cv2.COLOR_GRAY2RGB)
        out = cv2.add(out, cv2.multiply(motes, self.mote_rgb))
        return cv2.convertScaleAbs(out)  # saturating cast to uint8 (values are >= 0)


def image_frame_maker(picture_path, depth_path, duration_sec, iw, ih, seed, topic="neutral",
                      periodic=False, variant=None, dim=1.0, device=None, finish=None,
                      cinematic=False, fps=FPS):
    """(n_frames, frame(i) -> HxWx3 uint8, look) -- same contract as
    make_animated_video.frame_maker, but the picture is what moves.
    device: None = OpenCV on CPU; "cuda" (or "cpu") = PyTorch on that device
    (image_animation_gpu.py) -- same frames, drawn much faster on a GPU.
    finish (PyTorch only): vignette / logo / yuv420p done on the device too."""
    D = float(duration_sec)
    anim = _PictureAnimator(picture_path, depth_path, D, iw, ih, seed, topic, periodic,
                            variant, dim, cinematic)
    draw = anim
    if device:
        from image_animation_gpu import TorchPictureAnimator
        draw = TorchPictureAnimator(anim, device, finish)
    n_frames = int(round(D * fps))
    dt = D / n_frames if n_frames else 1.0  # so frame(n_frames) == frame(0) when periodic

    def frame(i):
        return draw(i * dt)

    look = {"mode": "image", "depth": bool(depth_path), "device": device or "cpu-opencv",
            "camera": "cinematic" if anim.cinematic else "calm",
            **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in anim.m.items()
               if k != "light_hz"}}
    return n_frames, frame, look


MONTAGE_CROSSFADE = 1.2  # seconds between two montage scenes
MONTAGE_SEED_STEP = 1009


def montage_frame_maker(pictures, duration_sec, iw, ih, seed, topic="neutral", variant=None,
                        dim=1.0, device=None, finish=None, cinematic=False, fps=FPS):
    """A montage: `pictures` [(picture, depth or None)] each animated for an
    equal share of the clip (with its own camera move), joined by
    MONTAGE_CROSSFADE-second crossfades. Same contract as image_frame_maker.
    Never periodic -- montages are for Shorts, not looped segments."""
    k = len(pictures)
    D = float(duration_sec)
    seg = D / k
    xf = min(MONTAGE_CROSSFADE, seg / 3)
    parts = []
    for i, (picture, depth) in enumerate(pictures):
        n_i, frame_i, look_i = image_frame_maker(
            picture, depth, seg + xf, iw, ih, seed + MONTAGE_SEED_STEP * i, topic, False,
            variant, dim, device=device, finish=finish, cinematic=cinematic, fps=fps)
        parts.append((n_i, frame_i, look_i))
    n_frames = int(round(D * fps))

    def weight(i, t):
        up = 1.0 if i == 0 else min(max((t - (i * seg - xf / 2)) / xf, 0.0), 1.0)
        down = 1.0 if i == k - 1 else min(max(((i + 1) * seg + xf / 2 - t) / xf, 0.0), 1.0)
        return min(up, down)

    def local(i, t):
        n_i = parts[i][0]
        return min(max(int(round((t - i * seg + xf / 2) * fps)), 0), n_i - 1)

    def frame(j):
        t = j / fps
        live = [(i, w) for i in range(k) if (w := weight(i, t)) > 0]
        if len(live) == 1:
            i = live[0][0]
            return parts[i][1](local(i, t))
        total = sum(w for _, w in live)
        acc = sum(parts[i][1](local(i, t)).astype(np.float32) * (w / total) for i, w in live)
        return np.clip(acc + 0.5, 0, 255).astype(np.uint8)

    look = dict(parts[0][2], mode="image-montage", scenes=k)
    return n_frames, frame, look


__all__ = ["image_frame_maker", "load_picture", "picture_colors", "pick_motion", "MOTION"]
