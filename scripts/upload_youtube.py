#!/usr/bin/env python3
"""
Upload a finished video to YouTube via the Data API v3, using a long-lived
refresh token (see references/youtube_oauth.md for how to obtain one and keep
it from expiring).

Requires: google-auth, google-auth-oauthlib, google-api-python-client
Requires env vars (populate from GitHub Secrets in CI):
    YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN

Usage:
    python upload_youtube.py --video final.mp4 --thumbnail thumbnail.png \
        --title "Deep Sleep Music - 8 Hours Black Screen" \
        --description "Ambient calm music for sleep and focus." \
        --tags sleep,ambient,calm,black screen
"""
import argparse
import http.client
import os
import random
import time

import httplib2
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

# Transient failures worth retrying (Google's recommended set for resumable
# uploads). Quota/auth errors (4xx) are NOT retried -- they won't fix themselves.
RETRIABLE_STATUS = {500, 502, 503, 504}
RETRIABLE_EXCEPTIONS = (OSError, httplib2.HttpLib2Error, http.client.HTTPException)
MAX_RETRIES = 8
UPLOAD_CHUNK_BYTES = 64 * 1024 * 1024


# YouTube API Services policy: one Google Cloud project per API client. This
# repo is ONE client that publishes to several channels, so every channel uses
# the same OAuth client (YT_CLIENT_ID / YT_CLIENT_SECRET, one project) and only
# its own refresh token differs (each channel's owner authorised that client).
# Never add a second project to get more quota -- request an extension instead.
SHARED_CLIENT = ("YT_CLIENT_ID", "YT_CLIENT_SECRET")


def get_service(prefix="YT"):
    """YouTube service for one channel: the app's single OAuth client plus
    that channel's refresh token ({prefix}_REFRESH_TOKEN, e.g. HEARTH_YT_...).

    No `scopes` are pinned here on purpose: the refresh then uses whatever
    scopes the token was originally granted, so an upload-only token and a
    broader upload+playlist token both work through the same code path.
    """
    creds = Credentials(
        token=None,
        refresh_token=os.environ[f"{prefix}_REFRESH_TOKEN"],
        client_id=os.environ[SHARED_CLIENT[0]],
        client_secret=os.environ[SHARED_CLIENT[1]],
        token_uri="https://oauth2.googleapis.com/token",
    )
    return build("youtube", "v3", credentials=creds)


def find_or_create_playlist(youtube, title, description=""):
    """Return the id of the channel's playlist with this exact title, creating
    it (public) if missing. playlists.list = 1 unit; insert = 50 units."""
    req = youtube.playlists().list(part="snippet", mine=True, maxResults=50)
    while req is not None:
        res = req.execute()
        for item in res.get("items", []):
            if item["snippet"]["title"] == title:
                return item["id"]
        req = youtube.playlists().list_next(req, res)
    body = {"snippet": {"title": title, "description": description},
            "status": {"privacyStatus": "public"}}
    created = youtube.playlists().insert(part="snippet,status", body=body).execute()
    print(f"  created playlist: {title}")
    return created["id"]


def add_to_playlist(youtube, playlist_id, video_id):
    """Append a video to a playlist (playlistItems.insert, 50 units)."""
    youtube.playlistItems().insert(part="snippet", body={
        "snippet": {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }
    }).execute()


def _norm_title(title):
    return " ".join(title.split()).casefold()


def recent_upload_titles(youtube, max_items=200):
    """Normalised titles of the channel's newest uploads, or None if they
    can't be read. Costs 1 unit for channels.list + 1 per 50 videos.

    Needs the 'youtube' scope: a token minted with only 'youtube.upload' gets
    a 403 here, which returns None -- the caller then uploads as before
    instead of blocking the day's video."""
    try:
        res = youtube.channels().list(part="contentDetails", mine=True).execute()
        items = res.get("items", [])
        if not items:
            return set()
        uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        titles = set()
        req = youtube.playlistItems().list(part="snippet", playlistId=uploads, maxResults=50)
        seen = 0
        while req is not None and seen < max_items:
            res = req.execute()
            for it in res.get("items", []):
                titles.add(_norm_title(it["snippet"]["title"]))
                seen += 1
            req = youtube.playlistItems().list_next(req, res)
        return titles
    except Exception as e:  # never let the safety check itself stop an upload
        print(f"  ! couldn't read recent uploads to check for duplicates: {e}")
        return None


def is_duplicate_title(existing, title):
    """True if `title` is already on the channel. `existing` is what
    recent_upload_titles returned (None = unknown -> not a duplicate)."""
    return existing is not None and _norm_title(title) in existing


def upload_video(youtube, video_path, title, description, tags, category_id="10", privacy="public",
                 synthetic=False):
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,  # 10 = Music
        },
        # Ambient/sleep music for adults -- never "made for kids" (COPPA):
        # set explicitly so it never falls back to a channel default.
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    if synthetic:
        # YouTube's "altered or synthetic content" disclosure (AI-made music).
        body["status"]["containsSyntheticMedia"] = True
    # 64 MB chunks: hours-long features are multi-GB, and a transient error
    # then retries one chunk instead of the whole file.
    media = MediaFileUpload(video_path, chunksize=UPLOAD_CHUNK_BYTES, resumable=True,
                            mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response, retries = None, 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                print(f"Upload progress: {int(status.progress() * 100)}%")
            continue
        except HttpError as e:
            if e.resp.status not in RETRIABLE_STATUS:
                raise
            error = f"HTTP {e.resp.status}"
        except RETRIABLE_EXCEPTIONS as e:
            error = f"{type(e).__name__}: {e}"
        retries += 1
        if retries > MAX_RETRIES:
            raise RuntimeError(f"upload failed after {MAX_RETRIES} retries ({error})")
        # Exponential backoff with jitter; next_chunk() then resumes from the
        # last byte YouTube confirmed instead of restarting the whole file.
        wait = min(2 ** retries, 64) * random.uniform(0.5, 1.0)
        print(f"  ! transient upload error ({error}); retry {retries}/{MAX_RETRIES} in {wait:.0f}s")
        time.sleep(wait)
    return response["id"]


def set_thumbnail(youtube, video_id, thumbnail_path):
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(thumbnail_path),
    ).execute()


def main():
    import json

    p = argparse.ArgumentParser()
    p.add_argument("--video", required=True)
    p.add_argument("--thumbnail", default=None)
    p.add_argument("--metadata", default=None,
                   help="JSON from make_metadata.py; overrides --title/--description/--tags")
    p.add_argument("--title", default=None)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="", help="comma-separated")
    p.add_argument("--privacy", default=None, choices=["public", "unlisted", "private"])
    args = p.parse_args()

    if args.metadata:
        meta = json.load(open(args.metadata, encoding="utf-8"))
        title = meta["title"]
        description = meta["description"]
        tags = meta.get("tags", [])
        category = meta.get("categoryId", "10")
        privacy = args.privacy or meta.get("privacyStatus", "private")
    else:
        if not args.title:
            p.error("--title is required when --metadata is not given")
        title = args.title
        description = args.description
        tags = [t.strip() for t in args.tags.split(",") if t.strip()]
        category = "10"
        privacy = args.privacy or "public"

    youtube = get_service()
    video_id = upload_video(youtube, args.video, title, description, tags,
                            category_id=category, privacy=privacy)
    print(f"Uploaded video ID: {video_id}")

    if args.thumbnail:
        set_thumbnail(youtube, video_id, args.thumbnail)
        print("Thumbnail set")


if __name__ == "__main__":
    main()
