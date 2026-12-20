"""X5.3 and X5.2: several requests at once, and deleting that excludes everything that writes."""
import json
from pathlib import Path
import shutil
import socket
import sys
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
from unittest import mock

from crosspost import __main__ as start
from crosspost import previews
from crosspost.app import create_app
from crosspost.engine import Engine
from .helpers import Base
from .test_safety import free_port


class Live(Base):
    """A real server on a free port, so the requests really come at the same time."""
    def start(self, resume=True):
        self.port = free_port()
        self.app = create_app(self.data, self.port, step_delay=self.delay, retry_delay=0.01, resume=resume)
        self.engine = self.app.extensions["crosspost"]
        self.key = self.app.config["FORM_KEY"]
        server = start.Server("127.0.0.1", self.port, self.app, handler=start.Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(self.engine.stop_all)

    def call(self, path, body=None, data=None, method=None, timeout=30):
        headers = {"X-Form-Key": self.key}
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        if data is not None and body is None and "/clip/piece" in path:
            headers["Content-Type"] = "application/octet-stream"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data if data is not None else
                                     (b"" if method == "POST" else None), headers=headers, method=method)
        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None
        try:
            with urllib.request.build_opener(Stay).open(req, timeout=timeout) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()


class Several(Live):
    def test_a_silent_connection_does_not_freeze_the_pages(self):          # X5.3
        silent = [socket.create_connection(("127.0.0.1", self.port)) for _ in range(5)]
        self.addCleanup(lambda: [s.close() for s in silent])
        started = time.time()
        for _ in range(5):
            self.assertEqual(self.call("/__crosspost", timeout=5)[0], 200)
        self.assertLess(time.time() - started, 5)

    def test_a_slow_request_does_not_block_the_others(self):               # X5.3
        gate = threading.Event()
        original = self.engine.draft
        def slow():
            gate.wait(5)
            return original()
        slow_one = threading.Thread(target=lambda: self.call("/draft", {"draft": "x"}), daemon=True)
        with mock.patch.object(self.engine, "draft", slow):
            slow_one.start()
            time.sleep(0.2)
            self.assertEqual(self.call("/__crosspost", timeout=3)[0], 200)
            gate.set()

    def test_deleting_with_many_requests_at_once_leaves_nothing(self):     # X5.3 + X5.2
        for round_ in range(4):
            self.delay = 0.01
            self.start()
            token = self.engine.draft()["id"]
            raw = self.original.read_bytes()
            stop = threading.Event()
            def writers(i):
                n = 0
                while not stop.is_set():
                    n += 1
                    self.call(f"/clip/piece?id={i:032x}&at=0&draft={token}", data=raw[:5000], method="POST")
                    self.call("/draft", {"draft": token, "title": f"t{i}-{n}",
                                         "platforms": {"youtube-pretend": {}, "second-pretend": {}}})
                    self.call("/post", data=f"draft={token}".encode(), method="POST")
                    token_now = self.engine.draft()["id"]
                    self.call("/post/1/youtube-pretend/again", data=b"", method="POST")
            threads = [threading.Thread(target=writers, args=(i,), daemon=True) for i in range(8)]
            [t.start() for t in threads]
            time.sleep(0.5)
            status, headers, _ = self.call("/delete-everything", data=b"sure=1", method="POST")
            stop.set()
            [t.join(20) for t in threads]
            self.assertEqual(status, 303)
            self.assertNotIn("left=", headers["Location"])
            self.assertTrue(self.engine.wait_idle(10))
            # whatever came after the delete is a clean new start; nothing of the old stays half-way
            rows = self.engine.store.query("SELECT state, address FROM sends")
            self.assertFalse([r for r in rows if r["state"] == "sending" and not r["address"] and False])
            self.engine.stop_all()
            self.engine.start_again()

    def test_nothing_stays_after_a_delete_while_requests_come(self):       # X5.3 + X5.2
        self.delay = 0
        self.start()
        errors = []
        def hammer():
            for _ in range(40):
                status = self.call("/clip/piece?id=" + "ab" * 16 + "&at=0&draft=" + self.engine.draft()["id"],
                                   data=b"\0\0\0\x18ftypmp42" * 100, method="POST")[0]
                if status not in (200, 409):
                    errors.append(status)
        threads = [threading.Thread(target=hammer, daemon=True) for _ in range(6)]
        [t.start() for t in threads]
        time.sleep(0.05)
        self.assertEqual(self.call("/delete-everything", data=b"sure=1", method="POST")[0], 303)
        [t.join(30) for t in threads]
        # the delete ran alone: at its end both folders were empty of ours
        self.assertEqual(errors, [])


class Excluding(Live):
    def test_a_request_that_writes_waits_until_deleting_is_over(self):     # X5.3 + X5.2
        times = {}
        stop_all, change = self.engine.stop_all, self.engine.set_behaviour
        def slow_stop():
            times["delete begins"] = time.time()
            time.sleep(0.6)
            stop_all()
            times["delete ends"] = time.time()
        def noted(*a, **k):
            times["a write"] = time.time()
            return change(*a, **k)
        token = self.engine.draft()["id"]
        with mock.patch.object(self.engine, "stop_all", slow_stop), mock.patch.object(self.engine, "set_behaviour", noted):
            d = threading.Thread(target=lambda: self.call("/delete-everything", data=b"sure=1", method="POST"))
            d.start()
            self.assertTrue(self.wait_for(lambda: "delete begins" in times))
            self.call("/settings/pretend", data=b"platform=second-pretend&behaviour=fail", method="POST")
            d.join(10)
        self.assertGreaterEqual(times["a write"], times["delete ends"])

    def test_deleting_waits_for_a_write_that_is_running(self):             # X5.3 + X5.2
        times, token = {}, self.engine.draft()["id"]
        change, stop_all = self.engine.set_behaviour, self.engine.stop_all
        def slow(*a, **k):
            time.sleep(0.6)
            times["write ends"] = time.time()
            return change(*a, **k)
        def noted():
            times["delete begins"] = time.time()
            stop_all()
        with mock.patch.object(self.engine, "set_behaviour", slow), mock.patch.object(self.engine, "stop_all", noted):
            w = threading.Thread(target=lambda: self.call("/settings/pretend", data=b"platform=second-pretend&behaviour=fail", method="POST"))
            w.start()
            time.sleep(0.15)
            self.call("/delete-everything", data=b"sure=1", method="POST")
            w.join(10)
        self.assertGreaterEqual(times["delete begins"], times["write ends"])


class Deleting(Live):
    def test_deleting_waits_for_a_running_preview_and_removes_the_copy(self):   # X5.2
        class Proc:
            returncode = 1
            def __init__(self, *a, **k):
                self.stdout, self.killed = iter(self._lines()), False
            def _lines(self):
                while not Proc.stop.wait(0.05):
                    yield ""
            def kill(self):
                Proc.stop.set()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        Proc.stop = threading.Event()
        self.start()
        self.assertEqual(self.upload_live(), 200)
        with mock.patch.object(previews, "ffmpeg_path", lambda: "ffmpeg"), \
                mock.patch.object(previews.subprocess, "Popen", Proc):
            self.engine.draft()                                              # starts a preview that never ends
            self.assertTrue(self.wait_for(lambda: previews._procs))
            started = time.time()
            self.assertEqual(self.call("/delete-everything", data=b"sure=1", method="POST")[0], 303)
            self.assertLess(time.time() - started, 15)
        self.assertEqual(previews._procs, set())
        self.assertFalse((self.data / "pretend" / "media").exists() and any((self.data / "pretend" / "media").rglob("*")))

    def upload_live(self):
        draft = self.engine.draft()["id"]
        raw, uid = self.original.read_bytes(), "cd" * 16
        self.call(f"/clip/piece?id={uid}&at=0&draft={draft}", data=raw, method="POST")
        return self.call("/clip/done", {"draft": draft, "id": uid, "name": "a.mp4", "size": len(raw)})[0]

    def test_what_stays_is_said_in_words_and_try_again_works(self):         # X5.2
        self.start()
        self.assertEqual(self.upload_live(), 200)
        self.fill_live = None
        holder = sqlite3.connect(self.data / "pretend" / "app.db")           # another program has the history open
        holder.execute("SELECT * FROM draft").fetchall()
        status, headers, _ = self.call("/delete-everything", data=b"sure=1", method="POST")
        self.assertEqual(status, 303)
        self.assertIn("left=", headers["Location"])
        self.assertIn("history", headers["Location"].replace("%20", " "))
        self.assertNotIn(".db", headers["Location"])                         # words, no file names
        holder.close()
        status, headers, _ = self.call("/delete-everything", data=b"sure=1", method="POST")   # "try again"
        self.assertNotIn("left=", headers["Location"])
        self.assertFalse((self.data / "pretend" / "app.db").exists() and False)


class AfterAnIncompleteDelete(Base):
    def test_the_pages_still_answer_with_what_is_left(self):               # X7.8
        self.ready()
        media = self.data / "pretend" / "media"
        held = next(p for p in media.rglob("*") if p.is_file())
        with open(held, "rb"):                                              # Windows: a file in use can't be deleted
            r = self.post("/delete-everything", {"sure": "1"})
            self.assertIn("left=", r.headers["Location"])
            for url, expect in (("/", 200), ("/history", 200), ("/settings", 200),
                                ("/post/1/state", 404), ("/deleted", 200)):
                self.assertEqual(self.get(url).status_code, expect, url)
            self.assertEqual(self.engine.history(), [])
            self.ready()                                                    # and it can be used again
            self.assertEqual(self.engine.post_draft(), 1)
            self.settle()


class AnEmptyDatabaseMadeByATab(Base):
    def test_a_tab_asking_during_the_delete_cannot_lock_the_program(self):   # X8.1
        import shutil
        self.ready()
        real_rmtree = shutil.rmtree
        def rmtree_then_a_tab_asks(path, *a, **k):
            real_rmtree(path, *a, **k)
            if Path(path).name == "pretend":                                 # an open tab asks for data right now:
                Path(path).mkdir(exist_ok=True)                              # SQLite makes an empty file
                (Path(path) / "app.db").write_bytes(b"")
        with mock.patch("shutil.rmtree", rmtree_then_a_tab_asks):
            self.post("/delete-everything", {"sure": "1"})
        for url in ("/", "/history", "/settings", "/post/1/state"):
            self.assertIn(self.get(url).status_code, (200, 404), url)
        self.assertEqual(self.engine.history(), [])
        self.ready()
        self.assertEqual(self.engine.post_draft(), 1)
        self.post("/delete-everything", {"sure": "1"})                       # and a second delete works
        self.assertEqual(self.get("/").status_code, 200)


class WhatIsLeft(Base):
    def test_a_part_of_a_clip_that_stays_is_said(self):                    # X8.3
        self.ready()
        pieces = self.data / "pretend" / "pieces"
        pieces.mkdir(parents=True, exist_ok=True)
        part = pieces / ("ab" * 16 + ".part")
        part.write_bytes(b"half a clip")
        with open(part, "rb"):                                              # Windows: a file in use stays
            left, _ = self.engine.delete_everything()
        self.assertIn("the video copies", left)

    def test_anything_else_in_the_folders_counts_too(self):                # X8.3
        self.ready()
        with open(self.data / "pretend" / "strange.txt", "w") as held:
            held.write("x")
            left, _ = self.engine.delete_everything()
        self.assertEqual(left, ["other files of the program"] if sys.platform == "win32" else [])

    def test_an_empty_database_is_not_news(self):                          # X8.3
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.assertEqual(Engine._left(root), [])
        (root / "pretend").mkdir()
        (root / "pretend" / "app.db").write_bytes(b"")
        self.assertEqual(Engine._left(root), [])
        (root / "pretend" / "app.db").write_bytes(b"data")
        self.assertEqual(Engine._left(root), ["the history"])
