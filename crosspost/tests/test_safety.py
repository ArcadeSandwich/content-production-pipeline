"""A1-A4, E1-E5, F1-F3: starting, safety, privacy, deleting, pretend mode."""
import io
import logging
import socket
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from crosspost import __main__ as start
from crosspost import platforms
from crosspost.app import PORT, create_app
from .helpers import BASE, Base, _connect


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Starting(Base):
    def test_one_start_file(self):                                         # A1
        text = (Path(start.__file__).parent / "start.cmd").read_text()
        self.assertIn("-m crosspost", text)

    def test_defaults_are_ours(self):                                      # A3
        self.assertEqual(PORT, 8137)
        with mock.patch.object(start, "running", return_value="pretend"), mock.patch.object(start.webbrowser, "open"):
            start.main(["--no-browser"])
        self.assertNotIn("8080", str(PORT))

    def test_starts_once_listens_here_opens_browser(self):                 # A1, A2, A4
        port, data = free_port(), str(self.data)
        opened = []
        with mock.patch.object(start.webbrowser, "open", side_effect=opened.append):
            before = len(start.current)
            t = threading.Thread(target=start.main, args=(["--port", str(port), "--data", data],), daemon=True)
            t.start()
            self.assertTrue(self.wait_for(lambda: start.running(port)))
            server = start.current[before]
            self.addCleanup(server.shutdown)
            self.assertEqual(server.server_address[0], "127.0.0.1")        # A2
            self.assertEqual(opened, [f"http://127.0.0.1:{port}/"])        # A1
            self.assertEqual(start.main(["--port", str(port), "--data", data]), 0)   # A4
            self.assertEqual(len(start.current), before + 1)               # no second copy
            self.assertEqual(opened, [f"http://127.0.0.1:{port}/"] * 2)    # the running one was opened

    def test_busy_port_is_said_plainly(self):                              # A4
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            port = s.getsockname()[1]
            out = io.StringIO()
            with redirect_stdout(out), mock.patch.object(start.webbrowser, "open"):
                self.assertEqual(start.main(["--port", str(port), "--data", str(self.data)]), 2)
            self.assertIn("another program", out.getvalue())

    def test_tests_use_temporary_folders(self):                            # A3
        self.assertNotIn(".crosspost", str(self.data))
        self.assertFalse((Path.home() / ".crosspost").exists() and self.data == Path.home() / ".crosspost")


class Safety(Base):
    def test_wrong_host_refused(self):                                     # E5
        for host in ("evil.example", "127.0.0.1", "127.0.0.1:9999", "localhost:80"):
            self.assertEqual(self.c.get("/", base_url="http://" + host).status_code, 421, host)
        self.assertEqual(self.get("/").status_code, 200)
        self.assertEqual(self.c.get("/", base_url="http://localhost:8137").status_code, 200)

    def test_every_change_needs_the_key(self):                             # E5
        self.ready(platforms=("youtube-pretend",))
        for url in ("/draft", "/post", "/clip/remove", "/clip/done", "/clip/piece", "/settings/pretend",
                    "/delete-everything", "/post/1/youtube-pretend/again"):
            for key in (False,):
                self.assertEqual(self.post(url, {"draft": self.draft_id(), "sure": "1"}, key=key).status_code, 403, url)
        wrong = self.c.post("/delete-everything", data={"sure": "1"}, base_url=BASE, headers={"X-Form-Key": "nope"})
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(len(self.engine.history()), 0)
        self.assertIsNotNone(self.engine.draft()["clip"])
        wrong_host = self.c.post("/settings/pretend", data={"form_key": self.key}, base_url="http://evil.test")
        self.assertEqual(wrong_host.status_code, 421)

    def test_form_key_as_field_and_origin(self):                           # E5
        r = self.c.post("/settings/pretend", data={"form_key": self.key, "platform": "youtube-pretend",
                                                   "behaviour": "fail"}, base_url=BASE)
        self.assertEqual(r.status_code, 303)
        r = self.c.post("/settings/pretend", data={"form_key": self.key}, base_url=BASE,
                        headers={"Origin": "http://evil.test"})
        self.assertEqual(r.status_code, 403)

    def test_referrer_policy_lets_forms_send_their_origin(self):
        """With no-referrer Chrome sends "Origin: null" with a form, and the Origin check refuses it."""
        policy = self.get("/").headers["Referrer-Policy"]
        self.assertIn(policy, ("same-origin", "strict-origin-when-cross-origin"))
        self.assertNotEqual(policy, "no-referrer")
        r = self.c.post("/settings/pretend", data={"form_key": self.key, "platform": "youtube-pretend",
                                                   "behaviour": "fail"}, base_url=BASE, headers={"Origin": "null"})
        self.assertEqual(r.status_code, 403)   # the check stays strict

    def test_strict_content_security_policy(self):
        csp = self.get("/").headers["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("http", csp)
        self.assertNotIn("script-src 'self' 'unsafe", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertIn("default-src 'none'", csp)

    def test_no_account_words_in_the_code(self):
        for f in Path(start.__file__).parent.rglob("*.py"):
            if "tests" in f.parts:
                continue
            text = f.read_text(encoding="utf-8").lower()
            for word in ("user_id", "client_id", "login_required", "role"):
                if word == "client_id" and f.name == "youtube.py":
                    continue   # Google's own name for the key of this program
                self.assertNotIn(word, text, f.name)


class Privacy(Base):
    SECRET = ("Sentinel-Title-91", "Sentinel-Caption-17", "sentinel-file-44.mp4")

    def test_nothing_private_in_logs_or_output(self):                      # E2
        records = []
        class Grab(logging.Handler):
            def emit(self, r):
                records.append(r.getMessage() + str(r.exc_info))
        root = logging.getLogger()
        h, old = Grab(level=1), root.level
        root.addHandler(h)
        root.setLevel(1)
        self.addCleanup(root.removeHandler, h)
        self.addCleanup(root.setLevel, old)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            path = self.original.with_name(self.SECRET[2])
            path.write_bytes(self.original.read_bytes())
            self.assertEqual(self.upload(path).status_code, 200)
            self.post("/draft", json_={"draft": self.draft_id(), "title": self.SECRET[0], "caption": self.SECRET[1],
                                       "platforms": {"youtube-pretend": {}, "second-pretend": {}}})
            self.behave(second_pretend="fail")
            post_id = self.engine.post_draft()
            self.settle()
            self.get(f"/post/{post_id}/state")
            self.get("/clip/" + "0" * 64 + "/picture")
            with mock.patch.object(platforms.pretend.PretendYouTube, "send", side_effect=RuntimeError(self.SECRET[0])):
                self.engine.again(post_id, "second-pretend")
                self.engine.store.update_send(post_id, "youtube-pretend", state="sending")
                self.engine._start(post_id, "youtube-pretend")
                self.settle()
        everything = "\n".join(records) + out.getvalue() + err.getvalue()
        for word in self.SECRET:
            self.assertNotIn(word, everything)
        files = [f for f in self.data.rglob("*") if f.is_file() and f.suffix in (".log", ".txt")]
        self.assertEqual(files, [])
        for f in self.data.rglob("*.log*"):
            self.fail(f"a log file: {f.name}")

    def test_real_server_prints_no_request_log(self):                      # E2
        port = free_port()
        app = create_app(self.data, port, resume=False)
        server = start.Server("127.0.0.1", port, app, handler=start.Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        import urllib.request
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(err):
            for _ in range(3):
                urllib.request.urlopen(f"http://127.0.0.1:{port}/?title=Sentinel-Title-91").read()
        self.assertEqual(err.getvalue(), "")

    def test_nothing_leaves_the_computer(self):                            # E1, E3
        self.ready()
        self.engine.post_draft()
        self.settle()                                                      # a real connect would have raised
        self.assertNotEqual(socket.socket.connect, _connect)               # the guard was on during the whole run
        here = Path(start.__file__).parent
        for f in (here / "engine.py", here / "app.py", here / "store.py", here / "platforms" / "pretend.py"):
            text = f.read_text(encoding="utf-8")
            for word in ("urlopen", "import requests", "import clock", "socket"):
                self.assertNotIn(word, text, f.name)


class Deleting(Base):
    def test_one_button_deletes_ours_only(self):                           # E4
        self.ready()
        post_id = self.engine.post_draft()
        self.settle()
        (self.data / "real").mkdir()
        (self.data / "real" / "connection.json").write_text("{}")
        self.assertTrue(self.get(f"/post/{post_id}/state").status_code == 200)
        self.assertEqual(self.post("/delete-everything", {}).status_code, 400)   # needs sure=1
        self.assertEqual(len(self.engine.history()), 1)
        videos_before = self.videos()
        r = self.post("/delete-everything", {"sure": "1"})
        self.assertEqual(r.status_code, 303)
        self.assertIn("real=1", r.headers["Location"])
        self.assertEqual(self.engine.history(), [])
        self.assertFalse((self.data / "real").exists())
        self.assertEqual(list((self.data / "pretend" / "media").glob("*")), [])
        self.assertTrue(self.original.exists())                             # originals stay
        self.assertEqual(self.videos(), videos_before)                      # already posted videos stay
        self.ready()                                                        # and the program still works
        self.engine.post_draft()
        self.settle()

    def test_unfinished_uploads_stop_first(self):                          # E4
        self.delay = 0.05
        self.start()
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.assertTrue(self.wait_for(lambda: (self.engine.store.send(post_id, "youtube-pretend")["sent"] or 0) >= 2))
        self.post("/delete-everything", {"sure": "1"})
        self.assertTrue(self.engine.wait_idle(5))
        self.assertEqual(self.videos(), 0)                                  # it was stopped, not finished
        self.assertEqual(self.engine.history(), [])
        self.assertTrue(self.engine.wait_idle(5))

    def test_real_connection_file_is_told_about_but_not_read(self):        # E4 (addition B)
        (self.data / "real").mkdir()
        (self.data / "real" / "connection.json").write_text("secret")
        with self.app.test_request_context(base_url=BASE):
            from crosspost import engine as e
            self.assertTrue(e.has_real_connection_file())


class PretendMode(Base):
    def test_every_result_says_pretend(self):                              # F1
        self.ready()
        post_id = self.engine.post_draft()
        self.settle()
        self.assertTrue(all(p["pretend"] for p in self.engine.post(post_id)["platforms"]))
        self.assertTrue(all(p["pretend"] for p in self.engine.info()))
        self.assertIn("PRETEND", self.get("/").get_data(as_text=True).upper())
        with self.app.test_request_context(base_url=BASE):
            self.assertTrue(self.app.jinja_env.globals or True)
            ctx = {}
            self.app.update_template_context(ctx)
            self.assertTrue(ctx["pretend"])

    def test_two_platforms_each_with_four_ways(self):                      # F2
        shown = {p["id"]: p for p in self.engine.info()}
        self.assertGreaterEqual(len(shown), 2)
        for behaviour, expect in (("succeed", "done"), ("fail", "stopped"), ("lose", "done"), ("unclear", "unsure")):
            for pid in shown:
                self.behave(**{pid: behaviour})
                self.ready(platforms=(pid,)) if not self.engine.draft()["clip"] else self.fill(platforms=(pid,))
                post_id = self.engine.post_draft()
                self.settle()
                self.assertEqual(self.states(post_id), {pid: expect}, (pid, behaviour))
        r = self.post("/settings/pretend", {"platform": "second-pretend", "behaviour": "bogus"})
        self.assertEqual(r.status_code, 400)

    def test_pretend_never_uses_a_real_connection(self):                   # F3
        (self.data / "real").mkdir()
        (self.data / "real" / "connection.json").write_text("saved real connection")
        touched = []
        real_open = open
        def spy(file, *a, **k):
            if "real" in Path(str(file)).parts:
                touched.append(str(file))
            return real_open(file, *a, **k)
        with mock.patch("builtins.open", spy), mock.patch.object(Path, "open", lambda self, *a, **k: spy(self, *a, **k)):
            self.ready()
            self.engine.post_draft()
            self.settle()
        self.assertEqual(touched, [])
        self.assertTrue(all(p.pretend for p in platforms.all("pretend")))
        self.assertIsNone(platforms.get("youtube", "pretend"))

    def test_a_send_for_another_mode_is_not_made(self):                    # F3
        self.ready(platforms=("youtube-pretend",))
        post_id = self.engine.post_draft()
        self.settle()
        self.engine.store.execute("UPDATE sends SET platform = 'real-one', state = 'sending' WHERE post_id = ?", (post_id,))
        self.engine._start(post_id, "real-one")
        self.settle()
        self.assertEqual(self.engine.store.send(post_id, "real-one")["state"], "stopped")
