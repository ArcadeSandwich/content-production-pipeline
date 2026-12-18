"""Fill an empty Prototype 3.1 with demo data: python -m prototype3_1.demo

Makes a second client, an editor and two artists, a few test-pattern videos (made with
ffmpeg), a campaign and posts in every status, by clicking through the app itself.
Does nothing if the data folder already has posts.
"""
import io
import secrets
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from werkzeug.security import generate_password_hash

from .app import OSLO, create_app, now
from .media import ffprobe_path

INSTANCE = Path(__file__).resolve().parent / "instance"


def make_video(path, w, h, colour):
    probe = ffprobe_path()
    if not probe:
        raise SystemExit("FFmpeg is needed to make the demo videos. Install it, then run this again.")
    ffmpeg = str(Path(probe).with_name("ffmpeg" + Path(probe).suffix))
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=25",
                    "-f", "lavfi", "-i", f"color=c={colour}:size={w}x{h}", "-filter_complex",
                    "[0][1]blend=all_mode=overlay:all_opacity=0.5", "-t", "6", "-pix_fmt", "yuv420p",
                    str(path)], check=True)


def main():
    app = create_app(INSTANCE, require_login=False)
    db = sqlite3.connect(app.config["DATABASE"])
    if db.execute("SELECT COUNT(*) FROM posts").fetchone()[0]:
        print("Prototype 3.1 already has posts; demo data not added.")
        return
    # Test users (no usable password: the prototype runs without sign-in).
    unusable = generate_password_hash(secrets.token_hex(16))
    db.execute("INSERT INTO clients (name, created) VALUES ('Second client', ?)", (now(),))
    for email, name, role, client in (("editor@demo", "Eddie Editor", "editor", None),
                                      ("ada@demo", "Ada Artist", "artist", 1),
                                      ("bo@demo", "Bo Artist", "artist", 2)):
        db.execute("INSERT INTO users (email, name, pw_hash, role, client_id, created) VALUES (?,?,?,?,?,?)",
                   (email, name, unusable, role, client, now()))
    db.commit()
    ids = {r[1]: r[0] for r in db.execute("SELECT id, name FROM users")}

    c = app.test_client()
    c.get("/")
    with c.session_transaction() as s:
        s["csrf"] = "t"

    def act(name):
        c.post("/act-as", data={"csrf": "t", "user_id": str(ids[name])})

    tmp = Path(tempfile.mkdtemp())
    clips = [("Single teaser.mp4", 640, 360, "orange", 1), ("Music video cut.mp4", 640, 360, "blue", 1),
             ("Lyric clip.mp4", 360, 640, "purple", 1), ("Behind the scenes.mp4", 360, 640, "green", 1),
             ("Studio session.mp4", 640, 360, "red", 2)]
    for name, w, h, colour, client in clips:
        make_video(tmp / name, w, h, colour)
        c.post("/library/upload", content_type="multipart/form-data",
               data={"csrf": "t", "client_id": str(client), "fallback": "horizontal",
                     "file": (io.BytesIO((tmp / name).read_bytes()), name)})
    # An edited version with revision marks, and rights for most videos.
    make_video(tmp / "Music video cut v1.mp4", 640, 360, "navy")
    c.post("/asset/2", content_type="multipart/form-data",
           data={"csrf": "t", "action": "version", "note": "Tighter intro",
                 "file": (io.BytesIO((tmp / "Music video cut v1.mp4").read_bytes()), "Music video cut v1.mp4")})
    for t, note in ((1.2, "Cut the intro shorter here"), (4.0, "Logo too small")):
        m = c.post("/version/6/marks", json={"t": t}, headers={"X-CSRF": "t"}).get_json()["marks"]
        c.post(f"/mark/{m[-1]['id']}", json={"note": note}, headers={"X-CSRF": "t"})
    for asset_id, rights, nb in ((1, "ok", ""), (2, "ok", ""), (4, "ok", ""), (5, "ok", "")):
        c.post(f"/asset/{asset_id}", data={"csrf": "t", "action": "rights", "rights": rights, "not_before": nb})

    r = c.post("/campaigns?client=1", data={"csrf": "t", "name": "Spring single",
                                            "brief": "New single out on Friday. Tone: warm, no hard sell.",
                                            "starts": datetime.now(OSLO).strftime("%Y-%m-%d")})
    today = datetime.now(OSLO).replace(minute=0, second=0, microsecond=0)

    def at(days, hour):
        return (today + timedelta(days=days)).replace(hour=hour).strftime("%Y-%m-%dT%H:%M")

    def new_post(version, title, caption, when, platforms, campaign=""):
        data = {"csrf": "t", "version_id": str(version), "title": title, "caption": caption,
                "publish_at": when, "campaign_id": campaign}
        data.update({f"pf_{p}": "on" for p in platforms})
        return c.post("/post/new", data=data).headers["Location"]

    act("Admin")
    p1 = new_post(1, "Single teaser", "Something new is coming Friday.", at(1, 18), ["youtube", "instagram"], "1")
    p2 = new_post(4, "Behind the scenes", "A day in the studio.", at(3, 12), ["tiktok", "instagram"], "1")
    p3 = new_post(6, "Tour announcement", "Tour dates out now!", at(1, 12), ["youtube", "facebook"])
    p4 = new_post(3, "Lyric clip", "Sing along.", at(5, 20), ["tiktok"], "1")
    p5 = new_post(1, "Release day", "Out everywhere now.", at(-2, 9), ["youtube"], "1")
    for p in (p1, p2, p4, p5):
        c.post(f"{p}/send", data={"csrf": "t"})
    act("Ada Artist")
    for p in (p1, p5):
        c.post(f"{p}/decide", data={"csrf": "t", "review_id": _review(app, p),
                                     "decision": "approved"})
    c.post(f"{p4}/decide", data={"csrf": "t", "review_id": _review(app, p4), "decision": "changes_requested",
                                 "note": "Can the lyrics be bigger?"})
    act("Admin")
    c.post(f"{p5}/publish", data={"csrf": "t"})
    # The lyric clip gets fixed and re-sent, so the artist can see what changed.
    c.post(f"{p4}/edit", data={"csrf": "t", "version_id": "3", "title": "Lyric clip",
                               "caption": "Sing along with us.", "publish_at": at(5, 20), "campaign_id": "1",
                               "pf_tiktok": "on", "pf_instagram": "on"})
    c.post(f"{p4}/send", data={"csrf": "t"})
    # Second client: approved, but no time set yet.
    act("Eddie Editor")
    p6 = new_post(5, "Studio session", "Live from the studio.", "", ["youtube"])
    c.post(f"{p6}/send", data={"csrf": "t"})
    act("Bo Artist")
    c.post(f"{p6}/decide", data={"csrf": "t", "review_id": _review(app, p6), "decision": "approved"})
    c.post(f"{p6}/comment", data={"csrf": "t", "body": "Love this one!"})
    print("Demo data added to", INSTANCE)


def _review(app, post_url):
    con = sqlite3.connect(app.config["DATABASE"])
    pid = int(post_url.rstrip("/").rsplit("/", 1)[1])
    return str(con.execute("SELECT MAX(id) FROM reviews WHERE post_id = ?", (pid,)).fetchone()[0])


if __name__ == "__main__":
    main()
