"""End-to-end test of the prototype workflow with the Flask test client.

Run: .venv\\Scripts\\python -m unittest discover -s tests -v
Needs ffmpeg/ffprobe (see prototype3_1/media.py) to make two tiny test videos.
"""
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from prototype3_1.app import create_app
from prototype3_1.media import ffprobe_path


def make_video(path, w, h):
    ffmpeg = str(Path(ffprobe_path()).with_name("ffmpeg.exe"))
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate=25",
                    "-t", "1", "-pix_fmt", "yuv420p", str(path)], check=True)


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        make_video(cls.tmp / "wide.mp4", 320, 180)
        make_video(cls.tmp / "tall.mp4", 180, 320)

    def setUp(self):
        # Each test gets its own empty app, so ids don't depend on test order.
        inst = Path(tempfile.mkdtemp(dir=self.tmp)) / "instance"
        self.app = create_app(inst)
        self.app.config["TESTING"] = True
        self.admin_pw = re.search(r"Password: (\S+)", (inst / "first-login.txt").read_text()).group(1)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def client_for(self, email, pw):
        c = self.app.test_client()
        c.get("/login")
        with c.session_transaction() as s:
            s["csrf"] = "t"
        r = c.post("/login", data={"email": email, "password": pw, "csrf": "t"})
        self.assertEqual(r.status_code, 302, f"login failed for {email}")
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return c

    def upload(self, c, name, title):
        # The file name becomes the title; the shape is detected.
        data = {"csrf": "t", "client_id": "1", "fallback": "horizontal",
                "file": (io.BytesIO((self.tmp / name).read_bytes()), f"{title}.mp4")}
        return c.post("/library/upload", data=data, content_type="multipart/form-data")

    def test_full_workflow(self):
        mgr = self.client_for("admin@local", self.admin_pw)

        # CSRF: a form post without the token is refused.
        self.assertEqual(mgr.post("/team", data={"action": "client", "name": "X"}).status_code, 400)

        # Library: shape detected automatically.
        r = self.upload(mgr, "wide.mp4", "Wide clip")
        self.assertEqual(r.status_code, 302)
        self.upload(mgr, "tall.mp4", "Tall clip")
        self.assertIn(b"Wide clip", mgr.get("/library?client=1&tab=horizontal").data)
        self.assertNotIn(b"Wide clip", mgr.get("/library?client=1&tab=vertical").data)
        self.assertIn(b"Tall clip", mgr.get("/library?client=1&tab=vertical").data)
        self.assertNotIn(b"Tags", mgr.get("/library?client=1").data, "upload form is just a button")

        # New version -> in production (green outline), listed first.
        mgr.post("/asset/1", data={"csrf": "t", "action": "version", "note": "tighter cut",
                                   "file": (io.BytesIO((self.tmp / "wide.mp4").read_bytes() + b"x"), "wide2.mp4")},
                 content_type="multipart/form-data")
        page = mgr.get("/library?client=1&tab=horizontal").data.decode()
        self.assertIn("thumb inprod", page)
        self.assertIn("v1", page)

        # Revision marks on a version: add, note, list in time order, delete.
        hdr = {"X-CSRF": "t"}
        self.assertEqual(mgr.post("/version/3/marks", json={"t": 0.5}).status_code, 400, "needs CSRF")
        mgr.post("/version/3/marks", json={"t": 0.8}, headers=hdr)
        marks = mgr.post("/version/3/marks", json={"t": 0.2}, headers=hdr).get_json()["marks"]
        self.assertEqual([m["t"] for m in marks], [0.2, 0.8])
        marks = mgr.post(f"/mark/{marks[0]['id']}", json={"note": "cut earlier"}, headers=hdr).get_json()["marks"]
        self.assertEqual(marks[0]["note"], "cut earlier")
        marks = mgr.post(f"/mark/{marks[1]['id']}", json={"delete": True}, headers=hdr).get_json()["marks"]
        self.assertEqual(len(marks), 1)
        page = mgr.get("/asset/1?v=3").data.decode()
        self.assertIn("cut earlier", page)
        self.assertNotIn("Details", page)
        self.assertEqual(mgr.get("/version/1/marks").get_json()["marks"], [], "marks belong to one version")

        # Invite an artist for client 1.
        mgr.post("/team", data={"csrf": "t", "action": "invite", "role": "artist", "client_id": "1"})
        token = re.search(r"/invite/([\w-]+)", mgr.get("/team").data.decode()).group(1)
        art = self.app.test_client()
        art.get(f"/invite/{token}")
        with art.session_transaction() as s:
            s["csrf"] = "t"
        r = art.post(f"/invite/{token}", data={"csrf": "t", "name": "Artist A", "email": "a@x.no",
                                               "password": "longpassword1"})
        self.assertEqual(r.status_code, 302)
        with art.session_transaction() as s:  # signing in starts a fresh session
            s["csrf"] = "t"
        # Invite works only once.
        self.assertIn(b"not valid", self.app.test_client().get(f"/invite/{token}").data)

        # Artist can't see the library or drafts.
        self.assertEqual(art.get("/library").status_code, 403)
        self.assertEqual(art.get("/media/1").status_code, 404)

        # Draft with per-platform boxes.
        r = mgr.post("/post/new", data={"csrf": "t", "version_id": "2", "title": "First post",
                                        "caption": "Hello", "publish_at": "2026-12-24T18:00",
                                        "pf_youtube": "on", "pf_youtube_privacy": "unlisted",
                                        "pf_youtube_category": "Gaming", "pf_tiktok": "on"})
        self.assertEqual(r.status_code, 302)
        post_url = r.headers["Location"]
        self.assertEqual(art.get(post_url).status_code, 404, "artist must not see a draft")

        # Oslo 18:00 in December = 17:00 UTC.
        with self.app.app_context():
            from prototype3_1.db import get_db
            row = get_db().execute("SELECT publish_at, platforms FROM posts WHERE id = 1").fetchone()
        self.assertTrue(row["publish_at"].startswith("2026-12-24T17:00"))
        self.assertEqual(json.loads(row["platforms"])["youtube"]["privacy"], "unlisted")

        # Send for review -> artist sees it and its file.
        mgr.post(f"{post_url}/send", data={"csrf": "t"})
        page = art.get(post_url).data.decode()
        self.assertIn("Waiting for approval", page)
        self.assertEqual(art.get("/media/2").status_code, 200)

        # Internal comment hidden from the artist.
        mgr.post(f"{post_url}/comment", data={"csrf": "t", "body": "secret note", "internal": "on"})
        mgr.post(f"{post_url}/comment", data={"csrf": "t", "body": "public note"})
        page = art.get(post_url).data.decode()
        self.assertNotIn("secret note", page)
        self.assertIn("public note", page)

        # Artist approves; edit afterwards forces re-approval and blocks publishing.
        art.post(f"{post_url}/decide", data={"csrf": "t", "review_id": "1", "decision": "approved"})
        self.assertIn("Approved", mgr.get(post_url).data.decode())
        mgr.post(f"{post_url}/edit", data={"csrf": "t", "version_id": "2", "title": "First post!",
                                           "caption": "Hello", "publish_at": "2026-12-24T18:00",
                                           "pf_youtube": "on", "pf_youtube_privacy": "unlisted",
                                           "pf_youtube_category": "Gaming", "pf_tiktok": "on"})
        mgr.post(f"{post_url}/publish", data={"csrf": "t"})
        self.assertIn("Draft", mgr.get(post_url).data.decode())
        # Old review link is outdated: approving it again is refused.
        art.post(f"{post_url}/decide", data={"csrf": "t", "review_id": "1", "decision": "approved"})
        self.assertEqual(art.get(post_url).status_code, 404, "post went back to draft")

        # Re-send, artist approves, manager publishes (simulated).
        mgr.post(f"{post_url}/send", data={"csrf": "t"})
        art.post(f"{post_url}/decide", data={"csrf": "t", "review_id": "2", "decision": "approved"})
        self.assertEqual(art.post(f"{post_url}/publish", data={"csrf": "t"}).status_code, 403)
        # Rights not checked yet: publishing is blocked.
        mgr.post(f"{post_url}/publish", data={"csrf": "t"})
        self.assertIn("Nobody has checked the rights", mgr.get(post_url).data.decode())
        self.assertNotIn("Published", mgr.get(post_url).data.decode())
        mgr.post("/asset/2", data={"csrf": "t", "action": "rights", "rights": "ok", "not_before": "2030-01-01"})
        mgr.post(f"{post_url}/publish", data={"csrf": "t"})
        self.assertIn("can&#39;t be posted before 2030-01-01", mgr.get(post_url).data.decode())
        mgr.post("/asset/2", data={"csrf": "t", "action": "rights", "rights": "ok", "not_before": ""})
        mgr.post(f"{post_url}/publish", data={"csrf": "t"})
        page = mgr.get(post_url).data.decode()
        self.assertIn("Published", page)
        # The artist got notifications; the manager's activity log has sentences.
        self.assertIn("was published", art.get("/notifications").data.decode())
        act = mgr.get("/activity").data.decode()
        self.assertIn("published \u201cFirst post!\u201d", act)
        self.assertIn("set the rights of", act)
        self.assertIn("Simulated", page)
        self.assertIn("Via phone", page)

        # Save-to-phone page and original file download.
        self.assertIn(b"Save video", art.get("/save/2").data)
        r = art.get("/media/2?download=1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, (self.tmp / "tall.mp4").read_bytes(), "file must be the untouched original")

        # Posts list shows the post in Oslo time.
        self.assertIn("24 Dec 2026 18:00", mgr.get("/posts").data.decode())


    def test_multi_upload_sorts_by_shape(self):
        mgr = self.client_for("admin@local", self.admin_pw)
        files = [(io.BytesIO((self.tmp / n).read_bytes()), f"multi-{n}") for n in ("wide.mp4", "tall.mp4")]
        r = mgr.post("/library/upload", data={"csrf": "t", "client_id": "1", "fallback": "horizontal", "file": files},
                     content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Uploaded 2 videos as RAW: 1 horizontal, 1 vertical", r.data.decode())
        self.assertIn(b"multi-wide", mgr.get("/library?client=1&tab=horizontal").data)
        self.assertIn(b"multi-tall", mgr.get("/library?client=1&tab=vertical").data)


    def test_clients_are_separate_workspaces(self):
        mgr = self.client_for("admin@local", self.admin_pw)
        mgr.post("/team", data={"csrf": "t", "action": "client", "name": "Client Two"})
        with self.app.app_context():
            from prototype3_1.db import get_db
            two = get_db().execute("SELECT id FROM clients WHERE name = 'Client Two'").fetchone()["id"]
        r = mgr.post("/library/upload", data={"csrf": "t", "client_id": str(two), "fallback": "horizontal",
                     "file": (io.BytesIO((self.tmp / "wide.mp4").read_bytes()), "only-two.mp4")},
                     content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        page2 = mgr.get(f"/library?client={two}").data.decode()
        self.assertIn("only-two", page2)
        self.assertIn('class="side"', page2)
        self.assertIn("Client Two", page2)
        # The library remembers the client; client 1 doesn't show client 2's video.
        self.assertIn("only-two", mgr.get("/library").data.decode())
        self.assertNotIn("only-two", mgr.get("/library?client=1").data.decode())
        # New post only offers the current client's videos.
        self.assertNotIn("only-two", mgr.get("/post/new?client=1").data.decode())
        self.assertIn("only-two", mgr.get(f"/post/new?client={two}").data.decode())


    def test_no_login_test_mode(self):
        from prototype3_1.app import create_app as make
        app = make(Path(tempfile.mkdtemp(dir=self.tmp)) / "instance", require_login=False)
        app.config["TESTING"] = True
        c = app.test_client()
        r = c.get("/library")
        self.assertEqual(r.status_code, 200)            # no sign-in screen
        page = r.data.decode()
        self.assertIn("Acting as Admin", page)
        self.assertNotIn("Log out", page)
        self.assertEqual(c.get("/login").status_code, 302)
        with c.session_transaction() as s:
            s["csrf"] = "t"
        mgr = c
        mgr.post("/team", data={"csrf": "t", "action": "invite", "role": "editor"})
        with app.app_context():
            from prototype3_1.db import get_db
            tok = get_db().execute("SELECT token FROM invites").fetchone()["token"]
        other = app.test_client()
        other.get("/library")
        with other.session_transaction() as s:
            s["csrf"] = "t"
        other.post(f"/invite/{tok}", data={"csrf": "t", "name": "Ed", "email": "ed@x.no",
                                           "password": "longpassword1"})
        with app.app_context():
            ed = get_db().execute("SELECT id FROM users WHERE email = 'ed@x.no'").fetchone()
        self.assertIsNotNone(ed)
        r = c.post("/act-as", data={"csrf": "t", "user_id": str(ed["id"])})
        self.assertEqual(r.status_code, 302)
        self.assertIn("selected>Acting as Ed", c.get("/library").data.decode())
        # With sign-in on (the default), there is no test mode.
        plain = self.app.test_client()
        self.assertEqual(plain.get("/library").status_code, 302)
        with plain.session_transaction() as s:
            s["csrf"] = "t"
        self.assertEqual(plain.post("/act-as", data={"csrf": "t", "user_id": "1"}).status_code, 404)


    def test_prototype3_pages(self):
        mgr = self.client_for("admin@local", self.admin_pw)
        self.upload(mgr, "wide.mp4", "Teaser")
        # Home has its sections and a client card.
        home = mgr.get("/").data.decode()
        for text in ("Needs your attention", "Waiting for the artist", "Coming up this week", "Demo client",
                     "uploaded 1 video"):
            self.assertIn(text, home)
        # Campaign: create, post into it, see it on the calendar.
        r = mgr.post("/campaigns", data={"csrf": "t", "name": "Spring single", "brief": "Single out in May"})
        camp = r.headers["Location"]
        self.assertIn("Spring single", mgr.get("/campaigns").data.decode())
        from datetime import datetime, timedelta
        soon = (datetime.now() + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M")
        r = mgr.post("/post/new", data={"csrf": "t", "version_id": "1", "title": "Teaser post",
                                        "caption": "Out on Friday", "publish_at": soon, "campaign_id": "1",
                                        "pf_youtube": "on"})
        post_url = r.headers["Location"]
        self.assertIn("Teaser post", mgr.get(camp).data.decode())
        cal = mgr.get("/posts?view=calendar").data.decode()
        self.assertIn('class="cal"', cal)
        self.assertIn("Teaser post", cal)
        self.assertIn("Teaser post", mgr.get("/posts?campaign=1").data.decode())
        # A draft going out within 48 hours shows under "Needs your attention".
        self.assertIn("not sent for review yet", mgr.get("/").data.decode())
        # Send, then edit: the post page shows what changed since it was sent.
        mgr.post(f"{post_url}/send", data={"csrf": "t"})
        mgr.post(f"{post_url}/edit", data={"csrf": "t", "version_id": "1", "title": "Teaser post",
                                           "caption": "Out on Saturday", "publish_at": soon, "campaign_id": "1",
                                           "pf_youtube": "on", "pf_tiktok": "on"})
        page = mgr.get(post_url).data.decode()
        self.assertIn("Changed since it was last sent", page)
        self.assertIn("<del>Friday</del>", page)
        self.assertIn("<ins>Saturday</ins>", page)
        self.assertIn("TikTok", page)
        # Activity page is for managers only.
        self.assertEqual(mgr.get("/activity").status_code, 200)


if __name__ == "__main__":
    unittest.main()
