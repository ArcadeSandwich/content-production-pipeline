"""Every uploaded video gets a picture and a light copy that any browser can play."""
import io
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from prototype3_1 import previews
from prototype3_1.app import create_app
from prototype3_1.media import probe


class Previews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.app = create_app(self.tmp / "instance", profiles=True)

    def post(self, c, url, **data):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return c.post(url, data={"csrf": "t", **data}, content_type="multipart/form-data")

    def person(self, name):
        c = self.app.test_client()
        self.post(c, "/profile/new", name=name, password="correct horse", again="correct horse")
        return c

    def upload(self, c, data, name="clip.mp4"):
        self.assertEqual(self.post(c, "/library/upload", client_id="1", fallback="vertical",
                                   file=(io.BytesIO(data), name)).status_code, 302)

    def wait(self, c):
        for _ in range(300):
            s = c.get("/media/1/state").get_json()
            if not s["working"]:
                return s
            time.sleep(.1)
        self.fail("the light copy never got ready")

    @unittest.skipUnless(previews.ffmpeg_path(), "needs FFmpeg")
    def test_phone_video_becomes_watchable(self):
        src = self.tmp / "src.mp4"   # like a phone's: upright, HEVC, 60 pictures a second, with sound
        subprocess.run([previews.ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=60:d=2",
                        "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx265", "-x265-params", "log-level=error",
                        "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
        ada, bo = self.person("Ada"), self.person("Bo")
        self.upload(ada, src.read_bytes())
        s = self.wait(ada)
        self.assertTrue(s["picture"] and s["video"], s)
        self.assertEqual(ada.get(s["picture"]).data[:3], b"\xff\xd8\xff")
        light = self.tmp / "light.mp4"
        light.write_bytes(ada.get(s["video"]).data)
        self.assertEqual((probe(light)["width"], probe(light)["height"]), (720, 1280))
        self.assertAlmostEqual(probe(light)["duration"], 2, delta=.2)
        self.assertLess(light.read_bytes().index(b"moov"), light.read_bytes().index(b"mdat"), "starts without the end")
        self.assertEqual(ada.get("/media/1").data, src.read_bytes(), "the original is untouched")
        self.assertEqual(ada.get(s["video"], headers={"Range": "bytes=0-9"}).status_code, 206)
        self.assertEqual(list((self.tmp / "instance").rglob("*.part*")), [])
        for url in ("/media/1/state", s["picture"], s["video"]):
            self.assertEqual(bo.get(url).status_code, 404, url)

    def test_not_a_video(self):
        ada = self.person("Ada")
        for data, name in ((b"not a video", "clip.mp4"), (b"#EXTM3U\n#EXTINF:1,\nfile:///secret.mp4\n", "list.m3u8")):
            self.upload(ada, data, name)
        s = self.wait(ada)
        self.assertEqual((s["picture"], s["video"]), (None, None))
        self.assertEqual(ada.get("/media/1").data, b"not a video")
        self.assertEqual(ada.get("/media/1/copy").status_code, 404)
        self.assertEqual(ada.get("/library?tab=vertical").status_code, 200)


if __name__ == "__main__":
    unittest.main()
