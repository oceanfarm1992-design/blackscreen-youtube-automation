#!/usr/bin/env python3
"""
One photo a day on each channel's Facebook Page: a FLUX picture from the
picture bank (no new pictures are made, so it costs nothing), with a short
caption, the AI disclosure and ~10 hashtags.

Which picture, without keeping any state (every day gets a different one):
  * a long-video day  -> that day's long-video picture
  * a Short day       -> that day's Short picture (its montage scene 1)
  * a quiet day       -> scene 4 (else 3) of the latest Short before it --
                         a scene the Short used only briefly
A picture kept despite a quality problem is never posted.

Run daily by modal_app.facebook_photos (dispatcher, PHOTO_HOUR UTC).
"""
import io
import os
import re
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import facebook_upload as FB  # noqa: E402
import picture_bank as PB  # noqa: E402

MAX_TAG_HASHTAGS = 8
EDGE_TRIM = 0.04  # as the thumbnails: cut the outer 4% where stray AI marks sit
JPEG_QUALITY = 92
LOOKBACK_DAYS = 7
# Never as a hashtag (age-restriction / suggestive words -- see the SEO memory).
BANNED = re.compile(r"sensual|sultry|seductive|intimate|sexy|nsfw|erotic|kiss|bedroom|"
                    r"for two|lover", re.I)


def photo_for(bank, K, T, slug, day):
    """(png path, bank meta) for this channel's photo of `day`, or None."""
    wanted = []
    if K.is_feature_day(T, day):
        wanted.append((day, "long", 1))
    if K.is_short_day(T, day):
        wanted.append((day, "short", 1))
    if not wanted:  # a quiet day: a briefly-seen scene of the latest Short
        for back in range(1, LOOKBACK_DAYS + 1):
            d = day - timedelta(days=back)
            if K.is_short_day(T, d):
                wanted += [(d, "short", 4), (d, "short", 3), (d, "short", 2)]
                break
    for d, fmt, part in wanted:
        hit = PB.lookup(bank, slug, d, fmt, part)
        if hit and not hit[2].get("problems"):
            return hit[0], hit[2]
    return None


def hashtag(text):
    words = re.sub(r"[^A-Za-z0-9 ]", " ", text.replace("&", " and ")).split()
    return "#" + "".join(w[:1].upper() + w[1:] for w in words) if words else ""


def hashtags(T, theme):
    """Brand + the theme's own SEO tags + the channel's, deduped, safe, ~10."""
    tags, seen = [hashtag(T.BRAND_NAME)], set()
    for t in list(theme.get("tags", [])) + list(getattr(T, "GLOBAL_TAGS", [])):
        tag = hashtag(t)
        key = tag.lower()
        if not tag or key in seen or BANNED.search(t) or len(tags) > MAX_TAG_HASHTAGS:
            continue
        seen.add(key)
        tags.append(tag)
    return tags + ["#AIart"]


def caption(T, theme, meta):
    first = re.split(r"(?<=[.!?])\s", theme.get("description", "").strip())[0]
    model = meta.get("model", PB.MODEL_LABEL)
    lines = [
        f"{theme.get('emoji', '')} {theme['name']} — {getattr(T, 'BRAND_TAGLINE', '')}".strip(),
        first,
        f"🖼️ AI-generated scene ({model}) from our ambient music videos — new music "
        f"every few days on the {T.BRAND_NAME} YouTube channel.",
        " ".join(hashtags(T, theme)),
    ]
    return "\n\n".join(line for line in lines if line)


def jpeg_bytes(png_path):
    """The picture with its outer edge trimmed, as a high-quality JPEG."""
    from PIL import Image
    with Image.open(png_path) as im:
        im = im.convert("RGB")
        dx, dy = int(im.width * EDGE_TRIM), int(im.height * EDGE_TRIM)
        im = im.crop((dx, dy, im.width - dx, im.height - dy))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def post_photo(requests, page_id, token, jpeg, text):
    r = requests.post(f"{FB.GRAPH}/{page_id}/photos", timeout=FB.TIMEOUT,
                      data={"caption": text, "published": "true", "access_token": token},
                      files={"source": ("photo.jpg", jpeg, "image/jpeg")})
    return FB._check(r).get("post_id") or FB._check(r).get("id")


def run_daily(day, channels, bank, env=None, log=print):
    """Post today's photo on every Page. {slug: status}; never raises."""
    import channel_kit as K
    env = os.environ if env is None else env
    system = env.get(FB.TOKEN_ENV, "").strip()
    results = {}
    for slug in FB.PAGE_KEYS:
        page = FB.page_id_for(slug, env)
        T = channels.get(slug)
        if not (page and system and T):
            results[slug] = "skipped: no Page/token"
            continue
        pick = photo_for(bank, K, T, slug, day)
        if not pick:
            results[slug] = "skipped: no usable picture in the bank"
            continue
        path, meta = pick
        theme = next((t for t in T.THEMES if t["key"] == meta.get("theme")), T.THEMES[0])
        try:
            import requests
            token = FB.page_token(requests, page, system)
            post = post_photo(requests, page, token, jpeg_bytes(path), caption(T, theme, meta))
            results[slug] = f"posted {post} ({os.path.basename(path)})"
        except Exception as e:  # noqa: BLE001 -- one Page failing never stops the others
            results[slug] = f"failed: {type(e).__name__}: {e}"
        log(f"{slug}: {results[slug]}")
    return results
