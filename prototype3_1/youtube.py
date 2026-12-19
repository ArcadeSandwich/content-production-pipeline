"""Connecting a profile to its YouTube channel, through Google's own permission page.

The person signs in at Google, never here. Google hands back a token: the permission to use the
channel. It is kept outside the project, in the private folder that also holds the website's Google
key (google-client.json), one locked (encrypted) file per profile. Never log a token, put it on a
page or commit it.
"""
import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from flask import current_app

from . import locked

PERMISSION_PAGE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNEL_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
VIDEO_URL = "https://www.googleapis.com/youtube/v3/videos?part=status&id="
# Upload videos, and see the channel's name and whether a post went out. Nothing more.
SCOPES = ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly")
TIMEOUT = 20

_lock = threading.Lock()


class Problem(Exception):
    """Something to tell the person. The text is shown on the page."""


class Away(Problem):
    """Google can't be reached right now. Trying again later can help."""


class Ended(Problem):
    """Google no longer accepts the permission; the person has to connect again."""


# ---------- the website's own key ----------

def _key():
    place = current_app.config["GOOGLE_DIR"]
    if not place:
        return None
    try:
        key = json.loads((Path(place) / "google-client.json").read_text("utf-8"))["web"]
        return key if key["client_id"] and key["client_secret"] else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        current_app.logger.error("google-client.json can't be read. Download it again from Google.")
        return None


def ready():
    return _key() is not None


def _need_key():
    key = _key()
    if key is None:
        raise Problem("YouTube isn't set up on this website yet: its Google key is missing.")
    return key


# ---------- one locked file per profile ----------

def _lock_key():
    return Path(current_app.config["GOOGLE_DIR"]) / "saved-connections.key"


def _file(folder):
    return Path(current_app.config["GOOGLE_DIR"]) / "youtube" / (Path(folder).name + ".json")


def connection(folder):
    """What is saved for this profile, or None. Holds the token: never pass it to a page whole."""
    if not current_app.config["GOOGLE_DIR"]:
        return None
    try:
        return json.loads(locked.unlock(_lock_key(), _file(folder).read_bytes()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, locked.KeyProblem) as e:
        current_app.logger.error("A saved YouTube connection can't be opened: %s", e)
        return None


def for_page(folder):
    """The connection without its token."""
    saved = connection(folder)
    return {k: saved.get(k) for k in ("channel_id", "channel", "connected", "ended")} if saved else None


def _cannot_lock(e):
    current_app.logger.error("The key for saved connections (saved-connections.key) can't be used: %s", e)
    return Problem("YouTube can't be connected now, because this website can't lock the permission safely.")


def _save(folder, data):
    try:
        locked.write(_file(folder), locked.lock(_lock_key(), json.dumps(data).encode()))
    except locked.KeyProblem as e:
        raise _cannot_lock(e) from None


# ---------- talking to Google ----------

def _send(url, form=None, token=None):
    """Returns (status, answer). Only the fixed Google addresses above are used."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode() if form is not None else None)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, body = r.status, r.read(1_000_000)
    except urllib.error.HTTPError as e:
        with e:
            status, body = e.code, e.read(1_000_000)
    except OSError:
        raise Away("Google could not be reached. Check the internet connection and try again.") from None
    try:
        answer = json.loads(body or b"{}")
    except ValueError:
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


def _reason(answer):
    """Google's short error word, safe to log."""
    error = answer.get("error")
    if isinstance(error, dict):
        details = error.get("errors") or [{}]
        return str(details[0].get("reason") or error.get("status") or "unknown")[:60]
    return str(error or "unknown")[:60]


def _channel(token):
    status, answer = _send(CHANNEL_URL, token=token)
    if status == 401:
        raise Ended("Google ended the connection. Connect YouTube again.")
    if status != 200:
        reason = _reason(answer)
        current_app.logger.warning("YouTube did not give the channel: %s %s", status, reason)
        if reason == "youtubeSignupRequired":
            raise Problem("This Google account has no YouTube channel yet. Make one on YouTube, then connect again.")
        if reason in ("accessNotConfigured", "SERVICE_DISABLED"):
            raise Problem("YouTube is not switched on in the Google project yet.")
        if reason in ("quotaExceeded", "rateLimitExceeded"):
            raise Problem("YouTube's daily limit for this website is used up. Try again tomorrow.")
        raise Problem("YouTube did not answer as expected. Try again in a few minutes.")
    items = answer.get("items") or []
    if not items:
        raise Problem("This Google account has no YouTube channel yet. Make one on YouTube, then connect again.")
    return items[0]["id"], items[0]["snippet"]["title"]


def start(return_address):
    """Returns (Google's page to open, what to remember in the session until the person is back)."""
    key = _need_key()
    allowed = key.get("redirect_uris") or []
    if return_address not in allowed:
        places = sorted({urllib.parse.urlsplit(a)._replace(path="", query="").geturl() for a in allowed})
        raise Problem("Google only knows this website under another address. Open it at "
                      + (" or ".join(places) or "the address given to Google") + " and connect there.")
    try:   # before the person goes to Google, not after
        with _lock:
            locked.prepare(_lock_key())
    except locked.KeyProblem as e:
        raise _cannot_lock(e) from None
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    page = PERMISSION_PAGE + "?" + urllib.parse.urlencode({
        "client_id": key["client_id"], "redirect_uri": return_address, "response_type": "code",
        "scope": " ".join(SCOPES), "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        "access_type": "offline", "prompt": "select_account consent"})
    return page, {"state": state, "verifier": verifier, "address": return_address, "at": time.time()}


def finish(folder, started, args):
    """The person is back from Google. Saves the connection and returns the channel's name."""
    if (not started or time.time() - started["at"] > 15 * 60
            or not secrets.compare_digest(started["state"].encode(), args.get("state", "").encode())):
        raise Problem("That took too long or was started in another window. Press Connect YouTube again.")
    if args.get("error"):
        raise Problem("YouTube was not connected, because permission was not given at Google."
                      if args["error"] == "access_denied" else "Google could not connect YouTube. Try again.")
    key = _need_key()
    status, answer = _send(TOKEN_URL, {
        "grant_type": "authorization_code", "code": args.get("code", ""), "code_verifier": started["verifier"],
        "redirect_uri": started["address"], "client_id": key["client_id"], "client_secret": key["client_secret"]})
    if status != 200 or not answer.get("access_token"):
        current_app.logger.warning("Google refused the connection: %s %s", status, _reason(answer))
        raise Problem("Google refused the connection. Press Connect YouTube to try again.")
    if not set(SCOPES) <= set(answer.get("scope", "").split()):
        raise Problem("YouTube was not connected: both boxes on Google's page must be ticked. Try again.")
    if not answer.get("refresh_token"):
        raise Problem("Google gave permission for one hour only. Press Connect YouTube to try again.")
    channel_id, channel = _channel(answer["access_token"])
    with _lock:
        _save(folder, {"channel_id": channel_id, "channel": channel, "refresh_token": answer["refresh_token"],
                       "connected": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "ended": False})
    return channel


def access_token(folder):
    """A fresh one-hour token for this profile's channel."""
    saved = connection(folder)
    if saved is None:
        raise Problem("YouTube is not connected yet.")
    key = _need_key()
    status, answer = _send(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": saved["refresh_token"],
                                       "client_id": key["client_id"], "client_secret": key["client_secret"]})
    if status == 200 and answer.get("access_token"):
        return answer["access_token"]
    current_app.logger.warning("Google gave no new token: %s %s", status, _reason(answer))
    if answer.get("error") == "invalid_grant":
        with _lock:
            now_saved = connection(folder)   # it may have been connected again in the meantime
            if now_saved and now_saved["refresh_token"] == saved["refresh_token"]:
                _save(folder, {**saved, "ended": True})
        raise Ended("Google ended the connection. Connect YouTube again.")
    raise Away("Google did not answer as expected. Try again in a few minutes.")


def check(folder):
    """Ask YouTube right now whether the connection works. Returns the channel's name."""
    return _channel(access_token(folder))[1]


def video_status(folder, video_id):
    """What YouTube says about a video of this channel, or None if it is not there any more."""
    status, answer = _send(VIDEO_URL + urllib.parse.quote(video_id, safe=""), token=access_token(folder))
    if status != 200:
        current_app.logger.warning("YouTube did not give the video: %s %s", status, _reason(answer))
        raise Away("YouTube did not answer as expected. Try again in a few minutes.")
    items = answer.get("items") or []
    return items[0].get("status") or {} if items else None


def disconnect(folder):
    """Forget the channel here and withdraw the permission at Google. False = Google was not told."""
    with _lock:
        saved = connection(folder)
        if current_app.config["GOOGLE_DIR"]:
            _file(folder).unlink(missing_ok=True)
    if saved is None or saved.get("ended"):
        return True
    try:
        status, answer = _send(REVOKE_URL, {"token": saved["refresh_token"]})
    except Problem:
        return False
    return status == 200 or answer.get("error") == "invalid_token"
