"""Every link on every page must stay inside its own prototype."""
import re
import sqlite3
import tempfile
import unittest
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from werkzeug.test import Client

from website import create_site

PAGES = ("/prototype1", "/prototype2", "/prototype3", "/prototype3.1")


class SiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dirs = {p: Path(tmp.name) / p.strip("/") for p in PAGES}
        self.c = Client(create_site(self.dirs))

    def crawl(self, page):
        todo, seen = [page + "/"], set()
        while todo:
            url = todo.pop()
            if url in seen:
                continue
            seen.add(url)
            r = self.c.get(url)
            self.assertLess(r.status_code, 400, url)
            if r.status_code in (301, 302, 303, 308):
                found = [("href", r.headers["Location"])]
            elif r.mimetype == "text/html":
                self.assertEqual(r.text.count('<nav id="protobar"'), 1, url)
                self.assertIn(f'href="{page}/" aria-current="page"', r.text, url)
                html = re.sub(r"<script>.*?</script>", "", r.text, flags=re.S)
                found = re.findall(r'(href|src|action)="([^"]+)"', html)
            else:
                found = []
            r.close()
            for kind, link in found:
                link = urlsplit(urljoin(url, unescape(link)))
                if link.scheme or link.netloc:
                    continue
                if link.path in [p + "/" for p in PAGES]:
                    continue
                self.assertTrue(link.path.startswith(page + "/"), f"{url} links to {link.path}")
                # Forms are only checked, not sent. The calendar's months would go on forever.
                if kind != "action" and not re.search(r"(^|&)(m|month)=", link.query):
                    todo.append(link.path + ("?" + link.query if link.query else ""))
        return seen

    def test_front_page_opens_3_1(self):
        self.assertEqual(self.c.get("/").headers["Location"], "/prototype3.1/")
        self.assertEqual(self.c.get("/nothing").status_code, 404)

    def test_links_stay_inside(self):
        for page in PAGES:
            with self.subTest(page):
                self.assertGreater(len(self.crawl(page)), 4)

    def test_switch_buttons(self):
        for page in PAGES:
            html = self.c.get(page + "/", follow_redirects=True).text
            for other in PAGES:
                self.assertIn(f'<a href="{other}/"', html, page)

    def test_saved_links_have_no_page_prefix(self):
        for page in ("/prototype3", "/prototype3.1"):
            html = self.c.get(page + "/team").text
            csrf = re.search(r'name="csrf" value="(\w+)"', html).group(1)
            r = self.c.post(page + "/campaigns?client=1", data={"csrf": csrf, "name": "Test campaign"})
            self.assertTrue(r.headers["Location"].startswith(page + "/"))
            con = sqlite3.connect(self.dirs[page] / "app.db")
            link = con.execute("SELECT link FROM activity WHERE link IS NOT NULL ORDER BY id DESC").fetchone()[0]
            con.close()
            self.assertFalse(link.startswith("/prototype"), link)
            self.assertIn(f'href="{page}{link}"', self.c.get(page + "/activity").text)

    def test_invite_links_use_the_proxy_address(self):
        html = self.c.get("/prototype3.1/team").text
        csrf = re.search(r'name="csrf" value="(\w+)"', html).group(1)
        self.c.post("/prototype3.1/team", data={"csrf": csrf, "action": "invite", "role": "editor"})
        html = self.c.get("/prototype3.1/team", headers={"X-Forwarded-Proto": "https",
                                                         "X-Forwarded-Host": "example.test"}).text
        self.assertIn("https://example.test/prototype3.1/", html)


if __name__ == "__main__":
    unittest.main()
