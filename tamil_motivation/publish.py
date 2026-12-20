"""Which script runs on a day, its YouTube/Facebook text, and the uploads.

One Short a day from TAMIL_START, in scripts.json order, each script once:
day N uses script N. When the approved scripts run out, nothing is posted
(never a repeat) until a new batch is added.
"""
import os
from datetime import date

TAMIL_START = date(2026, 12, 1)
YT_PREFIX = "TAMIL_YT"          # Modal secret yt-tamil
FB_PAGE_KEY = "FB_PAGE_ID_TAMIL_MOT"  # in the Modal secret "Facebook" (the user's key name)
CATEGORY = "22"                  # People & Blogs
BRAND = "உங்கள் இலக்கை நோக்கி"
TITLE_SUFFIX = " | Tamil Motivation #shorts"
HASHTAGS = ["#TamilMotivation", "#தமிழ்", "#உங்கள்இலக்கைநோக்கி", "#Motivation",
            "#TamilQuotes", "#LifeQuotes", "#shorts"]
TAGS = ["tamil motivation", "tamil motivational speech", "tamil quotes",
        "motivation in tamil", "life quotes tamil", "tamil shorts", "தமிழ் ஊக்கம்",
        "தன்னம்பிக்கை", BRAND]
# Diplomatic AI disclosure (as on the music channels): the voice is the
# creator's own, recreated with AI; the scene and music are AI-made.
# The subscribe ask: in every description (Tamil + English) and, as SUBSCRIBE_TEXT,
# on screen at the end of every video (render.py for Shorts, song_post.py for songs).
SUBSCRIBE_TEXT = ("இன்னும் Subscribe செய்யவில்லை என்றால், தினமும் தமிழில் வரும் "
                  "ஊக்கத்தைத் தவறவிடுவீர்கள்!")
SUBSCRIBE_LINE = (SUBSCRIBE_TEXT + " 🔔\n"
                  "If you are not subscribed to us, you will miss our daily motivation in Tamil. 🔔")
DISCLOSURE = ("🎙️ குரல்: எங்கள் சொந்தக் குரலிலிருந்து AI உதவியுடன் உருவாக்கப்பட்டது. "
              "பின்னணிக் காட்சியும் இசையும் AI மூலம் உருவாக்கப்பட்டவை.\n"
              "Voice recreated with AI from our own voice; the scene and music are AI-generated.")


def script_for(scripts: list, day: date, fallback_days=()):
    """The script for `day`, or None (before the start, or the bank ran out).
    From SONG_START every third day is a song day (tamil_songs/song_post.py):
    scripts move on only on script days -- and on song days that fell back to
    a script -- so none is ever skipped or repeated."""
    import song_post as SP
    if day < TAMIL_START:
        return None
    n = SP.script_index(day, TAMIL_START, fallback_days)
    return scripts[n] if 0 <= n < len(scripts) else None


def scripts_left(scripts: list, day: date, fallback_days=()) -> int:
    import song_post as SP
    return max(len(scripts) - SP.script_index(day, TAMIL_START, fallback_days) - 1, 0)


STORY_TITLE_SUFFIX = " | Tamil Motivational Story #shorts"
STORY_TAGS = ["tamil short story", "tamil motivational story", "தமிழ் சிறுகதை", "motivational story tamil"]


def metadata(script: dict) -> dict:
    story = script.get("kind") == "story"
    title = f"{script['hook']}{STORY_TITLE_SUFFIX if story else TITLE_SUFFIX}"
    body = "\n".join(script["lines"])
    tags_line = " ".join([script["hashtag"]] + HASHTAGS)
    description = (f"{body}\n\n"
                   f"{BRAND} — தினமும் ஒரு நம்பிக்கை வார்த்தை. "
                   f"பிடித்திருந்தால் Subscribe செய்து, உங்கள் நண்பர்களுடன் பகிருங்கள். 🙏\n\n"
                   f"{SUBSCRIBE_LINE}\n\n"
                   f"{DISCLOSURE}\n\n{tags_line}")
    return {"title": title[:100], "description": description[:4900],
            "tags": (STORY_TAGS if story else []) + TAGS + [script["theme_en"].lower() + " tamil"]}


def upload_youtube(video_path: str, meta: dict, log=print, privacy: str = "public") -> str:
    """Public upload with the synthetic-media flag. Skips (returns "") if a
    video with this exact title is already on the channel -- a retried run
    never posts twice."""
    import upload_youtube as U
    yt = U.get_service(YT_PREFIX)
    if U.is_duplicate_title(U.recent_upload_titles(yt), meta["title"]):
        log(f"already on the channel, not uploading again: {meta['title']}")
        return ""
    return U.upload_video(yt, video_path, meta["title"], meta["description"], meta["tags"],
                          category_id=CATEGORY, privacy=privacy, synthetic=True)


def upload_facebook(video_path: str, meta: dict, env=None) -> str:
    """The same Short as a Reel on the Page. Returns a status; never raises."""
    import facebook_upload as FB
    env = os.environ if env is None else env
    page, system = env.get(FB_PAGE_KEY, "").strip(), env.get(FB.TOKEN_ENV, "").strip()
    if not (page and system):
        return "skipped: no Page id / token"
    try:
        import requests
        token = FB.page_token(requests, page, system)
        text = FB.caption({"title": meta["title"], "description": meta["description"]}, "short")
        return f"reel {FB.publish_reel(requests, page, token, video_path, text)}"
    except Exception as e:  # noqa: BLE001 -- YouTube already has the video
        return f"failed: {type(e).__name__}: {e}"
