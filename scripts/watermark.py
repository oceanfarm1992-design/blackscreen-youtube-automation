#!/usr/bin/env python3
"""
Inaudible proof-of-ownership watermark in every upload's audio.

audiowmark (https://github.com/swesterfeld/audiowmark, built into the Modal
image) hides a 128-bit message in the sound -- inaudible at the default
strength, and recoverable after YouTube's AAC/Opus re-encoding. With our own
private key (Modal secret "watermark-key", WATERMARK_KEY = 32 hex digits)
only we can read or verify it, and nobody can forge it.

The message identifies the upload itself, so no separate register is needed:

    byte 0      version (1)
    byte 1      channel (music_library.CHANNEL_DIRS index)
    bytes 2-3   upload day (days since 2026-01-01)
    byte 4      format (0 long, 1 Short)
    bytes 5-6   Vol. number
    bytes 7-14  the upload's render seed (-> its music track, picture, motion)
    byte 15     checksum

This is for PROVING a video is ours (a claim dispute, a copied re-upload) --
it does not and cannot hide anything from Content ID, and it is not meant to.

Never blocks an upload: no audiowmark, no key, any error -> the audio is left
as it is and the upload goes on.

    python scripts/watermark.py read video.mp4 --key-file %USERPROFILE%\\.blackscreen\\watermark.key
    python scripts/watermark.py new-key --modal-secret watermark-key --backup PATH
"""
import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import zlib
from datetime import date, timedelta

VERSION = 1
EPOCH = date(2026, 1, 1)
FORMATS = ("long", "short")
KEY_ENV = "WATERMARK_KEY"
BIN = "audiowmark"
STRENGTH = 10            # audiowmark's default: inaudible, survives 128 kbit/s
LOOP_EDGE_SECONDS = 2.0  # loops: leave the first/last 2 s untouched (seam stays perfect)
LOOP_FADE_SECONDS = 1.0


def _channels():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import music_library as ML
    return ML.CHANNEL_DIRS


def payload(slug, day, fmt, volume, seed):
    """The upload's 128-bit message, as 32 hex digits."""
    body = bytes([VERSION, _channels().index(slug)])
    body += ((day - EPOCH).days & 0xFFFF).to_bytes(2, "big")
    body += bytes([FORMATS.index(fmt)])
    body += (int(volume or 0) & 0xFFFF).to_bytes(2, "big")
    body += (int(seed) & (2 ** 64 - 1)).to_bytes(8, "big")
    return (body + bytes([zlib.crc32(body) & 0xFF])).hex()


def decode(hex32):
    """dict(channel, day, format, volume, seed) -- or None if it isn't ours."""
    try:
        raw = bytes.fromhex(hex32)
    except ValueError:
        return None
    if len(raw) != 16 or raw[0] != VERSION or zlib.crc32(raw[:15]) & 0xFF != raw[15]:
        return None
    channels = _channels()
    if raw[1] >= len(channels) or raw[4] >= len(FORMATS):
        return None
    return {"channel": channels[raw[1]],
            "day": (EPOCH + timedelta(days=int.from_bytes(raw[2:4], "big"))).isoformat(),
            "format": FORMATS[raw[4]], "volume": int.from_bytes(raw[5:7], "big"),
            "seed": int.from_bytes(raw[7:15], "big")}


def valid_key(key_hex):
    return bool(key_hex) and re.fullmatch(r"[0-9a-fA-F]{32}", key_hex.strip()) is not None


def write_key_file(key_hex, path):
    with open(path, "w", encoding="ascii") as f:
        f.write(f"# watermarking key for audiowmark\n\nkey {key_hex.strip().lower()}\n")


def available(env=None):
    env = os.environ if env is None else env
    return bool(shutil.which(BIN)) and valid_key(env.get(KEY_ENV, ""))


def _blend_edges(original, marked, sr):
    """Keep a loop's first/last LOOP_EDGE_SECONDS original, crossfading to the
    marked audio over LOOP_FADE_SECONDS -- the loop point is untouched."""
    import numpy as np
    n = len(original)
    edge, fade = int(LOOP_EDGE_SECONDS * sr), int(LOOP_FADE_SECONDS * sr)
    if n <= 2 * (edge + fade):
        return original
    w = np.zeros(n, np.float32)
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, fade, dtype=np.float32))
    w[edge:edge + fade] = ramp
    w[edge + fade:n - edge - fade] = 1.0
    w[n - edge - fade:n - edge] = ramp[::-1]
    return original * (1 - w)[:, None] + marked[:n] * w[:, None]


def embed(wav, slug, day, fmt, volume, seed, loop=False, env=None):
    """Watermark `wav` in place. True if marked; False (audio untouched) if
    audiowmark/key are missing or anything fails."""
    env = os.environ if env is None else env
    if not available(env):
        print("  (no audio watermark: audiowmark or WATERMARK_KEY missing)")
        return False
    message = payload(slug, day, fmt, volume, seed)
    try:
        import numpy as np
        import soundfile as sf
        with tempfile.TemporaryDirectory() as tmp:
            key, out = os.path.join(tmp, "wm.key"), os.path.join(tmp, "marked.wav")
            write_key_file(env[KEY_ENV], key)
            subprocess.run([BIN, "add", "--key", key, "--strength", str(STRENGTH),
                            wav, out, message], check=True, capture_output=True, timeout=1800)
            original, sr = sf.read(wav, always_2d=True, dtype="float32")
            marked, msr = sf.read(out, always_2d=True, dtype="float32")
            if msr != sr or marked.shape[1] != original.shape[1] or len(marked) < len(original):
                raise ValueError("watermarked audio came back in a different shape")
            result = _blend_edges(original, marked, sr) if loop else marked[:len(original)]
            info = sf.info(wav)
            sf.write(wav, np.clip(result, -1, 1), sr, subtype=info.subtype)
    except Exception as e:  # noqa: BLE001 -- an optional extra must never stop an upload
        print(f"  ! audio watermark skipped ({type(e).__name__}: {e})")
        return False
    print(f"  audio watermark {message}{' (loop-safe)' if loop else ''}")
    return True


def read(media, key_file):
    """Every watermark of ours found in a video/audio file: [dict]."""
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "audio.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", media, "-vn", "-ac", "2",
                        "-ar", "48000", wav], check=True)
        out = subprocess.run([BIN, "get", "--key", key_file, wav], check=True,
                             capture_output=True, text=True).stdout
    found = {}
    for hex32 in re.findall(r"\b([0-9a-f]{32})\b", out):
        info = decode(hex32)
        if info:
            found[hex32] = info
    return list(found.values())


def new_key(modal_secret, backup):
    """Make a private key, store it in Modal and in a local backup file --
    never printed. Modal secrets can't be read back: keep the backup safe."""
    key_hex = secrets.token_hex(16)
    os.makedirs(os.path.dirname(os.path.abspath(backup)), exist_ok=True)
    if os.path.exists(backup):
        sys.exit(f"{backup} already exists -- refusing to replace an existing key")
    write_key_file(key_hex, backup)
    import modal
    modal.Secret.objects.create(modal_secret, {KEY_ENV: key_hex})
    print(f"Key stored in Modal secret '{modal_secret}' ({KEY_ENV}) and backed up to {backup}")


def main():
    p = argparse.ArgumentParser(description="Proof-of-ownership audio watermark.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read", help="find our watermark in a video/audio file")
    r.add_argument("media")
    r.add_argument("--key-file", required=True)
    k = sub.add_parser("new-key", help="create the private key (once)")
    k.add_argument("--modal-secret", default="watermark-key")
    k.add_argument("--backup", required=True)
    args = p.parse_args()
    if args.cmd == "new-key":
        new_key(args.modal_secret, args.backup)
        return
    found = read(args.media, args.key_file)
    if not found:
        print("No watermark of ours found.")
        sys.exit(1)
    for info in found:
        print(f"OURS: channel={info['channel']} day={info['day']} format={info['format']} "
              f"Vol.{info['volume']} seed={info['seed']}")


if __name__ == "__main__":
    main()
