#!/usr/bin/env python3
"""
The picture animation of image_animation.py, drawn with PyTorch on a GPU.

All the per-picture setup (depth, camera path, light mask, mist, particles)
is the CPU animator's own -- this class only re-does the per-frame drawing on
the device: one grid_sample warp + a few element-wise ops, ~1-3 ms a frame on
an L4 even at full 1080p, versus ~57 ms at half size on CPU. Frames match the
CPU path to within rounding, so the two are interchangeable mid-pipeline.

Used by make_animated_video.py when ANIMATION_DEVICE=cuda; any failure there
falls back to the CPU animator.
"""
import numpy as np

from image_animation import BASE_ZOOM, _PictureAnimator


def cuda_ready():
    """True when PyTorch can see a CUDA GPU (False without torch at all)."""
    try:
        import torch
    except ImportError:
        return False
    return bool(torch.cuda.is_available())


ICON_WIDTH, ICON_ALPHA, ICON_MARGIN = 0.09, 0.32, 0.03  # = make_animated_video's overlay


def _even(n):
    n = int(n)
    return n - (n % 2)


class TorchPictureAnimator:
    """frame at time t -> HxWx3 uint8, computed on `device` ("cuda" or "cpu").

    finish (optional) also does on the device what ffmpeg's filters would do
    on the CPU -- the bottleneck at full 1080p: {"vignette": angle} (ffmpeg's
    natural vignette, cos^4), {"icon": png} (the faint corner logo) and
    {"yuv": True} (BT.601 limited-range yuv420p, ffmpeg's default conversion),
    so ffmpeg only has to encode. A finished yuv frame is a flat uint8 array."""

    def __init__(self, base: _PictureAnimator, device="cuda", finish=None):
        import torch
        import torch.nn.functional as F
        self.torch, self.F, self.b = torch, F, base
        self.dev = torch.device(device)
        h, w = base.rgb.shape[:2]
        src = np.dstack([base.rgb, base.highlight]).astype(np.float32)
        self.src = self._t(src).permute(2, 0, 1).unsqueeze(0)  # 1 x 4 x H x W
        self.gx, self.gy, self.par = self._t(base.gx), self._t(base.gy), self._t(base.par)
        self.flow = [(self._t(f.tex), f) for f in base.flow]
        self.ripple = None
        if base.ripple is not None:
            w_sin, w_cos, f_r = base.ripple
            self.ripple = (self._t(w_sin), self._t(w_cos), f_r)
        self.light = (self._t(base.light_tex.tex), base.light_tex)
        self.mist = (self._t(base.mist.tex), base.mist)
        self.mist_k = self._t(base.mist_k).permute(2, 0, 1)  # 3 x H x W
        self.mote_rgb = self._t(np.array(base.mote_rgb[:3])).view(3, 1, 1)
        self.norm_x, self.norm_y = 2.0 / (w - 1), 2.0 / (h - 1)
        self._setup_finish(finish or {}, w, h)

    def _setup_finish(self, finish, w, h):
        torch = self.torch
        self.vignette = None
        if finish.get("vignette"):
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            d = np.hypot(xx - w / 2, yy - h / 2) / np.hypot(w / 2, h / 2)
            c = np.cos(float(finish["vignette"]) * np.clip(d, 0, 1))
            self.vignette = self._t(np.where(d > 1, 0.0, c ** 4)).unsqueeze(0)
        self.icon = None
        if finish.get("icon"):
            from PIL import Image
            iw = _even(w * ICON_WIDTH)
            with Image.open(finish["icon"]) as im:
                im = im.convert("RGBA")
                ih = max(1, round(im.height * iw / im.width))
                rgba = np.asarray(im.resize((iw, ih), Image.BICUBIC), np.float32)
            x0, y0 = w - iw - _even(w * ICON_MARGIN), h - ih - _even(h * ICON_MARGIN)
            alpha = self._t(rgba[:, :, 3] / 255.0 * ICON_ALPHA).unsqueeze(0)
            self.icon = (self._t(rgba[:, :, :3]).permute(2, 0, 1), alpha, x0, y0)
        self.yuv = bool(finish.get("yuv"))
        if self.yuv and (w % 2 or h % 2):
            raise ValueError("yuv420p needs an even frame size")
        self._yuv_m = torch.tensor([[65.481, 128.553, 24.966],
                                    [-37.797, -74.203, 112.0],
                                    [112.0, -93.786, -18.214]], device=self.dev) / 255.0
        self._yuv_off = torch.tensor([16.0, 128.0, 128.0], device=self.dev).view(3, 1, 1)

    def _finish(self, out):
        """vignette -> logo -> (yuv420p) on the device; out is 3xHxW, 0..255."""
        if self.vignette is not None:
            out = out * self.vignette
        if self.icon is not None:
            rgb, alpha, x0, y0 = self.icon
            ih, iw = alpha.shape[1:]
            region = out[:, y0:y0 + ih, x0:x0 + iw]
            out[:, y0:y0 + ih, x0:x0 + iw] = region * (1 - alpha) + rgb * alpha
        if not self.yuv:
            out = (out + 0.5).clamp_(0, 255).to(self.torch.uint8)  # round like convertScaleAbs
            return out.permute(1, 2, 0).contiguous().cpu().numpy()
        out = out.clamp(0, 255)
        yuv = self.torch.einsum("ij,jhw->ihw", self._yuv_m, out) + self._yuv_off
        chroma = self.F.avg_pool2d(yuv[1:].unsqueeze(0), 2)[0]  # 4:2:0 subsampling
        planes = self.torch.cat([yuv[0].flatten(), chroma[0].flatten(), chroma[1].flatten()])
        return (planes + 0.5).clamp_(0, 255).to(self.torch.uint8).cpu().numpy()

    def _t(self, a):
        return self.torch.from_numpy(np.ascontiguousarray(a, np.float32)).to(self.dev)

    @staticmethod
    def _scroll(pair, t):
        tex, s = pair  # the same integer offsets as image_animation._Scroll
        ox = int(round(s.vx * t)) % s.W
        oy = int(round(s.vy * t)) % s.H
        return tex[oy:oy + s.H, ox:ox + s.W]

    def _grid(self, t):
        b, two_pi = self.b, 2 * np.pi
        inv, ox, oy, shift_x, shift_y = b.camera(t)  # the same camera as the CPU path
        sway = b.sway_px
        map_x = (self.gx * inv + self.par * ox + (b.cx * (1 - inv) + shift_x)
                 + sway * self._scroll(self.flow[0], t))
        map_y = (self.gy * inv + self.par * oy + (b.cy * (1 - inv) + shift_y)
                 + sway * self._scroll(self.flow[1], t))
        if self.ripple is not None:
            w_sin, w_cos, f_r = self.ripple
            phase = two_pi * f_r * t
            map_x = map_x + w_sin * float(np.cos(phase)) - w_cos * float(np.sin(phase))
        return self.torch.stack([map_x * self.norm_x - 1, map_y * self.norm_y - 1], dim=-1)

    def __call__(self, t):
        b, torch = self.b, self.torch
        # reflection + align_corners=True == OpenCV's BORDER_REFLECT101
        warped = self.F.grid_sample(self.src, self._grid(t).unsqueeze(0), mode="bilinear",
                                    padding_mode="reflection", align_corners=True)[0]
        rgb, lit = warped[:3], warped[3]
        flick = 0.6 * self._scroll(self.light, t) + 0.4 * float(b.light_wave(t))
        gain = (lit * float(b.m["light_amp"] / 255.0 * b.dim) * flick
                + float((1.0 + 0.025 * b.breath(t)) * b.dim))
        motes = torch.from_numpy(np.ascontiguousarray(b.motes(t), np.float32)).to(self.dev)
        out = rgb * gain + self._scroll(self.mist, t) * self.mist_k + motes * self.mote_rgb
        return self._finish(out)
