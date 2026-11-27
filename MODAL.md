# Running the 7 channels on Modal

Everything the GitHub workflows did, on Modal (modal.com), billed by the
second. One hourly schedule starts each day's videos (same timetable as
before, UTC); each video renders in its own container and is uploaded from a
tiny one. Expected usage for the 7 channels: ~$15-25 a month, inside the
Starter plan's free $30. Commands below are for Windows (use `python3` on
Mac/Linux).

## 1. Modal account (once)
1. Sign up at modal.com (Starter plan, $0/month, $30 free usage every month).
2. Add a card, then in Settings -> Usage / Billing set a spending limit
   (e.g. $10 above the free credit) if Modal offers one.

## 2. Your PC (once)
    py -m pip install modal google-auth-oauthlib
    py -m modal setup                     (a browser opens: sign in to Modal)
Restore the code from the backups, side by side in one folder:
    git clone blackscreen-youtube-automation.bundle blackscreen-youtube-automation
    git clone imagee.bundle imagee
    cd blackscreen-youtube-automation
    git checkout claude/upbeat-lamport-xuysrg

## 3. Keys (once)
Copy local/env.example to .env, then create each channel's sign-in (pick
the matching channel in the browser each time):
    py scripts\get_refresh_token.py --client-secret client_secret.json --prefix YT --env-file .env
    py scripts\get_refresh_token.py --client-secret client_secret.json --prefix MANOR_YT --env-file .env
    ... HEARTH_YT, AETHER_YT, SANCTUARY_YT, HORIZON_YT, RESONANCE_YT
Paste new OPENROUTER_API_KEY / REPLICATE_API_KEY into .env (delete any line
you leave empty), then store it all in Modal:
    py -m modal secret create youtube-automation --from-dotenv .env

## 4. Set up and test (no uploads)
    py -m modal run modal_app.py::setup           (first time ~20-30 min: builds the image, downloads models)
    py -m modal run modal_app.py --channel manor --short          (a test Short)
    py -m modal run modal_app.py --channel manor --long --scenes  (a test feature with AI scenes + AI music)
Download a test result to watch it (the folder name is printed at the end):
    py -m modal volume get yt-runs <folder> .

## 5. Switch the schedule on
    py -m modal deploy modal_app.py
Watch it at modal.com -> Apps -> youtube-channels (logs per video) and the
Usage page. Every job also prints "[usage] ... this month so far ~$X".
To stop everything:   py -m modal app stop youtube-channels

If keys change later:  py -m modal secret create youtube-automation --from-dotenv .env --force
If the code changes:   py -m modal deploy modal_app.py
