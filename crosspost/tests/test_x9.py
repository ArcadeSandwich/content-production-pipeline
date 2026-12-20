"""X9: a delete that cannot change the database must not leave an upload that the next start finishes."""
import sqlite3
import threading
import time
from unittest import mock

from crosspost import platforms
from crosspost.app import create_app
from crosspost.platforms import pretend
from .helpers import Base


class Stuck(pretend.Pretend):
    id, label = "stuck-pretend", "Stuck (pretend)"
    started, release, calls = threading.Event(), threading.Event(), []

    def send(self, job):
        Stuck.calls.append(job.post_id)
        job.save(address="a", sent=1)
        Stuck.started.set()
        Stuck.release.wait(20)
        return "https://pretend.invalid/OLD"


class Held(Base):
    def setUp(self):
        Stuck.started, Stuck.release, Stuck.calls = threading.Event(), threading.Event(), []
        platforms.register(Stuck)
        self.addCleanup(platforms.unregister, Stuck)
        super().setUp()
        self.engine.DB_WAIT = 0.5
        self.engine.STOP_WAIT = 0.3
        self.addCleanup(Stuck.release.set)
        self.ready(platforms=("stuck-pretend",))
        self.engine.post_draft()
        self.assertTrue(Stuck.started.wait(5))

    def delete_then_restart(self):
        started = time.time()
        r = self.post("/delete-everything", {"sure": "1"})
        self.assertLess(time.time() - started, 10)                          # the answer is limited
        self.assertEqual(r.status_code, 303)
        self.assertIn("left=", r.headers["Location"])
        return r

    def restart_posts_nothing(self):
        Stuck.release.set()
        calls = len(Stuck.calls)
        again = create_app(self.data, step_delay=0, retry_delay=0.001, resume=True)
        self.addCleanup(again.extensions["crosspost"].stop_all)
        time.sleep(0.5)
        self.assertEqual(len(Stuck.calls), calls)                           # nothing was sent again
        rows = again.extensions["crosspost"].store.query("SELECT state FROM sends")
        self.assertNotIn("sending", [r["state"] for r in rows])

    def test_the_database_can_be_read_but_not_written(self):               # X9.1
        lock = sqlite3.connect(self.data / "pretend" / "app.db", isolation_level=None)
        lock.execute("BEGIN IMMEDIATE")                                     # another program is writing
        r = self.delete_then_restart()
        self.assertIn("history", r.headers["Location"])
        self.assertEqual(self.get("/").status_code, 200)
        lock.execute("ROLLBACK")
        lock.close()
        self.restart_posts_nothing()

    def test_the_database_is_locked_for_everybody(self):                   # X9.1
        lock = sqlite3.connect(self.data / "pretend" / "app.db", isolation_level=None)
        lock.execute("BEGIN EXCLUSIVE")
        r = self.delete_then_restart()
        self.assertIn("history", r.headers["Location"])
        lock.execute("ROLLBACK")
        lock.close()
        self.assertEqual(self.get("/").status_code, 200)                    # the pages work again, no restart
        self.restart_posts_nothing()

    def test_the_database_cannot_be_opened_at_all(self):                   # X9.1, X9.2
        real = sqlite3.connect
        def refuse(path, *a, **k):
            if str(path).endswith("app.db"):
                raise sqlite3.OperationalError("unable to open database file")
            return real(path, *a, **k)
        with mock.patch("sqlite3.connect", refuse), mock.patch("shutil.rmtree"):   # and nothing can be deleted
            r = self.delete_then_restart()
            self.assertIn("history", r.headers["Location"])
            self.assertEqual(self.get("/deleted").status_code, 200)
        self.assertEqual(self.get("/").status_code, 200)
        self.restart_posts_nothing()

    def test_the_mark_goes_away_when_it_worked(self):                      # X9.1
        self.delete_then_restart()
        self.assertFalse((self.data / "deleting.mark").exists())

    def test_if_not_even_the_mark_can_be_written_nothing_is_deleted(self):   # X9.1
        with mock.patch("pathlib.Path.write_text", side_effect=OSError("disk full")):
            r = self.post("/delete-everything", {"sure": "1"})
        self.assertIn("left=", r.headers["Location"])
        self.assertEqual(len(self.engine.history()), 1)                     # the history is still there


class PretendSchedule(Base):
    """X9.3: "YouTube (pretend)" follows the same rule about a chosen time as the real one."""
    def schedule(self, minutes):
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")

    def try_post(self, minutes):
        self.ready(platforms=("youtube-pretend",), when=self.schedule(minutes))
        return self.engine.post_draft()

    def test_five_minutes_ahead_is_refused_and_ten_is_not(self):
        from crosspost.platforms import Problem
        with self.assertRaises(Problem) as e:
            self.try_post(5)
        self.assertIn("at least 10 minutes", str(e.exception))
        self.assertEqual(self.engine.history(), [])
        post_id = self.try_post(12)
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "scheduled"})

    def test_no_clocks_nothing_is_scheduled(self):
        from crosspost import clock
        from crosspost.platforms import Problem
        with mock.patch.object(clock, "_ask_all", lambda: []):
            clock._last = None
            with self.assertRaises(Problem) as e:
                self.try_post(60)
        self.assertIn("clocks", str(e.exception))
        self.assertEqual(self.engine.history(), [])

    def test_a_pc_clock_three_hours_off_is_not_believed(self):
        import time as t
        from crosspost import clock
        from crosspost.platforms import Problem
        real = t.time() - 3 * 3600          # the clocks on the internet say it is 3 hours earlier than this PC says
        with mock.patch.object(clock, "_ask_all", lambda: [real] * 4):
            clock._last = None
            # 20 minutes ahead by this PC, but the online clocks are 3 hours behind it: even further ahead, fine
            self.assertIsNotNone(self.try_post(20))
        late = t.time() + 3 * 3600          # the online clocks are 3 hours AHEAD of this PC: 20 minutes is the past
        with mock.patch.object(clock, "_ask_all", lambda: [late] * 4):
            clock._last = None
            with self.assertRaises(Problem):
                self.try_post(20)

    def test_a_time_that_comes_too_close_while_sending_stops_before_the_last_piece(self):
        from crosspost.platforms import schedule
        calls = []
        real = schedule.real_time
        def clocks():
            calls.append(1)
            return real() + (7200 if len(calls) > 1 else 0)   # Post is fine; before the last piece it is late
        with mock.patch.object(schedule, "real_time", clocks):
            post_id = self.try_post(30)
            self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "stopped"})
        self.assertIn("not posted", self.engine.post(post_id)["platforms"][0]["message"])

    def test_post_now_and_a_platform_without_scheduling_never_ask_a_clock(self):
        from crosspost.platforms import schedule
        with mock.patch.object(schedule, "real_time", side_effect=AssertionError("a clock was asked")):
            self.ready(platforms=("youtube-pretend", "second-pretend"))
            post_id = self.engine.post_draft()
            self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done", "second-pretend": "done"})
