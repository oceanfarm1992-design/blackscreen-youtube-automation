"""Post the Tamil channel's videos to TikTok through Zernio (zernio.com).

Zernio holds the TikTok login ("connected account") and publishes for us:
  1. POST /media/presign  -> {uploadUrl, publicUrl}; PUT the video to uploadUrl
  2. POST /posts          -> content + mediaItems [publicUrl] + platforms
                             [{platform: tiktok, accountId}] + tiktokSettings
Key: TIK_ZERNIO_API (a Modal secret). Account: only the CONFIRMED one
(TIK_ZERNIO_ACCOUNT or CONFIRMED_ACCOUNT) -- nothing posts before that.

Built from Zernio's public documentation; every outcome is reported as a
string and NOTHING here raises -- TikTok failing must never cost the day's
YouTube or Facebook post. Run `modal run tamil_app.py::tiktok_check` to test
the key and see the connected accounts.
"""
import json
import os
import re
import urllib.error
import urllib.request

BASE = "https://zernio.com/api/v1"
KEY_NAMES = ("TIK_ZERNIO_API", "ZERNIO_API_KEY", "ZERNIO_API", "TIK_ZERNIO_KEY")
ACCOUNT_ENV = "TIK_ZERNIO_ACCOUNT"
# Nothing is posted to TikTok until the account is CONFIRMED: set this to the
# account's id or name once the owner has said it is the Tamil page (or set
# TIK_ZERNIO_ACCOUNT in the Modal secret). A first-time key shows what is
# connected (tiktok_check) -- it must never start posting to the wrong page.
# Confirmed by the owner on 2026-12-06: Zernio account "premium_product5" is the Tamil page.
CONFIRMED_ACCOUNT = "6b151ac7a83455719797a5f0"
TIMEOUT = 120
CAPTION_MAX = 2000          # TikTok's limit is 2,200
FAILED = ("failed", "error", "rejected", "cancelled")

# TikTok's own consent rules (Zernio requires both flags on every post).
TIKTOK_SETTINGS = {
    "privacy_level": "PUBLIC_TO_EVERYONE",
    "allow_comment": True, "allow_duet": True, "allow_stitch": True,
    "content_preview_confirmed": True, "express_consent_given": True,
}
AI_FIELD = "video_made_with_ai"   # TikTok's AI-generated-content label (see _post_body)


def api_key(env=None):
    env = os.environ if env is None else env
    for name in KEY_NAMES:
        if (env.get(name) or "").strip():
            return env[name].strip()
    return ""


def _call(method, path, key, body=None, raw=None, content_type="application/json", full_url=None):
    """(HTTP status, parsed JSON or text). Never raises on HTTP errors."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Content-Type": content_type} if data is not None else {}
    if full_url is None:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(full_url or BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    try:
        return status, json.loads(text) if text.strip() else {}
    except ValueError:
        return status, text


def _find_list(data):
    """The list of accounts in whatever envelope the API used."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("accounts", "data", "items", "results"):
            if isinstance(data.get(k), list):
                return data[k]
    return []


def list_accounts(key, call=_call):
    """[{"id", "platform", "name"}] of the connected accounts."""
    status, data = call("GET", "/accounts", key)
    if status >= 400:
        raise RuntimeError(f"accounts HTTP {status}: {str(data)[:200]}")
    out = []
    for a in _find_list(data):
        if not isinstance(a, dict):
            continue
        out.append({"id": a.get("_id") or a.get("id") or a.get("accountId"),
                    "platform": str(a.get("platform", "")).lower(),
                    "name": a.get("username") or a.get("displayName") or a.get("name") or ""})
    return out


def pick_account(accounts, env=None):
    """(account_id, None) or (None, why not). Only the CONFIRMED account
    (TIK_ZERNIO_ACCOUNT, else CONFIRMED_ACCOUNT; id or name) is ever used."""
    env = os.environ if env is None else env
    tiktok = [a for a in accounts if a["platform"] == "tiktok" and a["id"]]
    names = [a["name"] or a["id"] for a in tiktok]
    if not tiktok:
        return None, "no TikTok account connected in Zernio"
    want = (env.get(ACCOUNT_ENV) or CONFIRMED_ACCOUNT or "").strip().lower()
    if not want:
        return None, (f"waiting for you to confirm the TikTok page: connected {names}; "
                      f"set {ACCOUNT_ENV} to the right one")
    hit = next((a for a in tiktok if want in (str(a["id"]).lower(), a["name"].lower())), None)
    return (hit["id"], None) if hit else (None, f"confirmed account {want!r} is not among {names}")


def upload_video(path, key, call=_call):
    """The video's public URL on Zernio (presigned upload)."""
    name = os.path.basename(path)
    status, data = call("POST", "/media/presign", key,
                        {"filename": name, "contentType": "video/mp4", "size": os.path.getsize(path)})
    if status >= 400 or not isinstance(data, dict) or not data.get("uploadUrl") or not data.get("publicUrl"):
        raise RuntimeError(f"presign HTTP {status}: {str(data)[:200]}")
    with open(path, "rb") as fh:
        put_status, put_body = call("PUT", "", key, raw=fh.read(), content_type="video/mp4",
                                    full_url=data["uploadUrl"])
    if put_status >= 300:
        raise RuntimeError(f"upload HTTP {put_status}: {str(put_body)[:200]}")
    return data["publicUrl"]


def _hashtags(description, limit=5):
    seen, out = set(), []
    for tag in re.findall(r"#\S+", description or ""):
        low = tag.lower()
        if low not in seen and low != "#shorts":
            seen.add(low)
            out.append(tag)
    return out[:limit]


def caption(meta, kind):
    """The TikTok caption: the hook, a follow line, the AI note, hashtags."""
    hook = meta["title"].split(" | ")[0].replace("#shorts", "").strip()
    ai = ("Music and vocals are AI-made." if kind == "song"
          else "Voice, music and visuals are AI-made.")
    text = (f"{hook}\n\nதினமும் தமிழ் ஊக்கம் — Follow செய்யுங்கள்! 🔔\n"
            f"Follow for daily Tamil motivation.\n{ai}\n\n" + " ".join(_hashtags(meta.get("description"))))
    return text[:CAPTION_MAX]


def _post_body(account_id, public_url, text, with_ai_label=True):
    settings = dict(TIKTOK_SETTINGS)
    if with_ai_label:
        settings[AI_FIELD] = True
    return {"content": text, "mediaItems": [{"type": "video", "url": public_url}],
            "platforms": [{"platform": "tiktok", "accountId": account_id}],
            "publishNow": True, "tiktokSettings": settings}


def _failures(node):
    """Failure messages found anywhere in a response ('status': 'failed' ...)."""
    out = []
    if isinstance(node, dict):
        st = str(node.get("status", "")).lower()
        if st in FAILED:
            out.append(str(node.get("error") or node.get("message") or st)[:200])
        for v in node.values():
            out += _failures(v)
    elif isinstance(node, list):
        for v in node:
            out += _failures(v)
    return out


def outcome(status, data):
    """'posted' or 'failed: why' from a /posts response (207 = TikTok refused)."""
    bad = _failures(data)
    if status >= 400:
        return f"failed: HTTP {status} {str(data)[:200]}"
    if status == 207 or bad:
        return f"failed: {'; '.join(bad) or str(data)[:200]}"
    return "posted"


def publish(account_id, public_url, text, key, call=_call):
    body = _post_body(account_id, public_url, text)
    status, data = call("POST", "/posts", key, body)
    if status in (400, 422) and AI_FIELD in str(data):   # the AI label field isn't accepted: retry without it
        status, data = call("POST", "/posts", key, _post_body(account_id, public_url, text, False))
    return outcome(status, data)


def post_video(video_path, meta, kind="short", env=None, call=_call, log=print):
    """Upload the video and publish it on TikTok. Returns a status string;
    never raises."""
    try:
        key = api_key(env)
        if not key:
            return "skipped: no TIK_ZERNIO_API key"
        account, why = pick_account(list_accounts(key, call), env)
        if not account:
            return f"skipped: {why}"
        url = upload_video(video_path, key, call)
        result = publish(account, url, caption(meta, kind), key, call)
        log(f"tiktok: {result}")
        return result
    except Exception as e:  # noqa: BLE001 -- YouTube and Facebook already have the video
        return f"failed: {type(e).__name__}: {e}"
