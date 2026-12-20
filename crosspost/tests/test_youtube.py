"""D1-D6 and the real upload (C2, C3), with a pretend Google. No test contacts Google."""
import hashlib
import json
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

from crosspost import clock, platforms
from crosspost.platforms import schedule, youtube
from .helpers import BASE, Base
from .real_helpers import KEY, REFRESH, RealBase


def later(hours=2):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")


class Connecting(RealBase):
    connected = False

    def begin(self):
        r = self.post("/connection/youtube/start")
        self.assertEqual(r.status_code, 303)
        return urllib.parse.urlsplit(r.headers["Location"])

    def test_not_set_up_says_so_and_the_rest_works(self):                  # D1
        (self.home / "google-client.json").unlink()
        r = self.post("/connection/youtube/start")
        self.assertEqual(r.headers["Location"], "/settings")
        note = self.engine.notice()
        self.assertEqual(note["kind"], "problem")
        self.assertIn("isn't set up", note["text"])
        self.assertIsNone(self.engine.notice())                             # shown once
        info = {p["id"]: p for p in self.engine.info()}
        self.assertFalse(info["youtube"]["connection"]["connected"])
        self.assertIn("Not set up", info["youtube"]["connection"]["message"])
        self.assertEqual(self.google.log, [])
        self.assertEqual(self.get("/").status_code, 200)

    def test_a_web_key_is_not_a_desktop_key(self):                         # D1
        (self.home / "google-client.json").write_text(json.dumps({"web": KEY["installed"]}))
        self.post("/connection/youtube/start")
        self.assertEqual(self.engine.notice()["kind"], "problem")

    def test_google_page_is_desktop_with_pkce_and_our_port(self):          # D1
        page = self.begin()
        self.assertEqual((page.scheme, page.netloc, page.path), ("https", "accounts.google.com", "/o/oauth2/v2/auth"))
        q = dict(urllib.parse.parse_qsl(page.query))
        self.assertEqual(q["redirect_uri"], "http://127.0.0.1:8137/connection/youtube/back")
        self.assertEqual((q["code_challenge_method"], q["client_id"], q["access_type"]), ("S256", "test-client", "offline"))
        self.assertEqual(set(q["scope"].split()), set(youtube.SCOPES))

    def come_back(self, page, **more):
        q = dict(urllib.parse.parse_qsl(page.query))
        return self.get("/connection/youtube/back?" + urllib.parse.urlencode({"state": q["state"], "code": "c", **more}))

    def test_way_back_connects_with_the_matching_verifier(self):           # D1, addition C
        page = self.begin()
        r = self.come_back(page)
        self.assertEqual(r.headers["Location"], "/settings")
        self.assertEqual(self.engine.notice(), {"kind": "ok", "text": "My channel is connected."})
        form = self.google.forms[0]
        challenge = dict(urllib.parse.parse_qsl(page.query))["code_challenge"]
        import base64
        self.assertEqual(base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
                         .rstrip(b"=").decode(), challenge)
        self.assertTrue(self.engine.info()[0]["connection"]["connected"])

    def test_only_our_own_one_time_value_is_accepted(self):                # addition C
        page = self.begin()
        for query in ("", "?state=guess&code=c", "?code=c", "?state=&code=c"):
            self.assertEqual(self.get("/connection/youtube/back" + query).status_code, 403, query)
        self.assertEqual(self.google.forms, [])
        self.assertEqual(self.come_back(page).status_code, 303)
        self.assertEqual(self.come_back(page).status_code, 403)             # only once
        self.assertEqual(len(self.google.forms), 1)

    def test_old_value_is_refused(self):                                   # addition C
        page = self.begin()
        with mock.patch.object(type(self.engine), "STATE_LIFE", -1):
            self.assertEqual(self.come_back(page).status_code, 403)
        self.assertEqual(self.google.forms, [])

    def test_way_back_needs_the_right_host(self):                          # addition C, E5
        page = self.begin()
        q = dict(urllib.parse.parse_qsl(page.query))
        r = self.c.get("/connection/youtube/back?state=" + q["state"], base_url="http://evil.test")
        self.assertEqual(r.status_code, 421)

    def test_not_given_or_half_given_permission(self):                     # D1
        r = self.come_back(self.begin(), error="access_denied")
        self.assertIn("permission was not given", self.engine.notice()["text"])
        self.assertFalse(self.engine.info()[0]["connection"]["connected"])

    def test_no_refresh_token_is_not_connected(self):
        self.google.__class__.__call__  # noqa
        original = self.google.__call__
        def no_refresh(method, url, **kw):
            status, h, a = original(method, url, **kw)
            a.pop("refresh_token", None)
            return status, h, a
        with mock.patch.object(youtube, "google", no_refresh):
            r = self.come_back(self.begin())
        self.assertIn("one hour only", self.engine.notice()["text"])
        self.assertFalse(self.engine.info()[0]["connection"]["connected"])

    def test_saved_connection_is_encrypted(self):                          # D3
        self.come_back(self.begin())
        raw = (self.home / "connection.json").read_bytes()
        for secret in (REFRESH.encode(), b"My channel", b"UC1"):
            self.assertNotIn(secret, raw)
        self.assertTrue((self.home / "saved-connections.key").exists())
        self.assertNotIn(REFRESH.encode(), (self.home / "saved-connections.key").read_bytes())
        (self.home / "saved-connections.key").unlink()                      # without its key it can't be opened
        self.assertIsNone(youtube.saved(self.home))

    def test_disconnect_removes_and_tells_google(self):                    # D2
        self.come_back(self.begin())
        r = self.post("/connection/youtube/end")
        self.assertEqual(r.headers["Location"], "/settings")
        self.assertFalse((self.home / "connection.json").exists())
        self.assertEqual(self.google.revoked, [REFRESH])
        self.assertFalse(self.engine.info()[0]["connection"]["connected"])

    def test_disconnect_when_google_cannot_be_told(self):                  # D2
        self.come_back(self.begin())
        self.google.trouble[len(self.google.log)] = "lost before"
        r = self.post("/connection/youtube/end")
        self.assertEqual(r.headers["Location"], "/settings")
        self.assertEqual(self.engine.notice()["kind"], "not_told")
        self.assertFalse((self.home / "connection.json").exists())          # gone here anyway

    def test_changes_need_the_form_key(self):
        self.assertEqual(self.post("/connection/youtube/start", key=False).status_code, 403)
        self.assertEqual(self.post("/connection/youtube/end", key=False).status_code, 403)

    def test_a_connection_ended_by_google_says_so(self):
        self.come_back(self.begin())
        self.google.token_ok = False
        with self.assertRaises(youtube.Ended):
            youtube.access_token(self.home)
        self.assertIn("ended", self.engine.info()[0]["connection"]["message"])
        self.assertFalse(self.engine.info()[0]["connection"]["connected"])


class PretendHasNoGoogle(Base):
    def test_no_connection_routes_in_pretend_mode(self):                   # F3, addition C
        self.assertEqual(self.post("/connection/youtube/start").status_code, 404)
        self.assertEqual(self.get("/connection/youtube/back?state=x").status_code, 404)
        self.assertEqual(self.post("/connection/youtube/end").status_code, 404)

    def test_pretend_never_calls_google_or_lists_youtube(self):            # F3
        self.assertEqual([p.id for p in platforms.all("pretend") if not p.pretend], [])
        with mock.patch.object(youtube, "google", side_effect=AssertionError("Google was called")):
            self.ready()
            self.engine.post_draft()
            self.settle()
        self.assertIsNone(self.engine.platform("youtube"))

    def test_a_saved_connection_is_never_used_in_pretend_mode(self):       # F3
        (self.data / "real").mkdir()
        youtube._save(self.data / "real", {"channel": "x", "refresh_token": REFRESH, "ended": False})
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done"})
        self.assertEqual(self.post("/post", {"draft": self.draft_id()}, headers={"Accept": "application/json"}).status_code, 400)


class Posting(RealBase):
    def video(self):
        self.assertEqual(len(self.google.videos), 1)
        return self.google.videos[0]

    def test_post_now_ends_done_with_one_video(self):
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(self.video()["data"], self.original.read_bytes())
        self.assertIn("video0", self.engine.post(post_id)["platforms"][0]["link"])

    def test_privacy_is_as_chosen(self):                                   # D4
        for choice, expect in (("public", "public"), ("unlisted", "unlisted"), ("private", "private"), (None, "private")):
            self.google.videos.clear()
            self.google.uploads.clear()
            self.fill(platforms=()) if False else None
            self.upload()
            options = {"privacy": choice} if choice else {}
            self.post("/draft", json_={"draft": self.draft_id(), "title": "T", "platforms": {"youtube": options}})
            self.engine.post_draft()
            self.settle()
            self.assertEqual(self.video()["about"]["status"]["privacyStatus"], expect, choice)
            self.assertNotIn("publishAt", self.video()["about"]["status"])
        self.assertEqual(self.engine.draft()["platforms"], {})

    def test_the_choice_is_part_of_the_draft_before_posting(self):         # D4
        self.upload()
        self.post("/draft", json_={"draft": self.draft_id(), "title": "T", "platforms": {"youtube": {"privacy": "public"}}})
        self.assertEqual(self.engine.draft()["platforms"]["youtube"]["privacy"], "public")

    def test_scheduled_goes_up_private_with_the_public_time(self):         # D5
        when = later(2)
        post_id = self.post_now(when=when)
        self.settle()
        status = self.video()["about"]["status"]
        self.assertEqual(status["privacyStatus"], "private")
        self.assertEqual(status["publishAt"], when.replace("+00:00", "Z"))
        self.assertEqual(self.states(post_id), {"youtube": "scheduled"})

    def test_schedule_chosen_as_public_still_goes_up_private(self):        # D5
        self.upload()
        self.post("/draft", json_={"draft": self.draft_id(), "title": "T", "when": later(3), "later": True,
                                   "platforms": {"youtube": {"privacy": "public"}}})
        self.engine.post_draft()
        self.settle()
        self.assertEqual(self.video()["about"]["status"]["privacyStatus"], "private")

    def test_too_soon_is_refused_and_nothing_is_sent(self):                # D5
        self.ready(platforms=("youtube",), when=later(0.1))
        with self.assertRaises(platforms.Problem) as e:
            self.engine.post_draft()
        self.assertIn("10 minutes", str(e.exception))
        self.assertEqual((self.google.log, self.engine.history()), ([], []))

    def test_no_clocks_nothing_is_scheduled(self):                         # D5
        self.ready(platforms=("youtube",), when=later(2))
        with mock.patch.object(clock, "_ask_all", lambda: []):
            clock._last = None
            with self.assertRaises(platforms.Problem) as e:
                self.engine.post_draft()
        self.assertIn("clocks", str(e.exception))
        self.assertEqual((self.google.log, self.engine.history()), ([], []))

    def test_clocks_that_disagree_are_not_believed(self):                  # D5
        self.ready(platforms=("youtube",), when=later(2))
        t = time.time()
        with mock.patch.object(clock, "_ask_all", lambda: [t, t + 5000, t - 9000, t + 20000]):
            clock._last = None
            with self.assertRaises(platforms.Problem):
                self.engine.post_draft()

    def test_time_passing_during_the_upload_stops_it_before_the_last_piece(self):   # D5
        self.ready(platforms=("youtube",), when=later(2))
        calls = []
        real = schedule.real_time
        def clocks():
            calls.append(1)
            return real() + (7200 if len(calls) > 2 else 0)   # Post, opening the upload: fine; the last piece: late
        with mock.patch.object(schedule, "real_time", clocks):
            post_id = self.engine.post_draft()
            self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "stopped"})
        self.assertIn("not posted", self.engine.post(post_id)["platforms"][0]["message"])
        self.assertEqual(self.google.videos, [])

    def test_two_clocks_check_the_schedule_in_time(self):
        self.assertEqual(schedule.AHEAD, 600)
        self.assertEqual(schedule.LAST_MOMENT, 60)

    def test_not_connected_means_not_posted(self):
        (self.home / "connection.json").unlink()
        self.ready(platforms=("youtube",))
        with self.assertRaises(platforms.Problem):
            self.engine.post_draft()
        self.assertEqual(self.google.log, [])

    def test_unknown_size_is_no_reason_to_refuse(self):                     # E
        with mock.patch("crosspost.previews.probe", lambda p: None):        # no FFprobe
            post_id = self.post_now()
            self.assertEqual(self.engine.post(post_id)["clip"]["known"], False)
            self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(len(self.google.videos), 1)

    def test_what_is_no_video_is_refused_by_type_and_first_bytes(self):    # E
        text = self.original.with_name("notes.txt")
        text.write_bytes(b"hello")
        self.assertEqual(self.upload(text).status_code, 400)
        fake = self.original.with_name("fake.mp4")
        fake.write_bytes(b"this is only text, not a video at all")
        self.assertEqual(self.upload(fake).status_code, 400)
        self.assertIsNone(self.engine.draft()["clip"])
        self.assertEqual(self.upload().status_code, 200)

    def test_youtube_refusals_are_sentences(self):
        self.google.trouble[2] = (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "stopped"})
        self.assertIn("daily limit", self.engine.post(post_id)["platforms"][0]["message"])

    def test_title_with_angle_brackets_is_refused(self):
        self.ready(platforms=("youtube",), title="a <b> c")
        with self.assertRaises(platforms.Problem):
            self.engine.post_draft()


class Uploading(RealBase):
    def first_send(self):
        return next(i for i, r in enumerate(self.google.log) if r[0] == "POST" and "upload" in r[1])

    def test_address_is_saved_encrypted_before_the_first_piece(self):      # C2
        seen = []
        original = self.google.answer
        def watch(method, url, data, headers):
            if method == "PUT" and not headers["Content-Range"].startswith("bytes */"):
                row = self.engine.store.send(1, "youtube")
                seen.append(row["address"])
            return original(method, url, data, headers)
        self.google.answer = watch
        self.post_now()
        self.settle()
        self.assertTrue(seen[0])
        self.assertNotIn("googleapis", seen[0])

    def test_lost_connection_asks_first_and_makes_one_video(self):         # C2
        self.google.trouble[4] = "lost before"                              # a piece never arrives
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(len(self.google.videos), 1)
        self.assertTrue(self.asks())                                        # it asked how far YouTube got
        self.assertEqual(self.google.videos[0]["data"], self.original.read_bytes())

    def test_lost_answer_of_a_piece_does_not_repeat_it(self):              # C2
        self.google.trouble[4] = "lost after"                               # the piece arrived, the answer didn't
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(self.google.videos[0]["data"], self.original.read_bytes())

    def test_lost_answer_of_the_last_piece_still_one_video(self):          # C2
        count = len(self.original.read_bytes()) // 20000 + 1
        self.google.trouble[2 + count - 1] = "lost after"
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(len(self.google.videos), 1)

    def test_restart_mid_upload_goes_on_where_it_stopped(self):            # C2
        self.delay = 0.05
        self.start()
        post_id = self.post_now()
        self.assertTrue(self.wait_for(lambda: self.engine.store.send(post_id, "youtube")["sent"] >= 20000))
        self.engine.stop_all()
        row = self.engine.store.send(post_id, "youtube")
        self.assertEqual(row["state"], "sending")
        self.assertLess(row["sent"], len(self.original.read_bytes()))
        self.assertEqual(len(self.google.uploads), 1)
        self.delay = 0
        self.start()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual((len(self.google.uploads), len(self.google.videos)), (1, 1))   # the same address
        self.assertTrue(self.asks())

    def test_no_answer_at_the_very_end_is_unsure_and_never_repeated(self):  # C3
        self.google.trouble[2 + len(self.original.read_bytes()) // 20000] = "lost after"
        orig = self.google.answer
        def forget(method, url, data, headers):                             # YouTube no longer knows the address
            if headers.get("Content-Range", "").startswith("bytes */"):
                return 404, {}, {}
            return orig(method, url, data, headers)
        self.google.answer = forget
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "unsure"})
        made = len(self.google.log)
        self.start()
        self.engine.resume()
        self.settle()
        self.assertEqual(len(self.google.log), made)                        # nothing was sent again by itself
        self.assertFalse(self.engine.again(post_id, "youtube"))             # not even on a plain retry
        self.assertEqual(len(self.google.log), made)

    def test_success_without_a_video_id_is_unsure(self):                   # C3
        orig = self.google.answer
        def no_id(method, url, data, headers):
            status, h, a = orig(method, url, data, headers)
            return (status, h, {}) if status == 200 and method == "PUT" else (status, h, a)
        self.google.answer = no_id
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "unsure"})
        self.assertTrue(self.engine.post(post_id)["platforms"][0]["can_send_anyway"])

    def test_the_person_may_send_an_unsure_one_again(self):                # C3
        self.test_success_without_a_video_id_is_unsure()
        self.google.answer = self.google.__class__.answer.__get__(self.google)
        post_id = 1
        self.post(f"/post/{post_id}/youtube/again", {"sure": "1", "attempt": self.engine.post(post_id)["platforms"][0]["attempt"]})
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})

    def test_a_refreshed_token_is_tried_once(self):
        self.google.trouble[2] = (401, {})
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(sum(1 for r in self.google.log if r[1] == youtube.TOKEN_URL), 2)

    def test_a_server_error_goes_on_by_itself(self):
        self.google.trouble[3] = (503, {})
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "done"})
        self.assertEqual(len(self.google.videos), 1)


class TheEndWasReached(RealBase):
    """X5 point 7: after the last piece, nothing may end as "stopped" or forget the address."""
    def last_piece(self):
        return 2 + len(self.original.read_bytes()) // 20000   # token, start, then the pieces

    def check(self, post_id):
        self.settle()
        row = self.engine.store.send(post_id, "youtube")
        self.assertEqual(row["state"], "unsure")
        self.assertTrue(row["address"])                                     # not forgotten
        self.assertEqual(len(self.google.videos), 1)
        self.assertFalse(self.engine.again(post_id, "youtube"))             # no plain "Try again"
        self.assertEqual(len(self.google.videos), 1)

    def test_answer_lost_then_daily_limit_is_unsure(self):
        self.google.trouble[self.last_piece()] = "lost after"
        for i in (1, 2):   # a new token is asked for first; the question about the upload comes after
            self.google.trouble[self.last_piece() + i] = (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        self.check(self.post_now())

    def test_answer_lost_then_any_refusal_is_unsure(self):
        self.google.trouble[self.last_piece()] = "lost after"
        for i in (1, 2):
            self.google.trouble[self.last_piece() + i] = (400, {})
        self.check(self.post_now())

    def test_lasting_silence_after_the_last_piece_is_unsure(self):
        self.google.trouble[self.last_piece()] = "lost after"
        for i in range(1, 30):
            self.google.trouble[self.last_piece() + i] = "lost before"
        self.check(self.post_now())

    def test_before_the_end_a_refusal_is_still_stopped(self):
        self.google.trouble[3] = (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        post_id = self.post_now()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube": "stopped"})
