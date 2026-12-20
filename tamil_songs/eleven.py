"""ElevenLabs calls for a song: make it (Eleven Music), check how much of the
lyrics was sung clearly (Scribe, Tamil, in 10-second pieces so a held vowel
can't make the transcriber loop), and get word timings for the captions."""
import os
import subprocess
import tempfile

import songs as S


def make_music(requests, song: dict, key: str) -> bytes:
    r = requests.post(f"{S.API}/music", params={"output_format": "mp3_44100_128"},
                      headers={"xi-api-key": key},
                      json={"composition_plan": S.composition_plan(song), "model_id": S.MUSIC_MODEL},
                      timeout=900)
    if r.status_code != 200:
        raise RuntimeError(f"music HTTP {r.status_code}: {r.text[:300]}")
    return r.content


def make_plan_music(requests, plan: dict, key: str) -> bytes:
    """Instrumental music (mp3 bytes) from a composition plan (story.music_plan)."""
    r = requests.post(f"{S.API}/music", params={"output_format": "mp3_44100_128"},
                      headers={"xi-api-key": key},
                      json={"composition_plan": plan, "model_id": S.MUSIC_MODEL}, timeout=900)
    if r.status_code != 200:
        raise RuntimeError(f"music HTTP {r.status_code}: {r.text[:300]}")
    return r.content


def _stt(requests, path: str, key: str, timestamps: bool = False) -> dict:
    data = {"model_id": S.STT_MODEL, "language_code": "tam"}
    if timestamps:
        data["timestamps_granularity"] = "word"
    with open(path, "rb") as fh:
        r = requests.post(f"{S.API}/speech-to-text", headers={"xi-api-key": key}, data=data,
                          files={"file": (os.path.basename(path), fh, "audio/mpeg")}, timeout=600)
    if r.status_code != 200:
        raise RuntimeError(f"speech-to-text HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def check(requests, audio: bytes, song: dict, key: str) -> dict:
    """{"match", "heard", "hum_pieces_skipped", "words"}: the lyric check in
    short pieces, plus whole-song word timings for the captions."""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "song.mp3")
        with open(src, "wb") as fh:
            fh.write(audio)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", src, "-f", "segment",
                        "-segment_time", str(S.CHECK_PIECE_SECONDS), "-c", "copy",
                        os.path.join(d, "p%03d.mp3")], check=True)
        pieces, skipped = [], 0
        for name in sorted(n for n in os.listdir(d) if n.startswith("p")):
            path = os.path.join(d, name)
            if os.path.getsize(path) < 4000:          # a tiny leftover at the very end
                continue
            text = _stt(requests, path, key).get("text", "")
            if S.looks_stuck(text):
                skipped += 1
            else:
                pieces.append(text)
        words = _stt(requests, src, key, timestamps=True).get("words", [])
    heard = " ".join(pieces)
    return {"match": S.lyric_match(S.lyrics_text(song), heard) if heard else 0.0,
            "heard": heard[:2000], "hum_pieces_skipped": skipped, "words": words}
