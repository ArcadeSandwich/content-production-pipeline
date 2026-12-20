"""YouTube: connecting through Google's sign-in for desktop programs, and uploading in pieces.

The person signs in at Google, never here. The key file from Google ("google-client.json", with an
"installed" part) and the saved connection lie in the program's own data folder for real mode. The
connection is encrypted there (locked.py). Never log a token, put it on a page or commit it.

The upload goes in pieces. YouTube gives each upload its own address, and one such address can make
one video at most. It is saved (encrypted) before the first piece is sent. After a lost connection
or a restart we first ask YouTube there how far it got, so nothing is posted twice. A scheduled video
goes up right away as private, with the time at which YouTube itself makes it public; YouTube
publishes at once when that time is already past, so the time is compared with clocks on the
internet (clock.py), also just before the video is complete.

All contact with Google goes through google(). The tests replace it.
"""
import base64
import hashlib
import http.client
import json
import logging
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .. import clock, locked
from . import Lost, Platform, Problem, Unsure, register

log = logging.getLogger("crosspost.youtube")

PERMISSION_PAGE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNEL_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
START_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
# Upload videos, and see the channel's name. Nothing more.
SCOPES = ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly")
PIECE = 8 * 1024 * 1024   # YouTube wants a multiple of 256 KB
TIMEOUT = 300
CATEGORIES = {"Gaming": "20", "Entertainment": "24", "Music": "10", "People & Blogs": "22"}
AHEAD = 10 * 60           # a schedule must be at least this far ahead when Post is pressed
LAST_MOMENT = 60          # and this far when the video is complete
REASONS = {
    "quotaExceeded": "YouTube's daily limit for this program is used up. Try again tomorrow.",
    "rateLimitExceeded": "YouTube asks us to slow down. Try again in a few minutes.",
    "uploadLimitExceeded": "This channel has uploaded as many videos as YouTube allows for now. Try again tomorrow.",
    "youtubeSignupRequired": "This Google account has no YouTube channel yet. Make one on YouTube, then connect again.",
    "accessNotConfigured": "YouTube is not switched on in the Google project yet.",
    "invalidTitle": "YouTube does not accept this title. Change it and try again.",
    "invalidDescription": "YouTube does not accept this caption. Change it and try again.",
    "invalidTags": "YouTube does not accept these tags. Change them and try again.",
}
_lock = threading.Lock()


class Ended(Problem):
    """Google no longer accepts the permission; the person has to connect again."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None   # never take the token to another address


_live = []   # connections that are open now, so they can be cut at once
_live_lock = threading.Lock()


def _remember(conn, began):
    """Called when a connection is open. One that was being made while connections were cut is closed at once:
    nothing is sent over it."""
    with _live_lock:
        if _epoch != began:
            try:
                conn.sock.close()
            except OSError:
                pass
            raise OSError("cut")
        _live[:] = [c for c in _live if c.fileno() != -1]
        _live.append(conn.sock)


class _Plain(http.client.HTTPConnection):
    def connect(self):
        began = _epoch
        super().connect()
        _remember(self, began)


class _Secure(http.client.HTTPSConnection):
    def connect(self):
        began = _epoch
        super().connect()
        _remember(self, began)


class _PlainHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Plain, req)


class _SecureHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Secure, req, context=self._context)


_opener = urllib.request.build_opener(_NoRedirects, _PlainHandler, _SecureHandler)


def cut_connections():
    """Cuts every connection that waits for Google right now (a piece may take minutes to answer)."""
    global _epoch
    with _lock:   # a connection being saved right now is finished first; any later one sees the new number
        with _live_lock:
            _epoch += 1
            socks = list(_live)
    for sock in socks:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


_epoch = 0   # goes up when connections are cut; a request that began before gives up at once


def google(method, url, token=None, data=None, headers=None, form=None):
    """The one place that talks to Google. Returns (status, headers, answer). Raises Lost without an answer.
    The request runs in its own thread, so cut_connections() ends the wait at once instead of after minutes."""
    began, box = _epoch, {}

    def work():
        try:
            box["done"] = _ask(method, url, token, data, headers, form)
        except BaseException as e:   # handed to the one who waits
            box["failed"] = e
    worker = threading.Thread(target=work, name="google", daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(0.1)
        if _epoch != began:
            raise Lost("cut")
    if "failed" in box:
        raise box["failed"]
    return box["done"]


def _ask(method, url, token, data, headers, form):
    if form is not None:
        data, headers = urllib.parse.urlencode(form).encode(), {**(headers or {}),
                                                                "Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            status, got, body = r.status, r.headers, r.read(1_000_000)
    except urllib.error.HTTPError as e:
        try:
            with e:
                status, got, body = e.code, e.headers, e.read(1_000_000)
        except Exception as problem:
            raise Lost(type(problem).__name__) from None
    except Exception as e:   # no internet, timed out, cut off halfway
        raise Lost(type(e).__name__) from None
    try:
        answer = json.loads(body or b"{}")
    except ValueError:
        answer = {}
    return status, got, answer if isinstance(answer, dict) else {}


def _reason(answer):
    """Google's short error word, safe to log."""
    error = answer.get("error")
    if isinstance(error, dict):
        details = error.get("errors") or [{}]
        return str(details[0].get("reason") or error.get("status") or "unknown")[:60]
    return str(error or "unknown")[:60]


# ---------- the key and the saved connection (in the data folder) ----------

def key_file(home):
    return home / "google-client.json"


def connection_file(home):
    return home / "connection.json"


def _lock_key(home):
    return home / "saved-connections.key"


def _key(home):
    """The desktop key from Google, or None when it is not there."""
    try:
        key = json.loads(key_file(home).read_text("utf-8"))["installed"]
        return key if key["client_id"] and key["client_secret"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _need_key(home):
    key = _key(home)
    if key is None:
        raise Problem("YouTube isn't set up yet: the key file from Google (google-client.json, a desktop key) "
                      "is missing or not the right kind. Everything else works without it.")
    return key


def saved(home):
    """What is saved, or None. Holds the token: never pass it to a page whole."""
    try:
        return json.loads(locked.unlock(_lock_key(home), connection_file(home).read_bytes()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, locked.KeyProblem) as e:
        log.error("A saved YouTube connection can't be opened: %s", type(e).__name__)
        return None


def _save(home, data):
    try:
        locked.write(connection_file(home), locked.lock(_lock_key(home), json.dumps(data).encode()))
    except locked.KeyProblem as e:
        log.error("The key for saved connections can't be used: %s", e)
        raise Problem("YouTube can't be connected now, because this program can't lock the permission safely.") from None


def _channel(token):
    status, _, answer = google("GET", CHANNEL_URL, token=token)
    if status == 401:
        raise Ended("Google ended the connection. Connect YouTube again.")
    if status != 200:
        reason = _reason(answer)
        log.warning("YouTube did not give the channel: %s %s", status, reason)
        if reason in REASONS:
            raise Problem(REASONS[reason])
        raise Problem("YouTube did not answer as expected. Try again in a few minutes.")
    items = answer.get("items") or []
    if not items:
        raise Problem("This Google account has no YouTube channel yet. Make one on YouTube, then connect again.")
    return items[0]["id"], items[0]["snippet"]["title"]


def access_token(home):
    """A fresh one-hour token for the connected channel."""
    have = saved(home)
    if have is None or have.get("ended"):
        raise Problem("YouTube is not connected. Connect it first.")
    key = _need_key(home)
    began = _epoch
    status, _, answer = google("POST", TOKEN_URL, form={
        "grant_type": "refresh_token", "refresh_token": have["refresh_token"],
        "client_id": key["client_id"], "client_secret": key["client_secret"]})
    if status == 200 and answer.get("access_token"):
        return answer["access_token"]
    log.warning("Google gave no new token: %s %s", status, _reason(answer))
    if answer.get("error") == "invalid_grant":
        with _lock:
            if _epoch == began:   # after a delete there is nothing to mark
                _save(home, {**have, "ended": True})
        raise Ended("Google ended the connection. Connect YouTube again.")
    raise Lost("no new token")


# ---------- clocks (D5) ----------

def _real_time():
    try:
        return clock.now(max_age=60)
    except clock.NoClock:
        raise Problem("The clocks on the internet can't be reached, so a schedule can't be checked. "
                      "Nothing was scheduled. Try again in a few minutes.") from None


def _utc(when):
    try:
        at = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    except ValueError:
        raise Problem("The publish time is not a time.") from None
    if at.tzinfo is None:
        raise Problem("The publish time has no time zone.")
    return at.astimezone(timezone.utc)


# ---------- the platform ----------

@register
class YouTube(Platform):
    id = "youtube"
    label = "YouTube"
    can_schedule = True
    options = (
        {"name": "privacy", "label": "Who can see it", "kind": "select",
         "choices": ["private", "unlisted", "public"], "default": "private"},
        {"name": "category", "label": "Category", "kind": "select", "choices": list(CATEGORIES),
         "default": "People & Blogs"},
        {"name": "made_for_kids", "label": "Made for kids", "kind": "check", "default": False},
        {"name": "synthetic", "label": "Contains altered or made-up realistic content", "kind": "check",
         "default": False},
        {"name": "tags", "label": "Tags (separated by commas)", "kind": "text", "default": ""},
    )

    def cancel(self):
        cut_connections()

    # ----- connection -----
    def connection(self):
        if _key(self.home) is None:
            return {"connected": False, "name": "", "message":
                    "Not set up: the Google key file is missing. Everything else works without it."}
        have = saved(self.home)
        if have is None:
            return {"connected": False, "name": "", "message": "Not connected."}
        if have.get("ended"):
            return {"connected": False, "name": have.get("channel", ""), "message":
                    "Google ended the connection. Connect YouTube again."}
        return {"connected": True, "name": have.get("channel", ""), "message": ""}

    def connect_start(self, connect):
        key = _need_key(connect.home)
        back = f"http://127.0.0.1:{connect.port}/connection/{self.id}/back"
        try:   # before the person goes to Google, not after
            with _lock:
                locked.prepare(_lock_key(connect.home))
        except locked.KeyProblem:
            raise Problem("YouTube can't be connected now, because this program can't lock the permission safely.") from None
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        page = PERMISSION_PAGE + "?" + urllib.parse.urlencode({
            "client_id": key["client_id"], "redirect_uri": back, "response_type": "code",
            "scope": " ".join(SCOPES), "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "access_type": "offline", "prompt": "select_account consent"})
        return page, {"state": state, "verifier": verifier, "address": back}

    def connect_back(self, connect, started, args):
        if args.get("error"):
            raise Problem("YouTube was not connected, because permission was not given at Google."
                          if args["error"] == "access_denied" else "Google could not connect YouTube. Try again.")
        key = _need_key(connect.home)
        try:
            return self._back(connect, started, args, key)
        except Lost:
            raise Problem("Google could not be reached. Check the internet connection, then press Connect "
                          "YouTube again.") from None

    def _back(self, connect, started, args, key):
        began = _epoch
        status, _, answer = google("POST", TOKEN_URL, form={
            "grant_type": "authorization_code", "code": args.get("code", ""), "code_verifier": started["verifier"],
            "redirect_uri": started["address"], "client_id": key["client_id"], "client_secret": key["client_secret"]})
        if status != 200 or not answer.get("access_token"):
            log.warning("Google refused the connection: %s %s", status, _reason(answer))
            raise Problem("Google refused the connection. Press Connect YouTube to try again.")
        if not set(SCOPES) <= set(answer.get("scope", "").split()):
            raise Problem("YouTube was not connected: both boxes on Google's page must be ticked. Try again.")
        if not answer.get("refresh_token"):
            raise Problem("Google gave permission for one hour only. Press Connect YouTube to try again.")
        channel_id, channel = _channel(answer["access_token"])
        with _lock:
            if _epoch != began:   # everything was deleted (or stopped) while Google was answering
                raise Problem("The program was told to delete everything while this was connecting, so nothing "
                              "was saved. Press Connect YouTube again if you still want it.")
            _save(connect.home, {"channel_id": channel_id, "channel": channel,
                                 "refresh_token": answer["refresh_token"], "ended": False,
                                 "connected": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())})
        return channel

    def connect_end(self, connect):
        """Forget the connection here, then ask Google to end it. False = Google was not told."""
        with _lock:
            have = saved(connect.home)
            there = connection_file(connect.home).exists()
            connection_file(connect.home).unlink(missing_ok=True)
        if have is None:
            return not there   # a saved connection that can't be opened can't be ended at Google from here
        if have.get("ended"):
            return True
        try:
            status, _, answer = google("POST", REVOKE_URL, form={"token": have["refresh_token"]})
        except Lost:
            return False
        return status == 200 or answer.get("error") == "invalid_token"

    # ----- what is sent -----
    def _video(self, post, options, when):
        """Everything YouTube gets about the video. Raises Problem if YouTube would refuse it."""
        title, text = post["title"].strip(), post["caption"].replace("\r\n", "\n")
        tags = [t.strip() for t in (options.get("tags") or "").split(",") if t.strip()]
        if not title or len(title) > 100:
            raise Problem("YouTube needs a title of at most 100 characters.")
        if len(text.encode()) > 5000:
            raise Problem("The caption is too long for YouTube. It allows about 5000 characters.")
        if any(c in title + text + "".join(tags) for c in "<>"):
            raise Problem("YouTube does not allow < or > in the title, the caption or the tags.")
        if sum(len(t) + 3 for t in tags) > 500:
            raise Problem("There are too many tags. YouTube allows 500 characters in all.")
        status = {"privacyStatus": options.get("privacy") if options.get("privacy") in ("unlisted", "public")
                  else "private", "selfDeclaredMadeForKids": bool(options.get("made_for_kids"))}
        if options.get("synthetic"):
            status["containsSyntheticMedia"] = True
        if when:   # up as private now; YouTube itself makes it public at that time
            status.update(privacyStatus="private",
                          publishAt=_utc(when).isoformat(timespec="seconds").replace("+00:00", "Z"))
        return {"snippet": {"title": title, "description": text, "tags": tags,
                            "categoryId": CATEGORIES.get(options.get("category"), "22")}, "status": status}

    def check(self, post, options, clip, when):
        if not (self.connection() or {}).get("connected"):
            raise Problem("YouTube is not connected. Connect it on the settings page first.")
        if not clip:
            raise Problem("Choose a video first.")
        self._video(post, options, when)
        if when and _utc(when).timestamp() - _real_time() < AHEAD:
            raise Problem("The publish time must be at least 10 minutes from now. Choose a later time.")

    def _in_time(self, video):
        """Nothing may go out at a moment nobody chose."""
        at = video["status"].get("publishAt")
        if at and _utc(at).timestamp() - _real_time() < LAST_MOMENT:
            raise Problem("The publish time came before the video was completely sent, so it was not posted. "
                          "Choose a new time.")

    # ----- the upload -----
    def _refused(self, status, answer):
        reason = _reason(answer)
        log.warning("YouTube refused the video: %s %s", status, reason)
        return Problem(REASONS.get(reason, f"YouTube refused the video ({reason}). Nothing was posted."))

    def send(self, job):
        video = self._video(job.post, job.options, job.when)
        size = job.clip.stat().st_size
        if not size:
            raise Problem("The video file in this program is empty. Upload it again.")
        key, finishing, address = _lock_key(job.home), bool(job.extra.get("finishing")), None
        if job.address:
            try:
                address = locked.unlock(key, job.address.encode()).decode()
            except locked.KeyProblem:
                if finishing:
                    raise Unsure("the saved address can't be opened") from None
                job.save(address=None, sent=0, extra={})   # nothing was complete: start over
        at, ask, refreshed = job.sent if address else 0, address is not None, False
        token = access_token(job.home)
        with job.clip.open("rb") as f:
            while True:
                job.step()
                if address is None:
                    self._in_time(video)
                    status, headers, answer = google("POST", START_URL, token, json.dumps(video).encode(), {
                        "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": "video/*",
                        "X-Upload-Content-Length": str(size)})
                    if status == 200:
                        address = headers.get("Location") or ""
                        parts = urlsplit(address)
                        if not (parts.scheme == "https" and (parts.hostname or "").endswith(".googleapis.com")):
                            raise Lost("no address")
                        at, ask, finishing = 0, False, False
                        job.save(address=locked.lock(key, address.encode()).decode(), sent=0, extra={})
                        continue
                elif ask:   # "bytes */size" asks how much YouTube has
                    status, headers, answer = google("PUT", address, token, b"", {"Content-Range": f"bytes */{size}"})
                else:
                    f.seek(at)
                    data = f.read(min(PIECE, size - at))
                    if not data:
                        raise Problem("The video file in this program has changed. Upload it again.")
                    if at + len(data) == size:   # from here on there may be a video
                        self._in_time(video)
                        finishing = True
                        job.save(extra={"finishing": True})
                    try:
                        status, headers, answer = google("PUT", address, token, data, {
                            "Content-Type": "video/*", "Content-Range": f"bytes {at}-{at + len(data) - 1}/{size}"})
                    except Lost:
                        raise   # the next try asks YouTube first, because the address is saved
                if status == 401:
                    if refreshed:
                        raise self._refused(status, answer)
                    token, refreshed, ask = access_token(job.home), True, address is not None
                    continue
                refreshed = False
                if status in (200, 201):
                    if answer.get("id"):
                        return f"https://www.youtube.com/watch?v={answer['id']}"
                    raise Unsure("no video id in the answer")
                if status == 308:
                    have = headers.get("Range") or ""
                    have = int(have.rsplit("-", 1)[1]) + 1 if "-" in have else 0
                    if have <= at and not ask:   # YouTube did not take the piece: wait and ask again
                        raise Lost("piece not taken")
                    at, ask = have, False
                    job.save(sent=at)
                    job.progress(at * 100 // size)
                    if at >= size:   # YouTube has everything but is not finished with it
                        ask = True
                        raise Lost("not finished yet")
                elif status in (404, 410):   # YouTube no longer knows the address
                    if finishing:
                        raise Unsure("the address is gone at the very end")
                    job.save(address=None, sent=0, extra={})
                    raise Lost("the address is unknown")   # counted like a lost connection: same pause, same limit
                elif status in (408, 429) or status >= 500:
                    raise Lost(str(status))
                else:
                    if not finishing:   # once the end was reached the address is kept: a video may exist
                        job.save(address=None, sent=0, extra={})
                    raise self._refused(status, answer)
