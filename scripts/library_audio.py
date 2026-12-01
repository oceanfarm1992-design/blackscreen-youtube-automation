#!/usr/bin/env python3
"""
Mix tracks from the AI music library (scripts/music_library.py) with our own
synthesized layers -- the per-upload replacement for rendering ACE-Step live.

  --mode short  one track: a 59 s window of it, then the same nature bed /
                exact tones / fades as acestep_audio.py (the caller passes
                the same --bed / --tones flags).
  --mode long   several tracks crossfaded into one bed, laid LONG_MUSIC_DB
                under --under (the theme's synth soundscape, already rendered
                at the target length). With --loop the result stays a
                seamless loop (no fades), ready to be looped for hours.

Exits non-zero on any problem; the caller keeps the synth-only audio.
"""
import argparse
import os
import sys

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import acestep_audio as A  # noqa: E402
import music_library as ML  # noqa: E402


def _rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) + 1e-9


def short_mix(args):
    x, sr = sf.read(args.tracks[0], always_2d=True)
    x = ML.short_window(x, sr, args.seconds, args.seed)
    if A.check_audio(x, sr, args.seconds):
        sys.exit("library track too short or unusable: " + "; ".join(A.check_audio(x, sr, args.seconds)))
    if args.bed and os.path.exists(args.bed):
        bed, bed_sr = sf.read(args.bed, always_2d=True)
        x = A.mix_with_bed(x, sr, bed, bed_sr, args.seed)
    if args.tones and os.path.exists(args.tones):
        tones, tones_sr = sf.read(args.tones, always_2d=True)
        x = A.mix_tones(x, sr, tones, tones_sr, args.tones_lead)
    sf.write(args.out, A.finish(x, sr, args.seconds), sr)
    print(f"Wrote {args.out} (library {os.path.basename(args.tracks[0])}, {args.seconds:.0f}s)")


def long_mix(args):
    under, sr = sf.read(args.under, always_2d=True)
    clips = []
    for path in args.tracks:
        c, csr = sf.read(path, always_2d=True)
        clips.append(A._resample(c, csr, sr).astype(np.float32))
    seconds = len(under) / sr
    music = ML.seamless_chain(clips, sr, seconds)[:len(under)]
    if music.shape[1] != under.shape[1]:
        music = np.repeat(music[:, :1], under.shape[1], axis=1)
    gain = _rms(under) / _rms(music) * 10 ** (ML.LONG_MUSIC_DB / 20)
    out = under + music * gain
    if args.loop:  # a constant gain keeps the loop seamless
        out = out / (np.max(np.abs(out)) + 1e-9) * 0.9
    else:
        out = A.finish(out, sr, seconds)
    problems = A.check_audio(out, sr, seconds)
    if problems:
        sys.exit("long mix rejected: " + "; ".join(problems))
    sf.write(args.out, out.astype(np.float32), sr, subtype="PCM_16")
    print(f"Wrote {args.out} ({len(args.tracks)} library tracks under the soundscape, "
          f"{seconds:.0f}s{', seamless loop' if args.loop else ''})")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["short", "long"], required=True)
    p.add_argument("--tracks", nargs="+", required=True, help="library .flac file(s)")
    p.add_argument("--seconds", type=float, default=None,
                   help="short: length to cut (long uses --under's own length)")
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--bed", default=None)
    p.add_argument("--tones", default=None)
    p.add_argument("--tones-lead", action="store_true")
    p.add_argument("--key-root", default=None, help="accepted for parity with acestep_audio.py")
    p.add_argument("--under", default=None, help="long: the synth soundscape to mix under")
    p.add_argument("--loop", action="store_true", help="long: keep the result a seamless loop")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    missing = [t for t in args.tracks if not os.path.isfile(t)]
    if missing:
        sys.exit(f"missing library track(s): {missing}")
    if args.mode == "long":
        if not (args.under and os.path.isfile(args.under)):
            sys.exit("--mode long needs --under <synth wav>")
        long_mix(args)
    else:
        if not args.seconds:
            sys.exit("--mode short needs --seconds")
        short_mix(args)


if __name__ == "__main__":
    main()
