"""The platforms a post can go to, and the settings box each one shows.

Posting is simulated in this prototype: nothing is sent to any platform yet.
`route` says how a post will reach the platform once that part is built:
  "api"   - our program posts through the platform's official API
  "phone" - the platform has no usable posting API for us; the client saves
            the file to their phone and posts it themselves
"""

PLATFORMS = {
    "youtube": {
        "label": "YouTube", "route": "api",
        "options": [
            ("privacy", "Privacy when you post now", "select", ["private", "unlisted", "public"]),
            ("category", "Category", "select", ["Gaming", "Entertainment", "Music", "People & Blogs"]),
            ("made_for_kids", "Made for kids", "check", None),
            ("synthetic", "Shows realistic things made or changed with AI", "check", None),
            ("tags", "Tags (comma separated)", "text", None),
        ],
    },
    "instagram": {
        "label": "Instagram Reels", "route": "api",
        "options": [("share_to_feed", "Also show in feed", "check", None)],
    },
    "facebook": {
        "label": "Facebook Page", "route": "api",
        "options": [("format", "Format", "select", ["Reel", "Video"])],
    },
    "threads": {"label": "Threads", "route": "api", "options": []},
    "x": {"label": "X", "route": "api", "options": []},
    "linkedin": {
        "label": "LinkedIn", "route": "api",
        "options": [("visibility", "Visibility", "select", ["Public", "Connections"])],
    },
    "pinterest": {
        "label": "Pinterest", "route": "api",
        "options": [("board", "Board", "text", None), ("link", "Link", "text", None)],
    },
    "bluesky": {"label": "Bluesky", "route": "api", "options": []},
    "tiktok": {"label": "TikTok", "route": "phone", "options": []},
    "snapchat": {"label": "Snapchat", "route": "phone", "options": []},
}


def read_platform_form(form):
    """Turn the draft form's platform boxes into {platform: {option: value}}."""
    chosen = {}
    for key, spec in PLATFORMS.items():
        if form.get(f"pf_{key}") != "on":
            continue
        opts = {}
        for name, _label, kind, _choices in spec["options"]:
            field = f"pf_{key}_{name}"
            opts[name] = form.get(field) == "on" if kind == "check" else form.get(field, "").strip()
        chosen[key] = opts
    return chosen
