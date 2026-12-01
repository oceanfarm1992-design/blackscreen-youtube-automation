#!/usr/bin/env python3
"""
ONE-TIME per channel, run locally (not in CI): opens a browser login and stores
that channel's refresh token in GitHub Secrets.

This app uses ONE Google Cloud project / ONE OAuth client for every channel
(YouTube API Services policy: one project per API client -- several projects
acting as one, e.g. for extra quota, gets the projects suspended). So:
  * always pass the SAME client secret file (the app's single OAuth client);
  * sign in with the Google account that owns the channel, and pick that
    channel if Google asks which one;
  * each channel then gets its own <PREFIX>_REFRESH_TOKEN, while
    YT_CLIENT_ID / YT_CLIENT_SECRET are shared and set once.

Run it again whenever a token is revoked or expires (tokens issued while the
OAuth app is in "Testing" expire after 7 days -- publish it to Production).

Usage (from inside the repo folder):
    # once: the main channel, which also stores the shared client id/secret
    python scripts/get_refresh_token.py --client-secret client_secret.json --set-secrets

    # each other channel: same file, its own prefix
    python scripts/get_refresh_token.py --client-secret client_secret.json --prefix HEARTH_YT --set-secrets
    (AETHER_YT, SANCTUARY_YT, HORIZON_YT, RESONANCE_YT, MANOR_YT likewise)

    # Modal instead of GitHub (see MODAL.md): --modal writes the token straight
    # into the Modal secret yt-<channel> (yt-meditated for YT), plus the shared
    # client into yt-client the first time. Values are never printed.
    python scripts/get_refresh_token.py --client-secret client_secret.json --prefix HEARTH_YT --modal
"""
import argparse
import shutil
import subprocess
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

# upload = video uploads + thumbnails; youtube = playlist create/manage (needed
# by the auto-playlist step). Tokens minted before playlists existed carry only
# the upload scope and keep working for uploads — re-mint to enable playlists.
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
MODAL_CLIENT_SECRET = "yt-client"  # YT_CLIENT_ID / YT_CLIENT_SECRET, shared by every channel


def modal_secret_for(prefix):
    """The Modal secret (modal_app.py) holding this prefix's refresh token."""
    if prefix == "YT":
        return "yt-meditated"
    return f"yt-{prefix.removesuffix('_YT').lower()}"


def store_in_modal(pairs, prefix, force_client):
    """Write the token (and, first time or on request, the shared client) into
    Modal secrets. Values go from memory to Modal's API -- never printed."""
    import modal  # only needed for --modal

    existing = {s.name for s in modal.Secret.objects.list()}
    values = dict(pairs)
    client_keys = ("YT_CLIENT_ID", "YT_CLIENT_SECRET")
    targets = [(modal_secret_for(prefix), {f"{prefix}_REFRESH_TOKEN"})]
    if force_client or MODAL_CLIENT_SECRET not in existing:
        targets.insert(0, (MODAL_CLIENT_SECRET, set(client_keys)))
    for name, keys in targets:
        modal.Secret.objects.delete(name, allow_missing=True)
        modal.Secret.objects.create(name, {k: values[k] for k in sorted(keys)})
        print(f"  Modal secret {name}: {', '.join(sorted(keys))}")
    print("Now redeploy so this channel's schedules go live: modal deploy modal_app.py")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client-secret", required=True)
    p.add_argument("--prefix", default="YT",
                   help="whose refresh token this is: YT (Meditated Sleeping), HEARTH_YT, "
                        "AETHER_YT, SANCTUARY_YT, HORIZON_YT, RESONANCE_YT or MANOR_YT")
    p.add_argument("--set-secrets", action="store_true",
                   help="store the token directly with gh (no copy-paste)")
    p.add_argument("--set-client", action="store_true",
                   help="also store the shared YT_CLIENT_ID / YT_CLIENT_SECRET "
                        "(done automatically for --prefix YT)")
    p.add_argument("--modal", action="store_true",
                   help="store into Modal secrets (yt-client + yt-<channel>) instead of GitHub")
    args = p.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secret, SCOPES)
    # prompt=consent: Google only issues a refresh token on a consent screen, so
    # re-minting a channel that already approved this client still gets one.
    creds = flow.run_local_server(port=0, prompt="consent")
    if not creds.refresh_token:
        sys.exit("Google returned no refresh token -- run again and approve the consent screen.")

    pairs = [(f"{args.prefix}_REFRESH_TOKEN", creds.refresh_token)]
    if args.modal:
        print(f"\nOAuth client used: {creds.client_id}")
        store_in_modal([("YT_CLIENT_ID", creds.client_id),
                        ("YT_CLIENT_SECRET", creds.client_secret)] + pairs,
                       args.prefix, args.prefix == "YT" or args.set_client)
        return
    if args.prefix == "YT" or args.set_client:
        pairs = [("YT_CLIENT_ID", creds.client_id),
                 ("YT_CLIENT_SECRET", creds.client_secret)] + pairs
    print(f"\nOAuth client used: {creds.client_id}")
    print("Every channel must use this SAME client (one Cloud project for the whole app).")

    if args.set_secrets:
        gh = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
        print("\nSetting GitHub secrets via gh (run this inside the repo folder)...")
        for name, val in pairs:
            subprocess.run([gh, "secret", "set", name], input=val, text=True, check=True)
            print(f"  set {name}")
    else:
        print("\nSave these as GitHub Secrets:")
        for name, val in pairs:
            print(f"{name}={val}")


if __name__ == "__main__":
    main()
