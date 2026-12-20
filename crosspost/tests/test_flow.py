"""B3-B6, C1-C4: posting to several platforms."""
import hashlib
import threading
from pathlib import Path

from crosspost import platforms
from crosspost.platforms import pretend
from .helpers import Base


class Flow(Base):
    def test_progress_and_result_per_platform(self):                       # B3
        self.ready()
        r = self.post("/post", {"draft": self.draft_id()})
        self.assertEqual(r.status_code, 303)
        post_id = int(r.headers["Location"].rsplit("/", 1)[1])
        self.settle()
        shown = self.get(f"/post/{post_id}/state").get_json()
        self.assertEqual({p["id"]: p["state"] for p in shown["platforms"]},
                         {"youtube-pretend": "done", "second-pretend": "done"})
        self.assertTrue(all(p["percent"] == 100 and p["link"] for p in shown["platforms"]))

    def test_one_fails_other_finishes_retry_only_failed(self):             # B4
        self.behave(second_pretend="fail")
        self.ready()
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done", "second-pretend": "stopped"})
        self.assertEqual(self.videos(), 1)
        self.behave(second_pretend="succeed")
        self.assertFalse(self.engine.again(post_id, "youtube-pretend"))     # a finished one is not sent again
        self.assertTrue(self.engine.again(post_id, "second-pretend"))
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done", "second-pretend": "done"})
        self.assertEqual((self.videos("youtube-pretend"), self.videos("second-pretend")), (1, 1))

    def test_third_platform_needs_no_other_change(self):                   # B5
        class Third(pretend.Pretend):
            id, label = "third-pretend", "Third (pretend)"
        platforms.register(Third)
        self.addCleanup(platforms.unregister, Third)
        self.ready(platforms=("third-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"third-pretend": "done"})
        self.assertEqual(self.videos("third-pretend"), 1)

    def test_screens_and_engine_never_name_a_platform(self):               # B5
        import crosspost.app, crosspost.engine
        for module in (crosspost.app, crosspost.engine):
            text = Path(module.__file__).read_text(encoding="utf-8").lower()
            self.assertNotIn("youtube", text.replace("youtube-pretend", ""), module.__name__)

    def test_original_never_changed(self):                                 # B6
        before = hashlib.sha256(self.original.read_bytes()).hexdigest()
        self.ready()
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), before)
        stored = next(self.data.glob("pretend/media/*/*" + self.original.suffix))
        self.assertEqual(hashlib.sha256(stored.read_bytes()).hexdigest(), before)

    def test_double_click_reload_two_tabs_one_post(self):                  # C1
        self.ready()
        token, ids = self.draft_id(), []
        def press():
            ids.append(self.post("/post", {"draft": token}).headers["Location"])
        threads = [threading.Thread(target=press) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(set(ids)), 1)
        self.settle()
        self.assertEqual((self.videos("youtube-pretend"), self.videos("second-pretend")), (1, 1))
        # a new draft has been started since: the old page still lands on the same post
        self.assertEqual(self.post("/post", {"draft": token}).headers["Location"], ids[0])
        self.assertEqual(len(self.engine.history()), 1)

    def test_old_draft_answers_409_with_the_post(self):                    # C1, two tabs
        self.ready()
        old = self.draft_id()
        post_id = self.engine.post_draft()
        self.settle()
        for url, kw in (("/draft", {"json_": {"draft": old, "title": "x"}}),
                        ("/clip/remove", {"json_": {"draft": old}}),
                        ("/clip/done", {"json_": {"draft": old, "id": "ab" * 16, "name": "a", "size": 1}})):
            r = self.post(url, **kw)
            self.assertEqual((r.status_code, r.get_json()), (409, {"post": post_id}), url)
        r = self.c.post(f"/clip/piece?id={'ab' * 16}&at=0&draft={old}", data=b"x", base_url="http://127.0.0.1:8137",
                        headers={"X-Form-Key": self.key})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.engine.draft()["title"], "")                  # nothing changed

    def test_second_click_reaches_same_post_after_progress(self):
        self.ready()
        token = self.draft_id()
        first = self.engine.post_draft(token)
        self.settle()
        self.assertEqual(self.engine.post_draft(token), first)

    def test_lost_connection_goes_on_at_most_one_video(self):              # C2
        self.behave(youtube_pretend="lose", second_pretend="lose")
        self.ready()
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done", "second-pretend": "done"})
        self.assertEqual((self.videos("youtube-pretend"), self.videos("second-pretend")), (1, 1))

    def test_restart_mid_upload_goes_on_with_one_video(self):              # C2
        self.delay = 0.05
        self.start()
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.assertTrue(self.wait_for(lambda: (self.engine.store.send(post_id, "youtube-pretend")["sent"] or 0) >= 3))
        self.engine.stop_all()                                             # the program is closed
        row = self.engine.store.send(post_id, "youtube-pretend")
        self.assertEqual(row["state"], "sending")
        self.assertLess(row["sent"], 10)
        address = row["address"]
        self.delay = 0
        self.start()                                                       # started again
        self.settle()
        row = self.engine.store.send(post_id, "youtube-pretend")
        self.assertEqual((row["state"], row["address"]), ("done", address))
        self.assertEqual(self.videos(), 1)

    def test_made_before_we_heard_is_not_made_twice(self):                 # C2
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        # pretend the answer got lost after the video was made
        self.engine.store.update_send(post_id, "youtube-pretend", state="sending", percent=50, link="")
        self.start()
        self.settle()
        self.assertEqual((self.states(post_id), self.videos()), ({"youtube-pretend": "done"}, 1))

    def test_unclear_is_shown_and_never_sent_again_by_itself(self):        # C3
        self.behave(youtube_pretend="unclear")
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "unsure"})
        self.assertTrue(self.engine.post(post_id)["platforms"][0]["can_send_anyway"])
        self.behave(youtube_pretend="succeed")
        self.start()                                                       # restart: nothing is sent
        self.engine.resume()
        self.settle()
        self.assertFalse(self.engine.again(post_id, "youtube-pretend"))    # without "sure" nothing happens
        self.assertEqual((self.states(post_id), self.videos()), ({"youtube-pretend": "unsure"}, 1))
        self.post(f"/post/{post_id}/youtube-pretend/again", {"sure": "1", "attempt": self.engine.post(post_id)["platforms"][0]["attempt"]})  # only the person, after the question
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done"})

    def test_post_now_is_never_sent_later_by_itself(self):                 # C4
        self.behave(youtube_pretend="fail")
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.behave(youtube_pretend="succeed")
        self.start()
        self.engine.resume()
        self.settle()
        self.assertEqual((self.states(post_id), self.videos()), ({"youtube-pretend": "stopped"}, 0))

    def test_problems_before_posting(self):
        r = self.post("/post", {"draft": self.draft_id()}, headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.ready(platforms=("second-pretend",), when="2030-01-01T10:00:00+00:00")
        r = self.post("/post", {"draft": self.draft_id()}, headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("can't post at a chosen time", r.get_json()["problem"])
        self.assertEqual(self.engine.history(), [])

    def test_schedule_ends_scheduled(self):
        self.ready(platforms=("youtube-pretend",), when="2030-01-01T10:00:00+00:00")
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "scheduled"})


class NotLater(Base):
    def test_a_send_that_never_began_is_not_sent_after_a_restart(self):    # X5.1, C4
        self.delay = 0
        self.start(resume=False)                                            # the program is closed before it begins
        self.ready(platforms=("youtube-pretend", "second-pretend"))
        with self.engine._lock:
            self.engine.stopping.set()                                      # nothing starts: like a closed program
        post_id = self.engine.post_draft()
        self.engine.stopping.clear()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "sending", "second-pretend": "sending"})
        self.start()                                                        # started again: resume() runs
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "stopped", "second-pretend": "stopped"})
        self.assertEqual(self.videos(), 0)
        self.assertIn("closed before the upload began", self.engine.post(post_id)["platforms"][0]["message"])
        self.assertTrue(self.engine.again(post_id, "youtube-pretend"))      # only the person starts it
        self.settle()
        self.assertEqual(self.videos("youtube-pretend"), 1)


class DraftIdRequired(Base):
    def test_post_without_a_draft_id_posts_nothing(self):                  # X5.5, C1
        self.ready()
        for data in ({}, {"draft": ""}):
            self.assertEqual(self.post("/post", data).status_code, 400)
        self.assertEqual(self.post("/post", json_={}).status_code, 400)
        self.assertEqual(self.engine.history(), [])
        self.assertIsNotNone(self.engine.draft()["clip"])                  # the draft is untouched
        self.assertEqual(self.post("/post", {"draft": self.draft_id()}).status_code, 303)


class AttemptNumber(Base):
    def unsure_post(self):
        self.behave(youtube_pretend="unclear")
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        return post_id

    def shown(self, post_id):
        return self.engine.post(post_id)["platforms"][0]

    def test_send_anyway_from_an_old_page_changes_nothing(self):           # X5.6, C3
        post_id = self.unsure_post()
        old = self.shown(post_id)["attempt"]                                # the page the person looks at
        self.post(f"/post/{post_id}/youtube-pretend/again", {"sure": "1", "attempt": old})   # sent anyway once
        self.settle()
        self.assertEqual(self.videos(), 2)                                  # the first and the one the person chose
        self.assertEqual(self.shown(post_id)["state"], "unsure")            # unclear again
        self.assertGreater(self.shown(post_id)["attempt"], old)
        r = self.post(f"/post/{post_id}/youtube-pretend/again", {"sure": "1", "attempt": old})   # the old page again
        self.settle()
        self.assertEqual((r.status_code, r.headers["Location"]), (303, f"/post/{post_id}"))
        self.assertEqual(self.videos(), 2)                                  # no third video

    def test_without_an_attempt_nothing_happens(self):                     # X5.6
        post_id = self.unsure_post()
        for data in ({"sure": "1"}, {"sure": "1", "attempt": "x"}, {"sure": "1", "attempt": "99"}):
            self.assertEqual(self.post(f"/post/{post_id}/youtube-pretend/again", data).status_code, 303)
        self.settle()
        self.assertEqual((self.shown(post_id)["state"], self.videos()), ("unsure", 1))

    def test_the_current_number_works_for_a_stopped_one_too(self):         # X5.6
        self.behave(youtube_pretend="fail")
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.behave(youtube_pretend="succeed")
        self.post(f"/post/{post_id}/youtube-pretend/again", {"attempt": self.shown(post_id)["attempt"]})
        self.settle()
        self.assertEqual(self.shown(post_id)["state"], "done")
