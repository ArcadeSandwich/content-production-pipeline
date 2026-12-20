"""The four pages, against a small stand-in for the core.

Run from the main folder: python -B -m unittest crosspost.tests.test_pages
"""
import importlib
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType
from unittest import mock

from flask import Flask

HERE = Path(__file__).resolve().parent.parent


def option(name, label, kind="select", choices=(), default=""):
    return {"name": name, "label": label, "kind": kind, "choices": list(choices), "default": default}


def platform(id, label, options=(), can_schedule=False, pretend=True, behaviour="succeed", connection=None):
    return {"id": id, "label": label, "pretend": pretend, "options": list(options), "can_schedule": can_schedule,
            "behaviour": behaviour if pretend else None, "connection": connection}


def result(id, label, state, **more):
    return {"id": id, "label": label, "pretend": True, "state": state, "percent": 0, "message": "", "link": "", "when": None, "attempt": 4,
            "can_retry": state == "stopped", "can_send_anyway": state == "unsure", **more}


class Core:
    """What the pages ask the core for."""
    def __init__(self):
        self.platforms = [
            platform("one", "First place (pretend)", [option("seen", "Who can see it", choices=["private", "public"], default="private"),
                                                      option("kids", "Made for kids", "check", default=False)], can_schedule=True),
            platform("two", "Second place (pretend)", [option("tags", "Tags", "text")], behaviour="fail")]
        self.now = {"id": 7, "clip": None, "title": "", "caption": "", "when": None, "later": False, "platforms": {}}
        self.posts = []

    def info(self): return self.platforms
    def draft(self): return self.now
    def history(self): return self.posts
    def post(self, id): return next((p for p in self.posts if p["id"] == id), None)


CLIP = {"id": "c1", "name": "Beach.mp4", "seconds": 75, "width": 1080, "height": 1920, "picture": "/clip/picture", "picture_ready": True}


def a_post(*results, id=3, **more):
    return {"id": id, "title": "Summer", "caption": "Line one\nLine two", "clip": CLIP, "created": "2026-12-20T11:44:00+00:00", "platforms": list(results), **more}


try:
    pages = importlib.import_module("crosspost.pages")
except ImportError:   # the core is not in this branch yet
    with mock.patch.dict(sys.modules, {"crosspost.engine": ModuleType("crosspost.engine")}):
        pages = importlib.import_module("crosspost.pages")


def make_app(pretend=True, media_notice=None, notice=None):
    """The pages in a program as strict as the real one."""
    app = Flask("crosspost", root_path=str(HERE), static_folder=None)
    said = [notice] if notice else []   # said once, like the real one
    app.register_blueprint(pages.bp)
    app.context_processor(lambda: {"form_key": lambda: "the-form-key", "pretend": pretend, "media_notice": lambda: media_notice, "notice": lambda: said.pop() if said else None})
    return app


class Read(HTMLParser):
    """Every tag of a page as (name, attributes)."""
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def all(self, tag, **wanted):
        return [a for t, a in self.tags if t == tag and all(a.get(k.replace("_", "-")) == v for k, v in wanted.items())]


class Pages(unittest.TestCase):
    def setUp(self):
        self.core = Core()
        patch = mock.patch.object(pages, "engine", self.core)
        patch.start()
        self.addCleanup(patch.stop)
        self.web = make_app().test_client()

    def page(self, address, status=200):
        answer = self.web.get(address)
        self.assertEqual(answer.status_code, status, address)
        return answer.get_data(as_text=True)

    def every_page(self):
        self.core.now["clip"], self.core.now["platforms"] = CLIP, {"one": {}}
        self.core.platforms.append(platform("real", "Third place", pretend=False, connection={"connected": True, "name": "My channel", "message": "Since Monday"}))
        self.core.posts = [a_post(*(result(s, s, s, pretend=False, link="https://example.org/1") for s in ("sending", "done", "scheduled", "stopped", "unsure")))]
        return {a: self.page(a) for a in ("/", "/post/3", "/history", "/settings", "/deleted?real=1", "/deleted?left=the+history")}

    # ----- every page -----
    def test_pretend_mode_is_labelled_on_every_page(self):
        for address, text in self.every_page().items():
            self.assertIn('id="pretend"', text, address)
            self.assertIn("(pretend mode)</title>", text, address)
        app = make_app(pretend=False).test_client()
        self.assertNotIn('id="pretend"', app.get("/").get_data(as_text=True))

    def test_nothing_comes_from_outside_and_nothing_runs_inside_the_page(self):
        for address, text in self.every_page().items():
            for tag, a in Read(text).tags:
                self.assertNotIn("style", a, f"{address} <{tag}>")
                self.assertFalse([k for k in a if k.startswith("on")], f"{address} <{tag}>")
                for k in ("src", "action") + (() if tag == "a" else ("href",)):
                    self.assertRegex(a.get(k, "/"), r"^/(?!/)", f"{address} <{tag} {k}>")   # //address is outside too
            self.assertNotIn("<style", text)
            self.assertFalse(re.findall(r"<script(?![^>]*\ssrc=)", text), address)
        for f in (HERE / "static").glob("*.css"):
            for source in re.findall(r"url\(\"?([^)\"]+)", f.read_text(encoding="utf-8")):
                self.assertTrue((f.parent / source).is_file(), source)

    def test_every_change_is_a_post_with_the_form_key(self):
        for address, text in self.every_page().items():
            forms = re.findall(r"<form\b.*?</form>", text, flags=re.S)
            self.assertTrue(forms or address[:8] in ("/history", "/deleted"), address)
            for form in forms:
                self.assertIn('method="post"', form)
                self.assertEqual(form.count('name="form_key" value="the-form-key"'), 1, form[:120])

    def test_the_files_and_the_icons_exist(self):
        signs = set(re.findall(r'id="([^"]+)"', (HERE / "static/icons/icons.svg").read_text(encoding="utf-8")))
        for text in self.every_page().values():
            for file, sign in re.findall(r'(?:src|href)="(/static/[^"#]+)#?([^"]*)"', text):
                with self.web.get(file) as answer:
                    self.assertEqual(answer.status_code, 200, file)
                self.assertTrue(not sign or sign in signs, sign)

    def test_every_field_has_a_name_people_can_read(self):
        for address, text in self.every_page().items():
            bare = re.sub(r"<label\b.*?</label>", "", text, flags=re.S)
            for tag, a in Read(bare).tags:
                if tag in ("input", "select", "textarea") and a.get("type") != "hidden":
                    self.assertTrue(a.get("aria-label"), f"{address} <{tag} {a}>")
            ids = [a["id"] for _, a in Read(text).tags if "id" in a]
            self.assertEqual(len(ids), len(set(ids)), address)

    def test_no_platform_is_named_in_the_code_of_the_screens(self):
        for f in [HERE / "pages.py", *(HERE / "templates").glob("*"), *(HERE / "static").glob("*.*")]:
            self.assertFalse(re.findall(r"youtube|google|bluesky|instagram|facebook|threads|tiktok|linkedin|pinterest", re.sub(r"^END_ACCESS = .*", "", f.read_text(encoding="utf-8"), flags=re.M), flags=re.I), f.name)

    def test_what_people_write_is_shown_as_text(self):
        evil = '"><script>alert(1)</script>'
        self.core.now.update(title=evil, caption="\n</textarea>" + evil, clip={**CLIP, "name": evil})
        self.core.posts = [a_post(result("one", evil, "stopped", message=evil, link="javascript:alert(1)"), title=evil, caption=evil)]
        for address in ("/", "/post/3", "/history"):
            text = self.page(address)
            self.assertNotIn("<script>alert", text, address)
            self.assertNotIn("javascript:", text, address)
        self.assertIn("&lt;/textarea&gt;", self.page("/"))

    # ----- the crosspost screen -----
    def test_an_empty_draft_asks_for_a_clip(self):
        text = self.page("/")
        self.assertIn('type="file"', text)
        self.assertIn('name="draft" value="7"', text)
        self.assertNotIn("Remove clip", text)

    def test_a_reload_shows_the_draft_again(self):
        self.core.now.update(clip=CLIP, title="Summer & sun", caption="\nHello", when="2026-12-24T18:00", later=True,
                             platforms={"one": {"seen": "public", "kids": True}, "two": {"tags": "sea"}})
        text = self.page("/")
        self.assertIn('value="Summer &amp; sun"', text)
        self.assertRegex(text, r"<textarea[^>]*>\n\nHello</textarea>")   # a browser drops the first line break
        self.assertIn("Beach.mp4", text)
        self.assertIn("1:15 · 1080 × 1920", text)
        self.assertIn("Remove clip", text)
        self.assertIn('value="2026-12-24T18:00"', text)
        self.assertIn('name="clip" value="c1"', text)
        self.assertIn("<option selected>public</option>", text)
        self.assertEqual(len([a for a in Read(text).all("input", type="checkbox") if "checked" in a]), 3)
        self.assertIn('data-says="Tags" maxlength="500" value="sea"', text)

    def picked(self, text):
        return [a["value"] for a in Read(text).all("input", name="moment") if "checked" in a]

    def test_a_time_that_can_not_be_read_is_empty(self):
        for when in ("0002-01-08T18:00", "0202-01-08T18:00:00+00:00", "20266-01-08T18:00", "never", "9999-12-31T23:59:59-12:00", 1e20):
            self.core.now.update(when=when, later=True)
            self.core.posts = [a_post(result("e", "E", "scheduled", when=when))]
            text = self.page("/")
            self.assertIn(Read(text).all("input", id="time")[0]["value"][:1], ("", "0"), when)   # empty, or a year the program should have refused
            self.assertEqual(self.picked(text), ["later"])
            self.page("/post/3")
        self.core.now["when"] = "20266-01-08T18:00"
        self.assertEqual([a["value"] for a in Read(self.page("/")).all("input", id="time")], [""])

    def test_a_chosen_time_stays_chosen_without_a_time(self):
        self.assertEqual(self.picked(self.page("/")), ["now"])
        self.core.now["later"] = True
        text = self.page("/")
        self.assertEqual(self.picked(text), ["later"])
        self.assertNotIn("hidden", Read(text).all("input", id="time")[0])

    def test_what_the_program_says_is_shown_once_on_every_page(self):
        self.every_page()
        for address in ("/", "/post/3", "/history", "/settings", "/deleted"):
            for kind, look in (("problem", "bad"), ("ok", "ok"), ("not_told", "warn")):
                self.web = make_app(notice={"kind": kind, "text": "One <b>sentence</b>."}).test_client()
                self.web.get("/post/3", headers={"X-Only-Results": "1"})   # app.js reading the results
                text = self.page(address)
                self.assertIn("One &lt;b&gt;sentence&lt;/b&gt;.", text, address)
                box = Read(text).all("div", id="notice")[0]
                self.assertEqual(box["class"], "alert " + look)
                self.assertEqual(pages.END_ACCESS[1] in text, kind == "not_told", address)
                self.assertNotIn("sentence", self.page(address))

    def test_without_ffmpeg_one_sentence_says_what_is_missing(self):
        self.assertNotIn("media-notice", self.page("/"))
        self.web = make_app(media_notice="FFmpeg is missing. Posting works without it.").test_client()
        unknown = {**CLIP, "seconds": None, "width": None, "height": None, "picture_ready": None}
        self.core.now["clip"], self.core.posts = unknown, [a_post(result("a", "A", "done"), clip=unknown)]
        text = self.page("/")
        self.assertEqual(text.count("FFmpeg"), 1)
        self.assertNotIn("None", text)
        self.assertNotIn("FFmpeg", self.page("/post/3"))
        for address in ("/", "/post/3"):
            self.assertIn("No preview", self.page(address))
            self.assertNotIn("<img", self.page(address))   # it would never come

    def test_a_picture_that_is_still_being_made_is_waited_for(self):
        self.core.now["clip"] = {**CLIP, "picture_ready": False}
        self.assertIn('<img src="/clip/picture"', self.page("/"))
        self.assertNotIn("No preview", self.page("/"))

    def test_settings_of_a_platform_show_only_when_it_is_ticked(self):
        self.core.now["platforms"] = {"two": {}}
        first, second = [a for a in Read(self.page("/")).all("div", **{"class": "opts"})]
        self.assertIn("hidden", first)
        self.assertNotIn("hidden", second)

    def test_a_new_platform_needs_no_other_code(self):
        self.core.platforms.append(platform("third", "Third place (pretend)", [option("mood", "Mood", choices=["calm", "wild"], default="wild")]))
        text = self.page("/")
        self.assertIn('data-platform="third"', text)
        self.assertIn("<option selected>wild</option>", text)
        self.assertIn("Third place (pretend)", self.page("/settings"))

    # ----- one post -----
    def test_each_platform_has_its_own_result(self):
        self.core.posts = [a_post(result("a", "A", "sending", percent=42, message="Connection lost. Trying again."), result("b", "B", "stopped", message="The clip is too long."),
                                  result("c", "C", "unsure"), result("d", "D", "done", pretend=False, link="https://example.org/d"), result("e", "E", "scheduled", when="2999-12-24T18:00"))]
        text = self.page("/post/3")
        rows = {a["data-platform"]: a["data-state"] for a in Read(text).all("li")}
        self.assertEqual(rows, {"a": "sending", "b": "stopped", "c": "unsure", "d": "done", "e": "scheduled"})
        a, b, c, d, e = re.findall(r"<li data-platform.*?</li>", text, flags=re.S)
        self.assertIn('value="42"', a)
        self.assertIn("Connection lost. Trying again.", a)
        self.assertIn("The clip is too long.", b)
        self.assertIn('action="/post/3/b/again"', b)
        self.assertNotIn("data-confirm", b)
        self.assertIn("does not send it again by itself", c)
        self.assertIn('data-confirm="Send it once more to C?"', c)
        self.assertNotIn('name="sure"', c)   # only a yes adds it
        for row in (b, c):
            self.assertEqual(row.count('<input type="hidden" name="attempt" value="4">'), 1)
        self.assertIn('href="https://example.org/d" target="_blank" rel="noopener noreferrer"', d)
        self.assertIn("E makes it public at <strong>18:00 on Tuesday 24 December 2999</strong>", e)
        for row in (a, d, e):
            self.assertNotIn("/again", row)
        for row in (a, b, c, e):
            self.assertIn('class="tag">Pretend', row)

    def test_a_scheduled_post_before_and_after_its_time(self):
        link = "https://example.org/e"
        for pretend in (False, True):
            for when, right, wrong in (("2999-12-24T18:00", "E makes it public at", "was set"), ("2001-12-24T18:00", "It was set to go public at", "makes it public")):
                self.core.posts = [a_post(result("e", "E", "scheduled", when=when, pretend=pretend, link=link))]
                text = self.page("/post/3")
                self.assertIn(right, text)
                self.assertNotIn(wrong, text)
                self.assertEqual("data-due" in text, when > "2900")   # then app.js looks again at that moment
                self.assertEqual(link in text, not pretend)
                self.assertEqual('class="tag">Pretend' in text, pretend)

    def test_a_pretend_post_has_nothing_to_open(self):
        self.core.posts = [a_post(result("d", "D", "done", link="https://pretend.invalid/d"))]
        self.assertNotIn("pretend.invalid", self.page("/post/3"))

    def test_a_post_that_does_not_exist(self):
        self.assertIn("This post is not here", self.page("/post/99", 404))

    # ----- the history -----
    def test_the_history(self):
        self.assertIn("Nothing posted yet.", self.page("/history"))
        self.core.posts = [a_post(result("a", "A", "done"), result("b", "B", "stopped"), id=9), a_post(result("a", "A", "unsure"), title="", id=8)]
        text = self.page("/history")
        self.assertLess(text.index('href="/post/9"'), text.index('href="/post/8"'))
        for words in ("A: Posted", "B: Not posted", "A: Not clear", "<strong>Beach.mp4</strong>"):
            self.assertIn(words, text)
        self.assertEqual(text.count('class="tag">Pretend'), 2)   # on every pretend post, and on no other
        self.core.posts.append(a_post(result("d", "D", "done", pretend=False), id=7))
        self.assertEqual(self.page("/history").count('class="tag">Pretend'), 2)

    # ----- the settings -----
    def test_how_each_pretend_platform_behaves(self):
        self.core.platforms.append(platform("real", "Third place", pretend=False))
        text = self.page("/settings")
        self.assertEqual([a["value"] for a in Read(text).all("input", name="platform")], ["one", "two"])
        self.assertEqual(re.findall(r'value="(\w+)" selected', text), ["succeed", "fail"])

    def test_connections(self):
        self.core.platforms = [platform("a", "A"), platform("b", "B", pretend=False, connection={"connected": False, "name": "", "message": "It ended."}),
                               platform("c", "C", pretend=False, connection={"connected": True, "name": "My channel", "message": ""}),
                               platform("d", "D", connection={"connected": True, "name": "Pretend account", "message": ""})]
        text = self.page("/settings")
        for words in ("Needs no connection", "It ended.", "My channel", 'action="/connection/b/start"', 'action="/connection/c/end"'):
            self.assertIn(words, text)
        self.assertNotIn("/connection/a/", text)
        self.assertNotIn("/connection/d/", text)   # a pretend connection is always there

    def test_delete_everything_asks_first(self):
        text = self.page("/settings")
        form = re.search(r'<form method="post" action="/delete-everything".*?</form>', text, flags=re.S).group()
        self.assertIn('data-confirm="Delete everything?"', form)
        self.assertNotIn('name="sure"', form)
        self.assertIn("Your own video files stay", text)

    def test_after_deleting_everything(self):
        self.assertNotIn(pages.END_ACCESS[1], self.page("/deleted"))
        self.assertIn(f'href="{pages.END_ACCESS[1]}" target="_blank" rel="noopener noreferrer"', self.page("/deleted?real=1"))

    def test_what_could_not_be_deleted_is_said_with_a_way_to_try_again(self):
        text = self.page("/deleted?left=the+history,+the+video+copies,+the+Example+key+file")
        self.assertIn("Not everything is deleted", text)
        self.assertNotIn("Everything is deleted", text)
        self.assertIn("Still on this computer: the history, the video copies, the Example key file.", text)
        form = re.search(r'<form method="post" action="/delete-everything".*?</form>', text, flags=re.S).group()
        self.assertIn("Try again", form)
        self.assertIn("data-confirm=", form)   # a link from anywhere can lead here, so it asks
        self.assertNotIn('name="sure"', form)
        self.assertNotIn("delete-everything", self.page("/deleted"))
        self.assertIn(pages.END_ACCESS[1], self.page("/deleted?real=1&left=the+history"))
        self.assertNotIn(pages.END_ACCESS[1], self.page("/deleted?real=1&left=the+saved+connection"))   # it is not gone yet

    def test_a_video_that_may_have_been_posted_is_mentioned(self):
        self.assertNotIn("may have been posted", self.page("/deleted"))
        text = self.page("/deleted?maybe_posted=1&left=an+upload+that+is+still+stopping")
        self.assertEqual(text.count("may have been posted"), 1)
        self.assertIn("Still on this computer: an upload that is still stopping.", text)

    def test_a_link_can_not_put_its_own_words_on_the_page(self):
        text = self.page("/deleted?left=the+history,+Call+0800+123+now")
        self.assertIn("Still on this computer: the history.", text)
        self.assertNotIn("0800", text)
        self.assertIn("Still on this computer: some files.", self.page("/deleted?left=Call+0800"))


class WithTheRealCore(unittest.TestCase):
    """The same pages in the program itself, so that the two halves keep fitting."""
    def test_every_page_opens_and_a_post_shows_up(self):
        try:
            from crosspost.app import create_app
        except ImportError:
            self.skipTest("the core is not in this branch yet")
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(folder, step_delay=0, retry_delay=0)
            web, core = app.test_client(), app.extensions["crosspost"]
            here = {"base_url": "http://127.0.0.1:8137"}
            first = web.get("/", **here).get_data(as_text=True)
            for p in core.info():
                self.assertIn(p["label"], first)
            token = re.search(r'name="draft" value="(\w+)"', first).group(1)
            core.change_draft(token, title="Summer", platforms={p["id"]: {} for p in core.info()}, clip_sha="0" * 64, clip_name="a.mp4", clip_size=1)
            self.assertEqual(web.post("/post", data={"draft": token, "form_key": app.config["FORM_KEY"]}, **here).headers["Location"], "/post/1")
            self.assertTrue(core.wait_idle())
            for address, words in (("/post/1", "Posted"), ("/history", "Summer"), ("/settings", "Pretend platforms"), ("/deleted", "Everything is deleted")):
                answer = web.get(address, **here)
                self.assertEqual(answer.status_code, 200, address)
                self.assertIn(words, answer.get_data(as_text=True))
            old = web.post("/settings/pretend", data={"form_key": "from before"}, **here)
            self.assertEqual(old.status_code, 403)
            self.assertIn("That page was too old", old.get_data(as_text=True))
            core.stop_all()


if __name__ == "__main__":
    unittest.main()
