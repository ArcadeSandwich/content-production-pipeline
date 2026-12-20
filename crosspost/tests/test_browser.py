"""The whole program in a real, hidden browser: walk.mjs presses the buttons and looks at the pages.

It needs four things that are not in this repository, and it installs nothing. Without them it is skipped:
- Chrome or Edge: the variable CROSSPOST_BROWSER gives its full path
- Node 22 or newer
- FFmpeg, to make a small test clip
- the internet, only for its clocks: the program asks them before it schedules anything. Nothing is posted
CROSSPOST_PICTURES may name a folder for the pictures it takes; otherwise they are thrown away. It takes about two minutes.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from crosspost.previews import ffmpeg_path

HERE = Path(__file__).resolve().parent
BROWSER = os.environ.get("CROSSPOST_BROWSER")


class Browser(unittest.TestCase):
    @unittest.skipUnless(BROWSER, "CROSSPOST_BROWSER doesn't name a browser")
    def test_the_walk(self):
        node, ffmpeg = shutil.which("node"), ffmpeg_path()
        version = node and re.match(r"v(\d+)", subprocess.run([node, "--version"], capture_output=True, text=True).stdout)
        if not version or int(version[1]) < 22:
            self.skipTest("Node 22 or newer is not here")
        if not ffmpeg:
            self.skipTest("FFmpeg is not here")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            out = os.environ.get("CROSSPOST_PICTURES") or folder
            walk = subprocess.run([node, str(HERE / "walk.mjs"), str(HERE.parent.parent), out, str(port), sys.executable, BROWSER, ffmpeg])
        if walk.returncode == 2:
            self.skipTest("the clocks on the internet can't be reached")
        self.assertEqual(walk.returncode, 0, "the lines with FAIL say what went wrong")


if __name__ == "__main__":
    unittest.main()
