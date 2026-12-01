#!/usr/bin/env python3
"""
Build SEO metadata (title, description, tags) for a theme + format.

Usage:
    python make_metadata.py --theme rain --format long --hours 10 --out meta_long.json
    python make_metadata.py --theme auto --format short --out meta_short.json

Writes a JSON file consumed by the uploader, plus prints a human-readable summary.
"""
import argparse
import json
import sys

import channel_kit as K
import themes as T

# Windows consoles default to cp1252 and choke on emoji in titles; force UTF-8.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CATEGORY_MUSIC = "10"

# YouTube counts the combined length of all tags against a 500-char cap (and adds
# quotes around multi-word tags). Pack to a safe 480 so we never get rejected.
TAG_CHAR_LIMIT = 480


def with_volume(title: str, volume: int | None) -> str:
    """Add 'Vol. N' just before the title's emoji ('Creek Hollow Vol. 3 🏞️ ...'),
    so every repeat of a theme gets a distinct title instead of a duplicate."""
    if not volume:
        return title
    tag = f" Vol. {volume}"
    for i, ch in enumerate(title):
        if i and title[i - 1] == " " and ord(ch) > 0x2500:  # first emoji/symbol
            return title[:i - 1] + tag + title[i - 1:]
    if title.endswith(" #shorts"):
        return title[:-len(" #shorts")] + tag + " #shorts"
    return title + tag


def fit_title(title: str, limit: int = 100) -> str:
    """YouTube hard-caps titles at 100 chars. Trim the trailing descriptor at a
    word boundary, keeping a Short's closing '#shorts'."""
    if len(title) <= limit:
        return title
    tail = " #shorts" if title.endswith(" #shorts") else ""
    head = title[:len(title) - len(tail)]
    room = limit - len(tail)
    cut = head[:room]
    if head[room] != " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" |-&,") + tail


def pack_tags(theme: dict, fmt: str) -> list:
    """Theme-specific tags first (most relevant, slightly higher weight), then
    the shared niche pool, deduped, filling up to the 500-char YouTube limit."""
    pool = list(theme["tags"]) + T.GLOBAL_TAGS
    if fmt == "short":
        pool = ["shorts", "short video"] + pool  # Shorts discovery
    tags, seen, used = [], set(), 0
    for t in pool:
        t = t.strip()
        key = t.lower()
        if not t or key in seen:
            continue
        cost = len(t) + (2 if " " in t else 0) + 1  # quotes for phrases + comma
        if used + cost > TAG_CHAR_LIMIT:
            continue
        tags.append(t)
        seen.add(key)
        used += cost
    return tags


def build_metadata(theme: dict, fmt: str, hours: int, volume: int | None = None,
                   ai_music: str | None = None, ai_visuals: bool | str = False) -> dict:
    if fmt == "short":
        title = theme["short_title"]
    else:
        title = theme["long_title"].format(hours=hours)

    # YouTube hard-caps titles at 100 characters.
    title = fit_title(with_volume(title, volume))

    # Keyword-rich but natural description: a strong first line (search snippet),
    # the theme blurb, a how-to, a "perfect for" line, then <=3 hashtags. (>15
    # hashtags makes YouTube ignore ALL of them, so we keep exactly 3.)
    name = f"{theme['name']} (Vol. {volume})" if volume else theme["name"]
    lead = f"{hours} Hours of {name}" if fmt == "long" else name
    hashtags = " ".join("#" + t.replace(" ", "") for t in theme["tags"][:3])
    if fmt == "short":
        hashtags += " #shorts"
    description = (
        f"{lead} over a dim, slow-moving ambient animation — dark enough to sleep to, "
        f"and generated fresh for this video.\n\n"
        f"{theme['description']}\n\n"
        f"\U0001F3A7 How to use: play at a low, comfortable volume to fall asleep, "
        f"study, meditate, or relax — leave it on all night for uninterrupted rest.\n\n"
        f"Perfect for {T.PERFECT_FOR}.\n\n"
        f"{hashtags}"
        + K.footer(T, ai_music, ai_visuals)
    )

    tags = pack_tags(theme, fmt)

    return {
        "theme": theme["key"],
        "format": fmt,
        "hours": hours if fmt == "long" else None,
        "title": title,
        "description": description,
        "tags": tags,
        "categoryId": CATEGORY_MUSIC,
        # Informational only; the actual upload visibility is set by
        # publish_queue.py --privacy (the workflow uploads PUBLIC by default).
        "privacyStatus": "public",
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--theme", default="auto", help="theme key or 'auto' for date rotation")
    p.add_argument("--format", required=True, choices=["short", "long"])
    p.add_argument("--hours", type=int, default=T.LONG_HOURS_DEFAULT)
    p.add_argument("--volume", type=int, default=None,
                   help="repeat number of this theme; adds 'Vol. N' to the title")
    p.add_argument("--ai-music", action="store_true",
                   help="the music was made with ACE-Step: disclose it in the description")
    p.add_argument("--ai-layers", default="",
                   help="what our own code added to the AI music, for the disclosure")
    p.add_argument("--ai-visuals", nargs="?", const="SDXS", default=None, metavar="MODEL",
                   help="the picture is AI-made (by MODEL, default SDXS): disclose it")
    p.add_argument("--out", default="metadata.json")
    args = p.parse_args()

    theme = T.resolve_theme(args.theme)
    meta = build_metadata(theme, args.format, args.hours, args.volume,
                          ai_music=args.ai_layers if args.ai_music else None,
                          ai_visuals=args.ai_visuals)
    meta["containsSyntheticMedia"] = bool(args.ai_music or args.ai_visuals)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    print(f"Wrote {args.out}")
    print(f"  theme : {meta['theme']} ({args.format})")
    print(f"  title : {meta['title']}")
    print(f"  tags  : {len(meta['tags'])} tags")


if __name__ == "__main__":
    main()
