"""X7: the draft's time, notices, one-step posting, start.cmd with brackets, .mts files."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from crosspost import engine as engine_module
from crosspost import media
from .helpers import Base, future
from .test_start import HERE


class TheTime(Base):
    def draft_time(self, value, later=True):
        return self.post("/draft", json_={"draft": self.draft_id(), "when": value, "later": later})

    def test_a_time_that_cannot_be_used_is_refused_and_the_saved_one_stays(self):    # X7.1
        good = future(10)
        self.assertEqual(self.draft_time(good).status_code, 200)
        for bad in ("0002-01-01T10:00:00", "2-1-1", "202", "20266-01-01T10:00", "yesterday", "2000-01-01T00:00:00+00:00",
                    future(900), "2025-12-01T10:00:00+00:00"):
            r = self.draft_time(bad)
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("problem", r.get_json())
            self.assertEqual(self.engine.draft()["when"], good, bad)         # the earlier time is kept
        self.assertEqual(self.draft_time("").status_code, 200)               # emptying it is allowed
        self.assertIsNone(self.engine.draft()["when"])

    def test_an_already_saved_bad_time_is_read_as_empty(self):             # X7.1
        for bad in ("2", "202", "20266", "0002-01-01", "nonsense"):
            self.engine.store.execute("UPDATE draft SET when_at = ?", (bad,))
            self.assertIsNone(self.engine.draft()["when"], bad)
            self.assertEqual(self.get("/").status_code, 200, bad)            # the New post page is not locked

    def test_later_is_part_of_the_draft(self):                             # X7.4
        self.assertFalse(self.engine.draft()["later"])
        self.draft_time("", later=True)
        self.assertTrue(self.engine.draft()["later"])                        # also without a time yet
        self.upload()                                                        # choosing a clip does not change it
        self.assertTrue(self.engine.draft()["later"])

    def test_later_without_a_time_is_never_now(self):                      # X7.4
        self.ready(platforms=("youtube-pretend",))
        self.post("/draft", json_={"draft": self.draft_id(), "later": True})
        r = self.post("/post", {"draft": self.draft_id()}, headers={"Accept": "application/json"})
        self.assertEqual((r.status_code, r.get_json()["problem"]), (400, "Choose a time first."))
        self.assertEqual(self.engine.history(), [])
        self.assertEqual(self.engine.draft()["later"], True)

    def test_a_time_is_only_used_when_later_is_picked(self):               # X7.4
        self.ready(platforms=("youtube-pretend",), when=future(5))
        self.post("/draft", json_={"draft": self.draft_id(), "later": False})
        post_id = self.engine.post_draft()
        self.settle()
        self.assertEqual(self.states(post_id), {"youtube-pretend": "done"})   # posted now, not scheduled


class Notices(Base):
    def test_a_notice_is_shown_once_and_never_in_the_address(self):       # X7.2
        self.engine.set_notice("problem", "A sentence.")
        with self.app.test_request_context(base_url="http://127.0.0.1:8137"):
            ctx = {}
            self.app.update_template_context(ctx)
            self.assertEqual(ctx["notice"](), {"kind": "problem", "text": "A sentence."})
            self.assertIsNone(ctx["notice"]())

    def test_a_refused_post_goes_back_without_a_sentence_in_the_address(self):   # X7.2
        r = self.post("/post", {"draft": self.draft_id()})
        self.assertEqual(r.headers["Location"], "/")
        self.assertEqual(self.engine.notice()["kind"], "problem")


class OneStep(Base):
    def page(self, **more):
        d = self.engine.draft()
        return {"draft": d["id"], "clip": d["clip"]["id"], "title": "Page title", "caption": "Page caption",
                "platforms": {"youtube-pretend": {"privacy": "unlisted"}}, "later": False, "when": "", **more}

    def test_everything_the_page_shows_is_saved_and_posted_in_one_step(self):   # X7.9
        self.upload()
        r = self.post("/post", json_=self.page())
        self.assertEqual(r.status_code, 303)
        post = self.engine.post(int(r.headers["Location"].rsplit("/", 1)[1]))
        self.assertEqual((post["title"], post["caption"]), ("Page title", "Page caption"))
        self.assertEqual([p["id"] for p in post["platforms"]], ["youtube-pretend"])
        self.settle()

    def test_two_tabs_cannot_mix_their_texts(self):                        # X7.9
        self.upload()
        d = self.engine.draft()
        results = []
        def press(title):
            r = self.post("/post", json_=self.page(title=title, caption=title + " caption"))
            results.append((title, r.headers["Location"]))
        threads = [threading.Thread(target=press, args=(t,)) for t in ("Tab A", "Tab B", "Tab C", "Tab D")]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.settle()
        posts = self.engine.history()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["caption"], posts[0]["title"] + " caption")   # one tab's text, not a mix
        self.assertEqual(len({loc for _, loc in results}), 1)

    def test_another_clip_by_now_posts_nothing(self):                      # X7.9
        self.upload()
        old_page = self.page()
        other = self.original.with_name("other.mp4")
        other.write_bytes(self.original.read_bytes() + b"more")
        self.post("/clip/remove", json_={"draft": self.draft_id()})
        self.assertEqual(self.upload(other).status_code, 200)               # another tab chose another clip
        r = self.post("/post", json_=old_page)
        self.assertEqual((r.status_code, r.get_json()), (409, {"changed": True}))
        self.assertEqual(self.engine.history(), [])
        self.assertEqual(self.engine.draft()["clip"]["name"], "other.mp4")

    def test_a_page_without_a_clip_cannot_post_a_clip_it_does_not_show(self):   # X7.9
        self.upload()
        r = self.post("/post", json_=self.page(clip=""))
        self.assertEqual((r.status_code, r.get_json()), (409, {"changed": True}))
        self.assertEqual(self.engine.history(), [])

    def test_what_the_page_shows_is_kept_even_if_posting_is_refused(self):   # X7.9
        self.upload()
        r = self.post("/post", json_=self.page(title="", caption="kept text"), headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.engine.draft()["caption"], "kept text")
        self.assertEqual(self.engine.history(), [])

    def test_fields_not_sent_keep_what_was_saved(self):                    # X7.9
        self.ready(platforms=("youtube-pretend",), title="Saved title")
        d = self.engine.draft()
        r = self.post("/post", json_={"draft": d["id"], "clip": d["clip"]["id"]})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.engine.history()[0]["title"], "Saved title")
        self.settle()

    def test_form_posts_work_too(self):                                    # X7.9
        self.upload()
        d = self.engine.draft()
        r = self.post("/post", {"draft": d["id"], "clip": d["clip"]["id"], "title": "Form title", "caption": "c",
                                "platforms": json.dumps({"second-pretend": {}}), "later": "", "when": ""})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.engine.history()[0]["title"], "Form title")
        self.settle()


class Mts(Base):
    def test_mts_and_m2ts_in_their_usual_form_are_accepted(self):          # X7.6
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        for name, data in (("a.m2ts", b"\0\0\0\0\x47" + b"\0" * 20), ("a.mts", b"\0\0\0\0\x47" + b"\0" * 20),
                           ("a.ts", b"\x47" + b"\0" * 20)):
            (d / name).write_bytes(data)
            self.assertTrue(media.looks_like_video(d / name), name)
        (d / "x.m2ts").write_bytes(b"\0\0\0\0\x48" + b"\0" * 20)
        self.assertFalse(media.looks_like_video(d / "x.m2ts"))


class Brackets(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "start.cmd is for Windows")
    def test_start_cmd_works_in_a_folder_with_a_bracket(self):            # X7.5
        root = Path(tempfile.mkdtemp()) / "Program Files (x86)" / "Cross (post)"
        self.addCleanup(shutil.rmtree, root.parents[1], True)
        (root / "crosspost").mkdir(parents=True)
        shutil.copy(HERE / "start.cmd", root / "crosspost" / "start.cmd")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")], check=True,
                       capture_output=True)
        site = next(p for p in sys.path if p.endswith("site-packages"))
        (root / ".venv" / "Lib" / "site-packages" / "outer.pth").write_text(site)   # it sees Flask, as the tests do
        # a module of this name in the folder, so that `-m crosspost` has something to run that prints a mark
        (root / "crosspost" / "__init__.py").write_text("")
        (root / "crosspost" / "__main__.py").write_text("import sys; print('STARTED', sys.argv[1:])\n")
        for chosen in (None, str(root / ".venv" / "Scripts" / "python.exe")):   # the .venv branch, then CROSSPOST_PYTHON
            env = {k: v for k, v in os.environ.items() if k != "CROSSPOST_PYTHON"}
            if chosen:
                env["CROSSPOST_PYTHON"] = chosen
            r = subprocess.run(["cmd", "/c", str(root / "crosspost" / "start.cmd"), "--no-browser"], cwd=root, env=env,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=90)
            self.assertIn("STARTED ['--no-browser']", r.stdout, (chosen, r.stdout, r.stderr))

    def test_no_parenthesised_block_is_left_in_start_cmd(self):           # X7.5, for every Python it tries
        for line in (HERE / "start.cmd").read_text().splitlines():
            self.assertFalse(line.rstrip().endswith("("), line)
            self.assertFalse(line.strip().startswith(")"), line)
