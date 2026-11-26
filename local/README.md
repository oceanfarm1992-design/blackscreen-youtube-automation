# Running the channels on your own machine (no GitHub needed)

Everything the GitHub workflows did, on one Ubuntu machine: a rented server
(recommended: 4 CPU cores, 8 GB RAM, always on) or your Windows PC with WSL
(Ubuntu). Videos are made one at a time and uploaded on the same schedule.

1. Get the code (from the backup bundles):
       git clone blackscreen-youtube-automation.bundle blackscreen-youtube-automation
       git clone imagee.bundle imagee          # next to it, same parent folder
       cd blackscreen-youtube-automation
       git checkout claude/upbeat-lamport-xuysrg   # the newest work
2. Set up (once, ~20-30 min; downloads ~4 GB of AI models):
       bash local/setup.sh
3. Keys: open `.env` and fill in YT_CLIENT_ID / YT_CLIENT_SECRET, then make
   each channel's token (a browser window opens to pick the channel):
       .venv/bin/python scripts/get_refresh_token.py --client-secret client_secret.json --prefix YT --env-file .env
       .venv/bin/python scripts/get_refresh_token.py --client-secret client_secret.json --prefix MANOR_YT --env-file .env
       ... (AETHER_YT, HEARTH_YT, HORIZON_YT, RESONANCE_YT, SANCTUARY_YT)
   Check them:   .venv/bin/python scripts/check_youtube_auth.py
4. Test one video without uploading:
       bash local/run.sh manor 1 --no-upload      # the video lands in runs/
5. Switch on the schedule (times are UTC):
       sudo timedatectl set-timezone Etc/UTC       # rented server only
       (crontab -l 2>/dev/null; sed "s#REPO#$PWD#g" local/crontab.txt) | crontab -

Logs: runs/<channel>-<date>-slot<N>-*/run.log (kept 3 days).
