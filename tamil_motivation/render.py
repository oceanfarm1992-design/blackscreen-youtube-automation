"""Render one உங்கள் இலக்கை நோக்கி Short: the day's animated FLUX picture
(darkened), each Tamil line glowing in while the user's voice speaks it,
slow light rays and sparkles behind the text, a progress bar of the lines,
and the picture's AI music lowered under the voice. 1080x1920, 30 fps.

Tamil needs real text shaping: Pillow uses libraqm (apt libraqm0) with
Noto Sans Tamil (apt fonts-noto-core, SIL OFL). Style reference: the user's
sample 2 (per-line glowing text); nothing of it is reused.
"""
import glob
import os
import subprocess
import sys

import cv2
import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "scripts"))

W, H, FPS = 1080, 1920, 30
INTRO, LINE_GAP = 0.6, 0.7  # seconds
# After the last line: it fades out, then the subscribe card shows to the end.
LAST_LINE_HOLD, CARD_GAP, CARD_SECONDS, CARD_FADE = 0.9, 0.1, 3.2, 0.4
OUTRO = LAST_LINE_HOLD + CARD_GAP + CARD_SECONDS + 0.2  # seconds after the last line
CARD_Y, PILL_Y = 840, 1130
TEXT_WIDTH, TEXT_SIZE, BRAND_SIZE = 900, 74, 42
TEXT_CENTER_Y = 930
FADE_IN, FADE_OUT, LEAD = 0.35, 0.25, 0.12
BG_DIM = 0.55
RAYS_ALPHA, RAYS_SIZE = 0.20, 1300
SPARKLES = 36
BAR_Y, BAR_MARGIN, BAR_GAP, BAR_H = 1690, 150, 14, 8
# Audio: both stems are levelled first, so every track sits the same way under
# the voice. Music ~11 dB under the voice, ducked gently (~3-4 dB) while
# speaking, back up in the pauses; the mix is then brought to -14 LUFS.
VOICE_LUFS, MUSIC_LUFS, FINAL_LUFS = -16, -27, -14
DUCK_THRESHOLD, DUCK_RATIO = 0.05, 2.5
BRAND = "உங்கள் இலக்கை நோக்கி"
from publish import SUBSCRIBE_TEXT  # noqa: E402  (one wording for the card and the description)
ACCENTS = [(255, 196, 70), (255, 105, 130), (180, 130, 255), (80, 220, 190),
           (100, 175, 255), (255, 150, 70)]
WHITE = np.array([255, 255, 255], np.float32)


def font_path(bold: bool = True) -> str:
    name = "NotoSansTamil-Bold.ttf" if bold else "NotoSansTamil-Regular.ttf"
    hits = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
    if not hits:
        raise FileNotFoundError(f"{name} not found: install fonts-noto-core")
    return hits[0]


def timeline(durations: list) -> tuple:
    """Each line's (start, end) on the video clock, and the video's length."""
    spans, t = [], INTRO
    for d in durations:
        spans.append((t, t + d))
        t += d + LINE_GAP
    return spans, spans[-1][1] + OUTRO


def wrap(text: str, font, width: int) -> list:
    rows, row = [], ""
    for word in text.split():
        trial = f"{row} {word}".strip()
        if row and font.getlength(trial) > width:
            rows.append(row)
            row = word
        else:
            row = trial
    return rows + [row] if row else rows


def text_sprite(text: str, accent: tuple, font) -> tuple:
    """(premultiplied RGB float32, alpha float32): white text, the line's last
    word in its accent colour, and a soft accent glow around it all."""
    rows = wrap(text, font, TEXT_WIDTH)
    line_h = int(font.size * 1.45)
    pad = 60
    w, h = TEXT_WIDTH + 2 * pad, line_h * len(rows) + 2 * pad
    white, colour = Image.new("L", (w, h)), Image.new("L", (w, h))
    dw, dc = ImageDraw.Draw(white), ImageDraw.Draw(colour)
    for r, row in enumerate(rows):
        y = pad + r * line_h
        x = pad + (TEXT_WIDTH - font.getlength(row)) / 2
        head, _, last = row.rpartition(" ") if r == len(rows) - 1 else (row, "", "")
        if head:
            dw.text((x, y), head, font=font, fill=255)
        if last:
            x_last = x + (font.getlength(head + " ") if head else 0)
            dc.text((x_last, y), last, font=font, fill=255)
    both = Image.fromarray(np.maximum(np.asarray(white), np.asarray(colour)))
    glow = np.asarray(both.filter(ImageFilter.GaussianBlur(16)), np.float32) / 255 * 1.6
    mw = np.asarray(white, np.float32)[..., None] / 255
    mc = np.asarray(colour, np.float32)[..., None] / 255
    g = np.clip(glow, 0, 0.85)[..., None]
    acc = np.array(accent, np.float32)
    bright = np.minimum(acc * 1.15 + 30, 255)
    alpha = np.clip(np.maximum(np.maximum(mw, mc), g), 0, 1)
    prem = acc * g * (1 - mw - mc).clip(0, 1) + WHITE * mw + bright * mc
    return prem, alpha[..., 0]


def subscribe_card(size: int = 58) -> tuple:
    """(premultiplied RGB, alpha) of the closing card: the subscribe sentence
    in white with a soft glow (Tamil and English words each in a font that has
    their letters), and a red SUBSCRIBE button under it."""
    import mixed_text as MT
    f = MT.fonts(size)
    rows = MT.wrap(SUBSCRIBE_TEXT, f, TEXT_WIDTH)
    line_h, pad = int(size * 1.45), 60
    w, h = TEXT_WIDTH + 2 * pad, line_h * len(rows) + 2 * pad
    white = Image.new("L", (w, h))
    dw = ImageDraw.Draw(white)
    for r, row in enumerate(rows):
        MT.draw_row(dw, row, f, pad + (TEXT_WIDTH - MT.row_width(row, f)) / 2, pad + r * line_h, fill=255)
    glow = np.asarray(white.filter(ImageFilter.GaussianBlur(16)), np.float32) / 255 * 1.6
    mw = np.asarray(white, np.float32)[..., None] / 255
    g = np.clip(glow, 0, 0.85)[..., None]
    acc = np.array(ACCENTS[0], np.float32)
    alpha_t = np.clip(np.maximum(mw, g), 0, 1)
    prem_t = acc * g * (1 - mw).clip(0, 1) + WHITE * mw

    pill_w, pill_h, gap = 520, 130, 20
    H2, W2 = h + gap + pill_h, max(w, pill_w + 20)
    out_p = np.zeros((H2, W2, 3), np.float32)
    out_a = np.zeros((H2, W2), np.float32)
    x0 = (W2 - w) // 2
    out_p[:h, x0:x0 + w] = prem_t
    out_a[:h, x0:x0 + w] = alpha_t[..., 0]
    pill = Image.new("L", (pill_w, pill_h))
    ImageDraw.Draw(pill).rounded_rectangle([0, 0, pill_w - 1, pill_h - 1], radius=pill_h // 2, fill=255)
    pm = np.asarray(pill, np.float32) / 255
    top, px = h + gap, (W2 - pill_w) // 2
    out_p[top:top + pill_h, px:px + pill_w] = np.array((225, 35, 45), np.float32) * pm[..., None]
    out_a[top:top + pill_h, px:px + pill_w] = np.maximum(out_a[top:top + pill_h, px:px + pill_w], pm)
    lab = Image.new("L", (pill_w, pill_h))
    d = ImageDraw.Draw(lab)
    lat = MT.fonts(54)[1]
    d.text(((pill_w - d.textlength("SUBSCRIBE", font=lat)) / 2, 30), "SUBSCRIBE", font=lat, fill=255)
    lm = np.asarray(lab, np.float32)[..., None] / 255
    seg = out_p[top:top + pill_h, px:px + pill_w]
    out_p[top:top + pill_h, px:px + pill_w] = seg * (1 - lm) + WHITE * lm
    return out_p, out_a


def logo_sprite() -> tuple:
    """(premultiplied RGB, alpha) of the channel's logo mark."""
    import logo as LG
    arr = np.asarray(LG.image(), np.float32)
    alpha = arr[..., 3] / 255
    return arr[..., :3] * alpha[..., None], alpha


def brand_sprite(font) -> tuple:
    w = int(font.getlength(BRAND)) + 40
    img = Image.new("L", (w, int(font.size * 1.6)))
    ImageDraw.Draw(img).text((20, 4), BRAND, font=font, fill=255)
    a = np.asarray(img, np.float32) / 255 * 0.9
    return np.array(ACCENTS[0], np.float32) * a[..., None], a


def rays_mask(size: int = RAYS_SIZE, n: int = 14) -> np.ndarray:
    yy, xx = np.mgrid[:size, :size].astype(np.float32) - size / 2
    theta, r = np.arctan2(yy, xx), np.hypot(xx, yy)
    rays = (0.5 + 0.5 * np.cos(n * theta)) ** 6
    return (rays * np.exp(-r / (size * 0.33)) * np.clip(r / 90, 0, 1)).astype(np.float32)


def vignette() -> np.ndarray:
    """uint8 3-channel gain map (255 = 1.0): dims the picture, more at the edges."""
    yy, xx = np.mgrid[:H, :W].astype(np.float32)
    d = np.hypot((xx - W / 2) / (W / 2), (yy - H / 2) / (H / 2))
    g = BG_DIM * (1 - 0.35 * np.clip(d - 0.3, 0, 1))
    return cv2.merge([np.round(g * 255).astype(np.uint8)] * 3)


def blend(frame, prem, alpha, x, y, k=1.0):
    """Premultiplied 'over' of a sprite at (x, y) onto a uint8 frame, clipped.
    Only the sprite's own rectangle is touched."""
    h, w = alpha.shape
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return
    a = alpha[y0 - y:y1 - y, x0 - x:x1 - x, None] * k
    region = frame[y0:y1, x0:x1].astype(np.float32)
    out = region * (1 - a) + prem[y0 - y:y1 - y, x0 - x:x1 - x] * k
    frame[y0:y1, x0:x1] = np.clip(out, 0, 255).astype(np.uint8)


def add_glow(frame, mask, colour, x, y, k):
    """Additive coloured light (uint8, saturating) -- cheap enough for full-size rays."""
    h, w = mask.shape
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    m = mask[y0 - y:y1 - y, x0 - x:x1 - x]
    light = cv2.merge([cv2.convertScaleAbs(m, alpha=float(c) * k) for c in colour])
    frame[y0:y1, x0:x1] = cv2.add(frame[y0:y1, x0:x1], light)


class Sparkles:
    def __init__(self, seed: int):
        rng = np.random.default_rng(seed)
        self.x = rng.uniform(60, W - 60, SPARKLES)
        self.y0 = rng.uniform(0, H, SPARKLES)
        self.v = rng.uniform(12, 40, SPARKLES)
        self.f = rng.uniform(0.3, 1.1, SPARKLES)
        self.p = rng.uniform(0, 2 * np.pi, SPARKLES)
        self.s = rng.uniform(0.5, 1.0, SPARKLES)
        g = cv2.getGaussianKernel(25, 4)
        self.sprite = (g @ g.T / (g @ g.T).max()).astype(np.float32)

    def draw(self, frame, t):
        k = self.sprite.shape[0]
        for i in range(SPARKLES):
            y = int((self.y0[i] - self.v[i] * t) % H)
            x = int(self.x[i])
            b = 140 * self.s[i] * (0.5 + 0.5 * np.sin(2 * np.pi * self.f[i] * t + self.p[i]))
            if k // 2 <= x < W - k // 2 and k // 2 <= y < H - k // 2:
                add_glow(frame, self.sprite, (1.0, 1.0, 1.0), x - k // 2, y - k // 2, b)


def visibility(t: float, start: float, nxt: float) -> float:
    """0..1 fade of a line shown from just before it is spoken until the next."""
    a = (t - (start - LEAD)) / FADE_IN
    b = ((nxt - LEAD) - t) / FADE_OUT
    return float(np.clip(min(a, b), 0, 1))


def progress_bar(frame, spans, t, current, accent):
    n = len(spans)
    seg = (W - 2 * BAR_MARGIN - BAR_GAP * (n - 1)) / n
    for i, (s, e) in enumerate(spans):
        x0 = int(BAR_MARGIN + i * (seg + BAR_GAP))
        x1 = int(x0 + seg)
        bar = frame[BAR_Y:BAR_Y + BAR_H, x0:x1]
        bar[:] = cv2.addWeighted(bar, 0.6, np.full_like(bar, 255), 0.25, 0)
        fill = 1.0 if i < current else (np.clip((t - s) / (e - s), 0, 1) if i == current else 0)
        if fill > 0:
            xf = int(x0 + seg * fill)
            frame[BAR_Y:BAR_Y + BAR_H, x0:xf] = ACCENTS[i % len(ACCENTS)]


def frames(picture, depth, lines, spans, D, seed, topic="neutral"):
    """Yield the video's frames as uint8 RGB."""
    from image_animation import image_frame_maker
    n, bg, _ = image_frame_maker(picture, depth, D, W, H, seed, topic, cinematic=True, fps=FPS)
    big = ImageFont.truetype(font_path(True), TEXT_SIZE, layout_engine=ImageFont.Layout.RAQM)
    small = ImageFont.truetype(font_path(False), BRAND_SIZE, layout_engine=ImageFont.Layout.RAQM)
    sprites = [text_sprite(l, ACCENTS[i % len(ACCENTS)], big) for i, l in enumerate(lines)]
    brand = brand_sprite(small)
    rays, vign, sparkles = rays_mask(), vignette(), Sparkles(seed)
    nexts = [s for s, _ in spans[1:]] + [spans[-1][1] + LAST_LINE_HOLD]
    card = subscribe_card()
    mark = logo_sprite()
    import logo as LG
    mark_x, mark_y = LG.position(W)
    card_start = spans[-1][1] + LAST_LINE_HOLD + CARD_GAP
    for i in range(n):
        t = i / FPS
        f = cv2.multiply(bg(i), vign, scale=1 / 255)
        cur = max([k for k, (s, _) in enumerate(spans) if t >= s - LEAD] or [0])
        vis = visibility(t, spans[cur][0], nexts[cur])
        acc = ACCENTS[cur % len(ACCENTS)]
        rot = cv2.warpAffine(rays, cv2.getRotationMatrix2D((RAYS_SIZE / 2,) * 2, t * 6, 1.0),
                             (RAYS_SIZE, RAYS_SIZE))
        add_glow(f, rot, [c / 255 for c in acc], (W - RAYS_SIZE) // 2,
                 TEXT_CENTER_Y - RAYS_SIZE // 2, 255 * RAYS_ALPHA * (0.35 + 0.65 * vis))
        sparkles.draw(f, t)
        prem, alpha = sprites[cur]
        if vis > 0:
            ease = 1 - (1 - min((t - (spans[cur][0] - LEAD)) / FADE_IN, 1)) ** 3
            scale = 0.94 + 0.06 * ease
            if scale < 0.999:
                size = (int(alpha.shape[1] * scale), int(alpha.shape[0] * scale))
                prem, alpha = cv2.resize(prem, size), cv2.resize(alpha, size)
            x = (W - alpha.shape[1]) // 2
            y = TEXT_CENTER_Y - alpha.shape[0] // 2 + int(24 * (1 - ease))
            blend(f, prem, alpha, x, y, vis)
        ck = float(np.clip((t - card_start) / CARD_FADE, 0, 1))
        if ck > 0:
            blend(f, card[0], card[1], (W - card[1].shape[1]) // 2, CARD_Y, ck)
        blend(f, mark[0], mark[1], mark_x, mark_y)
        blend(f, brand[0], brand[1], (W - brand[1].shape[1]) // 2, 170)
        progress_bar(f, spans, t, cur, acc)
        yield f


def voice_track(takes: list, spans: list, D: float, sr: int) -> np.ndarray:
    track = np.zeros(int(D * sr) + sr, np.float32)
    for audio, (s, _) in zip(takes, spans):
        i = int(s * sr)
        track[i:i + len(audio)] += audio
    return track


def _level(lufs: float, peak: float = -2.0) -> str:
    """loudnorm to a loudness target (it outputs 192 kHz, hence the resample)."""
    return f"loudnorm=I={lufs}:TP={peak}:LRA=11,aresample=48000"


def audio_graph(D: float, has_music: bool, music_lufs: float = MUSIC_LUFS) -> str:
    """ffmpeg filter graph: input 1 = voice wav, input 2 = music -> [a]."""
    voice = f"[1:a]aresample=48000,pan=stereo|c0=c0|c1=c0,{_level(VOICE_LUFS)}"
    final = f"{_level(FINAL_LUFS, -1.5)}[a]"
    if not has_music:
        return f"{voice},{final}"
    return (f"{voice},asplit=2[v1][v2];"
            f"[2:a]aresample=48000,atrim=0:{D:.2f},{_level(music_lufs)},"
            f"afade=t=in:d=1.5,afade=t=out:st={max(D - 2.5, 0):.2f}:d=2.5[m];"
            f"[m][v1]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO}"
            f":attack=40:release=400[md];"
            f"[v2][md]amix=inputs=2:duration=first:normalize=0,{final}")


def render(picture, depth, lines, takes, sr, music, out_path, seed, topic="neutral", log=print,
           music_lufs=MUSIC_LUFS):
    """takes: one float32 voice array per line (at `sr`); music: path or None."""
    spans, D = timeline([len(a) / sr for a in takes])
    tmp = os.path.dirname(os.path.abspath(out_path))
    voice_wav = os.path.join(tmp, "voice.wav")
    sf.write(voice_wav, voice_track(takes, spans, D, sr), sr)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", voice_wav]
    if music:
        cmd += ["-i", music]
    cmd += ["-filter_complex", audio_graph(D, bool(music), music_lufs), "-map", "0:v", "-map", "[a]", "-t", f"{D:.2f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for n, frame in enumerate(frames(picture, depth, lines, spans, D, seed, topic)):
        proc.stdin.write(frame.tobytes())
        if n % (FPS * 10) == 0:
            log(f"frame {n} / {int(D * FPS)}")
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed")
    return {"seconds": round(D, 2), "spans": [(round(s, 2), round(e, 2)) for s, e in spans]}
