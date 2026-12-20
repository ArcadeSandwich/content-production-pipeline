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
