#!/usr/bin/env python3
"""
The AI music library: ACE-Step 1.5 tracks made in bulk on a GPU (see
music_library_app.py), stored once, and mixed into every upload with our own
synthesized layers -- so no upload has to wait 15 CPU-minutes for its music.

Layout (a Modal Volume, mounted at $MUSIC_LIBRARY, e.g. /music):

    <channel folder>/<theme key>/<NNN>.flac   numbered from 001, never reused
    <channel folder>/<theme key>/<NNN>.json   caption, key, bpm, seed, model

Picking: an upload's Vol. number walks the theme's tracks in order (Vol. 1 ->
001, Vol. 2 -> 002, ...), so consecutive uploads never share a track; a
library topped up later simply widens the cycle. Shorts take a 59 s window of
their track; long videos chain several tracks, crossfaded into a seamless
loop, under the theme's own synthesized soundscape.

Nothing here talks to Modal: the pipeline only reads files.
"""
import hashlib
import os

import numpy as np

LIBRARY_ENV = "MUSIC_LIBRARY"
TRACK_SECONDS = 120
LIBRARY_MODEL = "acestep-v15-turbo-Q8_0.gguf"
CHANNEL_DIRS = ("scripts", "aether", "sanctuary", "hearth", "horizon", "manor", "resonance")
CROSSFADE_SECONDS = 6.0
LONG_MUSIC_DB = -6.0  # long videos: the AI music sits this far under the soundscape


def root(env=None):
    env = os.environ if env is None else env
    path = env.get(LIBRARY_ENV, "").strip()
    return path if path and os.path.isdir(path) else None


def track_seed(slug, theme_key, number):
    """Deterministic 56-bit seed per library slot (re-making a slot = same track)."""
    h = hashlib.sha256(f"music|{slug}|{theme_key}|{int(number)}".encode()).digest()
    return int.from_bytes(h[:7], "big")


def track_name(number):
    return f"{int(number):03d}"


def list_tracks(library, slug, theme_key):
    """Sorted .flac paths for a theme ([] when none / no library)."""
    if not library:
        return []
    d = os.path.join(library, slug, theme_key)
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".flac")]


def pick_track(tracks, volume=None, seed=0):
    """The upload's track: Vol. N -> the Nth (cycling); no Vol. -> by seed."""
    if not tracks:
        return None
    i = (int(volume) - 1) if volume else int(seed)
    return tracks[i % len(tracks)]


def pick_tracks(tracks, count, volume=None, seed=0):
    """`count` tracks for a long video, starting at the upload's own track."""
    if not tracks:
        return []
    start = (int(volume) - 1) if volume else int(seed)
    return [tracks[(start + k) % len(tracks)] for k in range(min(count, len(tracks)))]


def short_window(x, sr, seconds, seed):
    """A `seconds`-long excerpt of a track at a seed-chosen offset."""
    n = int(round(seconds * sr))
    if len(x) <= n:
        return x
    offset = int(seed) % (len(x) - n + 1)
    return x[offset:offset + n]


def _fade(m):
    return (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, m)))[:, None]


def crossfade_concat(clips, xf):
    """Clips joined end to end, each join an equal-power-ish xf-sample crossfade."""
    w = _fade(xf)
    out = clips[0].astype(np.float32)
    for c in clips[1:]:
        c = c.astype(np.float32)
        out = np.concatenate([out[:-xf], out[-xf:] * w[::-1] + c[:xf] * w, c[xf:]])
    return out


def seamless_chain(clips, sr, seconds, crossfade=CROSSFADE_SECONDS):
    """Crossfade clips (repeating them as needed) into exactly `seconds` of
    audio whose end runs straight into its start -- it loops with no seam."""
    n, xf = int(round(seconds * sr)), int(crossfade * sr)
    usable = [c for c in clips if len(c) > 2 * xf]
    if not usable:
        raise ValueError("no clip is longer than two crossfades")
    channels = max(c.shape[1] for c in usable)
    usable = [np.repeat(c, channels, axis=1) if c.shape[1] < channels else c for c in usable]
    seq, total = [], xf
    while total < n + 2 * xf:
        c = usable[len(seq) % len(usable)]
        seq.append(c)
        total += len(c) - xf
    chain = crossfade_concat(seq, xf)[:n + xf]
    loop = chain[:n].copy()
    w = _fade(xf)
    # The sample after loop[n-1] is chain[n]; start the loop there and fade
    # over to the chain's real start, so the wrap point is continuous.
    loop[:xf] = loop[:xf] * w + chain[n:n + xf] * w[::-1]
    return loop
