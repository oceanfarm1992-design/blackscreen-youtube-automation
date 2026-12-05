"""Tamil songs with Eleven Music, on Modal (app "tamil-songs").

Uses the Modal secret `elevenlabs` (your ElevenLabs API key -- any key name
starting with ELEVEN works). Only songs marked "approved": true in the song
file are made. Each song is generated from its composition plan, then
ElevenLabs speech-to-text (Scribe, Tamil) writes down what was sung, and the
report shows how much of the lyrics came through clearly.

    py -m modal run tamil_songs_app.py                         # show plan + credit estimate only
    py -m modal run tamil_songs_app.py --go                    # make the approved songs
    py -m modal run tamil_songs_app.py --go --only song-02     # one song
    py -m modal run tamil_songs_app.py --go --approve --file tamil_songs/sad_songs.json
                                    # --approve = you approve these lyrics on this run

Files land in tamil_song_tests/ on your PC: <id>.mp3 and <id>.json (report).

Lyrics by GPT (the Tamil channel's writer model and key, secret "Facebook"):

    py -m modal run tamil_songs_app.py --write "mother waiting for her son abroad; never give up" --mood sad
                                    # -> tamil_songs/gpt_songs.json, not approved yet
    py -m modal run tamil_songs_app.py --go --approve --file tamil_songs/gpt_songs.json
"""
import json
import os
import sys

import modal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "tamil_songs"))
import songs as S  # noqa: E402

app = modal.App("tamil-songs")
image = (modal.Image.debian_slim(python_version="3.11")
         .apt_install("ffmpeg")
         .pip_install("requests>=2.32,<3")
         .add_local_dir(os.path.join(HERE, "tamil_songs"), "/root/tamil_songs",
                        ignore=["**/__pycache__/**"]))


@app.function(image=image, secrets=[modal.Secret.from_name("elevenlabs")], cpu=0.25,
              memory=512, timeout=900)
def make_song(song: dict) -> dict:
    """Generate one song and check its lyrics. Returns the mp3 bytes + a report."""
    import requests
    sys.path.insert(0, "/root/tamil_songs")
    import songs as S2
    key = S2.api_key(os.environ)
    r = requests.post(f"{S2.API}/music", params={"output_format": "mp3_44100_128"},
                      headers={"xi-api-key": key},
                      json={"composition_plan": S2.composition_plan(song),
                            "model_id": S2.MUSIC_MODEL}, timeout=600)
    if r.status_code != 200:
        return {"id": song["id"], "error": f"music HTTP {r.status_code}: {r.text[:500]}"}
    audio = r.content
    # Check the words in short pieces: over a long held "ஆ"/"ஓ" the transcriber
    # can loop and write that one sound hundreds of times; such pieces are
    # left out (they are the hums, not the lyrics).
    import subprocess
    import tempfile
    pieces, skipped, check_error = [], 0, None
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "song.mp3")
        with open(src, "wb") as fh:
            fh.write(audio)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", src, "-f", "segment",
                        "-segment_time", str(S2.CHECK_PIECE_SECONDS), "-c", "copy",
                        os.path.join(d, "p%03d.mp3")], check=True)
        for name in sorted(n for n in os.listdir(d) if n.startswith("p")):
            with open(os.path.join(d, name), "rb") as fh:
                t = requests.post(f"{S2.API}/speech-to-text", headers={"xi-api-key": key},
                                  data={"model_id": S2.STT_MODEL, "language_code": "tam"},
                                  files={"file": (name, fh, "audio/mpeg")}, timeout=300)
            if t.status_code != 200:
                check_error = f"speech-to-text HTTP {t.status_code}: {t.text[:300]}"
                break
            text = t.json().get("text", "")
            if S2.looks_stuck(text):
                skipped += 1
            else:
                pieces.append(text)
    heard = " ".join(pieces)
    stuck = bool(skipped) and not heard
    score = S2.lyric_match(S2.lyrics_text(song), heard) if heard else None
    return {"id": song["id"], "title": song["title"], "seconds": S2.seconds(song),
            "audio": audio, "heard": heard[:2000], "lyric_match": score,
            "verdict": ("check failed: the transcriber got stuck on one sound -- please listen"
                        if stuck else S2.verdict(score) if score is not None else "not checked"),
            "hum_pieces_skipped": skipped, "check_error": check_error,
            "model": S2.MUSIC_MODEL}


writer_image = (modal.Image.debian_slim(python_version="3.11")
                .pip_install("openai>=1.40,<3")
                .add_local_dir(os.path.join(HERE, "tamil_songs"), "/root/tamil_songs",
                               ignore=["**/__pycache__/**"]))


@app.function(image=writer_image, secrets=[modal.Secret.from_name("Facebook")], cpu=0.25,
              timeout=1800)
def write_lyrics(themes: list, mood: str, existing: list, first_number: int) -> list:
    """GPT writes one song per theme; returns [{"song", "problems"}]."""
    sys.path.insert(0, "/root/tamil_songs")
    import lyricist as L
    from openai import OpenAI
    client = OpenAI(api_key=os.environ[L.OPENAI_KEY_ENV].strip())

    def ask(messages):
        r = client.chat.completions.create(model=L.WRITER_MODEL, messages=messages)
        return r.choices[0].message.content or ""

    out = []
    for i, theme in enumerate(themes):
        song, probs = L.write_song(ask, theme, theme, mood, f"gpt-{first_number + i:02d}",
                                   existing + [o["song"] for o in out if o["song"]])
        out.append({"song": song, "problems": probs})
    return out


def _write(themes_text: str, mood: str, file: str) -> None:
    sys.path.insert(0, os.path.join(HERE, "tamil_songs"))
    import lyricist as L
    if mood not in L.MOODS:
        raise SystemExit(f"--mood must be one of {sorted(L.MOODS)}")
    themes = [t.strip() for t in themes_text.split(";") if t.strip()]
    path = os.path.join(HERE, file)
    existing = S.load(path) if os.path.exists(path) else []
    known = []
    for f in ("test_songs.json", "sad_songs.json"):
        p = os.path.join(HERE, "tamil_songs", f)
        if os.path.exists(p):
            known += S.load(p)
    nums = [int(s["id"].split("-")[1]) for s in existing if s["id"].startswith("gpt-")]
    results = write_lyrics.remote(themes, mood, existing + known, max(nums, default=0) + 1)
    for r in results:
        song = r["song"]
        if not song:
            print(f"FAILED: {r['problems']}")
            continue
        existing.append(song)
        print(f"\n{song['id']}  {song['title']}  ({song['meaning']}, {mood})")
        for sec in song["sections"]:
            print(f"  [{sec['name']}]")
            for line in sec["lines"]:
                print(f"    {line}")
        if r["problems"]:
            print("  ! check: " + "; ".join(r["problems"]))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(existing, fh, ensure_ascii=False, indent=1)
    print(f"\nSaved to {file} (not approved). Read them, then make them with:\n"
          f"  py -m modal run tamil_songs_app.py --go --approve --file {file}")


@app.local_entrypoint()
def main(file: str = "tamil_songs/test_songs.json", go: bool = False, only: str = "",
         out_dir: str = "tamil_song_tests", approve: bool = False, write: str = "",
         mood: str = "sad"):
    if write:
        return _write(write, mood, "tamil_songs/gpt_songs.json")
    songs = S.load(os.path.join(HERE, file) if not os.path.isabs(file) else file)
    if only:
        songs = [s for s in songs if s["id"] == only]
    if approve:  # the person running this approves the lyrics, this run only
        songs = [dict(s, approved=True) for s in songs]
        print(f"Lyrics approved by you on this run: {', '.join(s['id'] for s in songs)}")
    ready, waiting = [], []
    for s in songs:
        (waiting if S.problems(s) else ready).append(s)
    for s in waiting:
        print(f"SKIP {s['id']} {s['title']}: " + "; ".join(S.problems(s)))
    print(f"Ready: {len(ready)} song(s), {sum(S.seconds(s) for s in ready)} s, "
          f"about {S.credits(ready)} credits (+ a little for the lyric check)")
    if not go or not ready:
        print("Nothing generated. Approve the lyrics, then add --go." if not go else "")
        return
    os.makedirs(out_dir, exist_ok=True)
    for res in make_song.map(ready):
        if res.get("error"):
            print(f"FAILED {res['id']}: {res['error']}")
            continue
        with open(os.path.join(out_dir, f"{res['id']}.mp3"), "wb") as fh:
            fh.write(res.pop("audio"))
        with open(os.path.join(out_dir, f"{res['id']}.json"), "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
        score = res["lyric_match"]
        print(f"{res['id']} {res['title']}: {out_dir}/{res['id']}.mp3 -- lyrics "
              f"{'%.0f%%' % (score * 100) if score is not None else 'not checked'} "
              f"({res['verdict']})")
