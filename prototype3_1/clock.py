"""The real time, from several clocks on the internet.

A wrong clock on this computer would make a scheduled post go out at the wrong moment: YouTube
publishes at once when the time it gets is already past. So we ask independent time servers and only
believe what most of them agree on. Nothing about the website or the person is sent.
"""
import socket
import struct
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

TIME_SERVERS = ("time.google.com", "time.cloudflare.com", "time.windows.com", "pool.ntp.org")
WEBSITES = ("https://www.google.com/generate_204", "https://github.com")   # if a network blocks time servers
TIMEOUT = 4
AGREE = 5          # seconds the clocks may differ from each other
KEEP = 10 * 60     # ask again after this long
SINCE_1900 = 2208988800

_lock = threading.Lock()
_last = None       # (time.monotonic() then, the real time then, how many clocks agreed)


class NoClock(Exception):
    """Too few online clocks answered, or they don't agree."""


def _time_server(name):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(TIMEOUT)
        s.connect((name, 123))
        sent = time.monotonic()
        s.send(b"\x23" + 47 * b"\0")
        data = s.recv(512)
        back = time.monotonic()
    if len(data) < 48 or data[0] & 7 != 4 or data[0] >> 6 == 3 or not 1 <= data[1] <= 15:
        raise ValueError("not a usable answer")
    whole, part = struct.unpack("!II", data[40:48])
    return back, whole - SINCE_1900 + part / 2 ** 32 + (back - sent) / 2


def _website(url):
    sent = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=TIMEOUT) as r:
        back = time.monotonic()
        return back, parsedate_to_datetime(r.headers["Date"]).timestamp() + .5 + (back - sent) / 2


def _ask_all():
    """What each clock says it is right now. The tests replace this one."""
    def ask(job):
        try:
            return job[0](job[1])
        except Exception:
            return None
    jobs = [(_time_server, n) for n in TIME_SERVERS] + [(_website, u) for u in WEBSITES]
    with ThreadPoolExecutor(len(jobs)) as pool:
        answers = [a for a in pool.map(ask, jobs) if a]
    here = time.monotonic()
    return [real + here - then for then, real in answers]


def check(max_age=KEEP):
    """(the real time now, how many clocks agreed). Raises NoClock."""
    global _last
    with _lock:
        if _last is None or time.monotonic() - _last[0] > max_age:
            answers = sorted(_ask_all())
            middle = answers[len(answers) // 2] if answers else 0
            agreed = [a for a in answers if abs(a - middle) <= AGREE]
            if len(agreed) < 2 or len(agreed) * 2 <= len(answers):
                raise NoClock
            _last = (time.monotonic(), agreed[len(agreed) // 2], len(agreed))
        return _last[1] + time.monotonic() - _last[0], _last[2]


def now(max_age=KEEP):
    return check(max_age)[0]
