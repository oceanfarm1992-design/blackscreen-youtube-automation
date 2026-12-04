# Running the pipeline on Modal

The 7 channels run on [Modal](https://modal.com) (workspace **`tyktok92`**).
[modal_app.py](modal_app.py) is a thin scheduler around the same `produce.py`
and `publish_queue.py` the old GitHub workflows ran. The 24/7 Rain live stream
stays on the Hetzner VPS.

## Upload schedule (from 2026-12-01)

Per channel, per week (`scripts/channel_kit.py`):

- **1 long video**, on the channel's own weekday, so each day of the week
  carries one channel's long video: meditated day 0, sanctuary day 1, aether
  day 2, hearth day 3, horizon day 4, manor day 5, resonance day 6.
- **A Short every 2 days** after it (days 2, 4 and 6), **never** on the long
  video's day.

That makes about 30 long videos and 90 Shorts a month across all channels.
Theme order and Vol. numbers continue from November's cadence (a Short
daily, a long every 4 days), so no title repeats.

## How it runs: one cron

`dispatcher` is the **only** cron (hourly, UTC). Modal's Starter plan allows
5 per workspace; ai-news and world-videos use 2. Each hour it asks the
calendar what is due and starts it. Nothing runs on a day with nothing due.

| What | Function | Machine | When |
|---|---|---|---|
| Weekly long video | `<channel>_long` | L4 GPU + 4 CPU | the channel's long hour |
| Short | `<channel>_short` | 2 CPU | the channel's Short hour |
| Next 40 days of pictures | `make_picture_bank` | L40S GPU | the 24th, 03:00 UTC |

Posting hours (UTC, long / Short): meditated 0/12, sanctuary 2/14,
aether 5/17, hearth 7/19, horizon 9/21, manor 10/22, resonance 11/23.

## What each video is made of

- **Picture.** Each scheduled upload has its own **FLUX.1 [schnell]** picture
  in the picture bank (Volume `blackscreen-pictures`):
  - **Made ahead:** the monthly batch (`scripts/make_picture_bank.py`) loads
    the model once and makes every picture for the next 40 days.
  - **Different every time:** each prompt is the theme plus a view, time of
    day, weather, light and colour mood picked from the upload's number, so
    consecutive uploads of a theme differ in every one of those.
  - **Checked:** each picture must pass a quality check (not dark, washed out,
    flat or blurry) and a uniqueness check (its fingerprint must differ from
    every earlier picture of the channel), or a new seed is tried.
  - **Fallback:** a missing picture is made on the spot by the `imagee` app
    (SDXS).
- **Animation.** The picture itself moves (`scripts/image_animation.py`): a
  2.5D parallax camera from its depth map, lights breathing or flickering,
  water ripples, mist and particles in its own colours.
  - **Long videos** draw it on the GPU at full 1080p
    (`scripts/image_animation_gpu.py`), including vignette, logo and colour
    conversion, and encode with NVENC. Any GPU problem falls back to the CPU.
- **Music.** A numbered track from the AI music library (Volume
  `blackscreen-music`), mixed with our own synth layers:
  - **Shorts:** a 59 s slice of the track, with the nature bed and tones under it.
  - **Long videos:** eight tracks crossfaded into a seamless loop under the
    theme's synth soundscape.
  - **Never made per upload:** no AI music is rendered for an upload. A
    theme with no tracks uses the synth.
- **Disclosure:** the description names the AI music and the image model
  actually used, and the upload is flagged `containsSyntheticMedia`.
- **Facebook cross-posting** (`scripts/facebook_upload.py`, Modal secret
  `Facebook`):
  - **When:** right after each **public** YouTube upload, the same video goes
    to the channel's Facebook Page.
  - **Shorts become Reels.**
  - **Long videos up to 4 hours become Page videos**, which is Facebook's
    limit; the 8–10 h ones stay YouTube-only.
  - **Pages:** Aether & Ash, Aether Resonance, Hearth & Quill, The Static
    Horizon and Moss & Manor. Meditated and Sanctuary have no Page.
  - **Token:** a Meta system-user token that never expires; each Page's own
    posting token is fetched with it.
  - **Never blocks an upload:** a Facebook failure leaves the YouTube upload
    alone.
  - **Daily photo** (`scripts/facebook_photos.py`, dispatcher at 15:00 UTC,
    about $0):
    - **One per Page each day,** taken from the picture bank, so no new
      pictures are made.
    - **Which picture:** on a video day, that day's picture; on a quiet day,
      scene 4 of the latest Short.
    - **Clean image:** edges trimmed 4%, saved as JPEG.
    - **Caption:** theme name, brand tagline, a one-line description, the AI
      disclosure, and about 10 safe hashtags taken from the channel's SEO tags.
- **Proof-of-ownership watermark** (`scripts/watermark.py`, audiowmark):
  - **What it holds:** each upload's final audio carries an inaudible 128-bit
    code: channel, day, format, Vol. and render seed. That points to the exact
    upload, its music track and its picture.
  - **Private:** it uses our own key, Modal secret `watermark-key`, so only we
    can read it and nobody can forge it.
  - **Survives compression:** it still reads after AAC and Opus re-encoding
    (tested 2026-11-28).
  - **Loops stay seamless:** on loops the first and last 2 s are left
    untouched.
  - **What it's for:** proving a video is ours, in a claim dispute or against
    a copied re-upload. It doesn't hide anything from Content ID.
  - **Never blocks an upload.**
  - **Key backup:** `%USERPROFILE%\.blackscreen\watermark.key`. Modal
    secrets can't be read back, so **keep a copy somewhere safe**; without the
    key, old watermarks can't be verified.

## Month-end budget planner (spare credit only)

`budget_planner` ([scripts/budget_planner.py](scripts/budget_planner.py))
runs by itself in the cloud, so no PC needs to be on:

- **When:** the second-last day of each month, 06:00 UTC, started by
  `dispatcher` (no cron of its own).
- **How much:** it reads the workspace's real bill (all apps, including
  ai-news and world-videos), then spends only the **spare** credit:
  `credit left − (days left × typical day × 1.5) − $2 safety margin`.
  The typical day is the median of the last 7 days, so one-off jobs don't
  inflate it. Under $1 spare, nothing is made.
- **What:** up to half on **pictures** for uploads up to 75 days ahead
  (next month's batch then has less to make), then **music** for the library
  with whatever pictures didn't use (`blackscreen-music` app, `top_up`).
- **Never over budget:** each job stops itself between pictures/tracks once
  its share (with a 15% safety margin) is used.

```powershell
modal run modal_app.py::budget_planner --dry-run   # show the plan, spend nothing
```

## Tamil motivation channel: உங்கள் இலக்கை நோக்கி

A separate Modal app ([tamil_app.py](tamil_app.py), app `tamil-motivation`):

- **When:** one Short a day, inside India-time posting windows: weekdays
  2-4 PM (started 14:30 IST = 09:00 UTC), Saturdays and Sundays 9-11 AM
  (started 09:30 IST = 04:00 UTC); started by `dispatcher` (no cron of its own).
- **Script:** the next script, each used once, starting with #1 on
  2026-12-01: first the hand-approved ones in
  [tamil_motivation/scripts.json](tamil_motivation/scripts.json), then the
  automatically written ones.
- **Automatic scripts:** when 3 or fewer are left, `refill` has OpenAI
  **GPT-6.2-sol** write the next 10 (key `OPEN_AI_API` in secret `Facebook`).
  Each script is written, then corrected by the model, then checked in code
  (Tamil script only, no digits or English, 4–7 lines, no repeated theme or
  line, no risky words); the channel sign-off is always added by code. They
  are saved in the Volume `tamil-scripts` (`auto_scripts.json`, plus a
  readable `batch_bNN.md`). If writing fails, it tries again the next day; if
  the bank ever runs out, `daily` writes a batch before posting
  ([tamil_motivation/writer.py](tamil_motivation/writer.py)). Cost ≈ $0.12 a
  batch on the OpenAI account (≈ $0.40 a month). Read a batch:
  `modal volume get tamil-scripts batch_b03.md -`
- **Voice:** the creator's own voice (IndicF5, MIT) from a 7 s reference kept
  in the private Volume `tamil-voice`; speed 0.8.
- **Voice check:** every line is checked by Whisper and voiced again if
  reference words leak in or too many words are misheard
  ([tamil_motivation/narrate.py](tamil_motivation/narrate.py)).
- **Video:** the calmest of that day's music Shorts' pictures, animated and
  darkened, with glowing Tamil lines in time with the voice, light rays and a
  progress bar. Its AI music plays under the voice
  ([tamil_motivation/render.py](tamil_motivation/render.py)).
- **Posting:** public on YouTube (secret `yt-tamil`, synthetic-media flag),
  then as a Facebook Reel (`FB_PAGE_ID_TAMIL_MOT` in secret `Facebook`). A
  title that's already on the channel is never uploaded twice.
- **Cost:** about $0.05 a Short (GPU voice + CPU render), ≈ $1.5 a month.

Test without posting:

```powershell
modal run tamil_app.py --script-id b01-02 --day 2026-12-02 --out out/test.mp4
```

## One-time setup

### 1. Modal CLI (done)

```powershell
pip install modal
modal setup
```

### 2. YouTube credentials: one Google login per channel

Easiest: run the scripts in [logins/](logins/). Use `login_all.py` to go
through all 7 and deploy at the end, or `login_<channel>.py` for one channel.
Each opens Google's sign-in and saves that channel's login straight into
Modal.

All channels use the **same** `client_secret.json` (one Cloud project, per
YouTube policy; never split channels over projects). Each login writes
straight into Modal secrets and never prints the token. The manual command:

```powershell
python scripts/get_refresh_token.py --client-secret ..\client_secret.json --prefix YT --modal
```

The first run also stores `yt-client`. Repeat for each channel with its prefix:
`SANCTUARY_YT`, `AETHER_YT`, `HEARTH_YT`, `HORIZON_YT`, `MANOR_YT`, `RESONANCE_YT`.

### 3. Hugging Face token for FLUX (picture bank)

1. On huggingface.co, open **black-forest-labs/FLUX.1-schnell** and click
   **Agree and access repository**.
2. In **Settings → Access Tokens**, create a **Read** token.
3. On **modal.com → Secrets → Create**, pick the **Hugging Face** template
   and put the token in `HF_TOKEN`. The template's default name
   **`huggingface-secret`** works, and so does `huggingface` (done 2026-11-28
   as `huggingface-secret`).

### 4. Optional: OpenRouter

`modal secret create openrouter OPENROUTER_API_KEY=...` (type the key yourself).

### 5. Deploy

```powershell
modal deploy modal_app.py
```

Each deploy schedules every channel whose `yt-<channel>` secret exists (once
`yt-client` exists), and enables the picture batch once the Hugging Face
secret exists.
Redeploy after adding any secret.

## Commands

```powershell
modal run modal_app.py --channel hearth --slot 1                 # test a Short (nothing posted)
modal run modal_app.py --channel aether --test-feature --gpu     # test a long video on the GPU
modal run modal_app.py --channel meditated --slot 1 --upload     # publish today's Short for real
modal run modal_app.py::make_picture_bank                        # fill the picture bank now
modal run modal_app.py --check-watermark video.mp4               # whose upload is this?
modal run music_library_app.py --status                          # count library tracks
modal run music_library_app.py --budget 10                       # add music (spare credit only)
```

## Budget (agreed 2026-11-28)

| | Budget |
|---|---|
| **Recurring, from December 2026** | **≈ $11 / month** (updated 2026-11-29: montage + HQ Shorts) |
| Long videos (~30/month, L4 GPU) | ≈ $4.60 |
| Shorts (~90/month, 4 CPU, full 1080×1920, 30 fps; measured 206 s ≈ $0.016) | ≈ $1.45 |
| Monthly FLUX picture batch (~390 pictures: 4 per Short montage, 1 per long; L40S) | ≈ $3.50 |
| Dispatcher, music, storage (~105 GB) | ≈ $0 |
| **One-time, November 2026** (music library + tests) | ≈ $19–20 |
| **Music + picture top-ups** | automatic, only from spare credit (month-end budget planner) |

Modal's $30 monthly free credit (shared with ai-news and world-videos) covers
this, so the target is $0 out of pocket. Before adding anything that runs on
Modal (new GPU steps, extra crons, per-video AI work, bigger containers),
estimate its monthly cost against this budget first.

## Costs (Modal list prices, 2026-11)

Measured on Modal:

- **Music library:** about $0.0024 per 2-minute track (4 tracks in 36 s on an
  L4). The $20 batch on 2026-11-28 makes roughly 7,000 tracks. Top it up only
  when spare credit is left near month-end.
- **14:30 long video on the L4:** the animation renders at 124 fps at full
  1080p (15,660 frames in 127 s). The whole video takes 360 s (≈ $0.12);
  most of the rest is the synth audio and an on-the-spot imagee picture,
  which the picture bank removes (≈ $0.10).

Estimated:

- **Hours-long videos:** about 15 minutes, ≈ $0.26 (aether, hearth).
- **Meditated's 8–12 h videos:** about 9 minutes, ≈ $0.16.
- **Pictures:** about $0.5 a month for the monthly batch.
- **Shorts:** about $0.015 each.
- **Total:** about **$6–7 a month** on this schedule (long videos ≈ $4.6,
  Shorts ≈ $1.4, pictures ≈ $0.5). That's inside Modal's $30 monthly credit,
  which ai-news and world-videos share.

## Rolling back

The `schedule:` blocks in `.github/workflows/publish*.yml` are commented out,
and `workflow_dispatch` is kept. To go back, un-comment them and run
`modal app stop blackscreen-youtube`.
