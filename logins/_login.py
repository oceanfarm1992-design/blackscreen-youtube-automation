"""Shared helper for the per-channel YouTube login scripts in this folder.

Each script opens Google's sign-in in your browser, then writes that
channel's refresh token straight into its Modal secret (yt-<channel>). The
token is never printed or saved on disk. The first login also stores the
shared OAuth client (yt-client). All channels use the SAME client_secret.json
(one Google Cloud project -- YouTube API policy).
"""
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_SECRET = os.path.join(os.path.dirname(REPO), "client_secret.json")

# key -> (token prefix, YouTube channel name), in posting order.
CHANNELS = {
    "meditated": ("YT", "Meditated Sleeping"),
    "sanctuary": ("SANCTUARY_YT", "Sanctuary of Sci"),
    "aether": ("AETHER_YT", "Aether & Ash"),
    "hearth": ("HEARTH_YT", "Hearth & Quill"),
    "horizon": ("HORIZON_YT", "The Static Horizon"),
    "manor": ("MANOR_YT", "Moss & Manor"),
    "resonance": ("RESONANCE_YT", "Aether Resonance"),
    # Tamil motivation channel (உங்கள் இலக்கை நோக்கி). Its name is written in
    # Latin letters here because the Windows console can't print Tamil.
    "tamil": ("TAMIL_YT", "Ungal Ilakkai Nokki (Tamil motivation)"),
}
# Channels whose uploads aren't wired into modal_app.py yet: the login is saved,
# but there is nothing to deploy for them.
NOT_LIVE_YET = {"tamil"}


def login(key):
    """Run the Google login for one channel. Returns True on success."""
    prefix, name = CHANNELS[key]
    if not os.path.isfile(CLIENT_SECRET):
        print(f"client_secret.json not found at {CLIENT_SECRET}")
        return False
    print("=" * 64)
    print(f"  {name}")
    print("  A browser window opens. Sign in with the Google account that")
    print(f"  owns '{name}', and if Google asks which channel, pick it.")
    print("=" * 64)
    result = subprocess.run(
        [sys.executable, os.path.join(REPO, "scripts", "get_refresh_token.py"),
         "--client-secret", CLIENT_SECRET, "--prefix", prefix, "--modal"],
        cwd=REPO)
    if result.returncode == 0:
        print(f"OK: {name} is saved in Modal (secret yt-{key}).")
        return True
    print(f"FAILED: {name} -- nothing was saved. Run this script again.")
    return False


def deploy():
    """Redeploy so every channel with a saved login goes live."""
    print("Deploying to Modal so the logged-in channels go live...")
    return subprocess.run(["modal", "deploy", "modal_app.py"], cwd=REPO).returncode == 0


def run_one(key):
    """Entry point for a single-channel script: login, then offer to deploy."""
    if not login(key):
        pause()
        sys.exit(1)
    if key in NOT_LIVE_YET:
        print("Login saved. This channel isn't publishing yet, so there's nothing to deploy.")
        pause()
        return
    answer = input("Deploy now so it goes live? [Y/n] ").strip().lower()
    if answer in ("", "y", "yes"):
        deploy()
    pause()


def pause():
    """Keep the window open when the script was double-clicked."""
    try:
        input("\nPress Enter to close.")
    except EOFError:
        pass
