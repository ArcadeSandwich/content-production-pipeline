"""Posting on a schedule, the online clocks, and looking after posts when nobody has a page open."""
import io
import json
import sqlite3
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from prototype3_1 import clock, db, posting, youtube
from prototype3_1.tests import test_posting
from prototype3_1.tests.test_posting import CLIP


class Schedule(unittest.TestCase):
    # The same pretend YouTube and helpers as the other posting tests, without running those again.
    for name in ("send", "person", "form", "make", "sql", "go", "wait", "status"):
        locals()[name] = getattr(test_posting.Posting, name)
    del name

    def setUp(self):
        self.real = time.time()          # what the online clocks say
        patch = mock.patch.object(clock, "now", lambda max_age=0: self.clocks())
        patch.start()
        self.addCleanup(patch.stop)
        test_posting.Posting.setUp(self)
        self.video = {"uploadStatus": "processed", "privacyStatus": "private"}
        token = self.google
        self.google = lambda url, form=None, token_=None, **k: (
            self.videos() if url.startswith(youtube.VIDEO_URL) else token(url, form))

    def clocks(self):
        if self.real is None:
            raise clock.NoClock
        return self.real

    def videos(self):
        return 200, {"items": [{"status": self.video}] if self.video else []}

    def plan(self, minutes=120, **more):
        """A post with a publish time. Returns its number and that time."""
        at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).replace(second=0, microsecond=0)
        self.make(self.ada, publish_at=at.astimezone(ZoneInfo("Europe/Oslo")).strftime("%Y-%m-%dT%H:%M"), **more)
        return self.sql(self.ada, "SELECT MAX(id) FROM posts")[0][0], at

    def look(self):
        posting.look_after(self.app)
        self.wait()

    def post_row(self, post):
        return self.sql(self.ada, f"SELECT status, publish_at FROM posts WHERE id = {post}")[0]

    def move(self, post, minutes):
        """Pretend the publish time was this many minutes ago."""
        at = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        self.sql(self.ada, f"UPDATE youtube_posts SET publish_at = '{at}', checked = NULL WHERE post_id = {post}")
        return at

    def bell(self):
        return self.ada.get("/notifications").text

    def test_schedule_and_goes_out(self):
        post, at = self.plan()
        page = self.ada.get(f"/post/{post}").text
        self.assertIn("Schedule on YouTube", page)
        self.assertIn("Post to YouTube now", page)
        self.go(post=post, when="schedule")
        status = self.tube.videos[0]["about"]["status"]   # private until then, whatever Privacy says
        self.assertEqual(status, {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                                  "publishAt": at.strftime("%Y-%m-%dT%H:%M:%SZ")})
        self.assertEqual(self.post_row(post), ("scheduled", at.isoformat(timespec="seconds")))
        page = self.ada.get(f"/post/{post}").text
        self.assertIn("YouTube makes it public on", page)
        self.assertNotIn("Post to YouTube now", page)
        self.assertIn("already", self.go(post=post, when="schedule"))
        self.assertIn("in YouTube Studio", self.send(self.ada, f"/post/{post}/edit", follow=True, **self.form()).text)
        self.assertIn("My clip", self.ada.get("/").text)
        for url in ("/posts", "/posts?view=calendar", "/posts?status=scheduled"):
            self.assertIn("s-scheduled", self.ada.get(url).text)
        # Before its time nobody is asked. After it, YouTube is, and the person hears about it.
        with mock.patch.object(posting, "look_at_youtube", side_effect=AssertionError):
            self.look()
        self.move(post, 2)
        self.video = {"uploadStatus": "processed", "privacyStatus": "public"}
        self.look()
        self.assertEqual(self.post_row(post)[0], "published")
        self.assertIn("is public on YouTube now", self.bell())
        self.assertIn("a public video", self.ada.get(f"/post/{post}").text)
        self.assertEqual(len(self.tube.videos), 1)

    def test_not_out_yet(self):
        post, _ = self.plan()
        self.go(post=post, when="schedule")
        at = self.move(post, 2)
        self.video["publishAt"] = at.replace("+00:00", "Z")
        self.look()
        self.assertEqual(self.post_row(post)[0], "scheduled")
        with mock.patch.object(posting, "look_at_youtube", side_effect=AssertionError):
            self.look()   # not again within five minutes
        at = self.move(post, 90)
        self.video["publishAt"] = at.replace("+00:00", "Z")
        self.look()
        self.assertIn("has not made the video public yet", self.ada.get(f"/post/{post}").text)
        self.google = lambda *a, **k: (400, {"error": "invalid_grant"})   # the 7 days are over
        self.move(post, 90)
        self.look()
        self.assertIn("Could not see whether it went out", self.ada.get(f"/post/{post}").text)
        self.assertEqual(self.post_row(post)[0], "scheduled")

    def test_changed_on_youtube(self):
        post, at = self.plan()
        self.go(post=post, when="schedule")
        later = at + timedelta(days=1)
        self.video["publishAt"] = later.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.send(self.ada, f"/post/{post}/youtube/check")
        self.assertEqual(self.post_row(post), ("scheduled", later.isoformat(timespec="seconds")))
        del self.video["publishAt"]
        page = self.send(self.ada, f"/post/{post}/youtube/check", follow=True).text
        self.assertIn("schedule was taken off", page)
        self.assertEqual(self.post_row(post)[0], "published")

    def test_removed_or_refused_by_youtube(self):
        for video, say in ((None, "no longer on YouTube"),
                           ({"uploadStatus": "rejected", "rejectionReason": "duplicate"}, "did not accept the video (duplicate)")):
            post, _ = self.plan()
            self.go(post=post, when="schedule")
            before, self.video = len(self.tube.videos), video
            page = self.send(self.ada, f"/post/{post}/youtube/check", follow=True).text
            self.assertIn(say, page)
            self.assertEqual(self.post_row(post)[0], "draft")
            self.assertIn("is not on YouTube", self.bell())
            self.go(post=post, when="schedule")   # and it can be sent again
            self.assertEqual((self.status(post=post), len(self.tube.videos)), ("done", before + 1))

    def test_the_online_clock_decides(self):
        post, at = self.plan(minutes=120)
        self.real = at.timestamp() - 300   # this computer thinks there are two hours left; there are five minutes
        self.assertIn("at least 10 minutes", self.go(post=post, when="schedule"))
        self.real = None
        self.assertIn("clocks on the internet can&#39;t be reached", self.go(post=post, when="schedule"))
        self.assertEqual(self.tube.log, [])
        self.go(post=post, when="now")     # posting now needs no clock
        self.assertEqual(self.status(post=post), "done")
        self.assertEqual(self.tube.videos[0]["about"]["status"]["privacyStatus"], "public")

    def test_too_late_while_sending(self):
        post, at = self.plan()
        answer, tube = self.tube.answer, self.tube

        def slow(method, url, data, headers):
            if method == "PUT":
                self.real = at.timestamp() - 30   # it took nearly two hours
            return answer(method, url, data, headers)
        with mock.patch.object(tube, "answer", slow):
            self.go(post=post, when="schedule")
        self.assertEqual((self.status(post=post), tube.videos), ("stopped", []))
        self.assertIn("Choose a new time", self.ada.get(f"/post/{post}").text)
        self.assertIn("was not posted to YouTube", self.bell())
        self.look()                        # this one is not tried again by itself
        self.assertEqual(tube.videos, [])

    def test_goes_on_by_itself(self):
        post, _ = self.plan()
        self.tube.trouble = {n: "lost before" for n in range(2, 60)}
        self.go(post=post, when="schedule")
        self.assertIn("keeps trying by itself", self.ada.get(f"/post/{post}").text)
        self.assertIn("The website keeps trying", self.ada.get("/").text)
        self.tube.trouble = {}
        self.look()
        self.assertEqual((self.status(post=post), len(self.tube.uploads), self.tube.videos[0]["data"]), ("done", 1, CLIP))

    def test_changing_the_post_stops_trying(self):
        post, at = self.plan()
        self.tube.trouble = {n: "lost before" for n in range(2, 60)}
        self.go(post=post, when="schedule")
        self.tube.trouble = {}
        self.send(self.ada, f"/post/{post}/edit", **self.form(title="Wait"))
        self.look()
        self.assertEqual((self.status(post=post), self.tube.videos), ("stopped", []))

    def test_post_now_is_never_sent_later_by_itself(self):
        self.tube.trouble = {n: "lost before" for n in range(2, 60)}
        self.go()
        self.tube.trouble = {}
        self.look()
        self.assertEqual((self.status(), self.tube.videos), ("stopped", []))

    def test_cut_off_by_a_restart(self):
        post, _ = self.plan()
        with mock.patch.object(posting, "_send"):   # as if the website stopped right after the button
            self.go(post=post, when="schedule")
        self.look()                                 # no page is open
        self.assertEqual((self.status(post=post), len(self.tube.videos)), ("done", 1))

    def test_odd_input(self):
        for url, data in (("/post/new", self.form(publish_at="tomorrow")), ("/post/new", self.form(publish_at="0001-01-01T00:00")),
                          ("/post/1/edit", self.form(publish_at="9999-12-31T23:59")), ("/post/new", self.form(version_id="99")),
                          ("/post/new", {}), ("/post/1/edit", self.form(version_id="99")),
                          ("/post/1/youtube", {"when": "schedule"}), ("/post/1/youtube/check", {})):
            self.assertEqual(self.send(self.ada, url, follow=True, **data).status_code, 200, (url, data))
        self.assertEqual(self.sql(self.ada, "SELECT COUNT(*) FROM posts"), [(1,)])
        for month in ("0001-01", "9999-12", "2026-13", "x"):
            self.assertEqual(self.ada.get("/posts?view=calendar&m=" + month).status_code, 200)
        self.assertEqual(self.ada.get("/posts?client=99").status_code, 200)
        self.assertEqual(self.send(self.ada, "/library/upload", client_id="99", file=(io.BytesIO(b"x"), "a.mp4")).status_code, 404)
        for name in ("a.mp4:x", "a.m?4", "a. "):
            self.assertEqual(self.send(self.ada, "/library/upload", client_id="1", follow=True,
                                       file=(io.BytesIO(name.encode()), name)).status_code, 200)
            new = self.sql(self.ada, "SELECT MAX(id) FROM versions")[0][0]
            self.assertEqual(self.ada.get(f"/media/{new}").data, name.encode())
        before = self.sql(self.ada, "SELECT COUNT(*) FROM versions")
        self.assertIn("is empty", self.send(self.ada, "/library/upload", client_id="1", follow=True,
                                            file=(io.BytesIO(b""), "nothing.mp4")).text)
        self.assertEqual(self.sql(self.ada, "SELECT COUNT(*) FROM versions"), before)

    def test_pages(self):
        for url in ("/", "/post/1", "/post/1/edit", "/post/new", "/posts", "/asset/1", "/settings", "/team"):
            page = self.ada.get(url).text
            self.assertNotRegex(page, r"the artist\b", url)
            self.assertNotIn("approval", page, url)
            self.assertNotIn("3.1<", page, url)
        self.send(self.ada, "/asset/1", action="archive")
        self.assertNotIn("clip", self.ada.get("/library?tab=vertical").text.split("<main")[1].split("data-pieces")[-1])
        with mock.patch.object(clock, "check", lambda max_age=0: (time.time() + 60, 5)):
            self.assertIn("60 seconds behind", self.send(self.ada, "/clock/check", follow=True).text)
        with mock.patch.object(clock, "check", side_effect=clock.NoClock):
            self.assertIn("can&#39;t be reached", self.send(self.ada, "/clock/check", follow=True).text)

    def test_older_database(self):
        path = self.inst / "old.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE youtube_posts (post_id INTEGER PRIMARY KEY, status TEXT, video_id TEXT, updated TEXT)")
        con.execute("INSERT INTO youtube_posts VALUES (2, 'done', 'abc', 'x')")
        con.commit()
        con.close()
        db.init_db(path)
        db.init_db(path)
        con = sqlite3.connect(path)
        self.assertEqual(con.execute("SELECT video_id, publish_at, later, watch FROM youtube_posts").fetchall(),
                         [("abc", None, 0, 0)])
        con.close()


class Clocks(unittest.TestCase):
    def ask(self, *off):
        """The online clocks are this many seconds away from a fixed moment."""
        with mock.patch.object(clock, "_last", None), \
                mock.patch.object(clock, "_ask_all", lambda: [1_000_000 + o for o in off]):
            real, agreed = clock.check()
        return round(real - 1_000_000), agreed

    def test_most_must_agree(self):
        self.assertEqual(self.ask(0, 0.2, 1, 0.1, 1.2), (0, 5))
        self.assertEqual(self.ask(0, 0.1, 9000), (0, 2))
        self.assertEqual(self.ask(-5000, 0, 0.1, 0.2, 7000), (0, 3))
        for bad in ((), (0,), (0, 9000), (0, 0.1, 9000, 9000.1), (0, 100, 200)):
            with self.assertRaises(clock.NoClock, msg=bad):
                self.ask(*bad)

    def test_bad_answers_are_left_out(self):
        good = bytearray(48)
        good[0], good[1] = 0x24, 2
        good[40:44] = (clock.SINCE_1900 + 1_000_000).to_bytes(4, "big")

        def answer(data):
            s = mock.MagicMock()
            s.__enter__.return_value.recv.return_value = bytes(data)
            with mock.patch.object(clock.socket, "socket", return_value=s):
                return clock._time_server("test")[1]
        self.assertAlmostEqual(answer(good), 1_000_000, delta=1)
        for place, value in ((0, 0xE4), (0, 0x23), (1, 0), (1, 16)):   # not set right, not a server, "go away", lost
            bad = bytearray(good)
            bad[place] = value
            with self.assertRaises(ValueError):
                answer(bad)
        with self.assertRaises(ValueError):
            answer(good[:20])


if __name__ == "__main__":
    unittest.main()
