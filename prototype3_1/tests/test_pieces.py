"""Big uploads arrive in small pieces."""
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from prototype3_1 import pieces
from prototype3_1.app import create_app

ID = "ab" * 16


class Pieces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.inst = Path(tmp.name) / "instance"
        self.app = create_app(self.inst, profiles=True)
        self.ada, self.bo = self.person("Ada"), self.person("Bo")

    def post(self, c, url, **data):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return c.post(url, data={"csrf": "t", **data}, content_type="multipart/form-data", follow_redirects=True)

    def person(self, name):
        c = self.app.test_client()
        self.post(c, "/profile/new", name=name, password="correct horse", again="correct horse")
        return c

    def piece(self, c, at, data, upload_id=ID, csrf="t"):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        r = c.post(f"/upload/piece?id={upload_id}&at={at}", data=data, content_type="application/octet-stream",
                   headers={"X-CSRF": csrf})
        return r.status_code, (r.get_json(silent=True) or {}).get("have")

    def finish(self, c, size, url="/library/upload", **data):
        return self.post(c, url, client_id="1", fallback="vertical",
                         piece=json.dumps({"id": ID, "name": "Big clip.mp4", "size": size}), **data).text

    def left(self):
        return list(self.inst.rglob("uploads/*"))

    def test_pieces_become_one_video(self):
        data = os.urandom(300_000)
        self.assertEqual(self.piece(self.ada, 0, data[:100_000]), (200, 100_000))
        self.assertEqual(self.piece(self.ada, 0, data[:100_000]), (409, 100_000), "sent twice: added once")
        self.assertEqual(self.piece(self.ada, 200_000, data[200_000:]), (409, 100_000), "a gap is not accepted")
        self.assertIn("did not arrive completely", self.finish(self.ada, len(data)))
        self.assertEqual(self.piece(self.ada, 100_000, data[100_000:]), (200, 300_000))
        self.assertIn("did not arrive completely", self.finish(self.bo, len(data)), "only the person who sent it")
        self.assertIn("Big clip", self.finish(self.ada, len(data)))
        self.assertEqual(self.ada.get("/media/1").data, data)
        self.assertEqual(self.left(), [])
        # The same for an edited version of a video.
        self.piece(self.ada, 0, b"edited")
        self.finish(self.ada, 6, "/asset/1", action="version", note="Shorter")
        self.assertEqual(self.ada.get("/media/2").data, b"edited")
        # And without JavaScript the old way still works.
        self.post(self.ada, "/library/upload", client_id="1", fallback="vertical", file=(io.BytesIO(b"old"), "Old.mp4"))
        self.assertEqual(self.ada.get("/media/3").data, b"old")

    def test_refused(self):
        self.assertEqual(self.piece(self.app.test_client(), 0, b"x")[0], 401)
        self.assertEqual(self.piece(self.ada, 0, b"x", csrf="wrong")[0], 400)
        for bad in ("../../x", "AB" * 16, "", ID + "0"):
            self.assertEqual(self.piece(self.ada, 0, b"x", upload_id=bad)[0], 400, bad)
        self.assertEqual(self.piece(self.ada, -1, b"x")[0], 400)
        self.assertEqual(self.piece(self.ada, 8 * 1024 ** 3, b"x")[0], 400)
        with mock.patch.object(pieces, "MAX_PIECE", 10):
            self.assertEqual(self.piece(self.ada, 0, b"x" * 11)[0], 413)
        for bad in ("", "[]", "{}", '{"id": 5, "name": "x", "size": 1}', "null"):
            self.assertIn("did not arrive completely", self.post(self.ada, "/library/upload", client_id="1", piece=bad).text)
        self.assertEqual(self.left(), [])

    def test_unfinished_uploads_are_cleared(self):
        self.piece(self.ada, 0, b"half")
        old = time.time() - pieces.KEEP_UNFINISHED - 60
        os.utime(self.left()[0], (old, old))
        self.piece(self.ada, 0, b"new", upload_id="cd" * 16)
        self.assertEqual([p.stem for p in self.left()], ["cd" * 16])


if __name__ == "__main__":
    unittest.main()
