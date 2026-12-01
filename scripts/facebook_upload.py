#!/usr/bin/env python3
"""
Cross-post each upload to the channel's Facebook Page, right after YouTube:
a Short as a Reel, a long video (up to FB_MAX_SECONDS -- Facebook's 4-hour
Page-video limit) as a Page video. 8-10 h videos stay YouTube-only.

Credentials (Modal secret "Facebook"): SYSTEM_GENERATED_TOKEN -- a Meta
Business system-user token (never expires) with pages_manage_posts,
pages_read_engagement, pages_show_list -- plus one FB_PAGE_ID_* per Page.
Each Page's own posting token is fetched with it at upload time.

Never blocks anything: no secret, a channel without a Page, a Graph API
error -- the YouTube upload has already happened and simply stands alone.
"""
import os
import time

GRAPH = "https://graph.facebook.com/v23.0"
GRAPH_VIDEO = "https://graph-video.facebook.com/v23.0"
TOKEN_ENV = "SYSTEM_GENERATED_TOKEN"
# channel folder -> its Page-id key in the "Facebook" secret (as the user named them)
PAGE_KEYS = {
    "aether": "FB_PAGE_ID_AETHER_ASH",
    "resonance": "FB_PAGE_ID_AETHER_RESONANCE",
    "hearth": "FB_PAGE_ID_HEATH_QUILL",
    "horizon": "FB_PAGE_ID_HORIZON",
    "manor": "FB_PAGE_ID_MOSS",
}
FB_MAX_SECONDS = 4 * 3600
CAPTION_LIMIT = 5000
TIMEOUT = 120


def page_id_for(slug, env=None):
    env = os.environ if env is None else env
    key = PAGE_KEYS.get(slug)
    return (env.get(key, "").strip() or None) if key else None


def caption(meta, fmt):
    """Reel caption / video description: the YouTube title + description,
    minus YouTube-only tags."""
    title = meta["title"].replace(" #shorts", "").replace("#shorts", "").strip()
    desc = meta.get("description", "").replace(" #shorts", "").strip()
    text = f"{title}\n\n{desc}" if fmt == "short" else desc
    return text[:CAPTION_LIMIT]


def _check(resp):
    data = resp.json()
    if resp.status_code >= 400 or "error" in data:
        err = data.get("error", {})
        raise RuntimeError(f"Graph API {resp.status_code}: {err.get('message', data)}")
    return data


def page_token(requests, page_id, system_token):
    r = requests.get(f"{GRAPH}/{page_id}", params={"fields": "access_token",
                                                   "access_token": system_token}, timeout=TIMEOUT)
    token = _check(r).get("access_token")
    if not token:
        raise RuntimeError("no Page access token (is the system user assigned to the Page?)")
    return token


def publish_reel(requests, page_id, token, video_path, text):
    """Facebook Reels API: start -> upload the file -> finish (publish)."""
    start = _check(requests.post(f"{GRAPH}/{page_id}/video_reels",
                                 data={"upload_phase": "start", "access_token": token},
                                 timeout=TIMEOUT))
    video_id = start["video_id"]
    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        _check(requests.post(start["upload_url"], data=f, timeout=600, headers={
            "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)}))
    _check(requests.post(f"{GRAPH}/{page_id}/video_reels", timeout=TIMEOUT, data={
        "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
        "description": text, "access_token": token}))
    return video_id


def publish_video(requests, page_id, token, video_path, title, text):
    """Chunked (resumable) Page-video upload: start -> transfer... -> finish."""
    size = os.path.getsize(video_path)
    url = f"{GRAPH_VIDEO}/{page_id}/videos"
    s = _check(requests.post(url, timeout=TIMEOUT, data={
        "upload_phase": "start", "file_size": str(size), "access_token": token}))
    session, video_id = s["upload_session_id"], s["video_id"]
    start, end = int(s["start_offset"]), int(s["end_offset"])
    with open(video_path, "rb") as f:
        while start < end:
            f.seek(start)
            chunk = f.read(end - start)
            for attempt in range(3):
                try:
                    t = _check(requests.post(url, timeout=600, data={
                        "upload_phase": "transfer", "upload_session_id": session,
                        "start_offset": str(start), "access_token": token},
                        files={"video_file_chunk": ("chunk", chunk)}))
                    break
                except Exception:  # noqa: BLE001 -- retry a flaky chunk, then give up
                    if attempt == 2:
                        raise
                    time.sleep(5 * (attempt + 1))
            start, end = int(t["start_offset"]), int(t["end_offset"])
    _check(requests.post(url, timeout=TIMEOUT, data={
        "upload_phase": "finish", "upload_session_id": session, "title": title[:250],
        "description": text, "published": "true", "access_token": token}))
    return video_id


def publish(slug, man, meta, video_path, env=None):
    """Cross-post one uploaded video. Returns a status string for the manifest."""
    env = os.environ if env is None else env
    page = page_id_for(slug, env)
    system = env.get(TOKEN_ENV, "").strip()
    if not page:
        return "no Facebook Page for this channel"
    if not system:
        return f"skipped: no {TOKEN_ENV}"
    fmt = man.get("format")
    seconds = float((man.get("qc") or {}).get("duration_sec") or 0)
    if fmt == "long" and seconds > FB_MAX_SECONDS:
        return f"skipped: {seconds / 3600:.1f} h is over Facebook's 4 h limit"
    try:
        import requests
        token = page_token(requests, page, system)
        if fmt == "short":
            vid = publish_reel(requests, page, token, video_path, caption(meta, fmt))
            status = f"reel {vid}"
        else:
            title = meta["title"].replace("#shorts", "").strip()
            vid = publish_video(requests, page, token, video_path, title, caption(meta, fmt))
            status = f"video {vid}"
    except Exception as e:  # noqa: BLE001 -- YouTube already has it; never fail the run
        print(f"  ! Facebook cross-post failed ({type(e).__name__}: {e})")
        return f"failed: {type(e).__name__}"
    print(f"  + Facebook {status}")
    return status
