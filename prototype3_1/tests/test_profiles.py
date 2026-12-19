"""Profiles: one person can never see, change or post another person's things."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prototype3_1 import profiles
from prototype3_1.app import create_app


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.inst = Path(tmp.name) / "instance"
        self.app = create_app(self.inst, profiles=True)

    def post(self, c, url, **data):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return c.post(url, data={"csrf": "t", **data}, content_type="multipart/form-data")

    def person(self, name, pw="correct horse"):
        c = self.app.test_client()
        r = self.post(c, "/profile/new", name=name, password=pw, again=pw)
        self.assertEqual(r.status_code, 302, r.text)
        return c

    def log_in(self, name, pw, c=None, **kw):
        c = c or self.app.test_client()
        return c, self.post(c, "/login", name=name, password=pw, **kw)

    def test_every_page_needs_a_login(self):
        self.person("Ada")
        c = self.app.test_client()
        open_pages = {"login", "new_profile", "static", "logout", "act_as", "accept_invite"}
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in open_pages:
                continue
            url = rule.rule
            for arg in rule.arguments:
                url = url.replace(f"<int:{arg}>", "1")
            for method in rule.methods & {"GET", "POST"}:
                with c.session_transaction() as s:
                    s["csrf"] = "t"
                r = c.open(url, method=method, data={"csrf": "t"} if method == "POST" else None)
                self.assertEqual(r.status_code, 302, f"{method} {url}")
                self.assertIn("/login", r.headers["Location"], f"{method} {url}")
        self.assertEqual(c.get("/invite/x").status_code, 404)
        self.assertIn("/login", self.post(c, "/act-as", user_id="1").headers["Location"])
        self.assertEqual(self.post(self.person("Bo"), "/act-as", user_id="1").status_code, 404)

    def test_nothing_big_is_read_before_login(self):
        class Body(io.BytesIO):
            used = 0

            def read(self, *a):
                data = super().read(*a)
                Body.used += len(data)
                return data

            readinto = None

        c = self.app.test_client()
        r = c.post("/library/upload", input_stream=Body(b"x" * 500_000), content_length=500_000,
                   content_type="multipart/form-data; boundary=b")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Body.used, 0)
        self.assertEqual(self.post(c, "/login", name="x" * 100_000, password="x").status_code, 413)
        self.assertEqual(self.post(c, "/profile/new", name="x" * 100_000, password="x").status_code, 413)

    def test_profiles_are_separate(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        self.post(ada, "/library/upload", client_id="1", fallback="vertical", file=(io.BytesIO(b"ada"), "Ada clip.mp4"))
        self.post(ada, "/post/new", version_id="1", title="Ada post", caption="", pf_youtube="on")
        self.assertIn("Ada clip", ada.get("/library?tab=vertical").text)
        self.assertEqual(ada.get("/media/1").data, b"ada")
        self.assertEqual(ada.get("/post/1").status_code, 200)
        for url in ("/asset/1", "/media/1", "/save/1", "/post/1", "/post/1/edit"):
            self.assertEqual(bo.get(url).status_code, 404, url)
        for url in ("/post/1/send", "/post/1/publish", "/post/1/decide", "/post/1/comment", "/asset/1"):
            self.assertEqual(self.post(bo, url, title="x", body="x").status_code, 404, url)
        for url in ("/", "/library?tab=vertical", "/posts", "/activity", "/team", "/notifications"):
            self.assertNotIn("Ada", bo.get(url).text, url)
        # The same number belongs to each person's own clip.
        self.post(bo, "/library/upload", client_id="1", fallback="vertical", file=(io.BytesIO(b"bo"), "Bo clip.mp4"))
        self.assertEqual(bo.get("/media/1").data, b"bo")
        self.assertEqual(ada.get("/media/1").data, b"ada")

    def test_log_in_and_out(self):
        self.person("Ada  Lovelace")
        c, r = self.log_in("ada lovelace", "wrong password")
        self.assertIn("Wrong name or password", r.text)
        self.assertEqual(self.log_in("Nobody", "wrong password")[1].status_code, 200)
        c, r = self.log_in("ada lovelace", "correct horse")
        self.assertEqual(r.status_code, 302)
        self.assertIn("Log out Ada Lovelace", c.get("/").text)
        old = c.get_cookie("p31_session").value
        self.post(c, "/logout")
        self.assertEqual(c.get("/").status_code, 302)
        c.set_cookie("p31_session", old)
        self.assertEqual(c.get("/").status_code, 302, "a copied cookie must stop working after logging out")

    def test_open_profile(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        c = self.app.test_client()
        self.assertNotIn("Continue as", c.get("/login").text)
        self.assertIn("needs its password", self.post(c, "/login", pick="1").text)
        self.assertEqual(c.get("/").status_code, 302)
        self.post(ada, "/settings/open", on="1", password="wrong password")
        self.assertNotIn("Continue as", c.get("/login").text)
        self.post(ada, "/settings/open", on="1", password="correct horse")
        page = c.get("/login").text
        self.assertIn("Continue as Ada", page)
        self.assertNotIn("Continue as Bo", page)
        for wrong in ("2", "99", "x", ""):   # 2 is Bo, who did not switch it on
            self.assertEqual(self.post(c, "/login", pick=wrong).status_code, 200, wrong)
        self.assertEqual(c.post("/login", data={"pick": "1"}).status_code, 400)   # not from another website
        self.assertTrue(self.post(c, "/login?next=/settings", pick="1").headers["Location"].endswith("/settings"))
        self.assertIn("Log out Ada", c.get("/").text)
        self.post(ada, "/settings/open", on="0", password="correct horse")
        self.assertEqual(c.get("/").status_code, 302, "closing logs the others out")
        self.assertNotIn("Continue as", c.get("/login").text)
        self.assertEqual(ada.get("/").status_code, 200)
        self.assertEqual(bo.get("/").status_code, 200)

    def test_accounts_from_before_open_profiles(self):
        self.person("Ada")
        con = profiles.sqlite3.connect(self.inst / "accounts.db")
        con.execute("ALTER TABLE profiles DROP COLUMN open")
        con.commit()
        con.close()
        self.app = create_app(self.inst, profiles=True)
        self.assertNotIn("Continue as", self.app.test_client().get("/login").text)
        self.assertEqual(self.log_in("Ada", "correct horse")[1].status_code, 302)

    def test_names_and_passwords(self):
        self.person("Ada")
        c = self.app.test_client()
        for name, pw, again, text in (("ADA ", "correct horse", "correct horse", "taken"), ("Bo", "short", "short", "at least 8"),
                                      ("Bo", "correct horse", "other horse", "not the same"),
                                      ("Bo", "x" * 201, "x" * 201, "too long"), ("../x/y", "correct horse", "correct horse", "Pick a name"),
                                      (" ", "correct horse", "correct horse", "Pick a name")):
            r = self.post(c, "/profile/new", name=name, password=pw, again=again)
            self.assertEqual(r.status_code, 200)
            self.assertIn(text, r.text)
        for name in ("हिन्दी", "ภาษาไทย", "Bjørn_2"):
            self.person(name)
        self.assertNotIn(b"correct horse", (self.inst / "accounts.db").read_bytes())

    def test_guessing_is_limited(self):
        self.person("Ada")
        self.person("Bo")
        for _ in range(profiles.LIMITS["pair"]):
            self.assertIn("Wrong name", self.log_in("Ada", "wrong password")[1].text)
        self.assertIn("Too many tries", self.log_in("ADA", "correct horse")[1].text)
        self.assertEqual(self.log_in("Bo", "correct horse")[1].status_code, 302, "others can still log in")
        later = profiles.time.time() + profiles.WINDOW + 1
        with mock.patch.object(profiles.time, "time", return_value=later):
            self.assertEqual(self.log_in("Ada", "correct horse")[1].status_code, 302)

    def test_owner_is_not_locked_out(self):
        ada = self.person("Ada")
        self.post(ada, "/logout")
        for i in range(profiles.LIMITS["name"]):
            self.log_in("Ada", "wrong password", environ_base={"REMOTE_ADDR": f"10.0.0.{i}"})
        new = {"REMOTE_ADDR": "10.0.1.1"}
        self.assertIn("Too many tries", self.log_in("Ada", "correct horse", environ_base=new)[1].text)
        self.assertEqual(self.log_in("Ada", "correct horse", ada)[1].status_code, 302)
        # Knowing the browser is no free pass for guessing, and says nothing about other profiles.
        self.post(ada, "/logout")
        for _ in range(profiles.LIMITS["pair"]):
            self.assertIn("Wrong name", self.log_in("Ada", "wrong password", ada)[1].text)
        self.assertIn("Too many tries", self.log_in("Ada", "correct horse", ada)[1].text)
        self.assertEqual(ada.get("/").status_code, 302)

    def test_background_buttons_notice_a_lost_login(self):
        r = self.app.test_client().post("/version/1/marks", json={"t": 1}, headers={"X-CSRF": "t"})
        self.assertEqual(r.status_code, 401)

    def test_one_lost_folder_does_not_stop_the_others(self):
        ada, bo = self.person("Ada"), self.person("Bo")
        folder = next(p.parent for p in self.inst.glob("profiles/*/app.db")
                      if b"Ada" in p.read_bytes())
        folder.rename(self.inst / "moved")
        self.assertEqual(ada.get("/").status_code, 302)
        with self.assertLogs("prototype3_1.app", "ERROR"):
            self.app = create_app(self.inst, profiles=True)
        self.assertEqual(self.log_in("Bo", "correct horse")[1].status_code, 302)
        self.assertIn("data is missing", self.log_in("Ada", "correct horse")[1].text)
        self.assertFalse(folder.exists())

    def test_next_page_stays_on_the_site(self):
        self.person("Ada")
        for nxt, goes in (("/posts", "/posts"), ("//evil.test", "/"), ("/\\evil.test", "/"), ("https://evil.test", "/")):
            c = self.app.test_client()
            with c.session_transaction() as s:
                s["csrf"] = "t"
            r = c.post("/login", query_string={"next": nxt}, data={"csrf": "t", "name": "Ada", "password": "correct horse"})
            self.assertEqual(r.headers["Location"], goes)

    def test_cookie_and_old_data(self):
        c = self.app.test_client()
        r = c.get("/login", base_url="https://example.test")
        self.assertIn("Secure", r.headers["Set-Cookie"])
        self.assertIn("HttpOnly", r.headers["Set-Cookie"])
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        # A cookie from the old test mode does not count as a login.
        with c.session_transaction() as s:
            s["uid"] = 1
        self.assertEqual(c.get("/").status_code, 302)

    def test_profiles_survive_a_restart(self):
        self.person("Ada")
        self.app = create_app(self.inst, profiles=True)
        self.assertEqual(self.log_in("Ada", "correct horse")[1].status_code, 302)


if __name__ == "__main__":
    unittest.main()
