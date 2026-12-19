"""Posting to YouTube, now or on a schedule: sends a post's original video to the profile's own channel.

The video goes up in pieces, in the background. YouTube gives each upload its own address, and one
such address can make one video at most. It is saved (locked) before the first piece is sent. After a
lost connection or a restart we first ask YouTube there how far it got, so nothing is posted twice.

A scheduled video goes up right away as private, with the time at which YouTube itself makes it public.
So it goes out on time even if this website is off. YouTube publishes at once when that time is already
past, so just before a video is complete we compare the time with clocks on the internet (clock.py).
"""
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app

from . import clock, locked, profiles, youtube

START_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
PIECE = 8 * 1024 * 1024   # YouTube wants a multiple of 256 KB
PIECE_TIMEOUT = 300
TRIES = 8                 # in a row without getting any further
CATEGORIES = {"Gaming": "20", "Entertainment": "24", "Music": "10", "People & Blogs": "22"}
REASONS = {
    "quotaExceeded": "YouTube's daily limit for this website is used up. Try again tomorrow.",
    "rateLimitExceeded": "YouTube asks us to slow down. Try again in a few minutes.",
    "uploadLimitExceeded": "This channel has uploaded as many videos as YouTube allows for now. Try again tomorrow.",
    "youtubeSignupRequired": "This Google account has no YouTube channel yet. Make one on YouTube, then connect again.",
    "accessNotConfigured": "YouTube is not switched on in the Google project yet.",
    "invalidTitle": "YouTube does not accept this title. Change it and try again.",
    "invalidDescription": "YouTube does not accept this caption. Change it and try again.",
    "invalidTags": "YouTube does not accept these tags. Change them and try again.",
}

AHEAD = 10 * 60           # a schedule must be at least this far ahead when the button is pressed
LAST_MOMENT = 60          # and this far when the video is complete

_lock = threading.Lock()
_running = set()


class _Lost(Exception):
    """No usable answer. Trying again is safe, after asking how far it got."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None   # never take the token to another address


_opener = urllib.request.build_opener(_NoRedirects)


def _request(method, url, token, data, headers):
    """Returns (status, headers, answer). The tests replace this one."""
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Authorization": "Bearer " + token})
    try:
        with _opener.open(req, timeout=PIECE_TIMEOUT) as r:
            status, got, body = r.status, r.headers, r.read(1_000_000)
    except urllib.error.HTTPError as e:
        try:
            with e:
                status, got, body = e.code, e.headers, e.read(1_000_000)
        except Exception as problem:
            raise _Lost(type(problem).__name__) from None
    except Exception as e:   # no internet, timed out, cut off halfway
        raise _Lost(type(e).__name__) from None
    try:
        answer = json.loads(body or b"{}")
    except ValueError:
        answer = {}
    return status, got, answer if isinstance(answer, dict) else {}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db(folder):
    con = sqlite3.connect(Path(folder) / "app.db", timeout=30)
    con.row_factory = sqlite3.Row
    return con


def _row(folder, post_id):
    con = _db(folder)
    try:
        return con.execute("SELECT * FROM youtube_posts WHERE post_id = ?", (post_id,)).fetchone()
    finally:
        con.close()


def _set(folder, post_id, **values):
    con = _db(folder)
    try:
        with con:
            con.execute(f"UPDATE youtube_posts SET {', '.join(k + ' = ?' for k in values)}, updated = ? "
                        "WHERE post_id = ?", (*values.values(), _now(), post_id))
    finally:
        con.close()


# ---------- what is sent ----------

def details(post, version, path, scheduled=False):
    """Everything YouTube gets. Raises youtube.Problem if YouTube would refuse it."""
    path, opts = Path(path), json.loads(post["platforms"]).get("youtube") or {}
    if not path.is_file() or not path.stat().st_size or not version["width"]:
        raise youtube.Problem("This file is not a video that can be posted.")
    title, text = post["title"].strip(), post["caption"].replace("\r\n", "\n")
    tags = [t.strip() for t in (opts.get("tags") or "").split(",") if t.strip()]
    if not title or len(title) > 100:
        raise youtube.Problem("YouTube needs a title of at most 100 characters.")
    if len(text.encode()) > 5000:
        raise youtube.Problem("The caption is too long for YouTube. It allows about 5000 characters.")
    if any(c in title + text + "".join(tags) for c in "<>"):
        raise youtube.Problem("YouTube does not allow < or > in the title, the caption or the tags.")
    if sum(len(t) + 3 for t in tags) > 500:
        raise youtube.Problem("There are too many tags. YouTube allows 500 characters in all.")
    status = {"privacyStatus": opts.get("privacy") if opts.get("privacy") in ("unlisted", "public") else "private",
              "selfDeclaredMadeForKids": bool(opts.get("made_for_kids"))}
    if opts.get("synthetic"):
        status["containsSyntheticMedia"] = True
    if scheduled:
        if not post["publish_at"]:
            raise youtube.Problem("Set a publish time first.")
        if _seconds(post["publish_at"]) - _real_time() < AHEAD:
            raise youtube.Problem("The publish time must be at least 10 minutes from now. Choose a later time.")
        status.update(privacyStatus="private", publishAt=post["publish_at"].replace("+00:00", "Z"))
    return {"file": str(path), "size": path.stat().st_size, "video": {
        "snippet": {"title": title, "description": text, "tags": tags,
                    "categoryId": CATEGORIES.get(opts.get("category"), "22")},
        "status": status}}


def _seconds(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _real_time():
    try:
        return clock.now(max_age=60)
    except clock.NoClock:
        raise youtube.Away("The clocks on the internet can't be reached, so a schedule can't be checked. "
                           "Try again in a few minutes.") from None


def _in_time(what):
    """Nothing may go out at a moment nobody chose."""
    at = what["video"]["status"].get("publishAt")
    if at and _seconds(at) - _real_time() < LAST_MOMENT:
        raise youtube.Problem("The publish time came before the video was completely sent, so it was not posted. "
                              "Choose a new time.")


# ---------- starting and looking ----------

def start(folder, post_id, what, user_id, again=False):
    """Begin, or go on after a stop. False = it is already on its way or posted.
    again=True is the person saying that a video with an unknown ending may be sent once more."""
    con = _db(folder)
    try:
        with con:
            started = con.execute(
                "INSERT INTO youtube_posts (post_id, status, details, user_id, created, updated) "
                "VALUES (?, 'sending', ?, ?, ?, ?) ON CONFLICT (post_id) DO UPDATE SET status = 'sending', "
                "details = excluded.details, user_id = excluded.user_id, message = '', later = 0, "
                "updated = excluded.updated "
                "WHERE status = 'stopped'", (post_id, json.dumps(what), user_id, _now(), _now())).rowcount
            if not started and again:
                started = con.execute(
                    "UPDATE youtube_posts SET status = 'sending', details = ?, user_id = ?, message = '', sent = 0, "
                    "address = NULL, address_details = NULL, finishing = 0, updated = ? "
                    "WHERE post_id = ? AND status = 'unsure'", (json.dumps(what), user_id, _now(), post_id)).rowcount
    finally:
        con.close()
    if started:
        _work(folder, post_id)
    return bool(started)


def state(folder, post_id):
    """Where it is, for the page, or None. Goes on with an upload that a restart of the website cut off."""
    row = _row(folder, post_id)
    if row is None:
        return None
    if row["status"] == "sending":
        _work(folder, post_id)
    size = json.loads(row["details"])["size"]
    return {"status": row["status"], "percent": min(99, row["sent"] * 100 // size), "message": row["message"],
            **{k: row[k] for k in ("video_id", "updated", "publish_at", "privacy", "later", "watch")}}


def give_up(folder, post_id):
    """The person changes the post: don't go on with the old one by itself."""
    _set(folder, post_id, later=0)


def _work(folder, post_id):
    job, app = (str(folder), post_id), current_app._get_current_object()
    with _lock:
        if job in _running:
            return
        _running.add(job)

    def run():
        try:
            with app.app_context():
                _safely(folder, post_id)
        finally:
            with _lock:
                _running.discard(job)
    threading.Thread(target=run, name=f"youtube-{post_id}", daemon=True).start()


def _safely(folder, post_id):
    try:
        try:
            _send(folder, post_id)
        except youtube.Problem as problem:
            what = json.loads(_row(folder, post_id)["details"])
            later = isinstance(problem, youtube.Away) and "publishAt" in what["video"]["status"]
            _set(folder, post_id, status="stopped", message=str(problem), later=int(later))
            if not later:
                _tell(folder, post_id, "was not posted to YouTube")
        except Exception as e:   # only the kind of error: its text could hold a private address
            current_app.logger.error("Posting to YouTube stopped: %s", type(e).__name__)
            _set(folder, post_id, status="stopped", message="Something went wrong on this website. Try again.")
            _tell(folder, post_id, "was not posted to YouTube")
    except Exception as e:
        current_app.logger.error("Could not save that posting stopped: %s", type(e).__name__)


def _tell(folder, post_id, what):
    """Put it in the bell: the person has probably left the page."""
    con = _db(folder)
    try:
        with con:
            con.execute("INSERT INTO notifications (user_id, text, link, created) "
                        "SELECT y.user_id, '\u201c' || p.title || '\u201d ' || ?, '/post/' || p.id, ? "
                        "FROM posts p JOIN youtube_posts y ON y.post_id = p.id WHERE p.id = ?", (what, _now(), post_id))
    finally:
        con.close()


# ---------- when nobody is looking ----------

def keep_going(app, every=30):
    """Goes on with posts that were cut off, and sees whether scheduled ones went out."""
    def run():
        while True:
            try:
                look_after(app)
            except Exception as e:
                app.logger.error("Looking after the posts failed: %s", type(e).__name__)
            time.sleep(every)
    threading.Thread(target=run, name="posts", daemon=True).start()


def look_after(app):
    with app.app_context():
        for folder in profiles.all_folders(app):
            try:
                _look_after(folder)
            except Exception as e:   # one damaged profile must not stop the others
                app.logger.error("Looking after a profile failed: %s", type(e).__name__)


def _look_after(folder):
    con = _db(folder)
    try:
        with con:
            con.execute("UPDATE youtube_posts SET status = 'sending', message = '', later = 0 "
                        "WHERE status = 'stopped' AND later = 1")
        sending = con.execute("SELECT post_id FROM youtube_posts WHERE status = 'sending'").fetchall()
        waiting = con.execute("SELECT * FROM youtube_posts WHERE status = 'done' AND watch = 1").fetchall()
    finally:
        con.close()
    for row in sending:
        _work(folder, row["post_id"])
    here = datetime.now(timezone.utc).timestamp()
    for row in waiting:
        late = here - _seconds(row["publish_at"])
        pause = 300 if late < 3600 else 3600
        if late > 60 and (row["checked"] is None or here - _seconds(row["checked"]) > pause):
            try:
                look_at_youtube(folder, row["post_id"])
            except youtube.Problem as problem:
                _set(folder, row["post_id"], checked=_now(), message=f"Could not see whether it went out. {problem}")


def look_at_youtube(folder, post_id):
    """Ask YouTube how a posted video is doing and write it down."""
    row = _row(folder, post_id)
    if row is None or row["status"] != "done":
        return
    real = youtube.video_status(folder, row["video_id"])
    if real is None:
        return _back(folder, post_id, "The video is no longer on YouTube.")
    if real.get("uploadStatus") in ("rejected", "failed"):
        why = real.get("rejectionReason") or real.get("failureReason") or "no reason given"
        return _back(folder, post_id, f"YouTube did not accept the video ({str(why)[:60]}).")
    privacy, at = real.get("privacyStatus"), real.get("publishAt")
    new, post = {"checked": _now(), "privacy": privacy, "message": ""}, {}
    if row["watch"]:
        late = datetime.now(timezone.utc).timestamp() - _seconds(row["publish_at"])
        if privacy != "private":
            new["watch"], post["status"] = 0, "published"
        elif at:
            if _seconds(at) != _seconds(row["publish_at"]):   # changed in YouTube Studio
                new["publish_at"] = post["publish_at"] = datetime.fromtimestamp(
                    _seconds(at), timezone.utc).isoformat(timespec="seconds")
            elif late > 3600:
                new["message"] = "The time has passed, but YouTube has not made the video public yet."
        elif not 0 <= late <= 600:   # right after its time YouTube may need a moment
            new["watch"], post["status"] = 0, "published"
            new["message"] = "The schedule was taken off on YouTube, so the video stays private."
    _set(folder, post_id, **new)
    if post:
        con = _db(folder)
        try:
            with con:
                con.execute(f"UPDATE posts SET {', '.join(k + ' = ?' for k in post)}, updated = ? WHERE id = ?",
                            (*post.values(), _now(), post_id))
        finally:
            con.close()
    if new.get("watch") == 0:
        _tell(folder, post_id, f"is {privacy} on YouTube now")


def _back(folder, post_id, message):
    """There is no video on YouTube, so the post can be changed and sent again."""
    con = _db(folder)
    try:
        with con:
            con.execute("UPDATE youtube_posts SET status = 'stopped', message = ?, video_id = NULL, watch = 0, "
                        "later = 0, sent = 0, finishing = 0, updated = ? WHERE post_id = ?", (message, _now(), post_id))
            con.execute("UPDATE posts SET status = 'draft', updated = ? WHERE id = ?", (_now(), post_id))
    finally:
        con.close()
    _tell(folder, post_id, "is not on YouTube")


# ---------- the upload itself ----------

def _refused(status, answer):
    reason = youtube._reason(answer)
    current_app.logger.warning("YouTube refused the video: %s %s", status, reason)
    return youtube.Problem(REASONS.get(reason, f"YouTube refused the video ({reason}). Nothing was posted."))


def _open(what, token):
    """Ask YouTube for an upload address. This does not make a video yet."""
    status, headers, answer = _request("POST", START_URL, token, json.dumps(what["video"]).encode(), {
        "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": "video/*",
        "X-Upload-Content-Length": str(what["size"])})
    if status == 200:
        address = headers.get("Location") or ""
        parts = urlsplit(address)
        if parts.scheme == "https" and (parts.hostname or "").endswith(".googleapis.com"):
            return status, address, answer
        raise _Lost("no address")
    return status, None, answer


def _send(folder, post_id):
    row = _row(folder, post_id)
    if row is None or row["status"] != "sending":
        return
    key = youtube._lock_key()
    what = json.loads(row["details"])
    address, theirs, finishing = None, None, bool(row["finishing"])
    if row["address"]:
        try:
            address = locked.unlock(key, row["address"]).decode()
            theirs = json.loads(row["address_details"])
        except locked.KeyProblem:
            if finishing:
                return _unsure(folder, post_id)
    at, ask, tries, refreshed = 0, address is not None, 0, False
    token = youtube.access_token(folder)

    def wait():
        nonlocal tries
        tries += 1
        if tries > TRIES:
            raise youtube.Away("The connection to YouTube was lost. Try again: it goes on where it stopped.")
        time.sleep(min(60, 2 ** (tries - 1)))

    with open(what["file"], "rb") as f:
        while True:
            try:
                if address is None:
                    _in_time(what)
                    status, address, answer = _open(what, token)
                    if address:
                        theirs, at, ask, finishing = what, 0, False, False
                        _set(folder, post_id, address=locked.lock(key, address.encode()), sent=0, finishing=0,
                             address_details=json.dumps(what))
                        continue
                elif ask:   # "bytes */size" asks how much YouTube has
                    status, headers, answer = _request("PUT", address, token, b"", {
                        "Content-Range": f"bytes */{theirs['size']}"})
                else:
                    f.seek(at)
                    data = f.read(min(PIECE, what["size"] - at))
                    if not data:
                        raise youtube.Problem("The video file on this website has changed. Upload it again.")
                    if at + len(data) == what["size"]:   # from here on there may be a video
                        _in_time(what)
                        finishing = True
                        _set(folder, post_id, finishing=1)
                    status, headers, answer = _request("PUT", address, token, data, {
                        "Content-Type": "video/*",
                        "Content-Range": f"bytes {at}-{at + len(data) - 1}/{what['size']}"})
            except _Lost:
                ask = address is not None
                wait()
                continue

            if status == 401:
                if refreshed:
                    raise _refused(status, answer)
                token, refreshed, ask = youtube.access_token(folder), True, address is not None
                continue
            refreshed = False
            if status in (200, 201):
                return (_done(folder, post_id, answer, theirs) if answer.get("id")
                        else _unsure(folder, post_id))
            if status == 308:
                have = headers.get("Range") or ""
                have = int(have.rsplit("-", 1)[1]) + 1 if "-" in have else 0
                if theirs != what and have < theirs["size"]:   # the post was changed after it stopped
                    address = None   # a half-sent upload never becomes a video, so start over
                    continue
                if have > at:
                    tries = 0
                elif not ask:
                    wait()
                at, ask = have, False
                _set(folder, post_id, sent=at)
                if at >= theirs["size"]:   # YouTube has everything but is not finished with it
                    ask = True
                    wait()
            elif status in (404, 410):   # YouTube no longer knows the address
                if finishing:
                    return _unsure(folder, post_id)
                address = None
                wait()
            elif status in (408, 429) or status >= 500:
                ask = address is not None
                wait()
            else:
                _set(folder, post_id, address=None, address_details=None, finishing=0, sent=0)
                raise _refused(status, answer)


def _unsure(folder, post_id):
    _set(folder, post_id, status="unsure", message="The connection was lost at the very end, so the video may be "
         "on YouTube already. Look in YouTube Studio before you post it again.")


def _done(folder, post_id, answer, sent):
    """sent: what YouTube got. After a late change of the post that can differ from the post."""
    wanted, real = sent["video"]["status"], answer.get("status") or {}
    at = wanted.get("publishAt")
    at = at and at.replace("Z", "+00:00")
    privacy = real.get("privacyStatus") or wanted["privacyStatus"]
    con = _db(folder)
    try:
        with con:
            con.execute("UPDATE youtube_posts SET status = 'done', video_id = ?, message = '', address = NULL, "
                        "address_details = NULL, later = 0, publish_at = ?, watch = ?, privacy = ?, checked = NULL, "
                        "updated = ? WHERE post_id = ?", (answer["id"], at, int(bool(at)), privacy, _now(), post_id))
            con.execute("UPDATE posts SET status = ?, publish_at = ?, updated = ? WHERE id = ?",
                        ("scheduled" if at else "published", at or _now(), _now(), post_id))
            con.execute("INSERT INTO activity (user_id, client_id, text, link, created) "
                        "SELECT y.user_id, p.client_id, ? || ' \u201c' || p.title || '\u201d ' || ?, "
                        "'/post/' || p.id, ? FROM posts p JOIN youtube_posts y ON y.post_id = p.id WHERE p.id = ?",
                        ("scheduled" if at else "posted", "on YouTube" if at else f"to YouTube as {privacy}",
                         _now(), post_id))
    finally:
        con.close()
