"""X5.8: the tests' own guards must turn red when something is wrong."""
import socket
import unittest
import urllib.request
from unittest import mock

from crosspost import platforms, previews
from crosspost.platforms import Platform, register, unregister
from .helpers import REACHED, Base


class OutsideAddress(Base):
    expect_reaching_out = True

    def test_a_swallowed_attempt_to_leave_is_still_seen(self):             # E1
        try:
            urllib.request.urlopen("http://203.0.113.9/", timeout=1)   # code that catches everything ...
        except Exception:
            pass
        self.assertEqual(len(REACHED), 1)                                  # ... is still seen by the guard

    def test_the_guard_turns_a_test_red(self):
        class Probe(Base):
            def runTest(self):
                try:
                    socket.create_connection(("203.0.113.9", 80), timeout=1)
                except Exception:
                    pass
        result = unittest.TestResult()
        Probe().run(result)
        self.assertEqual(len(result.failures) + len(result.errors), 1)


class Previews(Base):
    def test_ffmpeg_may_open_only_local_files(self):                       # E1
        seen = []
        class Stop(Exception):
            pass
        def popen(cmd, **kw):
            seen.append(cmd)
            raise Stop
        path = self.data / "x.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0\0\0\x18ftypmp42")
        with mock.patch.object(previews.subprocess, "Popen", popen), \
                mock.patch.object(previews, "ffmpeg_path", lambda: "ffmpeg"):
            with self.assertRaises(Stop):
                previews._run(path, path.with_suffix(".poster.jpg"), [], [])
        cmd = seen[0]
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file,pipe")
        formats = cmd[cmd.index("-format_whitelist") + 1].split(",")
        for network in ("hls", "dash", "concat", "rtsp", "http", "tcp"):
            self.assertNotIn(network, formats)


class PretendHasNoRealPlatform(Base):
    def test_a_real_platform_never_shows_up_in_pretend_mode(self):         # F3
        class Fake(Platform):
            id, label, pretend = "fake-real", "Fake", False
        register(Fake)
        self.addCleanup(unregister, Fake)
        self.assertNotIn("fake-real", [p.id for p in platforms.all("pretend")])
        self.assertNotIn("fake-real", [p["id"] for p in self.engine.info()])
        self.assertIn("fake-real", [p.id for p in platforms.all("real")])
        self.assertIsNone(self.engine.platform("fake-real"))
        self.assertEqual([p.id for p in platforms.all("pretend") if not p.pretend], [])
        self.assertTrue(all(p.pretend for p in self.engine.platforms()))
        self.post("/post", {"draft": self.draft_id()})
        self.assertEqual(self.engine.history(), [])
