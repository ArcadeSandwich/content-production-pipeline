"""A pretend Google and a pretend YouTube for the real-mode tests. Nothing here goes on the internet."""
import json
import time
from unittest import mock

from crosspost import clock, previews
from crosspost.app import create_app
from crosspost.platforms import Lost, youtube
from .helpers import Base

KEY = {"installed": {"client_id": "test-client", "client_secret": "test-secret",
                     "redirect_uris": ["http://localhost"]}}
REFRESH = "refresh-secret-123"


class PretendGoogle:
    """Answers like Google and keeps uploads like YouTube does. trouble: {request number: what goes wrong}."""
    def __init__(self):
        self.uploads, self.videos, self.log, self.trouble = {}, [], [], {}
        self.forms, self.revoked, self.token_ok = [], [], True

    def __call__(self, method, url, token=None, data=None, headers=None, form=None):
        headers = headers or {}
        n = len(self.log)
        trouble = self.trouble.get(n)
        self.log.append((method, url.split("?")[0], headers.get("Content-Range")))
        if url == youtube.TOKEN_URL:
            self.forms.append(form)
            if form["grant_type"] == "authorization_code":
                return 200, {}, {"access_token": "one-hour", "refresh_token": REFRESH,
                                 "scope": " ".join(youtube.SCOPES)}
            return (200, {}, {"access_token": "one-hour"}) if self.token_ok else (400, {}, {"error": "invalid_grant"})
        if url == youtube.REVOKE_URL:
            self.revoked.append(form["token"])
            if trouble == "lost before":
                raise Lost("test")
            return 200, {}, {}
        if url.startswith(youtube.CHANNEL_URL.split("?")[0]):
            return 200, {}, {"items": [{"id": "UC1", "snippet": {"title": "My channel"}}]}
        if trouble == "lost before":
            raise Lost("test")
        if isinstance(trouble, tuple):
            return trouble[0], {}, trouble[1]
        answer = self.answer(method, url, data, headers)
        if trouble == "lost after":
            raise Lost("test")
        return answer

    def answer(self, method, url, data, headers):
        if method == "POST":
            address = f"https://www.googleapis.com/upload/{len(self.uploads)}"
            self.uploads[address] = {"about": json.loads(data), "size": int(headers["X-Upload-Content-Length"]),
                                     "data": b"", "id": None}
            return 200, {"Location": address}, {}
        up = self.uploads.get(url)
        if up is None:
            return 404, {}, {}
        what, size = headers["Content-Range"].removeprefix("bytes ").split("/")
        assert int(size) == up["size"], headers
        if what != "*":
            assert int(what.split("-")[0]) == len(up["data"]), headers
            up["data"] += data
        if len(up["data"]) < up["size"]:
            return 308, {"Range": f"bytes=0-{len(up['data']) - 1}"} if up["data"] else {}, {}
        if up["id"] is None:
            up["id"] = f"video{len(self.videos)}"
            self.videos.append(up)
        return 200, {}, {"id": up["id"]}


class RealBase(Base):
    """Real mode with a pretend Google. The key file is there and YouTube is connected."""
    connected, with_key = True, True

    def start(self, resume=True):
        self.app = create_app(self.data, mode="real", step_delay=self.delay, retry_delay=0.001, resume=resume)
        self.engine = self.app.extensions["crosspost"]
        self.addCleanup(self.engine.stop_all)
        self.c = self.app.test_client()
        self.key = self.app.config["FORM_KEY"]
        self.home = self.engine.home

    def setUp(self):
        self.google = self.__dict__.setdefault("google", PretendGoogle())
        self.now = time.time()
        self._real_google = youtube.google
        for patch in (mock.patch.object(youtube, "google", self.google), mock.patch.object(youtube, "PIECE", 20000),
                      mock.patch.object(previews, "probe", lambda p: {"width": 1080, "height": 1920, "duration": 5}),
                      mock.patch.object(previews, "ffmpeg_path", lambda: None),
                      mock.patch.object(clock, "_ask_all", lambda: [time.time()] * 4)):
            patch.start()
            self.addCleanup(patch.stop)
        clock._last = None
        super().setUp()
        if self.with_key:
            (self.home / "google-client.json").write_text(json.dumps(KEY))
        if self.connected:
            youtube._save(self.home, {"channel_id": "UC1", "channel": "My channel", "refresh_token": REFRESH,
                                      "connected": "2026-12-19T00:00:00+00:00", "ended": False})

    def uploads(self):
        return [r for r in self.google.log if r[0] == "PUT" and r[2] and not r[2].startswith("bytes */")]

    def asks(self):
        return [r for r in self.google.log if r[2] and r[2].startswith("bytes */")]

    def post_now(self, **kw):
        self.ready(platforms=("youtube",), **kw)
        return self.engine.post_draft()
