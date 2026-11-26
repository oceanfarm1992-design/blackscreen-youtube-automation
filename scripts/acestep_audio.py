#!/usr/bin/env python3
"""
Render an upload's music with ACE-Step 1.5 (acestep.cpp, CPU) instead of the
numpy synth. Used by channels that list a format in themes.ACESTEP_FORMATS
(trial: Moss & Manor Shorts).

Every upload gets its own composition: the seed is the upload's render seed,
the key steps through 12 keys with the Vol. number (so consecutive uploads of
a theme are never in the same key), and the tempo and a mood phrase also vary.
Always instrumental.

The result is checked (length, not silent, no clipping) and the script exits
non-zero if anything is wrong -- the caller then falls back to the synth, so
a bad render never reaches YouTube.

Long videos (--pieces N): one long render is far too slow on a CPU (10 min
of music took ~79 min), so the music becomes a SUITE -- N separate ~2-minute
pieces, each its own composition (own seed, mood and tempo, alternating
between the key and its relative major/minor), joined with slow equal-power
crossfades. --loop makes the end flow back into the start, for hours-long
videos that repeat the suite. --deadline-minutes stops composing new pieces
in time; whatever pieces are ready are used.

Usage:
    python scripts/acestep_audio.py --bin acestep.cpp/build/ace-synth \
        --models ~/.cache/ai-models/acestep15 --caption "..." --seconds 59 \
        --seed 123 --variant 7 --out audio.wav
    python scripts/acestep_audio.py ... --seconds 870 --pieces 7 --out suite.wav
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np
import soundfile as sf

SYNTH_MODEL = "acestep-v15-turbo-Q4_K_M.gguf"
KEYS = ("D major", "B minor", "F major", "A minor", "G major", "E minor",
        "C major", "D minor", "A major", "F# minor", "E flat major", "C minor")
MOODS = ("soft and intimate", "warm and unhurried", "gentle, with space between notes",
         "dreamy and slow", "hushed and peaceful", "tender, late-evening feel",
         "airy and calm", "quiet and reflective")


NOTES = ("C", "C#", "D", "E flat", "E", "F", "F#", "G", "A flat", "A", "B flat", "B")
_ALIASES = {"D flat": "C#", "D#": "E flat", "G flat": "F#", "G#": "A flat", "A#": "B flat"}
SUITE_CROSSFADE = 8.0
PIECE_SECONDS = 130.0


def relative_key(keyscale):
    """'D major' -> 'B minor', 'A minor' -> 'C major' (same notes, other mood)."""
    root, mode = keyscale.rsplit(" ", 1)
    i = NOTES.index(_ALIASES.get(root, root))
    if mode == "major":
        return f"{NOTES[(i - 3) % 12]} minor"
    return f"{NOTES[(i + 3) % 12]} major"


def suite_pieces(seconds):
    """How many ~2-minute pieces make a suite of this length (at least 2)."""
    return max(2, int(round(seconds / PIECE_SECONDS)))


def piece_seconds(seconds, pieces, loop=False, xf=SUITE_CROSSFADE):
    """Length of each piece so that the crossfaded suite lasts `seconds`
    (a loop also crossfades its end back into its start)."""
    if loop:
        return seconds / pieces + xf
    return (seconds + (pieces - 1) * xf) / pieces


def piece_request(caption, seconds, seed, variant, key_root, i):
    """Piece i of a suite: its own seed, mood and tempo; the key alternates
    between the suite's key and its relative (or, with tones, parallel) key."""
    base = build_request(caption, seconds, seed, variant, key_root)
    req = build_request(caption, seconds, int(seed) + 1009 * i, variant, key_root)
    if key_root:
        v = (int(variant) if variant is not None else int(seed)) + i
        req["keyscale"] = f"{key_root} {'major' if v % 2 == 0 else 'minor'}"
    else:
        req["keyscale"] = base["keyscale"] if i % 2 == 0 else relative_key(base["keyscale"])
    req["bpm"] = min(84, max(56, base["bpm"] + (i * 5) % 13 - 6))
    req["caption"] = f"{caption}, {piece_mood(seed, i)}, instrumental"
    return req


def piece_mood(seed, i):
    """Each piece of a suite in its own mood (every mood before one repeats)."""
    return MOODS[((int(seed) // 7) + i * 3) % len(MOODS)]


def join_pieces(pieces, sr, xf=SUITE_CROSSFADE, loop=False):
    """Equal-power crossfades between consecutive pieces; with loop=True the
    end also crossfades into the start (the result then loops seamlessly)."""
    n = int(xf * sr)
    t = np.linspace(0, 1, n)[:, None]
    fin, fout = np.sqrt(t), np.sqrt(1 - t)
    out = pieces[0]
    for p in pieces[1:]:
        out = np.concatenate([out[:-n], out[-n:] * fout + p[:n] * fin, p[n:]])
    if loop:
        out = np.concatenate([out[-n:] * fout + out[:n] * fin, out[n:-n]])
    return out


def mood_for(seed):
    return MOODS[(int(seed) // 7) % len(MOODS)]


def build_request(caption, seconds, seed, variant=None, key_root=None):
    v = int(variant) if variant is not None else int(seed)
    # A wellness theme's music is kept in the key of its tone; consecutive
    # uploads then alternate major and minor instead of stepping the key.
    key = (f"{key_root} {'major' if v % 2 == 0 else 'minor'}" if key_root
           else KEYS[(v * 5) % len(KEYS)])
    return {
        "synth_model": SYNTH_MODEL,
        "caption": f"{caption}, {mood_for(seed)}, instrumental",
        "lyrics": "[Instrumental]",
        "bpm": 58 + int(seed) % 23,                  # 58-80 bpm
        "keyscale": key,                            # every key before one repeats
        "timesignature": "4",
        "duration": float(seconds),
        "inference_steps": 8,
        "guidance_scale": 1.0,
        "shift": 3.0,
        "seed": int(seed) % (2 ** 62),
        "output_format": "wav16",
    }


def check_audio(x, sr, seconds):
    """List of problems with a render (empty = usable)."""
    problems = []
    if x.ndim == 1:
        x = x[:, None]
    dur = len(x) / sr
    if abs(dur - seconds) > 1.5:
        problems.append(f"length {dur:.1f}s, wanted {seconds:.0f}s")
    if not np.isfinite(x).all():
        problems.append("NaN/inf samples")
    rms = float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0
    if rms < 0.003:
        problems.append(f"near-silent (rms {rms:.4f})")
    if len(x) and float(np.mean(np.abs(x) > 0.999)) > 0.01:
        problems.append("heavily clipped")
    return problems


def _resample(x, sr_from, sr_to):
    if sr_from == sr_to:
        return x
    n = int(round(len(x) * sr_to / sr_from))
    t_old = np.arange(len(x)) / sr_from
    t_new = np.arange(n) / sr_to
    return np.stack([np.interp(t_new, t_old, x[:, c]) for c in range(x.shape[1])], axis=1)


def bed_level_db(seed):
    """How far under the music the nature bed sits for this upload: -14..-7 dB."""
    return -14.0 + (int(seed) // 3 % 15) * 0.5


def mix_with_bed(music, sr, bed, bed_sr, seed, loop=False):
    """Lay this repo's own synthesized nature bed under the AI music: matched
    to the music's loudness, set bed_level_db() below it, and slowly breathing
    (+-2.5 dB over ~20-40 s) so the blend itself changes through the track."""
    n = len(music)
    bed = _fit(bed, bed_sr, sr, n, music.shape[1])
    rms = lambda a: float(np.sqrt(np.mean(np.square(a)))) + 1e-9
    gain = rms(music) / rms(bed) * 10 ** (bed_level_db(seed) / 20)
    rng = np.random.default_rng(abs(int(seed)) + 17)
    t = np.arange(n) / sr
    period = rng.uniform(20, 40)
    if loop:  # a whole number of breaths per loop, so the seam is invisible
        period = (n / sr) / max(1, round((n / sr) / period))
    breathe = 10 ** (2.5 * np.sin(2 * np.pi * t / period + rng.uniform(0, 2 * np.pi)) / 20)
    return music + bed * (gain * breathe)[:, None]


def _fit(x, sr_from, sr_to, n, channels):
    x = _resample(x, sr_from, sr_to)
    if x.shape[1] == 1:
        x = np.repeat(x, channels, axis=1)
    return np.resize(x, (n, channels)) if len(x) < n else x[:n]


def mix_tones(music, sr, tones, tones_sr, lead):
    """Add the exact wellness tones / binaural beats our own code rendered.
    lead=True (frequency tracks): the tone is the point, so the AI music sits
    12 dB under it. Otherwise the tones sit 10 dB under the music, close to the
    synth's own balance. Resampling keeps every frequency exact."""
    tones = _fit(tones, tones_sr, sr, len(music), music.shape[1])
    rms = lambda a: float(np.sqrt(np.mean(np.square(a)))) + 1e-9
    if lead:
        return music * (rms(tones) / rms(music) * 10 ** (-12 / 20)) + tones
    return music + tones * (rms(music) / rms(tones) * 10 ** (-10 / 20))


def finish(x, sr, seconds, fade=1.5, loop=False):
    """Exact length, gentle fades (none on a loop), peak 0.9."""
    n = int(round(seconds * sr))
    x = x[:n] if len(x) >= n else np.pad(x, ((0, n - len(x)), (0, 0)))
    if loop:
        return x / (np.max(np.abs(x)) + 1e-9) * 0.9
    m = min(int(fade * sr), n // 2)
    w = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, m))[:, None]
    x = x.copy()
    x[:m] *= w
    x[-m:] *= w[::-1]
    return x / (np.max(np.abs(x)) + 1e-9) * 0.9


def render_piece(binary, models, req):
    with tempfile.TemporaryDirectory() as tmp:
        rpath = os.path.join(tmp, "request.json")
        with open(rpath, "w", encoding="utf-8") as f:
            json.dump(req, f)
        subprocess.run([binary, "--models", models, "--request", rpath], check=True)
        return sf.read(os.path.join(tmp, "request0.wav"), always_2d=True)


def render_suite(args):
    """Compose the pieces one by one (each checked; a failed piece is skipped)
    and join them. Fewer pieces than planned (deadline, failures) are cycled
    to fill the length; none at all exits non-zero (the caller falls back)."""
    n = args.pieces
    plen = piece_seconds(args.seconds, n, args.loop)
    start = time.time()
    done, reqs, sr = [], [], None
    for i in range(n):
        if done and args.deadline_minutes:
            per = (time.time() - start) / (i)
            if time.time() - start + per * 1.2 > args.deadline_minutes * 60:
                print(f"  deadline: stopping after {len(done)} of {n} pieces")
                break
        req = piece_request(args.caption, round(plen + 0.5), args.seed, args.variant,
                            args.key_root, i)
        print(f"ACE-Step piece {i + 1}/{n}: {req['keyscale']}, {req['bpm']} bpm, "
              f"{req['duration']:.0f}s -- {req['caption']}")
        t0 = time.time()
        try:
            x, sr_i = render_piece(args.bin, args.models, req)
        except (subprocess.CalledProcessError, OSError, RuntimeError) as e:
            print(f"  ! piece {i + 1} failed: {e}")
            continue
        problems = check_audio(x, sr_i, req["duration"])
        if problems:
            print(f"  ! piece {i + 1} rejected: " + "; ".join(problems))
            continue
        sr = sr or sr_i
        done.append(_resample(x, sr_i, sr)[: int(plen * sr)])
        reqs.append(dict(req, mood=piece_mood(args.seed, i)))
        print(f"  piece {i + 1} ready in {(time.time() - start) / 60:.1f} min total "
              f"({(time.time() - t0) / 60:.1f} min)")
    if not done:
        sys.exit("ACE-Step suite: no usable piece")
    unique = len(done)
    while len(done) < n:                      # too few pieces: cycle what we have
        done.append(done[len(done) % unique])
    x = join_pieces(done, sr, loop=args.loop)
    keys = list(dict.fromkeys(r["keyscale"] for r in reqs))
    bpms = [r["bpm"] for r in reqs]
    moods = list(dict.fromkeys(r["mood"] for r in reqs))
    info = {"key": keys[0], "keys": keys, "bpm": bpms[0], "bpm_range": [min(bpms), max(bpms)],
            "mood": moods[0], "moods": moods, "pieces": unique, "loop": bool(args.loop),
            "minutes": round((time.time() - start) / 60, 1)}
    return x, sr, info


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bin", default=os.environ.get("ACESTEP_BIN"))
    p.add_argument("--models", default=os.environ.get("ACESTEP_MODELS"))
    p.add_argument("--caption", required=True)
    p.add_argument("--seconds", type=float, required=True)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--variant", type=int, default=None)
    p.add_argument("--bed", default=None,
                   help="optional nature bed WAV (from generate_theme_audio.py) mixed under the music")
    p.add_argument("--tones", default=None,
                   help="optional exact tone/binaural layer WAV (generate_theme_audio --theme none)")
    p.add_argument("--tones-lead", action="store_true",
                   help="frequency track: the tones lead and the music sits under them")
    p.add_argument("--key-root", default=None,
                   help="keep the music in this key (e.g. 'C' for 528 Hz)")
    p.add_argument("--pieces", type=int, default=1,
                   help="long videos: compose this many separate pieces and join them")
    p.add_argument("--loop", action="store_true",
                   help="with --pieces: make the suite loop seamlessly (hours-long videos)")
    p.add_argument("--deadline-minutes", type=float, default=None,
                   help="with --pieces: stop composing new pieces after this long")
    p.add_argument("--out", required=True)
    p.add_argument("--info", default=None,
                   help="write what this render did (JSON) for the video description")
    args = p.parse_args()
    if not (args.bin and os.path.exists(args.bin) and args.models and os.path.isdir(args.models)):
        sys.exit("ACE-Step not available (ACESTEP_BIN / ACESTEP_MODELS)")

    if args.pieces > 1:
        x, sr, info = render_suite(args)
    else:
        req = build_request(args.caption, args.seconds, args.seed, args.variant, args.key_root)
        print(f"ACE-Step: {req['keyscale']}, {req['bpm']} bpm -- {req['caption']}")
        x, sr = render_piece(args.bin, args.models, req)
        problems = check_audio(x, sr, args.seconds)
        if problems:
            sys.exit("ACE-Step render rejected: " + "; ".join(problems))
        info = {"key": req["keyscale"], "bpm": req["bpm"], "mood": mood_for(args.seed)}
    label = "ACE-Step 1.5"
    if args.bed and os.path.exists(args.bed):
        bed, bed_sr = sf.read(args.bed, always_2d=True)
        x = mix_with_bed(x, sr, bed, bed_sr, args.seed, loop=args.loop)
        label += f" + own nature bed at {bed_level_db(args.seed):.1f} dB"
    if args.tones and os.path.exists(args.tones):
        tones, tones_sr = sf.read(args.tones, always_2d=True)
        x = mix_tones(x, sr, tones, tones_sr, args.tones_lead)
        label += " + own exact tones" + (" (leading)" if args.tones_lead else "")
    sf.write(args.out, finish(x, sr, args.seconds, loop=args.loop), sr)
    print(f"Wrote {args.out} ({args.seconds:.0f}s, {sr} Hz, {label})")
    if args.info:
        with open(args.info, "w", encoding="utf-8") as f:
            json.dump(dict(info, engine="acestep",
                           bed_db=bed_level_db(args.seed) if args.bed else None,
                           tones_lead=bool(args.tones and args.tones_lead)), f)


if __name__ == "__main__":
    main()
