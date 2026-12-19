"""Storing uploaded videos and reading their size and shape with ffprobe."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# ffprobe is part of FFmpeg. Set FFPROBE to its path if it is not on PATH.
DEFAULT_FFPROBE = r"E:\oak-world-tts-test\ffmpeg\ffmpeg-9.0.2-essentials_build\bin\ffprobe.exe"


def ffprobe_path():
    env = os.environ.get("FFPROBE")
    if env:
        return env
    found = shutil.which("ffprobe")
    if found:
        return found
    return DEFAULT_FFPROBE if Path(DEFAULT_FFPROBE).exists() else None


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
