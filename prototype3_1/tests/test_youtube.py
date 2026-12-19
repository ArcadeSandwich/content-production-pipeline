"""Connecting YouTube, with a pretend Google. Nothing here goes on the internet."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from prototype3_1 import locked, profiles, youtube
from prototype3_1.app import create_app

HOME = "https://site.test"
BACK = HOME + "/youtube/callback"


class Google:
    """Answers like Google does."""
    def __init__(self):
        self.calls = []
        self.scope = " ".join(youtube.SCOPES)
        self.refresh = (200, {"access_token": "one-hour"})
        self.channels = (200, {"items": [{"id": "UC1", "snippet": {"title": "Ada <b>Music</b>"}}]})
        self.revoke = (200, {})

    def __call__(self, url, form=None, token=None):
        self.calls.append((url, form, token))
        if url == youtube.CHANNEL_URL:
            return self.channels
        if url == youtube.REVOKE_URL:
            return self.revoke
        if form["grant_type"] == "refresh_token":
            return self.refresh
        return 200, {"access_token": "one-hour", "refresh_token": "SECRET-TOKEN", "scope": self.scope}


class YouTube(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.inst, self.private = Path(tmp.name) / "instance", Path(tmp.name) / "private"
        self.private.mkdir()
        (self.private / "google-client.json").write_text(json.dumps(
            {"web": {"client_id": "id", "client_secret": "WEBSITE-SECRET", "redirect_uris": [BACK]}}))
        self.app = create_app(self.inst, profiles=True, google_dir=self.private)
        self.google = Google()
        patch = mock.patch.object(youtube, "_send", self.google)
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, c, url, base_url=HOME, follow=False, **data):
        with c.session_transaction(base_url=base_url) as s:
            s["csrf"] = "t"
        return c.post(url, data={"csrf": "t", **data}, base_url=base_url, follow_redirects=follow)

    def person(self, name):
        c = self.app.test_client()
        self.assertEqual(self.post(c, "/profile/new", name=name, password="correct horse",
                                   again="correct horse").status_code, 302)
        return c

    def get(self, c, url):
        return c.get(url, base_url=HOME, follow_redirects=True)

    def go_to_google(self, c):
        r = self.post(c, "/youtube/connect")
        self.assertTrue(r.headers["Location"].startswith(youtube.PERMISSION_PAGE), r.headers["Location"])
        return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["Location"]).query).items()}

    def connect(self, c):
        return self.get(c, "/youtube/callback?code=abc&state=" + self.go_to_google(c)["state"])

    def files(self):
        return list((self.private / "youtube").glob("*"))

    def test_connect_and_disconnect(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        asked = self.go_to_google(ada)
        self.assertEqual(asked["redirect_uri"], BACK)
        self.assertEqual(asked["access_type"], "offline")
        self.assertEqual(asked["code_challenge_method"], "S256")
        page = self.connect(ada).text
        self.assertIn("YouTube is connected: Ada &lt;b&gt;Music&lt;/b&gt;", page)
        self.assertNotIn("SECRET", page)
        self.assertEqual(len(self.files()), 1)   # and no half-written files
        # Nobody else gets the channel, and the token is nowhere in the website's own data.
        self.assertNotIn("Music", self.get(bo, "/settings").text)
        self.assertIn("not connected yet", self.post(bo, "/youtube/check", follow=True).text)
        for path in self.inst.parent.rglob("*"):   # the private folder too: what is saved there is locked
            if path.is_file():
                self.assertNotIn(b"SECRET-TOKEN", path.read_bytes(), path)
        self.post(bo, "/youtube/disconnect")
        self.assertEqual(len(self.files()), 1)
        self.assertIn("works", self.post(ada, "/youtube/check", follow=True).text)
        self.assertIn("YouTube is disconnected.", self.post(ada, "/youtube/disconnect", follow=True).text)
        self.assertEqual(self.google.calls[-1][:2], (youtube.REVOKE_URL, {"token": "SECRET-TOKEN"}))
        self.assertEqual(self.files(), [])

    def test_only_the_browser_that_started_can_finish(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        state = self.go_to_google(ada)["state"]
        for c, query in ((bo, "state=" + state), (ada, "state=wrong"), (ada, "state=" + state)):   # last: used up
            self.assertIn("another window", self.get(c, "/youtube/callback?code=abc&" + query).text)
        self.go_to_google(ada)
        self.assertIn("another window", self.get(ada, "/youtube/callback?code=abc&state=%C3%A6").text)
        state = self.go_to_google(ada)["state"]
        with mock.patch.object(youtube.time, "time", return_value=youtube.time.time() + 16 * 60):
            self.assertIn("took too long", self.get(ada, "/youtube/callback?code=abc&state=" + state).text)
        self.assertEqual(self.google.calls, [])
        self.assertEqual(self.files(), [])

    def test_clear_messages(self):
        ada = self.person("Ada")
        state = self.go_to_google(ada)["state"]
        self.assertIn("permission was not given",
                      self.get(ada, "/youtube/callback?error=access_denied&state=" + state).text)
        self.google.scope = youtube.SCOPES[0]
        self.assertIn("both boxes", self.connect(ada).text)
        self.google.scope = " ".join(youtube.SCOPES)
        self.google.channels = (200, {"items": []})
        self.assertIn("no YouTube channel", self.connect(ada).text)
        self.google.channels = (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        self.assertIn("daily limit", self.connect(ada).text)
        self.assertEqual(self.files(), [])
        self.assertIn("Open it at " + HOME, self.get(ada, "/settings") and self.other_address())

    def other_address(self):
        c, base = self.app.test_client(), "http://localhost"
        self.post(c, "/profile/new", base_url=base, name="Cy", password="correct horse", again="correct horse")
        return self.post(c, "/youtube/connect", base_url=base, follow=True).text

    def test_the_lock(self):
        ada, key = self.person("Ada"), self.private / "saved-connections.key"
        self.connect(ada)
        good = key.read_bytes()
        self.app = create_app(self.inst, profiles=True, google_dir=self.private)   # the website starts again
        self.post(ada, "/login", name="Ada", password="correct horse")
        self.assertIn("works", self.post(ada, "/youtube/check", follow=True).text)
        self.assertEqual(key.read_bytes(), good)
        # Without the right key nothing opens, the page still loads, and the key is not replaced.
        key.write_bytes(b"not a key")
        self.assertNotIn("Music", self.get(ada, "/settings").text)
        asked = len(self.google.calls)
        self.assertIn("lock the permission safely", self.post(ada, "/youtube/connect", follow=True).text)
        self.assertEqual((key.read_bytes(), len(self.google.calls)), (b"not a key", asked))
        # A new key can't open the old file, but connecting again works.
        key.unlink()
        self.assertNotIn("Music", self.get(ada, "/settings").text)
        self.connect(ada)
        self.assertIn("works", self.post(ada, "/youtube/check", follow=True).text)

    @unittest.skipUnless(locked.WINDOWS, "only on Windows")
    def test_windows_key_is_not_in_the_open(self):
        key = self.private / "saved-connections.key"
        data = locked.lock(key, b"hello")
        self.assertEqual(locked.unlock(key, data), b"hello")
        with self.assertRaises(ValueError):
            locked.Fernet(key.read_bytes())

    def test_key_outside_windows(self):
        key = self.private / "saved-connections.key"
        with mock.patch.object(locked, "WINDOWS", False):
            data = locked.lock(key, b"hello")
            self.assertEqual(locked.unlock(key, data), b"hello")
            locked.Fernet(key.read_bytes())

    def test_ended_connection(self):
        ada = self.person("Ada")
        self.connect(ada)
        self.google.refresh = (503, {})
        self.assertIn("Try again in a few minutes", self.post(ada, "/youtube/check", follow=True).text)
        self.assertIn("Check connection", self.get(ada, "/settings").text)
        self.google.refresh = (400, {"error": "invalid_grant"})
        page = self.post(ada, "/youtube/check", follow=True).text
        self.assertIn("Google ended this connection", page)
        self.assertIn("Connect YouTube</button>", page)
        self.google.refresh = (200, {"access_token": "one-hour"})
        self.connect(ada)
        self.assertNotIn("Google ended this connection", self.get(ada, "/settings").text)

    def test_without_the_google_key(self):
        (self.private / "google-client.json").unlink()
        ada = self.person("Ada")
        self.assertIn("key is missing", self.get(ada, "/settings").text)
        self.assertIn("key is missing", self.post(ada, "/youtube/connect", follow=True).text)
        self.app = create_app(self.inst, profiles=True)
        bo = self.person("Bo")
        self.assertIn("key is missing", self.get(bo, "/settings").text)
        self.assertEqual(self.post(bo, "/youtube/disconnect").status_code, 302)
        old = create_app(self.inst / "old", require_login=False)
        self.assertEqual(old.test_client().get("/settings").status_code, 404)

    def test_change_password_logs_out_the_others(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        phone = self.app.test_client()
        self.post(phone, "/login", name="Ada", password="correct horse")
        self.assertIn("on 1 other browser.", self.get(ada, "/settings").text)
        for old, new, again, say in (("wrong", "new password", "new password", "not your password now"),
                                     ("correct horse", "short", "short", "at least 8"),
                                     ("correct horse", "new password", "other password", "not the same")):
            self.assertIn(say, self.post(ada, "/settings/password", follow=True, old=old, new=new, again=again).text)
        self.assertEqual(phone.get("/settings", base_url=HOME).status_code, 200)
        self.assertIn("password is changed", self.post(ada, "/settings/password", follow=True, old="correct horse",
                                                       new="new password", again="new password").text)
        self.assertEqual(phone.get("/settings", base_url=HOME).status_code, 302)
        self.assertEqual(bo.get("/settings", base_url=HOME).status_code, 200)
        self.assertEqual(self.post(phone, "/login", name="Ada", password="correct horse").status_code, 200)
        self.assertEqual(self.post(phone, "/login", name="Ada", password="new password").status_code, 302)
        self.post(ada, "/settings/log-out-others")
        self.assertEqual(phone.get("/settings", base_url=HOME).status_code, 302)
        self.assertEqual(ada.get("/settings", base_url=HOME).status_code, 200)
        self.assertEqual(bo.get("/settings", base_url=HOME).status_code, 200)
        for _ in range(profiles.LIMITS["pair"]):
            self.post(ada, "/settings/password", old="wrong", new="new password", again="new password")
        self.assertIn("Too many tries", self.post(ada, "/settings/password", follow=True, old="new password",
                                                  new="third password", again="third password").text)


if __name__ == "__main__":
    unittest.main()
