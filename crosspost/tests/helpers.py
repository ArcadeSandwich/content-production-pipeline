import json
import socket
import tempfile
import time
import unittest
from pathlib import Path

from unittest import mock

from crosspost import clock
from crosspost.app import create_app

def future(days=30):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")


HOST = "127.0.0.1:8137"
BASE = "http://" + HOST
_connect = socket.socket.connect


REACHED = []   # every try to leave this computer; a test is red when this is not empty, even if the error was caught


def _only_here(self, address, *a):
    if not (isinstance(address, tuple) and address[0] in ("127.0.0.1", "localhost", "::1")):
        REACHED.append(str(address))   # remembered: code that swallows the error can't hide it
        raise AssertionError("the program reached out to " + str(address))
    return _connect(self, address, *a)


class Base(unittest.TestCase):
    """A fresh program in a temporary folder. Nothing may leave this computer (E1)."""
    delay = 0

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.original = Path(tmp.name) / "original.mp4"
        self.original.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"not really a video " * 5000)
        socket.socket.connect = _only_here
        self.addCleanup(setattr, socket.socket, "connect", _connect)
        REACHED.clear()
        clock._last = None
        patch = mock.patch.object(clock, "_ask_all", lambda: [time.time()] * 4)   # pretend clocks: nothing is asked
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.nothing_left_the_computer)
        self.start()

    expect_reaching_out = False   # only the test that tests the guard sets this

    def nothing_left_the_computer(self):
        if not self.expect_reaching_out:
            self.assertEqual(REACHED, [], "something tried to reach an outside address")
        REACHED.clear()

    def start(self, resume=True):
        self.app = create_app(self.data, step_delay=self.delay, retry_delay=0.01, resume=resume)
        self.engine = self.app.extensions["crosspost"]
        self.addCleanup(self.engine.stop_all)
        self.c = self.app.test_client()
        self.key = self.app.config["FORM_KEY"]

    def get(self, url, **kw):
        return self.c.get(url, base_url=BASE, **kw)

    def post(self, url, data=None, json_=None, key=True, **kw):
        headers = {"X-Form-Key": self.key} if key else {}
        headers.update(kw.pop("headers", {}))
        if json_ is not None:
            return self.c.post(url, json=json_, base_url=BASE, headers=headers, **kw)
        return self.c.post(url, data=data or {}, base_url=BASE, headers=headers, **kw)

    def draft_id(self):
        return self.engine.draft()["id"]

    def upload(self, path=None, draft=None):
        path = Path(path or self.original)
        draft = draft or self.draft_id()
        raw, uid, at = path.read_bytes(), "ab" * 16, 0
        while at < len(raw):
            piece = raw[at:at + 20000]
            r = self.c.post(f"/clip/piece?id={uid}&at={at}&draft={draft}", data=piece, base_url=BASE,
                            content_type="application/octet-stream", headers={"X-Form-Key": self.key})
            assert r.status_code == 200, r.status_code
            at += len(piece)
        return self.post("/clip/done", json_={"draft": draft, "id": uid, "name": path.name, "size": len(raw)})

    def fill(self, platforms=("youtube-pretend", "second-pretend"), title="A title", when=None, **extra):
        r = self.post("/draft", json_={"draft": self.draft_id(), "title": title, "caption": "caption",
                                       "when": when, "later": bool(when), "platforms": {p: {} for p in platforms}, **extra})
        assert r.status_code == 200, (r.status_code, r.data)

    def ready(self, **kw):
        assert self.upload().status_code == 200
        self.fill(**kw)

    def states(self, post_id):
        return {p["id"]: p["state"] for p in self.engine.post(post_id)["platforms"]}

    def settle(self):
        assert self.engine.wait_idle(20)

    def behave(self, **kw):
        for pid, b in kw.items():
            self.engine.set_behaviour(pid.replace("_", "-"), b)

    def videos(self, platform=None):
        from crosspost.platforms import pretend
        return pretend.videos(self.data / "pretend-world", platform)

    def wait_for(self, check, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if check():
                return True
            time.sleep(0.02)
        return False
