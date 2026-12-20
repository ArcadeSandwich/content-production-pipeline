"""X6: a send that was told to stop never writes again; the end of an upload; and the guards that stayed green."""
import http.server
import json
import logging
import sqlite3
import threading
import time
import urllib.parse
from unittest import mock

from crosspost import platforms
from crosspost.platforms import Lost, Platform, Problem, pretend, youtube
from .helpers import BASE, Base
from .real_helpers import REFRESH, PretendGoogle, RealBase


class Stuck(pretend.Pretend):
    """A pretend platform whose piece takes "300 seconds" and ignores being told to stop."""
    id, label = "stuck-pretend", "Stuck (pretend)"
    started, release, wrote = threading.Event(), threading.Event(), []

    def send(self, job):
        job.save(address="a", sent=1)
        Stuck.started.set()
        Stuck.release.wait(20)
        try:
            job.save(sent=5)               # a late write of a send that was told to stop
            job.progress(50)
            Stuck.wrote.append("wrote")
        except Exception:
            Stuck.wrote.append("stopped")
            raise
        return "https://pretend.invalid/OLD"


class GenerationEnded(Base):
    def setUp(self):
        Stuck.started, Stuck.release, Stuck.wrote = threading.Event(), threading.Event(), []
        platforms.register(Stuck)
        self.addCleanup(platforms.unregister, Stuck)
        super().setUp()
        self.engine.STOP_WAIT = 0.3
        self.addCleanup(Stuck.release.set)

    def test_a_send_that_was_told_to_stop_never_writes_again(self):        # X6.1
        self.ready(platforms=("stuck-pretend",))
        first = self.engine.post_draft()
        self.assertTrue(Stuck.started.wait(5))
        left, maybe = self.engine.delete_everything()
        self.assertIn("an upload that is still stopping", left)             # it could not be waited for ...
        self.ready(platforms=("youtube-pretend",))                          # ... and a new post is made
        second = self.engine.post_draft()
        self.settle_one(second)
        Stuck.release.set()                                                 # the old send wakes up and tries to write
        self.assertTrue(self.wait_for(lambda: Stuck.wrote))
        time.sleep(0.2)
        self.assertEqual(Stuck.wrote, ["stopped"])                          # it was refused at the one place
        self.assertGreater(second, first)                                   # numbers are never used again
        shown = self.engine.post(second)["platforms"]
        self.assertEqual([(p["id"], p["state"]) for p in shown], [("youtube-pretend", "done")])
        self.assertNotIn("OLD", shown[0]["link"])
        self.assertEqual(len(self.engine.history()), 1)

    def settle_one(self, post_id):
        self.assertTrue(self.wait_for(lambda: self.engine.post(post_id)["platforms"][0]["state"] == "done"))

    def test_post_numbers_are_never_used_again(self):                      # X6.1
        self.ready(platforms=("youtube-pretend",))
        a = self.engine.post_draft()
        self.settle()
        self.engine.delete_everything()
        self.ready(platforms=("youtube-pretend",))
        b = self.engine.post_draft()
        self.settle()
        self.assertEqual((a, b), (1, 2))
        self.engine.delete_everything()
        self.start()                                                        # even after the program was started again
        self.ready(platforms=("youtube-pretend",))
        self.assertEqual(self.engine.post_draft(), 3)


class RealDelete(RealBase):
    def test_cutting_the_connection_ends_a_waiting_piece(self):            # X6.1
        class Silent(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(20)
            log_message = lambda *a: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Silent)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        result = []
        def ask():
            try:
                youtube.google.__wrapped__ if False else None
                self._real_google("GET", f"http://127.0.0.1:{server.server_port}/", token="t")
            except Lost:
                result.append("lost")
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        time.sleep(0.5)
        started = time.time()
        youtube.cut_connections()
        t.join(5)
        self.assertEqual(result, ["lost"])
        self.assertLess(time.time() - started, 3)

    def test_delete_while_the_last_piece_is_on_its_way_says_so(self):      # X6.1
        self.engine.STOP_WAIT = 0.3
        gate, reached = threading.Event(), threading.Event()
        original = self.google.answer
        last = len(self.original.read_bytes()) // 20000
        count = []
        def answer(method, url, data, headers):
            if method == "PUT" and not headers["Content-Range"].startswith("bytes */"):
                count.append(1)
                if len(count) == last + 1:
                    reached.set()
                    gate.wait(10)
            return original(method, url, data, headers)
        self.google.answer = answer
        self.addCleanup(gate.set)
        self.post_now()
        self.assertTrue(reached.wait(10))
        left, maybe = self.engine.delete_everything()
        self.assertTrue(maybe)
        gate.set()
        time.sleep(0.3)
        self.assertEqual(self.engine.history(), [])                         # the late answer wrote nothing

    def test_the_page_gets_one_sentence_about_it(self):                    # X6.1
        with mock.patch.object(type(self.engine), "delete_everything", lambda self: ([], True)):
            r = self.post("/delete-everything", {"sure": "1"})
        self.assertIn("maybe_posted=1", r.headers["Location"])


class AfterTheLastPiece(RealBase):
    def last_piece_lost_then(self, after):
        """The last piece arrives, its answer is lost, and everything after that is what `after` says."""
        original = self.google.answer
        state = {"end": False}
        def answer(method, url, data, headers):
            if state["end"] and method == "PUT":
                return after(method, url, data, headers)
            status, h, a = original(method, url, data, headers)
            if status == 200 and method == "PUT" and a.get("id"):
                state["end"] = True
                raise Lost("answer lost")
            return status, h, a
        self.google.answer = answer
        return state

    def unsure(self):
        post_id = self.post_now()
        self.settle()
        row = self.engine.store.send(post_id, "youtube")
        self.assertEqual(row["state"], "unsure")
        self.assertTrue(row["address"])
        self.assertEqual(len(self.google.videos), 1)
        self.assertFalse(self.engine.again(post_id, "youtube"))

    def test_the_internet_stays_away(self):                                # X6.2
        def away(*a):
            raise Lost("away")
        self.last_piece_lost_then(away)
        self.unsure()

    def test_google_ended_the_connection(self):                            # X6.2
        state = self.last_piece_lost_then(lambda *a: (200, {}, {}))
        original = self.google.token_ok
        class Flip:
            pass
        self.google.token_ok = False                                       # from the first refresh after the end
        # the first token request (before sending) must still work: make it work until the end is reached
        calls = self.google.__class__.__call__
        def call(this, method, url, token=None, data=None, headers=None, form=None):
            this.token_ok = not state["end"]
            return calls(this, method, url, token, data, headers, form)
        with mock.patch.object(PretendGoogle, "__call__", call):
            self.unsure()

    def test_401_twice(self):                                              # X6.2
        self.last_piece_lost_then(lambda *a: (401, {}, {}))
        self.unsure()

    def test_something_breaks_inside(self):                                # X6.2
        def broken(*a):
            raise RuntimeError("private text")
        self.last_piece_lost_then(broken)
        self.unsure()

    def test_only_a_clear_yes_gives_anything_else(self):                   # X6.2
        orig = self.google.answer
        self.last_piece_lost_then(lambda method, url, data, headers: orig(method, url, data, headers))
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})

    def test_a_damaged_saved_address_at_the_very_end_is_not_started_over(self):   # X6.6
        self.engine.stopping.set()
        self.ready(platforms=("youtube",))
        post_id = self.engine.post_draft()
        self.engine.store.update_send(post_id, "youtube", address="damaged", sent=1000, extra=json.dumps({"finishing": True}))
        self.engine.stopping.clear()
        self.start()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "unsure"})
        self.assertEqual([r for r in self.google.log if r[0] == "POST" and "upload" in r[1]], [])

    def test_a_damaged_saved_address_before_the_end_starts_over_once(self):     # X6.6
        self.engine.stopping.set()
        self.ready(platforms=("youtube",))
        post_id = self.engine.post_draft()
        self.engine.store.update_send(post_id, "youtube", address="damaged", sent=1000)
        self.engine.stopping.clear()
        self.start()
        self.settle()
        self.assertEqual((self.states(post_id), len(self.google.videos)), ({"youtube": "done"}, 1))


class AddressNotKnown(RealBase):
    def test_404_without_an_end_is_counted_like_a_lost_connection(self):   # X6.3
        orig = self.google.answer
        def unknown(method, url, data, headers):
            if method == "PUT":
                return 404, {}, {}
            return orig(method, url, data, headers)
        self.google.answer = unknown
        post_id = self.post_now()
        self.settle()
        starts = [r for r in self.google.log if r[0] == "POST" and "upload" in r[1]]
        self.assertLessEqual(len(starts), 9)                                # the same limit as a lost connection
        self.assertEqual(self.states(post_id), {"youtube": "stopped"})

    def test_a_first_piece_accepted_by_every_new_address_does_not_start_the_count_again(self):   # X8.5
        orig = self.google.answer
        def second_piece_unknown(method, url, data, headers):
            up = self.google.uploads.get(url)
            if method == "PUT" and up is not None and len(up["data"]) >= youtube.PIECE:
                return 404, {}, {}                                          # the first piece was taken, the next not
            return orig(method, url, data, headers)
        self.google.answer = second_piece_unknown
        post_id = self.post_now()
        self.assertTrue(self.wait_for(lambda: self.states(post_id) == {"youtube": "stopped"}, 20))
        starts = [r for r in self.google.log if r[0] == "POST" and "upload" in r[1]]
        self.assertLessEqual(len(starts), 9)                                # it ends, it does not go on for ever


class Disconnecting(RealBase):
    def test_a_connection_that_cannot_be_opened_is_not_told_to_google(self):    # X6.4
        (self.home / "connection.json").write_bytes(b"damaged")
        r = self.post("/connection/youtube/end")
        self.assertEqual(self.engine.notice()["kind"], "not_told")
        self.assertFalse((self.home / "connection.json").exists())
        self.assertEqual(self.google.revoked, [])

    def test_without_a_connection_there_is_nothing_to_tell(self):
        (self.home / "connection.json").unlink()
        self.assertEqual(self.post("/connection/youtube/end").headers["Location"], "/settings")

    def test_no_internet_on_the_way_back_is_a_sentence(self):              # X6.5
        r = self.post("/connection/youtube/start")
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.headers["Location"]).query))["state"]
        original = self.google.__class__.__call__
        def away(this, method, url, *a, **k):
            if url == youtube.TOKEN_URL:
                raise Lost("away")
            return original(this, method, url, *a, **k)
        with mock.patch.object(PretendGoogle, "__call__", away):
            r = self.get("/connection/youtube/back?state=" + state + "&code=c")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["Location"], "/settings")
        self.assertIn("internet", self.engine.notice()["text"])


class Guards(RealBase):
    connected = False

    def start_sign_in(self):
        r = self.post("/connection/youtube/start")
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.headers["Location"]).query))["state"]

    def test_the_token_never_follows_a_redirect(self):                     # X6.6
        got = []
        class B(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                got.append(self.headers.get("Authorization"))
                self.send_response(200); self.end_headers()
            log_message = lambda *a: None
        b = http.server.HTTPServer(("127.0.0.1", 0), B)
        threading.Thread(target=b.serve_forever, daemon=True).start()
        self.addCleanup(b.shutdown)
        class A(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{b.server_port}/x")
                self.end_headers()
            log_message = lambda *a: None
        a = http.server.HTTPServer(("127.0.0.1", 0), A)
        threading.Thread(target=a.serve_forever, daemon=True).start()
        self.addCleanup(a.shutdown)
        status, _, _ = self._real_google("GET", f"http://127.0.0.1:{a.server_port}/", token="secret-token")
        self.assertEqual(status, 302)
        self.assertEqual(got, [])                                           # the second address never heard of it

    def test_the_upload_address_must_be_a_google_address(self):            # X6.6
        for bad in ("https://evil.example/up", "http://www.googleapis.com/up", "https://evilgoogleapis.com/up",
                    "https://www.googleapis.com.evil.test/up", "https://googleapis.com/up", ""):
            self.google.log.clear()
            self.google.uploads.clear()
            orig = self.google.answer
            def wrong(method, url, data, headers, bad=bad, orig=orig):
                if method == "POST":
                    return 200, {"Location": bad}, {}
                return orig(method, url, data, headers)
            self.google.answer = wrong
            self.upload()
            self.fill(platforms=("youtube",))
            (self.home / "connection.json").exists() or youtube._save(self.home, {
                "channel_id": "UC1", "channel": "c", "refresh_token": REFRESH, "ended": False})
            post_id = self.engine.post_draft()
            self.settle()
            self.assertEqual([r for r in self.google.log if r[0] == "PUT" and "googleapis" not in r[1]
                              or r[1] == bad and bad], [], bad)
            self.assertEqual([r for r in self.google.log if r[0] == "PUT"], [], bad)
            self.assertEqual(self.states(post_id), {"youtube": "stopped"}, bad)
            self.google.answer = orig

    def test_a_sign_in_value_of_another_platform_is_not_accepted(self):    # X6.6
        called = []
        class Other(Platform):
            id, label, pretend = "other-real", "Other", False
            def connect_back(self, connect, started, args):
                called.append(1)
                return "x"
        platforms.register(Other)
        self.addCleanup(platforms.unregister, Other)
        state = self.start_sign_in()
        r = self.get("/connection/other-real/back?state=" + state + "&code=c")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(called, [])
        self.assertEqual(self.google.forms, [])

    def test_half_of_the_permissions_is_not_enough(self):                  # X6.6
        original = self.google.__class__.__call__
        def half(this, method, url, *a, **k):
            status, h, ans = original(this, method, url, *a, **k)
            if "scope" in ans:
                ans["scope"] = youtube.SCOPES[0]
            return status, h, ans
        state = self.start_sign_in()
        with mock.patch.object(PretendGoogle, "__call__", half):
            r = self.get("/connection/youtube/back?state=" + state + "&code=c")
        self.assertIn("both boxes", self.engine.notice()["text"])
        self.assertFalse(self.engine.info()[0]["connection"]["connected"])
        self.assertFalse((self.home / "connection.json").exists())

    def test_no_saved_connection_data_in_any_log(self):                    # X6.6
        records = []
        class Grab(logging.Handler):
            def emit(self, r):
                records.append(r.getMessage() + str(r.exc_info))
        root, h, old = logging.getLogger(), Grab(level=1), logging.getLogger().level
        root.addHandler(h)
        root.setLevel(1)
        self.addCleanup(root.removeHandler, h)
        self.addCleanup(root.setLevel, old)
        original = PretendGoogle.__call__
        def refuse(this, method, url, *a, **k):   # Google refuses the first code
            form = k.get("form") or {}
            if form.get("grant_type") == "authorization_code" and not this.forms:
                this.forms.append(form)
                return 400, {}, {"error": "invalid_grant"}
            return original(this, method, url, *a, **k)
        with mock.patch.object(PretendGoogle, "__call__", refuse):
            self.get("/connection/youtube/back?state=" + self.start_sign_in() + "&code=bad")
        state = self.start_sign_in()
        self.get("/connection/youtube/back?state=" + state + "&code=c")
        self.google.trouble[2] = (401, {})
        self.google.trouble[5] = (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        post_id = self.post_now()
        self.settle()
        self.google.token_ok = False
        self.engine.again(post_id, "youtube")
        self.settle()
        (self.home / "saved-connections.key").write_bytes(b"damaged")
        youtube.saved(self.home)
        self.post("/connection/youtube/end")
        everything = "\n".join(records)
        for secret in (REFRESH, "one-hour", "My channel", "UC1", "test-secret", "googleapis.com/upload", "code=bad", "bad"):
            self.assertNotIn(secret, everything)
        self.assertTrue(records)                                            # something was logged: the check is real


class SlowGoogle(RealBase):
    """X8.2: a Google that does not answer must not hold deleting up, and a late answer saves nothing."""
    connected = False

    def slow(self, release):
        def ask(method, url, token, data, headers, form):
            release.wait(30)
            return 200, {}, {"access_token": "t", "refresh_token": REFRESH, "scope": " ".join(youtube.SCOPES),
                             "items": [{"id": "UC1", "snippet": {"title": "My channel"}}]}
        patch = mock.patch.object(youtube, "_ask", ask)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(release.set)
        real = mock.patch.object(youtube, "google", self._real_google)
        real.start()
        self.addCleanup(real.stop)

    def begin_and_come_back_in_a_thread(self):
        r = self.post("/connection/youtube/start")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.headers["Location"]).query))
        out = []
        t = threading.Thread(target=lambda: out.append(self.app.test_client().get(
            "/connection/youtube/back?" + urllib.parse.urlencode({"state": q["state"], "code": "c"}),
            base_url=BASE)), daemon=True)
        t.start()
        time.sleep(0.5)
        return t, out

    def test_a_slow_google_does_not_hold_deleting_and_a_late_answer_saves_nothing(self):   # X8.2
        release = threading.Event()
        self.slow(release)
        t, out = self.begin_and_come_back_in_a_thread()
        started = time.time()
        self.post("/delete-everything", {"sure": "1"})
        self.assertLess(time.time() - started, 5)                           # not up to 300 s
        release.set()
        t.join(10)
        self.assertFalse((self.home / "connection.json").exists())          # the late answer saved nothing
        self.assertEqual(self.engine.notice()["kind"], "problem")
        self.assertEqual(self.get("/").status_code, 200)

    def test_a_slow_disconnect_does_not_hold_deleting_up(self):            # X8.2
        youtube._save(self.home, {"channel_id": "UC1", "channel": "My channel", "refresh_token": REFRESH,
                                  "connected": "2026-12-19T00:00:00+00:00", "ended": False})
        release = threading.Event()
        self.slow(release)
        t = threading.Thread(target=lambda: self.app.test_client().post(
            "/connection/youtube/end", data={"form_key": self.key}, base_url=BASE), daemon=True)
        t.start()
        time.sleep(0.5)
        started = time.time()
        self.post("/delete-everything", {"sure": "1"})
        self.assertLess(time.time() - started, 5)
        release.set()
        t.join(10)
        self.assertFalse((self.home / "connection.json").exists())


class WaitsForPlatform(pretend.Pretend):
    """A platform whose check waits for the platform until it is told to cut the connection."""
    id, label = "waiting-pretend", "Waiting (pretend)"
    cut, inside = threading.Event(), threading.Event()

    def check(self, post, options, clip, when):
        WaitsForPlatform.inside.set()
        if not WaitsForPlatform.cut.wait(20):
            raise Problem("never cut")
        raise Problem("The connection was cut.")

    def cancel(self):
        WaitsForPlatform.cut.set()


class SlowRequestsAndDelete(Base):
    def setUp(self):
        WaitsForPlatform.cut, WaitsForPlatform.inside = threading.Event(), threading.Event()
        platforms.register(WaitsForPlatform)
        self.addCleanup(platforms.unregister, WaitsForPlatform)
        super().setUp()
        self.addCleanup(WaitsForPlatform.cut.set)

    def test_a_request_waiting_for_a_platform_does_not_hold_the_delete(self):    # X8.2
        self.ready(platforms=("waiting-pretend",))
        t = threading.Thread(target=lambda: self.post("/post", {"draft": self.draft_id()}), daemon=True)
        t.start()                                                            # holds the gate while it waits
        self.assertTrue(WaitsForPlatform.inside.wait(5))
        started = time.time()
        self.post("/delete-everything", {"sure": "1"})
        self.assertLess(time.time() - started, 5)
        t.join(5)


class LateAnswer(RealBase):
    connected = False

    def test_an_answer_that_comes_after_a_delete_saves_nothing(self):      # X8.2, the moment after the answer
        r = self.post("/connection/youtube/start")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.headers["Location"]).query))
        real_channel = youtube._channel
        def channel_then_a_delete(token):
            answer = real_channel(token)
            youtube.cut_connections()                                        # a delete began just now
            return answer
        with mock.patch.object(youtube, "_channel", channel_then_a_delete):
            self.get("/connection/youtube/back?" + urllib.parse.urlencode({"state": q["state"], "code": "c"}))
        self.assertFalse((self.home / "connection.json").exists())
        self.assertEqual(self.engine.notice()["kind"], "problem")


class WritesThatFail(Base):
    def failing(self, times=None):
        """Store.update_send fails (disk full) for every state write, `times` times or for ever."""
        real = self.engine.store.update_send
        count = {"n": 0}
        def update(post_id, platform, **values):
            if "state" in values and (times is None or count["n"] < times):
                count["n"] += 1
                raise sqlite3.OperationalError("database or disk is full")
            return real(post_id, platform, **values)
        patch = mock.patch.object(self.engine.store, "update_send", update)
        patch.start()
        self.addCleanup(patch.stop)
        return count

    def test_a_last_write_that_fails_twice_is_tried_again_until_it_works(self):   # X8.4
        self.engine.WRITE_PAUSE = 0.01
        count = self.failing(times=5)
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.assertEqual(self.wait_state(post_id, "done"), "done")
        self.assertEqual(count["n"], 5)

    def test_a_write_that_keeps_failing_never_holds_a_delete_up(self):     # X8.4
        self.engine.WRITE_PAUSE = 0.2
        count = self.failing()
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.assertTrue(self.wait_for(lambda: count["n"] >= 2))             # it is trying
        started = time.time()
        self.post("/delete-everything", {"sure": "1"})
        self.assertLess(time.time() - started, 5)
        self.assertEqual(self.engine.history(), [])
        self.assertTrue(self.wait_for(lambda: not self.engine._running))    # the send has ended, it is not waiting
        self.assertEqual(self.get("/").status_code, 200)

    def wait_state(self, post_id, state):
        self.wait_for(lambda: self.engine.post(post_id)["platforms"][0]["state"] == state)
        return self.engine.post(post_id)["platforms"][0]["state"]


class TogetherSlowGoogleAndFailingWrites(RealBase):
    def test_a_late_google_answer_and_a_failing_write_cannot_hold_the_delete_or_save(self):   # X8.2 + X8.4
        self.engine.WRITE_PAUSE = 0.2
        real = self.engine.store.update_send
        def update(post_id, platform, **values):
            if "state" in values:
                raise sqlite3.OperationalError("database or disk is full")
            return real(post_id, platform, **values)
        patch = mock.patch.object(self.engine.store, "update_send", update)
        patch.start()
        self.addCleanup(patch.stop)
        release = threading.Event()
        self.addCleanup(release.set)
        # a connection being made (waits for Google) while a send's last write keeps failing
        begin = self.post("/connection/youtube/start")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(begin.headers["Location"]).query))
        def ask(method, url, token, data, headers, form):
            if url.startswith(youtube.CHANNEL_URL.split("?")[0]) or url == youtube.TOKEN_URL and form and \
                    form.get("grant_type") == "authorization_code":
                release.wait(30)
            return 200, {}, {"access_token": "t", "refresh_token": REFRESH, "scope": " ".join(youtube.SCOPES),
                             "items": [{"id": "UC1", "snippet": {"title": "My channel"}}]}
        with mock.patch.object(youtube, "_ask", ask), mock.patch.object(youtube, "google", self._real_google):
            self.ready(platforms=("youtube",))
            self.engine.post_draft()
            back = threading.Thread(target=lambda: self.app.test_client().get(
                "/connection/youtube/back?" + urllib.parse.urlencode({"state": q["state"], "code": "c"}),
                base_url=BASE), daemon=True)
            back.start()
            time.sleep(0.5)
            started = time.time()
            self.post("/delete-everything", {"sure": "1"})
            self.assertLess(time.time() - started, 5)
            release.set()
            back.join(10)
        self.assertFalse((self.home / "connection.json").exists())
        self.assertEqual(self.engine.history(), [])
        self.assertTrue(self.wait_for(lambda: not self.engine._running))


class ConnectionBeingMade(RealBase):
    def test_nothing_goes_out_over_a_connection_that_was_being_made_when_a_delete_began(self):   # X8.6
        import http.client
        got = []
        class Listener(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            log_message = lambda *a: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Listener)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        real_connect = http.client.HTTPConnection.connect
        def connect_then_cut(conn):
            real_connect(conn)
            youtube.cut_connections()                                        # the delete began as the connection opened
        url = f"http://127.0.0.1:{server.server_port}/upload"
        with mock.patch.object(http.client.HTTPConnection, "connect", connect_then_cut):
            with self.assertRaises(Lost):
                self._real_google("POST", url, token="t", data=b"x" * 100)
        time.sleep(0.2)
        self.assertEqual(got, [])                                           # not one byte reached the other side
        status, _, _ = self._real_google("POST", url, token="t", data=b"x")  # and the next request is fine
        self.assertEqual(status, 200)
