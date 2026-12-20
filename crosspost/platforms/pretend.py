"""Pretend platforms. They talk to nobody: their "other side" is a small file next to the program's data.

Each can be set to: succeed, fail, lose the connection, or give an unclear answer (see BEHAVIOURS).
The pretend upload is resumable like a real one: it keeps an address and how far it got, and the
other side makes at most one video per address, so going on after a restart never makes a second one.
"""
import secrets
import sqlite3
from pathlib import Path

from . import Lost, Platform, Problem, Unsure, register, schedule

BEHAVIOURS = {"succeed": "Succeed", "fail": "Fail", "lose": "Lose the connection", "unclear": "Give an unclear answer"}
STEPS = 10
LOSE_AT = 5      # the connection is lost after this many steps ...
LOSE_TIMES = 2   # ... this many times in a row, then it comes back


def _world(folder):
    """The pretend platforms' own side. It is not part of the program's data, like a real posted video."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(Path(folder) / "world.db", timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS videos (platform TEXT, address TEXT, title TEXT, "
                "PRIMARY KEY (platform, address))")
    return con


def videos(folder, platform=None):
    """How many videos the pretend platform has. For tests."""
    con = _world(folder)
    try:
        q, a = "SELECT COUNT(*) FROM videos", ()
        if platform:
            q, a = q + " WHERE platform = ?", (platform,)
        return con.execute(q, a).fetchone()[0]
    finally:
        con.close()


class Pretend(Platform):
    pretend = True

    def connection(self):
        return {"connected": True, "name": "Pretend account", "message": "Nothing real is connected."}

    def check(self, post, options, clip, when):
        if not (post["title"] or "").strip():
            raise Problem(f"{self.label} needs a title.")
        if when and not self.can_schedule:
            raise Problem(f"{self.label} can't post at a chosen time. Post now, or untick it.")

    def send(self, job):
        behaviour = job.setting(default="succeed")
        if job.address is None:
            job.save(address=secrets.token_hex(8), sent=0)
        con = _world(job.world)
        try:
            def link():
                return f"https://pretend.invalid/{self.id}/{job.address}"
            if con.execute("SELECT 1 FROM videos WHERE platform = ? AND address = ?",
                           (self.id, job.address)).fetchone():
                return link()   # it was made before we heard about it: ask, don't make another
            while job.sent < STEPS:
                job.step()
                if job.sent == STEPS - 1 and self.can_schedule:
                    schedule.check_last_moment(job.when)   # before the last piece, as the real one does
                if behaviour == "fail" and job.sent >= 3:
                    raise Problem(f"{self.label} refused the video. This is a pretend failure.")
                if behaviour == "lose" and job.sent >= LOSE_AT and job.lost < LOSE_TIMES:
                    raise Lost("pretend connection lost")
                job.save(sent=job.sent + 1)
                job.progress(job.sent * 100 // STEPS)
            with con:
                con.execute("INSERT OR IGNORE INTO videos VALUES (?, ?, ?)", (self.id, job.address, "x"))
            if behaviour == "unclear":
                raise Unsure("pretend answer lost")
            return link()
        finally:
            con.close()


@register
class PretendYouTube(Pretend):
    id = "youtube-pretend"
    label = "YouTube (pretend)"
    can_schedule = True
    options = (
        {"name": "privacy", "label": "Who can see it", "kind": "select",
         "choices": ["private", "unlisted", "public"], "default": "private"},
        {"name": "category", "label": "Category", "kind": "select",
         "choices": ["Gaming", "Entertainment", "Music", "People & Blogs"], "default": "People & Blogs"},
        {"name": "made_for_kids", "label": "Made for kids", "kind": "check", "default": False},
        {"name": "tags", "label": "Tags (separated by commas)", "kind": "text", "default": ""},
    )

    def check(self, post, options, clip, when):
        super().check(post, options, clip, when)
        if len(post["title"].strip()) > 100:
            raise Problem(f"{self.label} needs a title of at most 100 characters.")
        schedule.check_ahead(when)   # the same rule as the real YouTube (and post now never asks a clock)


@register
class PretendSecond(Pretend):
    id = "second-pretend"
    label = "Second platform (pretend)"
    can_schedule = False
    options = (
        {"name": "audience", "label": "Audience", "kind": "select",
         "choices": ["everyone", "friends"], "default": "everyone"},
    )
