"""A still picture and a light copy of each video, so every browser can show it quickly.

Phones and editors make 4K and HEVC files that many browsers can't play, or only after a long wait.
The light copy is only for watching on the website. The original is never changed; that is what gets
posted. Both are made by FFmpeg in the background, one at a time, next to the original.
"""
import os
import secrets
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .media import ffprobe_path, probe

# Only real video files. Playlist formats could make FFmpeg open other files on this machine.
FORMATS = "mov,mp4,matroska,webm,avi,mpegts,mpeg,flv,asf,ogg"
SHORT_SIDE = 720

_lock = threading.Lock()
_procs = set()       # FFmpeg processes that are running now
_halted = False      # deleting everything: nothing new starts
_jobs = {}   # path -> {"percent": 0-99} while working, {"failed": True} when it did not work
_pictures, _copies = ThreadPoolExecutor(1, "picture"), ThreadPoolExecutor(1, "copy")


def ffmpeg_path():
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    beside = ffprobe_path()
    for place in (os.environ.get("FFMPEG_DIR"), Path(beside).parent if beside else None):
        if place and (Path(place) / name).is_file():
            return str(Path(place) / name)
    return shutil.which("ffmpeg")


def picture(path):
    return Path(path).with_suffix(".poster.jpg")


def copy(path):
    return Path(path).with_suffix(".preview.mp4")


def _run(path, target, before, after, duration=0, job=None):
    """Runs FFmpeg into a temporary file first, so a half-made file is never shown."""
    new = target.with_name(f"{target.stem}.{secrets.token_hex(4)}.part{target.suffix}")
    cmd = [ffmpeg_path(), "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", *before,
           "-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS, "-i", str(path), "-map", "0:v:0", *after, str(new)]
    quiet = {}
    if os.name == "nt":   # lets everything else on the machine go first
        quiet["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    elif shutil.which("nice"):
        cmd = ["nice", "-n", "10", *cmd]
    try:
        with _lock:
            if _halted:
                return False
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, **quiet)
            _procs.add(p)
        with p:
            for line in p.stdout:
                key, _, value = line.strip().partition("=")
                if job is not None and key == "out_time_us" and value.isdigit() and duration:
                    job["percent"] = min(99, int(int(value) / 10_000 / duration))
        if p.returncode or _halted or not new.exists() or not new.stat().st_size:
            return False
        os.replace(new, target)
        return True
    finally:
        with _lock:
            _procs.discard(locals().get("p"))
        new.unlink(missing_ok=True)


def _make_picture(path):
    if not picture(path).exists():
        at = min(1.0, (probe(path) or {}).get("duration", 0) / 2)
        _run(path, picture(path), ["-ss", f"{at:.2f}"],
             ["-frames:v", "1", "-vf", "scale='if(gt(iw,ih),-2,540)':'if(gt(iw,ih),540,-2)'", "-q:v", "4"])


def _make_copy(path, job):
    done = copy(path).exists() or _run(
        path, copy(path), [],
        ["-map", "0:a:0?", "-sn", "-dn",
         "-vf", f"scale='if(gt(iw,ih),-2,min({SHORT_SIDE},trunc(iw/2)*2))':'if(gt(iw,ih),min({SHORT_SIDE},trunc(ih/2)*2),-2)'",
         "-fpsmax", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p", "-g", "30",
         "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart"],
        (probe(path) or {}).get("duration", 0), job)
    with _lock:
        if done:
            _jobs.pop(str(path), None)
        else:
            job["failed"] = True   # tried again after the website restarts


def _safely(work, path, job):
    try:
        work(path, job) if work is _make_copy else work(path)
    except Exception:
        job["failed"] = True


def state(path):
    """What is ready. Starts the work if it has not been done yet, so older videos get it too."""
    path = Path(path)
    has_copy = copy(path).exists()
    result = {"picture": picture(path).exists(), "copy": has_copy, "working": False, "percent": 0}
    if (has_copy and result["picture"]) or not path.exists() or not ffmpeg_path():
        return result
    with _lock:
        if _halted:
            return result
        job = _jobs.get(str(path))
        if job is None:
            job = _jobs[str(path)] = {"percent": 0}
            _pictures.submit(_safely, _make_picture, path, job)
            _copies.submit(_safely, _make_copy, path, job)
    return {**result, "working": not job.get("failed"), "percent": job["percent"]}


def halt():
    """Stops FFmpeg and waits until no picture or copy is being made. Nothing new starts until go() is called."""
    global _halted, _pictures, _copies
    with _lock:
        _halted = True
        for p in list(_procs):
            try:
                p.kill()
            except OSError:
                pass
    for pool in (_pictures, _copies):
        pool.shutdown(wait=True)
    with _lock:
        _jobs.clear()
        _pictures, _copies = ThreadPoolExecutor(1, "picture"), ThreadPoolExecutor(1, "copy")


def go():
    global _halted
    with _lock:
        _halted = False
