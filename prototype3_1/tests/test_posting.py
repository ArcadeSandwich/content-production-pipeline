"""Post to YouTube now, with a pretend YouTube. Nothing here goes on the internet."""
import http.server
import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from prototype3_1 import posting, youtube
from prototype3_1.app import create_app

CLIP = bytes(range(256)) * 10   # 2560 bytes: three pieces of 1000


class PretendYouTube:
    """Keeps uploads like YouTube does. trouble: what goes wrong at request number n."""
    def __init__(self):
        self.uploads, self.videos, self.log, self.trouble = {}, [], [], {}

    def __call__(self, method, url, token, data, headers):
        n = len(self.log)
        trouble = self.trouble.get(n)
        self.log.append((method, headers.get("Content-Range")))
        if trouble == "lost before":
            raise posting._Lost("test")
        if isinstance(trouble, tuple):
            return trouble[0], {}, trouble[1]
        answer = self.answer(method, url, data, headers)
        if trouble == "lost after":
            raise posting._Lost("test")
        return answer

    def answer(self, method, url, data, headers):
        if method == "POST":
            address = f"https://www.googleapis.com/upload/{len(self.uploads)}"
            self.uploads[address] = {"about": json.loads(data), "size": int(headers["X-Upload-Content-Length"]),
                                     "data": b"", "id": None}
            return 200, {"Location": address}, {}
        up = self.uploads.get(url)
        if up is None:
            return 404, {}, {}
        what, size = headers["Content-Range"].removeprefix("bytes ").split("/")
        assert int(size) == up["size"], headers
        if what != "*":
            assert int(what.split("-")[0]) == len(up["data"]), headers
            up["data"] += data
        if len(up["data"]) < up["size"]:
            return 308, {"Range": f"bytes=0-{len(up['data']) - 1}"} if up["data"] else {}, {}
        if up["id"] is None:
            up["id"] = f"video{len(self.videos)}"
            self.videos.append(up)
        return 200, {}, {"id": up["id"]}


class Posting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.inst, self.private = Path(tmp.name) / "instance", Path(tmp.name) / "private"
        (self.private / "youtube").mkdir(parents=True)
        (self.private / "google-client.json").write_text(json.dumps(
            {"web": {"client_id": "id", "client_secret": "s", "redirect_uris": []}}))
        self.app = create_app(self.inst, profiles=True, google_dir=self.private)
        self.tube = PretendYouTube()
        self.google = lambda url, form=None, token=None: (200, {"access_token": "one-hour"})
        for patch in (mock.patch.object(posting, "_request", self.tube), mock.patch.object(posting, "PIECE", 1000),
                      mock.patch.object(posting, "time", SimpleNamespace(sleep=lambda s: None)),
                      mock.patch.object(youtube, "_send", lambda *a, **k: self.google(*a, **k))):
            patch.start()
            self.addCleanup(patch.stop)
        self.ada = self.person("Ada")

    def send(self, c, url, follow=False, **data):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return c.post(url, data={"csrf": "t", **data}, content_type="multipart/form-data", follow_redirects=follow)

    def person(self, name, connected=True):
        c = self.app.test_client()
        self.send(c, "/profile/new", name=name, password="correct horse", again="correct horse")
        folder = max((self.inst / "profiles").iterdir(), key=lambda p: p.stat().st_ctime_ns)
        c.folder = folder
        if connected:
            with self.app.app_context():
                youtube._save(folder, {"channel_id": "UC", "channel": f"{name}'s channel", "refresh_token": "r",
                                       "connected": "2026-12-19T00:00:00+00:00", "ended": False})
        self.send(c, "/library/upload", client_id="1", fallback="vertical", file=(io.BytesIO(CLIP), "clip.mp4"))
        self.sql(c, "UPDATE versions SET width = 1080, height = 1920")
        self.make(c)
        return c

    def form(self, **more):
        return {"version_id": "1", "title": "My clip", "caption": "Hi", "pf_youtube": "on",
                "pf_youtube_privacy": "public", "pf_youtube_category": "Music", "pf_youtube_tags": "a, b", **more}

    def make(self, c, **more):
        self.assertEqual(self.send(c, "/post/new", **self.form(**more)).status_code, 302)

    def sql(self, c, text):
        con = sqlite3.connect(c.folder / "app.db")
        with con:
            rows = con.execute(text).fetchall()
        con.close()
        return rows

    def go(self, c=None, post=1, **data):
        c = c or self.ada
        r = self.send(c, f"/post/{post}/youtube", follow=True, **data)
        self.wait()
        return r.text

    def wait(self):
        end = time.monotonic() + 20
        while posting._running:
            self.assertLess(time.monotonic(), end, "posting never ended")
            time.sleep(.01)

    def status(self, c=None, post=1):
        return (c or self.ada).get(f"/post/{post}/youtube/state").get_json()["status"]

    def test_posts_once_as_private(self):
        self.send(self.ada, "/post/1/edit", **self.form(pf_youtube_privacy=""))
        page = self.ada.get("/post/1").text
        self.assertIn("Post to YouTube now", page)
        self.assertNotIn("simulated", page)
        self.assertEqual(self.tube.log, [], "nothing is sent before the button is pressed")
        self.go()
        self.assertEqual(self.status(), "done")
        self.assertEqual(len(self.tube.videos), 1)
        video = self.tube.videos[0]
        self.assertEqual(video["data"], CLIP)
        self.assertEqual(video["about"], {
            "snippet": {"title": "My clip", "description": "Hi", "tags": ["a", "b"], "categoryId": "10"},
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}})   # nothing is public by accident
        page = self.ada.get("/post/1").text
        self.assertIn("watch?v=video0", page)
        self.assertNotIn("Post to YouTube now", page)
        self.assertIn("already", self.go())
        self.assertIn("already", self.go(again="1"))
        self.assertEqual(len(self.tube.uploads), 1)
        self.assertIn("to YouTube as private", self.ada.get("/activity").text)

    def test_every_lost_connection_still_gives_one_video(self):
        # Post 1 takes 4 requests. Lose each of them, before and after YouTube got it.
        for post, (n, kind) in enumerate([(n, k) for n in range(4) for k in ("lost before", "lost after")], 2):
            with self.subTest(request=n, kind=kind):
                self.make(self.ada)
                before = len(self.tube.videos)
                self.tube.trouble = {len(self.tube.log) + n: kind}
                self.go(post=post)
                self.assertEqual(self.status(post=post), "done")
                self.assertEqual(len(self.tube.videos), before + 1)
                self.assertEqual(self.tube.videos[-1]["data"], CLIP)

    def test_long_break_then_try_again(self):
        self.tube.trouble = {n: "lost before" for n in range(2, 50)}
        self.go()
        self.assertEqual(self.status(), "stopped")
        self.assertIn("Try again", self.ada.get("/post/1").text)
        self.tube.trouble = {}
        self.go()
        self.assertEqual(self.status(), "done")
        self.assertEqual((len(self.tube.uploads), self.tube.videos[0]["data"]), (1, CLIP), "it went on, not over")

    def test_the_answer_to_the_last_piece_is_lost(self):
        self.tube.trouble = {3: "lost after", **{n: "lost before" for n in range(4, 50)}}
        self.go()
        self.assertEqual((self.status(), len(self.tube.videos)), ("stopped", 1))
        self.tube.trouble = {}
        # Changed in the meantime: the video that is there already still counts.
        self.send(self.ada, "/post/1/edit", **self.form(title="Other title"))
        self.go()
        self.assertEqual((self.status(), len(self.tube.videos)), ("done", 1))

    def test_changed_after_it_stopped(self):
        self.tube.trouble = {n: "lost before" for n in range(2, 50)}
        self.go()
        self.send(self.ada, "/post/1/edit", **self.form(title="Better title"))
        self.tube.trouble = {}
        self.go()
        self.assertEqual([v["about"]["snippet"]["title"] for v in self.tube.videos], ["Better title"])

    def test_not_sure_never_posts_by_itself(self):
        self.tube.trouble = {3: "lost after", 4: (404, {})}
        self.go()
        self.assertEqual(self.status(), "unsure")
        self.assertIn("YouTube Studio", self.ada.get("/post/1").text)
        self.assertIn("already", self.go())   # only after the extra yes
        self.assertEqual(len(self.tube.uploads), 1)
        self.go(again="1")
        self.assertEqual((self.status(), len(self.tube.videos)), ("done", 2))

    def test_website_restarts_halfway(self):
        with mock.patch.object(posting, "_send"):   # as if the website stopped right after the button
            self.go()
        self.sql(self.ada, "UPDATE youtube_posts SET sent = 5")
        self.assertIn("can&#39;t be changed now", self.send(self.ada, "/post/1/edit", follow=True, **self.form()).text)
        self.wait()
        self.app = create_app(self.inst, profiles=True, google_dir=self.private)
        self.status()   # an open page asks, and that is enough to go on
        self.wait()
        self.assertEqual((self.status(), len(self.tube.videos)), ("done", 1))

    def test_refusals_are_clear(self):
        for status, reason, say in ((403, "quotaExceeded", "daily limit"), (400, "uploadLimitExceeded", "as many videos"),
                                    (400, "somethingNew", "somethingNew")):
            self.tube.trouble = {len(self.tube.log): (status, {"error": {"errors": [{"reason": reason}]}})}
            self.go()
            self.assertIn(say, self.ada.get("/post/1").text)
        self.tube.trouble = {len(self.tube.log) + 1: (401, {})}   # the one-hour permission ran out
        self.go()
        self.assertEqual((self.status(), len(self.tube.videos)), ("done", 1))

    def test_ended_connection(self):
        self.google = lambda *a, **k: (400, {"error": "invalid_grant"})
        self.go()
        page = self.ada.get("/post/1").text
        self.assertIn("Google ended the connection", page)
        self.assertIn("Connect it in Settings", page)
        self.assertEqual(self.tube.log, [])

    def test_checked_before_sending(self):
        for say, more in (("at most 100", {"title": "x" * 101}), ("&lt; or &gt;", {"caption": "a <b>"}),
                          ("too long", {"caption": "æ" * 2501}), ("tick YouTube", {"pf_youtube": ""})):
            self.make(self.ada, **more)
            self.assertIn(say, self.go(post=self.sql(self.ada, "SELECT MAX(id) FROM posts")[0][0]))
        self.sql(self.ada, "UPDATE assets SET rights = 'dont'")
        self.assertIn("marked", self.go())
        self.sql(self.ada, "UPDATE assets SET rights = 'unchecked'")
        self.sql(self.ada, "UPDATE versions SET width = NULL")
        self.assertIn("not a video", self.go())
        self.assertEqual(self.tube.log, [])

    def test_others_and_secrets(self):
        bo = self.person("Bo", connected=False)
        self.assertIn("not connected yet", bo.get("/post/1").text)
        self.assertIn("Connect YouTube in Settings first", self.go(bo))
        self.make(self.ada)
        self.assertEqual(self.send(bo, "/post/2/youtube").status_code, 404)
        self.assertEqual(bo.get("/post/2/youtube/state").status_code, 404)
        self.tube.trouble = {n: "lost before" for n in range(2, 50)}
        self.go()
        self.assertNotIn(b"googleapis.com/upload", (self.ada.folder / "app.db").read_bytes())
        self.assertEqual(bo.get("/post/1/youtube/state").status_code, 404)

    def test_the_real_request(self):
        seen = []

        class Server(http.server.BaseHTTPRequestHandler):
            def do_PUT(self):
                seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"])),
                             self.headers["Content-Range"], self.headers["Authorization"]))
                code = int(self.path[1:])
                self.send_response(code)
                self.send_header("Range", "bytes=0-4")
                if code == 302:
                    self.send_header("Location", "/200")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Server)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        real, base = REAL_REQUEST, f"http://127.0.0.1:{server.server_port}/"
        for code in (308, 302, 200, 404):
            status, headers, answer = real("PUT", base + str(code), "tok", b"hello", {"Content-Range": "bytes 0-4/9"})
            self.assertEqual((status, headers.get("Range"), answer), (code, "bytes=0-4", {}))
        self.assertEqual(len(seen), 4, "a redirect is not followed")
        self.assertEqual(seen[0], ("/308", b"hello", "bytes 0-4/9", "Bearer tok"))
        with self.assertRaises(posting._Lost):
            real("PUT", "http://127.0.0.1:1/", "tok", b"", {})


REAL_REQUEST = posting._request

if __name__ == "__main__":
    unittest.main()
