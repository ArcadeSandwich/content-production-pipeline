"""E (no FFmpeg needed), F (start.cmd really starts), G (--real, pretend by default)."""
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from crosspost import __main__ as start
from crosspost import media, previews
from .helpers import Base
from .test_safety import free_port

HERE = Path(start.__file__).parent
FLASK_PYTHON = os.environ.get("CROSSPOST_TEST_PYTHON") or sys.executable


class NoFFmpeg(Base):
    def test_everything_works_without_ffmpeg_and_ffprobe(self):            # E
        with mock.patch.object(media, "ffprobe_path", lambda: None), mock.patch.object(previews, "ffmpeg_path", lambda: None):
            self.ready()
            post_id = self.engine.post_draft()
            self.settle()
            self.assertEqual(self.states(post_id), {"youtube-pretend": "done", "second-pretend": "done"})
            clip = self.engine.post(post_id)["clip"]
            self.assertEqual((clip["known"], clip["seconds"], clip["width"]), (False, None, None))
            notice = self.engine.media_notice()
            self.assertIn("FFprobe and FFmpeg are not installed", notice)
            self.assertIn("Posting works without them", notice)

    def test_picture_and_preview_say_there_will_be_none(self):             # I
        self.ready()
        with mock.patch.object(previews, "ffmpeg_path", lambda: None):
            clip = self.engine.draft()["clip"]
        self.assertEqual((clip["picture_ready"], clip["preview_ready"]), (None, None))
        with mock.patch.object(previews, "state", lambda p: {"picture": False, "copy": False, "working": True, "percent": 3}):
            clip = self.engine.draft()["clip"]
        self.assertEqual((clip["picture_ready"], clip["preview_ready"]), (False, False))
        with mock.patch.object(previews, "state", lambda p: {"picture": True, "copy": False, "working": True, "percent": 3}):
            clip = self.engine.draft()["clip"]
        self.assertEqual((clip["picture_ready"], clip["preview_ready"]), (True, False))

    def test_no_notice_when_both_are_there(self):                          # E
        with mock.patch.object(media, "ffprobe_path", lambda: "x"), mock.patch.object(previews, "ffmpeg_path", lambda: "y"):
            self.assertIsNone(self.engine.media_notice())

    def test_templates_get_the_notice(self):                               # E
        with self.app.test_request_context(base_url="http://127.0.0.1:8137"):
            ctx = {}
            self.app.update_template_context(ctx)
            self.assertIn("media_notice", ctx)

    def test_video_judged_by_ending_and_first_bytes(self):                 # E
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        for name, data, expect in (("a.mp4", b"\0\0\0\x18ftypmp42xx", True), ("a.mkv", b"\x1a\x45\xdf\xa3zz", True),
                                   ("a.avi", b"RIFF\0\0\0\0AVI LIST", True), ("a.mp4", b"plain text here!", False),
                                   ("a.txt", b"\0\0\0\x18ftypmp42xx", False), ("a.png", b"\x89PNG\r\n\x1a\n", False)):
            (d / name).write_bytes(data)
            self.assertEqual(media.looks_like_video(d / name), expect, (name, data))


class StartFile(unittest.TestCase):
    def run_cmd(self, *args, env=None, cwd=None, timeout=60):
        return subprocess.run(["cmd", "/c", str(cwd / "crosspost" / "start.cmd"), *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    @unittest.skipUnless(sys.platform == "win32", "start.cmd is for Windows")
    def test_start_cmd_really_starts_and_only_that_process_is_ended(self):  # F
        port, data = free_port(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        env = {**os.environ, "CROSSPOST_PYTHON": FLASK_PYTHON}
        proc = subprocess.Popen(["cmd", "/c", str(HERE / "start.cmd"), "--data", data, "--port", str(port),
                                 "--no-browser"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, cwd=str(HERE))
        try:
            end = __import__("time").time() + 40
            mode = None
            while __import__("time").time() < end and mode is None:
                mode = start.running(port)
                __import__("time").sleep(0.3)
            self.assertEqual(mode, "pretend")
        finally:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)   # only this one
            proc.wait(10)

    @unittest.skipUnless(sys.platform == "win32", "start.cmd is for Windows")
    def test_without_a_python_that_has_flask_it_says_so_and_stays_open(self):   # F
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "crosspost").mkdir()
        shutil.copy(HERE / "start.cmd", root / "crosspost" / "start.cmd")
        system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        env = {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "PATH": system}
        if shutil.which("py", path=system) or shutil.which("python", path=system):
            self.skipTest("a Python is on the minimal path")
        r = self.run_cmd(env=env, cwd=root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needs Python 3 with Flask", r.stdout)
        self.assertIn("pip install", r.stdout)

    @unittest.skipUnless(sys.platform == "win32", "start.cmd is for Windows")
    def test_a_python_without_flask_is_passed_over(self):                  # F
        text = (HERE / "start.cmd").read_text()
        order = [text.index(x) for x in ("CROSSPOST_PYTHON", ".venv", "py -3", "python -c")]
        self.assertEqual(order, sorted(order))
        self.assertIn("import flask", text)


class RealFlag(Base):
    def serve(self, *args):
        port = free_port()
        before = len(start.current)
        t = threading.Thread(target=start.main, args=(["--port", str(port), "--data", str(self.data), "--no-browser", *args],),
                             daemon=True)
        t.start()
        self.assertTrue(self.wait_for(lambda: start.running(port)))
        self.addCleanup(start.current[before].shutdown)
        return port

    def test_default_is_pretend(self):                                     # G
        self.assertEqual(start.running(self.serve()), "pretend")

    def test_real_flag_starts_real_mode_only_then(self):                   # G
        port = self.serve("--real")
        self.assertEqual(start.running(port), "real")
        self.assertTrue((self.data / "real").exists())

    def test_the_other_mode_says_it_is_already_running(self):              # G
        for first, second in (("--real", None), (None, "--real")):
            port = free_port()
            before = len(start.current)
            args = lambda flag: ["--port", str(port), "--data", str(self.data), "--no-browser"] + ([flag] if flag else [])
            threading.Thread(target=start.main, args=(args(first),), daemon=True).start()
            self.assertTrue(self.wait_for(lambda: start.running(port)))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(start.main(args(second)), 3)
            self.assertIn("already running in", out.getvalue())
            self.assertEqual(len(start.current), before + 1)
            start.current[before].shutdown()


class OneCopy(Base):
    """X5.4: the port and a lock on the data folder come first; only then anything is sent."""
    def run_main(self, port, data, *flags):
        before = len(start.current)
        threading.Thread(target=start.main, args=(["--port", str(port), "--data", str(data), "--no-browser", *flags],),
                         daemon=True).start()
        self.assertTrue(self.wait_for(lambda: start.running(port)))
        self.addCleanup(start.current[before].shutdown)

    def test_a_busy_port_touches_nothing_and_sends_nothing(self):
        data = self.data / "other"
        first = Base.__new__(Base)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            port = s.getsockname()[1]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(start.main(["--port", str(port), "--data", str(data), "--no-browser"]), 2)
        self.assertFalse(data.exists())                                     # not even the folder was made

    def test_resume_comes_after_the_port_and_the_lock(self):
        calls, test = [], self
        from crosspost.engine import Engine
        real = Engine.resume
        with mock.patch.object(Engine, "resume", lambda eng: (calls.append((test.data / "x" / "running.lock").exists()), real(eng))), \
                mock.patch.object(start, "running", wraps=start.running):
            port = free_port()
            self.run_main(port, self.data / "x")
        self.assertEqual(calls, [True])                                     # the lock was already held

    def test_second_copy_on_the_same_data_opens_the_running_one(self):
        port, port2, data = free_port(), free_port(), self.data / "same"
        self.run_main(port, data)
        opened = []
        with mock.patch.object(start.webbrowser, "open", side_effect=opened.append):
            before = len(start.current)
            self.assertEqual(start.main(["--port", str(port2), "--data", str(data)]), 0)
        self.assertEqual(opened, [f"http://127.0.0.1:{port}/"])
        self.assertEqual(len(start.current), before)                        # no second program
        self.assertIsNone(start.running(port2))

    def test_second_copy_says_so_when_the_first_cannot_be_found(self):
        port, port2, data = free_port(), free_port(), self.data / "same"
        self.run_main(port, data)
        (data / "running.json").write_text(json.dumps({"port": free_port(), "mode": "pretend"}))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(start.main(["--port", str(port2), "--data", str(data), "--no-browser"]), 2)
        self.assertIn("already running with this data folder", out.getvalue())

    def test_the_lock_is_gone_when_the_process_ends(self):
        data = self.data / "gone"
        lock = start.hold_folder(data, 1, "pretend")
        self.assertIsNotNone(lock)
        self.assertIsNone(start.hold_folder(data, 2, "pretend"))
        lock.close()
        again = start.hold_folder(data, 3, "pretend")
        self.assertIsNotNone(again)
        again.close()
