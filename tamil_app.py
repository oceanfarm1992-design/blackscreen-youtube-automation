"""உங்கள் இலக்கை நோக்கி -- the Tamil motivation channel on Modal (app "tamil-motivation").

One Short a day: an approved script (tamil_motivation/scripts.json) voiced in
the user's own voice (IndicF5, every line checked by Whisper), over the
picture of one of that day's music Shorts with its AI music lowered under the
voice, posted publicly to YouTube (secret yt-tamil) and as a Facebook Reel.

`daily` is started by blackscreen-youtube's dispatcher (no cron of its own) at
14:30 India time on weekdays and 09:30 on weekends (modal_app.tamil_due). When REFILL_WHEN_LEFT or fewer scripts are left, `refill`
has GPT-6.2-sol (tamil_motivation/writer.py) write the next batch of 10; they
are checked automatically and kept in the Volume `tamil-scripts`
(auto_scripts.json, plus a readable batch_NN.md). Test without posting:

    modal run tamil_app.py --script-id b01-01 --day 2026-12-01 --out test.mp4

The user's voice reference lives only in the private Volume `tamil-voice`.

Slot days (tamil_songs/song_post.py): from 2026-12-07 every third day is a special
day. SLOT_KIND decides what it posts: "story" (from 2026-12-22: a narrated short story
over sad piano and strings -- GPT writes it, refill_stories; Eleven Music makes the sad
music; your cloned voice reads it) or "song" (the earlier songs, kept switched off).
When a story can't be made the day posts the next script instead.

Song days (tamil_songs/song_post.py): from 2026-12-07 every third day posts an
energetic motivational song instead -- GPT lyrics (refill_songs), sung by
Eleven Music (secret `elevenlabs`), checked by Tamil speech-to-text (made
again once if under 85% clear; still unclear -> that day posts the next
script instead), lyrics synced on an ember background. Bank and history live
in the Volume `tamil-scripts` (songs_bank.json, songs_posted.json,
fallback_days.json).
"""
import json
import os
import sys
from datetime import date

import modal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "tamil_motivation"))
import tiktok as TT  # noqa: E402  (TikTok through Zernio; never raises)
APP_DIR = "/root/app"
PICTURE_DIR, MUSIC_DIR, VOICE_DIR = "/pictures", "/music", "/voice"
AUTO_DIR = "/auto"
AUTO_FILE = f"{AUTO_DIR}/auto_scripts.json"
SONG_BANK = f"{AUTO_DIR}/songs_bank.json"
SONGS_POSTED = f"{AUTO_DIR}/songs_posted.json"
FALLBACK_DAYS = f"{AUTO_DIR}/fallback_days.json"
SONG_DAYS_DONE = f"{AUTO_DIR}/song_days_done.json"  # {day: song id}: a retry never posts twice
STORY_BANK = f"{AUTO_DIR}/stories_bank.json"
STORIES_POSTED = f"{AUTO_DIR}/stories_posted.json"
STORY_DAYS_DONE = f"{AUTO_DIR}/story_days_done.json"  # {day: story id}: a retry never posts twice
REFILL_WHEN_LEFT = 3  # write the next batch when this many scripts (or fewer) are left
# Calm channels first; the bank keeps one picture per scheduled Short.
PICTURE_ORDER = ("scripts", "aether", "hearth", "manor", "sanctuary", "horizon", "resonance")

app = modal.App("tamil-motivation")
voice_volume = modal.Volume.from_name("tamil-voice")
pictures = modal.Volume.from_name("blackscreen-pictures").read_only()
music = modal.Volume.from_name("blackscreen-music").read_only()
auto_volume = modal.Volume.from_name("tamil-scripts", create_if_missing=True)
HF =[modal.Secret.from_name("huggingface-secret")]


def _code(img: modal.Image) -> modal.Image:
    return (img.env({"PYTHONPATH": f"{APP_DIR}:{APP_DIR}/scripts:{APP_DIR}/tamil_motivation"
                                   f":{APP_DIR}/tamil_songs"})
            .add_local_dir(os.path.join(HERE, "tamil_songs"), f"{APP_DIR}/tamil_songs",
                           ignore=["**/__pycache__/**"])
            .add_local_dir(os.path.join(HERE, "scripts"), f"{APP_DIR}/scripts",
                           ignore=["**/__pycache__/**"])
            .add_local_dir(os.path.join(HERE, "tamil_motivation"), f"{APP_DIR}/tamil_motivation",
                           ignore=["**/__pycache__/**"]))


# IndicF5 needs these exact pins (newer transformers/torchaudio/numpy break it).
voice_image = _code(
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("git", "ffmpeg")
    .pip_install("git+https://github.com/ai4bharat/IndicF5.git", "soundfile", "librosa")
    .pip_install("pyarrow>=15,<18", "datasets>=3,<3.6", "numpy<2", "transformers==4.49.0",
                 "accelerate<1.5", "torch==2.6.0", "torchaudio==2.6.0")
    .env({"HF_HOME": f"{VOICE_DIR}/hf"}))

# Tamil text shaping: libraqm + Noto Sans Tamil.
render_image = _code(
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-noto-core", "libraqm0", "libfribidi0")
    .pip_install("numpy<3", "soundfile", "opencv-python-headless>=4.10,<5", "Pillow>=11,<14",
                 "google-auth>=2.62.0,<3", "google-auth-oauthlib>=1.5.0,<2",
                 "google-api-python-client>=2.201.0,<3", "requests>=2.32,<3"))
PUBLISH_SECRETS = [modal.Secret.from_name(n) for n in ("yt-client", "yt-tamil", "Facebook")]
SONG_SECRET = modal.Secret.from_name("elevenlabs")
# The TikTok key (TIK_ZERNIO_API) may sit in any secret the app already has, or in a
# separate one with one of these names; those that exist when deploying are attached.
TIKTOK_SECRET_NAMES = ("zernio", "Zernio", "tiktok", "TikTok", "tik-zernio", "tik_zernio",
                       "TIK_ZERNIO_API", "tik-zernio-api")


def _tiktok_secrets() -> list:
    if not modal.is_local():          # in a container the deployed function already has them
        return []
    existing = {x.name for x in modal.Secret.objects.list()}
    return [modal.Secret.from_name(n) for n in TIKTOK_SECRET_NAMES if n in existing]
writer_image = _code(modal.Image.debian_slim(python_version="3.11").pip_install("openai>=1.40,<3"))


@app.function(image=voice_image, secrets=HF, volumes={VOICE_DIR: voice_volume}, gpu="L4",
              cpu=2.0, memory=16384, timeout=1800)
def narrate(lines: list) -> list:
    """One checked take per line: {"audio", "check", "takes"} (audio at 24 kHz)."""
    from narrate import Narrator
    takes = Narrator().voice(lines)
    voice_volume.commit()  # keeps the downloaded model weights cached
    return takes


def pick_picture(bank: str, day: date):
    """(slug, picture, depth, meta) of the calmest channel with a Short that day."""
    import picture_bank as PB
    for slug in PICTURE_ORDER:
        hit = PB.lookup(bank, slug, day, "short", 1)
        if hit and not hit[2].get("problems"):
            return slug, hit[0], hit[1], hit[2]
    raise RuntimeError(f"no usable Short picture in the bank for {day}")


def pick_music(library: str, slug: str, theme: str, day: date):
    import music_library as ML
    return ML.pick_track(ML.list_tracks(library, slug, theme), seed=day.toordinal())


def _make(script: dict, day: date, out: str, track: str = None, music_lufs: float = None) -> dict:
    """Voice (GPU call) + render (this container) -> `out`; a report dict.
    `track`: a music file to use instead of the calm library track (stories)."""
    import render
    slug, picture, depth, meta = pick_picture(PICTURE_DIR, day)
    if track is None:
        track = pick_music(MUSIC_DIR, slug, meta.get("theme", ""), day)
    takes = narrate.remote(script["lines"])
    extra = {"music_lufs": music_lufs} if music_lufs else {}
    info = render.render(picture, depth, script["lines"], [t["audio"] for t in takes],
                         24000, track, out, seed=day.toordinal(), **extra)
    return {"picture": f"{slug}/{os.path.basename(picture)}",
            "music": (os.path.relpath(track, MUSIC_DIR) if track and track.startswith(MUSIC_DIR)
                      else ("new music made for this video" if track else None)),
            **info,
            "checks": [dict(t["check"], takes=t["takes"]) for t in takes]}


def _read_auto() -> list:
    try:
        with open(AUTO_FILE, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return []
    return json.loads(text) if text.strip() else []


def _load_scripts() -> list:
    """Your approved scripts (repo), then the automatically written ones (Volume)."""
    with open(os.path.join(APP_DIR, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        approved = json.load(fh)
    auto_volume.reload()
    return approved + _read_auto()


@app.function(image=writer_image, secrets=[modal.Secret.from_name("Facebook")],
              volumes={AUTO_DIR: auto_volume}, cpu=0.25, timeout=1800)
def refill(day_iso: str, force: bool = False) -> dict:
    """Write the next batch if REFILL_WHEN_LEFT or fewer scripts are left on
    `day_iso` (or `force`). Safe to call twice: it re-checks first."""
    import publish as P
    import writer as W
    from openai import OpenAI
    scripts = _load_scripts()
    left = P.scripts_left(scripts, date.fromisoformat(day_iso))
    if left > REFILL_WHEN_LEFT and not force:
        return {"status": "not needed", "left": left}
    client = OpenAI(api_key=os.environ[W.OPENAI_KEY_ENV].strip())
    usage = {"input": 0, "output": 0}

    def ask(messages: list) -> str:
        r = client.chat.completions.create(model=W.WRITER_MODEL, messages=messages)
        usage["input"] += r.usage.prompt_tokens
        usage["output"] += r.usage.completion_tokens
        return r.choices[0].message.content or ""

    entries = W.write_batch(ask, scripts, approved=f"auto-{day_iso}")
    if entries:
        merged = _read_auto() + entries
        tmp = AUTO_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, AUTO_FILE)  # never leaves a half-written file
        batch = entries[0]["id"].split("-")[0]
        with open(f"{AUTO_DIR}/batch_{batch}.md", "w", encoding="utf-8") as fh:
            fh.write(W.to_markdown(entries, f"உங்கள் இலக்கை நோக்கி: {batch} (written by {W.WRITER_MODEL})",
                                   f"Written and checked automatically on {day_iso}."))
        auto_volume.commit()
    return {"status": "written", "added": [e["id"] for e in entries], "left_before": left,
            "usage": usage}


@app.function(image=render_image, volumes={PICTURE_DIR: pictures, MUSIC_DIR: music},
              cpu=4.0, memory=8192, timeout=1800)
def make_short(script: dict, day_iso: str) -> dict:
    """A test video, returned instead of posted."""
    out = f"/tmp/{script['id']}.mp4"
    report = _make(script, date.fromisoformat(day_iso), out)
    with open(out, "rb") as fh:
        return {"video": fh.read(), **report}


def _refill(day_iso: str, log) -> None:
    """Ask `refill` for the next batch; a failure is logged and retried tomorrow."""
    try:
        log(f"refill: {refill.remote(day_iso)}")
    except Exception as e:  # never let script writing break the day's post
        log(f"refill failed ({type(e).__name__}: {e}); will try again tomorrow")


@app.function(image=writer_image, secrets=[modal.Secret.from_name("Facebook")],
              volumes={AUTO_DIR: auto_volume}, cpu=0.25, timeout=1800)
def refill_stories(day_iso: str, force: bool = False, reset: bool = False) -> dict:
    """GPT writes the next short stories (checked in code) into the story bank.
    reset: first throw away the stories not yet posted (to rewrite them under new rules).
    Prints what it wrote (modal run shows output, not return values)."""
    import story as ST
    import story_writer as SW
    import writer as W
    import song_post as SP
    from openai import OpenAI
    auto_volume.reload()
    bank, posted = SP.load_json(STORY_BANK, []), SP.load_json(STORIES_POSTED, [])
    if reset:
        bank = [b for b in bank if b["id"] in set(posted)]
    if ST.stories_left(bank, posted) > ST.REFILL_WHEN_LEFT and not force:
        return {"status": "not needed", "left": ST.stories_left(bank, posted)}
    client = OpenAI(api_key=os.environ[W.OPENAI_KEY_ENV].strip())

    def ask(messages: list) -> str:
        r = client.chat.completions.create(model=W.WRITER_MODEL, messages=messages)
        return r.choices[0].message.content or ""

    entries = SW.story_batch(ask, _load_scripts(), bank, approved=f"auto-{day_iso}",
                             count=ST.REFILL_COUNT)
    if entries or reset:
        SP.save_json(STORY_BANK, bank + entries)
        auto_volume.commit()
    for e in entries:
        print("STORY_WRITTEN " + json.dumps({"id": e["id"], "theme": e["theme_en"], "hook": e["hook"],
                                              "lines": e["lines"]}, ensure_ascii=False))
    return {"status": "written", "added": [e["id"] for e in entries]}


def _story_day(day: date, log, test: bool = False):
    """Make and post the day's short story: GPT's story, your cloned voice,
    fresh sad piano & strings. Returns a report, or None when no story could be
    made (the day then posts a script instead). test=True: one PRIVATE YouTube
    upload to review, nothing else posted, nothing recorded."""
    import tempfile

    import eleven as E
    import publish as P
    import requests
    import song_post as SP
    import songs as S
    import story as ST
    auto_volume.reload()
    done = SP.load_json(STORY_DAYS_DONE, {})
    if not test and day.isoformat() in done:
        log(f"{day}: story {done[day.isoformat()]} already posted today")
        return {"day": day.isoformat(), "story": done[day.isoformat()], "status": "already posted"}
    bank, posted = SP.load_json(STORY_BANK, []), SP.load_json(STORIES_POSTED, [])
    if ST.stories_left(bank, posted) <= ST.REFILL_WHEN_LEFT:
        try:
            log(f"refill_stories: {refill_stories.remote(day.isoformat())}")
        except Exception as e:  # noqa: BLE001
            log(f"refill_stories failed ({type(e).__name__}: {e})")
        auto_volume.reload()
        bank = SP.load_json(STORY_BANK, [])
    story = ST.next_story(bank, posted)
    if not story:
        log("no story in the bank")
        return None
    with tempfile.TemporaryDirectory() as d:
        track, sad = None, False
        try:                                  # new sad piano & strings, made for this story
            plan = ST.music_plan(day.toordinal())
            mp3 = os.path.join(d, "sad.mp3")
            with open(mp3, "wb") as fh:
                fh.write(E.make_plan_music(requests, plan, S.api_key(os.environ)))
            track, sad = mp3, True
        except Exception as e:  # noqa: BLE001 -- the story still posts, over the calm library music
            log(f"sad music failed ({type(e).__name__}: {e}); using the library music")
        out = os.path.join(d, "story.mp4")
        report = _make(story, day, out, track=track, music_lufs=ST.MUSIC_LUFS if sad else None)
        meta = P.metadata(story)
        if test:
            video_id = P.upload_youtube(out, meta, log=log, privacy="private")
            log(f"{day}: TEST story {story['id']} uploaded PRIVATE -> https://youtu.be/{video_id}")
            return {"day": day.isoformat(), "story": story["id"], "youtube": video_id,
                    "private": True, "sad_music": sad, "seconds": report.get("seconds")}
        video_id = P.upload_youtube(out, meta, log=log)
        fb = P.upload_facebook(out, meta) if video_id else "skipped: not uploaded to YouTube"
        tt = (TT.post_video(out, meta, "short", log=log) if video_id
              else "skipped: not uploaded to YouTube")
    posted.append(story["id"])
    SP.save_json(STORIES_POSTED, posted)
    done[day.isoformat()] = story["id"]
    SP.save_json(STORY_DAYS_DONE, done)
    auto_volume.commit()
    log(f"{day}: story {story['id']} -> https://youtu.be/{video_id} | facebook {fb} | tiktok {tt}")
    return {"day": day.isoformat(), "story": story["id"], "title": story["hook"], "youtube": video_id,
            "facebook": fb, "tiktok": tt, "sad_music": sad, "seconds": report.get("seconds")}


@app.function(image=writer_image, secrets=[modal.Secret.from_name("Facebook")],
              volumes={AUTO_DIR: auto_volume}, cpu=0.25, timeout=1800)
def refill_songs(day_iso: str) -> dict:
    """GPT writes the next songs' lyrics (checked in code) into the song bank."""
    import lyricist as L
    import song_post as SP
    from openai import OpenAI
    auto_volume.reload()
    bank, posted = SP.load_bank(SONG_BANK, f"{APP_DIR}/tamil_songs"), SP.load_json(SONGS_POSTED, [])
    if SP.songs_left(bank, posted) > SP.REFILL_WHEN_LEFT:
        return {"status": "not needed"}
    client = OpenAI(api_key=os.environ[L.OPENAI_KEY_ENV].strip())

    def ask(messages: list) -> str:
        r = client.chat.completions.create(model=L.WRITER_MODEL, messages=messages)
        return r.choices[0].message.content or ""

    added = []
    for theme in SP.next_themes(bank):
        sid = f"song-{day_iso}-{len(bank) + 1:03d}"
        song, probs = L.write_song(ask, theme, theme, SP.MOOD, sid, bank)
        if song and not probs:
            song["approved"] = True            # automatic: checked in code, then by ear-check below
            bank.append(song)
            added.append(sid)
    SP.save_json(SONG_BANK, bank)
    auto_volume.commit()
    return {"status": "written", "added": added}


def _song_day(day: date, log):
    """Make, check and post the day's song. Returns a report, or None when no
    good song could be made (the day then posts a script instead)."""
    import tempfile

    import eleven as E
    import publish as P
    import requests
    import song_post as SP
    import songs as S
    auto_volume.reload()
    done = SP.load_json(SONG_DAYS_DONE, {})
    if day.isoformat() in done:
        log(f"{day}: song {done[day.isoformat()]} already posted today")
        return {"day": day.isoformat(), "song": done[day.isoformat()], "status": "already posted"}
    bank, posted = SP.load_bank(SONG_BANK, f"{APP_DIR}/tamil_songs"), SP.load_json(SONGS_POSTED, [])
    if SP.songs_left(bank, posted) <= SP.REFILL_WHEN_LEFT:
        try:
            log(f"refill_songs: {refill_songs.remote(day.isoformat())}")
        except Exception as e:  # noqa: BLE001
            log(f"refill_songs failed ({type(e).__name__}: {e})")
        auto_volume.reload()
        bank = SP.load_bank(SONG_BANK, f"{APP_DIR}/tamil_songs")
    song = SP.next_song(bank, posted)
    if not song:
        log("no song in the bank")
        return None
    key = S.api_key(os.environ)
    best = None
    for attempt in range(SP.TRIES):
        try:
            audio = E.make_music(requests, song, key)
            check = E.check(requests, audio, song, key)
        except Exception as e:  # noqa: BLE001
            log(f"song attempt {attempt + 1} failed: {type(e).__name__}: {e}")
            continue
        log(f"song {song['id']} attempt {attempt + 1}: {check['match']:.0%} of the lyrics clear")
        if best is None or check["match"] > best[1]["match"]:
            best = (audio, check)
        if check["match"] >= SP.MIN_MATCH:
            break
    if not best or best[1]["match"] < SP.MIN_MATCH:
        log(f"song {song['id']} not clear enough; posting a script today instead")
        return None
    audio, check = best
    with tempfile.TemporaryDirectory() as d:
        mp3 = os.path.join(d, "song.mp3")
        with open(mp3, "wb") as fh:
            fh.write(audio)
        length = S.seconds(song)
        lines = SP.align(song, check["words"], length)
        if len(lines) < 0.6 * sum(len(sec["lines"]) for sec in song["sections"]):
            lines = SP.section_timing(song, length)
        out = os.path.join(d, "song.mp4")
        SP.render(mp3, lines, song["title"], out, d, day.toordinal(),
                  os.path.join(APP_DIR, "scripts"), length)
        meta = SP.metadata(song)
        import upload_youtube as U
        yt = U.get_service(P.YT_PREFIX)
        if U.is_duplicate_title(U.recent_upload_titles(yt), meta["title"]):
            video_id = ""
            log(f"already on the channel: {meta['title']}")
        else:
            video_id = U.upload_video(yt, out, meta["title"], meta["description"], meta["tags"],
                                      category_id=SP.YT_CATEGORY, privacy="public", synthetic=True)
        fb = P.upload_facebook(out, meta) if video_id else "skipped: not uploaded to YouTube"
        tt = (TT.post_video(out, meta, "song", log=log) if video_id
              else "skipped: not uploaded to YouTube")
    posted.append(song["id"])
    SP.save_json(SONGS_POSTED, posted)
    done[day.isoformat()] = song["id"]
    SP.save_json(SONG_DAYS_DONE, done)
    auto_volume.commit()
    log(f"{day}: song {song['id']} -> https://youtu.be/{video_id} | facebook {fb} | tiktok {tt}")
    return {"day": day.isoformat(), "song": song["id"], "title": song["title"],
            "youtube": video_id, "facebook": fb, "tiktok": tt, "lyrics_clear": check["match"]}


@app.function(image=render_image, secrets=PUBLISH_SECRETS + [SONG_SECRET] + _tiktok_secrets(),
              volumes={PICTURE_DIR: pictures, MUSIC_DIR: music, AUTO_DIR: auto_volume},
              cpu=4.0, memory=8192, timeout=3600)
def daily(day_iso: str) -> dict:
    """The day's Short: make it, post it to YouTube, then as a Facebook Reel.
    Then top up the script bank when it is running low."""
    import logging

    import publish as P
    log = logging.getLogger("tamil").info
    logging.basicConfig(level=logging.INFO)
    import song_post as SP
    day = date.fromisoformat(day_iso)
    auto_volume.reload()
    fallback_days = SP.load_json(FALLBACK_DAYS, [])
    if SP.is_song_day(day) and day_iso not in fallback_days:
        kind = SP.slot_kind(day)
        try:
            report = _story_day(day, log) if kind == "story" else _song_day(day, log)
        except Exception as e:  # noqa: BLE001 -- never lose the day
            log(f"{kind} day failed ({type(e).__name__}: {e}); posting a script instead")
            report = None
        if report:
            return report
        fallback_days.append(day_iso)
        SP.save_json(FALLBACK_DAYS, fallback_days)
        auto_volume.commit()
    scripts = _load_scripts()
    script = P.script_for(scripts, day, fallback_days)
    if not script:  # ran out (e.g. earlier refills failed): write now, then post
        _refill(day_iso, log)
        scripts = _load_scripts()
        script = P.script_for(scripts, day, fallback_days)
    if not script:
        log(f"{day}: no script left and none could be written -- nothing posted")
        return {"day": day_iso, "status": "no script"}
    out = f"/tmp/{script['id']}.mp4"
    report = _make(script, day, out)
    meta = P.metadata(script)
    video_id = P.upload_youtube(out, meta, log=log)
    fb = P.upload_facebook(out, meta) if video_id else "skipped: not uploaded to YouTube"
    tt = TT.post_video(out, meta, "short", log=log) if video_id else "skipped: not uploaded to YouTube"
    left = P.scripts_left(scripts, day, fallback_days)
    log(f"{day}: {script['id']} -> https://youtu.be/{video_id} | facebook {fb} | tiktok {tt} | "
        f"{left} script(s) left")
    if left <= REFILL_WHEN_LEFT:
        _refill(day_iso, log)
    from datetime import timedelta
    tomorrow = day + timedelta(days=1)
    if SP.is_song_day(tomorrow):                  # tomorrow's text ready before the slot day
        refill = refill_stories if SP.slot_kind(tomorrow) == "story" else refill_songs
        try:
            log(f"refill for tomorrow ({SP.slot_kind(tomorrow)}): {refill.remote(day_iso)}")
        except Exception as e:  # noqa: BLE001
            log(f"refill for tomorrow failed ({type(e).__name__}: {e}); tomorrow tries again")
    return {"day": day_iso, "script": script["id"], "youtube": video_id, "facebook": fb,
            "tiktok": tt, "scripts_left": left, **report}


TIKTOK_TEST_DONE = f"{AUTO_DIR}/tiktok_test_done.json"


@app.function(image=writer_image, volumes={AUTO_DIR: auto_volume}, cpu=0.25, timeout=300)
def story_mark_posted(story_id: str) -> dict:
    """Record a story as already posted (for example a review copy the owner made
    public by hand), so the story days move on to the next one."""
    import song_post as SP
    import story as ST
    auto_volume.reload()
    bank, posted = SP.load_json(STORY_BANK, []), SP.load_json(STORIES_POSTED, [])
    if story_id not in {b["id"] for b in bank}:
        res = {"status": "unknown story", "story": story_id}
    else:
        if story_id not in posted:
            posted.append(story_id)
            SP.save_json(STORIES_POSTED, posted)
            auto_volume.commit()
        nxt = ST.next_story(bank, posted)
        res = {"status": "marked posted", "story": story_id, "next": nxt and nxt["id"],
               "left": ST.stories_left(bank, posted)}
    print("STORY_MARKED " + json.dumps(res, ensure_ascii=False))
    return res


STORY_SOCIAL_DONE = f"{AUTO_DIR}/story_social_done.json"


@app.function(image=render_image, secrets=PUBLISH_SECRETS + [SONG_SECRET] + _tiktok_secrets(),
              volumes={PICTURE_DIR: pictures, MUSIC_DIR: music, AUTO_DIR: auto_volume},
              cpu=4.0, memory=8192, timeout=3600)
def story_social(story_id: str, day_iso: str) -> dict:
    """A story that is already on YouTube (the owner made the review copy public):
    make it again and post it to Facebook and TikTok ONLY. Once per story."""
    import logging
    import tempfile

    import eleven as E
    import publish as P
    import requests
    import song_post as SP
    import songs as S
    import story as ST
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("tamil").info
    day = date.fromisoformat(day_iso)
    auto_volume.reload()
    done = SP.load_json(STORY_SOCIAL_DONE, {})
    if story_id in done:
        res = {"status": "already posted", "story": story_id, **done[story_id]}
        print("STORY_SOCIAL " + json.dumps(res, ensure_ascii=False))
        return res
    story = next((b for b in SP.load_json(STORY_BANK, []) if b["id"] == story_id), None)
    if not story:
        res = {"status": "unknown story", "story": story_id}
        print("STORY_SOCIAL " + json.dumps(res, ensure_ascii=False))
        return res
    with tempfile.TemporaryDirectory() as d:
        track, sad = None, False
        try:
            mp3 = os.path.join(d, "sad.mp3")
            with open(mp3, "wb") as fh:
                fh.write(E.make_plan_music(requests, ST.music_plan(day.toordinal()), S.api_key(os.environ)))
            track, sad = mp3, True
        except Exception as e:  # noqa: BLE001
            log(f"sad music failed ({type(e).__name__}: {e}); using the library music")
        out = os.path.join(d, "story.mp4")
        _make(story, day, out, track=track, music_lufs=ST.MUSIC_LUFS if sad else None)
        meta = P.metadata(story)
        fb = P.upload_facebook(out, meta)
        tt = TT.post_video(out, meta, "short", log=log)
    done[story_id] = {"facebook": str(fb), "tiktok": str(tt), "day": day_iso}
    SP.save_json(STORY_SOCIAL_DONE, done)
    auto_volume.commit()
    res = {"status": "posted", "story": story_id, "facebook": str(fb), "tiktok": str(tt), "sad_music": sad}
    print("STORY_SOCIAL " + json.dumps(res, ensure_ascii=False))
    return res


@app.function(image=render_image, secrets=PUBLISH_SECRETS + [SONG_SECRET] + _tiktok_secrets(),
              volumes={PICTURE_DIR: pictures, MUSIC_DIR: music, AUTO_DIR: auto_volume},
              cpu=4.0, memory=8192, timeout=3600)
def story_test(day_iso: str) -> dict:
    """Review copy: make the next story exactly as a story day would and upload it
    PRIVATE to YouTube (watch it in YouTube Studio). Nothing else is posted and
    the story is not used up."""
    import logging
    log = logging.getLogger("tamil").info
    logging.basicConfig(level=logging.INFO)
    res = _story_day(date.fromisoformat(day_iso), log, test=True) or {"status": "no story could be made"}
    print("STORY_TEST " + json.dumps(res, ensure_ascii=False))
    return res


@app.function(image=render_image, secrets=PUBLISH_SECRETS + _tiktok_secrets(),
               volumes={PICTURE_DIR: pictures, MUSIC_DIR: music, AUTO_DIR: auto_volume},
               cpu=4.0, memory=8192, timeout=3600)
def tiktok_test(day_iso: str) -> dict:
    """One-off: make the day's motivational Short again and post it to TikTok
    ONLY (not YouTube, not Facebook; no script is used up). Runs once per
    day: asking again for the same day does nothing."""
    import logging

    import publish as P
    import song_post as SP
    log = logging.getLogger("tamil").info
    logging.basicConfig(level=logging.INFO)
    day = date.fromisoformat(day_iso)
    auto_volume.reload()
    done = SP.load_json(TIKTOK_TEST_DONE, {})
    if day_iso in done:
        res = {"day": day_iso, "status": "already tested", "tiktok": done[day_iso]}
    else:
        script = P.script_for(_load_scripts(), day, SP.load_json(FALLBACK_DAYS, []))
        if not script:
            res = {"day": day_iso, "status": "no script for that day"}
        else:
            out = f"/tmp/{script['id']}_tiktok.mp4"
            _make(script, day, out)
            tt = TT.post_video(out, P.metadata(script), "short", log=log)
            done[day_iso] = tt
            SP.save_json(TIKTOK_TEST_DONE, done)
            auto_volume.commit()
            res = {"day": day_iso, "script": script["id"], "tiktok": tt}
    print("TIKTOK_TEST " + json.dumps(res, ensure_ascii=False))
    return res


@app.function(image=render_image, secrets=PUBLISH_SECRETS + _tiktok_secrets(), cpu=0.25, timeout=300)
def tiktok_check() -> dict:
    """Does the Zernio key work, and which TikTok account will be posted to?
    (modal run tamil_app.py::tiktok_check) -- posts nothing. The result is
    printed (modal run shows a remote function's output, not its return value)."""
    import tiktok as T
    key = T.api_key()
    if not key:
        res = {"ok": False, "why": "no TIK_ZERNIO_API (or ZERNIO_API_KEY) in this app's secrets",
               "env_names_seen": sorted(k for k in os.environ if any(w in k.upper() for w in ("ZERNIO", "TIK")))}
    else:
        try:
            accounts = T.list_accounts(key)
            account, why = T.pick_account(accounts)
            res = {"ok": bool(account), "will_post_to": account, "why": why,
                   "connected": [{"platform": a["platform"], "name": a["name"], "id": a["id"]}
                                 for a in accounts]}
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "why": f"{type(e).__name__}: {e}"}
    print("TIKTOK_CHECK " + json.dumps(res, ensure_ascii=False))
    return res


@app.local_entrypoint()
def main(script_id: str = "b01-01", day: str = "", out: str = "tamil_test.mp4"):
    with open(os.path.join(HERE, "tamil_motivation", "scripts.json"), encoding="utf-8") as fh:
        script = next(s for s in json.load(fh) if s["id"] == script_id)
    res = make_short.remote(script, day or date.today().isoformat())
    with open(out, "wb") as fh:
        fh.write(res.pop("video"))
    with open(out + ".json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    sys.stdout.write(f"wrote {out} ({res['seconds']} s, picture {res['picture']})\n")
