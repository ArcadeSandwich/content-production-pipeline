"""Storing uploaded videos and reading their size and shape with ffprobe."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# ffprobe is part of FFmpeg. Set FFPROBE to its path if it is not on PATH.


def ffprobe_path():
    env = os.environ.get("FFPROBE")
    if env:
        return env
    found = shutil.which("ffprobe")
    if found:
        return found
    return None


def probe(path):
    """Return {'width', 'height', 'duration'} or None if ffprobe is missing or fails."""
    exe = ffprobe_path()
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:stream_side_data=rotation:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout
        data = json.loads(out)
        stream = data["streams"][0]
        w, h = int(stream["width"]), int(stream["height"])
        for side in stream.get("side_data_list", []):
            if abs(int(side.get("rotation", 0))) in (90, 270):
                w, h = h, w
        duration = float(data.get("format", {}).get("duration") or 0)
        return {"width": w, "height": h, "duration": duration}
    except Exception:
        return None


def _ending(filename):
    ext = Path(filename or "").suffix.lower()[:10]
    # Windows can't save these, and a colon would hide the file inside another one.
    return ".bin" if not ext or ext[-1] in " ." or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in ext) else ext


def store_upload(file_storage, media_dir):
    """Save an uploaded file under its SHA-256 name. Existing files are never overwritten.

    Returns (sha256, size, stored_path).
    """
    media_dir = Path(media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)
    ext = _ending(file_storage.filename)
    digest = hashlib.sha256()
    size = 0
    fd, tmp = tempfile.mkstemp(dir=media_dir, suffix=".part")
    with os.fdopen(fd, "wb") as out:
        while True:
            chunk = file_storage.stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
            size += len(chunk)
    sha = digest.hexdigest()
    final = media_dir / sha[:2] / f"{sha}{ext}"
    final.parent.mkdir(exist_ok=True)
    if final.exists():
        os.remove(tmp)
    else:
        os.replace(tmp, final)
    return sha, size, final


def stored_path(media_dir, sha, filename):
    ext = _ending(filename)
    return Path(media_dir) / sha[:2] / f"{sha}{ext}"


_MAGIC = (b"\x1a\x45\xdf\xa3", b"OggS", b"FLV\x01", b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", b"\x00\x00\x01\xba",
          b"\x00\x00\x01\xb3")
VIDEO_ENDINGS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mpg", ".mpeg", ".ts", ".m2ts", ".flv", ".wmv",
                 ".asf", ".ogv", ".3gp", ".mts"}


def looks_like_video(path, name=None):
    """Judged by the file's ending and its first bytes, so it works without FFmpeg."""
    if Path(name or path).suffix.lower() not in VIDEO_ENDINGS:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return (head[4:8] == b"ftyp" or head.startswith(_MAGIC) or (head[:4] == b"RIFF" and head[8:12] == b"AVI ")
            or head[:1] == b"\x47" or head[4:5] == b"\x47" or head[4:8] in (b"moov", b"mdat", b"free", b"wide", b"skip"))
