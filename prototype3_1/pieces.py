"""Uploads in small pieces. Services in front of a website often refuse big requests (Cloudflare: 100 MB),
and a piece that gets lost can simply be sent again.

The browser makes up a random id per file and sends the pieces in order. They are added to one file in
the profile's own folder. When all are there, the normal upload form is sent with {id, name, size}.
"""
import json
import re
import threading
import time
from pathlib import Path

MAX_PIECE = 32 * 1024 ** 2
KEEP_UNFINISHED = 24 * 3600

_lock = threading.Lock()


def _file(folder, upload_id):
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id or ""):
        return None
    return Path(folder) / f"{upload_id}.part"


def add(folder, upload_id, at, data, limit):
    """Add a piece that starts at byte `at`. Returns (accepted, bytes there now); None = not allowed."""
    path = _file(folder, upload_id)
    if path is None or at is None or at < 0 or at + len(data) > limit:
        return None
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        if at == 0:   # a new upload: clear away what others left unfinished
            for old in path.parent.glob("*.part"):
                if old.stat().st_mtime < time.time() - KEEP_UNFINISHED:
                    old.unlink(missing_ok=True)
        have = path.stat().st_size if path.exists() else 0
        if have != at:
            return False, have
        with path.open("ab") as f:
            f.write(data)
        return True, have + len(data)


class Upload:
    """Looks like a normal uploaded file to the rest of the program."""
    def __init__(self, path, name):
        self.path, self.filename, self.stream = path, name, path.open("rb")

    def done(self):
        self.stream.close()
        self.path.unlink(missing_ok=True)


def collect(folder, fields):
    """The files that were sent in pieces. Returns (uploads, names of files that are not complete)."""
    uploads, broken = [], []
    for field in fields:
        name = "file"
        try:
            info = json.loads(field)
            name = str(info["name"])
            path = _file(folder, info["id"])
            if path is None or path.stat().st_size != info["size"]:
                raise ValueError
            uploads.append(Upload(path, name))
        except (ValueError, KeyError, TypeError, OSError):
            broken.append(name)
    return uploads, broken
