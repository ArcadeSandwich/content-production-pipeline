"""The engine: the open draft, posting it, and sending to every platform in the background.

The screens call the plain functions at the bottom (draft(), post(id), history() ...). They use
the engine of the running app. Everything that matters is in the database, so a restart goes on
with uploads that were on their way, and nothing else is ever sent by itself.
"""
import contextlib
import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from flask import current_app

from . import platforms, previews
from .media import stored_path
from .platforms import Lost, Problem, Unsure
from .store import Store, now

STATES = ("sending", "stopped", "unsure", "done", "scheduled")
TRIES = 8   # lost connections in a row before it stops and asks the person


class Gate:
    """Many requests that write may run together; deleting everything runs alone. Deleting is not starved."""
    def __init__(self):
        self._c, self._readers, self._writer, self._waiting = threading.Condition(), 0, False, 0

    @contextlib.contextmanager
    def shared(self):
        with self._c:
            while self._writer or self._waiting:
                self._c.wait()
            self._readers += 1
        try:
            yield
        finally:
            with self._c:
                self._readers -= 1
                self._c.notify_all()

    @contextlib.contextmanager
    def exclusive(self):
        with self._c:
            self._waiting += 1
            while self._writer or self._readers:
                self._c.wait()
            self._waiting -= 1
            self._writer = True
        try:
            yield
        finally:
            with self._c:
                self._writer = False
                self._c.notify_all()


UNSURE_TEXT = ("The answer was lost at the very end, so the video may be posted already. "
               "Look at the platform before you send it again.")


class Changed(Exception):
    """The open draft holds another clip than the page shows (another tab changed it)."""


_ANY = object()


def read_when(value):
    """A saved time as an ISO text, or None when it is empty or can't be read (never an error)."""
    try:
        at = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return at.isoformat(timespec="seconds") if 2000 <= at.year <= 9999 else None


def clean_when(value):
    """The time a person chose, as ISO text with its offset. Raises Problem when it can't be used."""
    if value in (None, ""):
        return None
    at = read_when(value)
    if at is None:
        raise Problem("That time can't be read. Choose a full date and time.")
    at = datetime.fromisoformat(at)
    if at.tzinfo is None:
        at = at.astimezone()   # the time of this computer
    here = datetime.now(timezone.utc)
    if at <= here:
        raise Problem("That time has passed. Choose a later time.")
    if at > here + timedelta(days=730):
        raise Problem("That time is more than 2 years ahead. Choose an earlier time.")
    return at.isoformat(timespec="seconds")


class Cancelled(Exception):
    """The program is closing or everything is being deleted."""


class Job:
    """What a platform gets for one send. It reports through this and never touches the database."""
    def __init__(self, engine, row, post, options, gen):
        self._engine, self.post_id, self.platform, self.gen = engine, row["post_id"], row["platform"], gen
        self.options, self.post = options, post
        self.address, self.sent = row["address"], row["sent"]
        self.extra = json.loads(row["extra"] or "{}")   # whatever a platform wants kept between tries
        self.home = engine.home
        self.lost = 0
        self.moved = False
        self.peak = self.sent   # the farthest this try has got
        self.world = engine.world
        self.clip = stored_path(engine.store.media, post["clip_sha"], post["clip_name"])
        self.when = post["when_at"]

    def setting(self, default=None):
        return self._engine.store.setting(f"pretend:{self.platform}", default)

    def save(self, **values):
        """address, sent (how far it got) and extra (a dict) are kept in the database."""
        if "extra" in values:
            self.extra = values["extra"]
            values["extra"] = json.dumps(values["extra"])
        self._engine._write(self.gen, self.post_id, self.platform, **values)
        if values.get("sent", 0) > self.sent:
            self.moved = True
        self.peak = max(self.peak, values.get("sent", 0))
        self.address, self.sent = values.get("address", self.address), values.get("sent", self.sent)

    def progress(self, percent):
        self._engine._write(self.gen, self.post_id, self.platform, percent=min(99, percent))

    def step(self):
        """Call between pieces: waits a little (pretend) and stops when asked."""
        if self._engine.stopping.wait(self._engine.step_delay) or self.gen != self._engine.generation:
            raise Cancelled


class Engine:
    def __init__(self, folder, mode="pretend", world=None, step_delay=0.15, retry_delay=1.0, port=8137):
        self.mode, self.step_delay, self.retry_delay, self.port = mode, step_delay, retry_delay, port
        self.store = Store(folder)
        self.home = self.store.folder
        self._notice = None
        self._settle_lock = threading.RLock()
        self.gate = Gate()
        self.generation = 0   # a send of an older generation never writes again
        self._wlock = threading.Lock()
        self.states = {}   # one-time values for the way back from a platform's sign-in page
        self.world = world or (self.store.folder.parent / "pretend-world")
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        self._running = {}

    # ----- platforms -----
    def platforms(self):
        return platforms.all(self.mode, self.home)

    def platform(self, platform_id):
        return platforms.get(platform_id, self.mode, self.home)

    def info(self):
        """For the settings page and the draft form."""
        return [{"id": p.id, "label": p.label, "pretend": p.pretend, "options": list(p.options),
                 "can_schedule": p.can_schedule, "connection": p.connection(),
                 "behaviour": self.store.setting(f"pretend:{p.id}", "succeed") if p.pretend else None}
                for p in self.platforms()]

    def set_behaviour(self, platform_id, behaviour):
        from .platforms.pretend import BEHAVIOURS
        p = self.platform(platform_id)
        if p is None or not p.pretend or behaviour not in BEHAVIOURS:
            raise Problem("That setting is not known.")
        self.store.set_setting(f"pretend:{platform_id}", behaviour)

    def media_notice(self):
        """One plain sentence when FFmpeg or FFprobe is missing, else None. The program posts without them."""
        from .media import ffprobe_path
        from .previews import ffmpeg_path
        missing = [n for n, f in (("FFprobe", ffprobe_path), ("FFmpeg", ffmpeg_path)) if not f()]
        if not missing:
            return None
        return (f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not installed, so there is no picture, "
                "length or size to show for the video. Posting works without them.")

    # ----- a sentence for the next page -----
    def set_notice(self, kind, text):
        """kind: problem, ok or not_told. The program keeps the sentence and shows it once."""
        self._notice = {"kind": kind, "text": text}

    def notice(self):
        with self._lock:
            n, self._notice = self._notice, None
        return n

    # ----- connecting to a platform -----
    STATE_LIFE = 15 * 60
    STOP_WAIT = 10   # seconds a send may take to notice that it was told to stop

    def _connect(self, platform_id):
        p = self.platform(platform_id)
        if p is None or p.pretend:
            raise Problem("That platform is not known.")
        return p, SimpleNamespace(home=self.home, port=self.port)

    def connect_start(self, platform_id):
        """The platform's page to open. Remembers a one-time value for the way back."""
        p, ctx = self._connect(platform_id)
        page, started = p.connect_start(ctx)
        with self._lock:
            self.states = {k: v for k, v in self.states.items() if time.time() - v[2] < self.STATE_LIFE}
            self.states[started["state"]] = (platform_id, started, time.time())
        return page

    def connect_back(self, platform_id, args):
        """Only a value that this running program made a short while ago is accepted, and only once."""
        with self._lock:
            found = self.states.pop(args.get("state", ""), None)
        if not found or found[0] != platform_id or time.time() - found[2] > self.STATE_LIFE:
            raise PermissionError
        p, ctx = self._connect(platform_id)
        return p.connect_back(ctx, found[1], args)

    def connect_end(self, platform_id):
        p, ctx = self._connect(platform_id)
        return p.connect_end(ctx)

    # ----- the draft -----
    def _clip(self, sha, name, size):
        if not sha:
            return None
        path = stored_path(self.store.media, sha, name)
        info = previews.probe(path) or {}
        state = previews.state(path)
        return {"id": sha, "name": name, "size": size, "known": bool(info),   # without FFprobe: no length or shape
                "seconds": round(info["duration"], 1) if info else None,
                "width": info.get("width"), "height": info.get("height"),
                "picture": f"/clip/{sha}/picture", "preview": f"/clip/{sha}/preview",
                "picture_ready": self._ready(state, "picture"), "preview_ready": self._ready(state, "copy")}

    @staticmethod
    def _ready(state, what):
        """True: it is there. False: it is being made, wait. None: there will be none (no FFmpeg, or it failed)."""
        return True if state[what] else (False if state["working"] else None)

    def draft(self):
        d = self.store.query("SELECT * FROM draft WHERE id = 1")[0]
        chosen = json.loads(d["platforms"])
        return {"id": d["token"], "clip": self._clip(d["clip_sha"], d["clip_name"], d["clip_size"]),
                "title": d["title"], "caption": d["caption"], "when": read_when(d["when_at"]),
                "later": bool(d["later"]),
                "platforms": {p.id: p.clean(chosen[p.id]) for p in self.platforms() if p.id in chosen}}

    def post_of_draft(self, token):
        """The post this draft became, or None."""
        rows = self.store.query("SELECT id FROM posts WHERE token = ?", (token,))
        return rows[0]["id"] if rows else None

    def change_draft(self, token, **fields):
        """Saves fields of the open draft. False when that draft is no longer the open one."""
        keys = {"title": "title", "caption": "caption", "when": "when_at", "platforms": "platforms",
                "clip_sha": "clip_sha", "clip_name": "clip_name", "clip_size": "clip_size", "later": "later"}
        values = {}
        for k, v in fields.items():
            if k == "platforms":
                v = json.dumps({p.id: p.clean(v.get(p.id)) for p in self.platforms() if isinstance(v, dict) and p.id in v})
            elif k in ("title", "caption"):
                v = str(v or "")[:5000]
            elif k == "when":
                v = clean_when(v)   # a time that can't be used is refused and the saved one stays
            elif k == "later":
                v = int(bool(v))
            values[keys[k]] = v
        if not values:
            return True
        sets = ", ".join(f"{k} = ?" for k in values)
        return bool(self.store.execute(f"UPDATE draft SET {sets} WHERE id = 1 AND token = ?", (*values.values(), token)))

    # ----- posting -----
    def post_draft(self, token=None, fields=None, clip=_ANY):
        """Turns the open draft into one post, in one database step. Whoever comes second gets the same post.
        fields (title, caption, platforms, later, when) are what the page shows: they are saved and posted in
        that same step, so two tabs can't mix their texts. clip: the clip the page shows; another one is Changed."""
        fields = fields or {}
        with self._settle_lock:   # a delete that was not finished is settled before anything new is made
            if not self._settle():
                raise Problem(self.STILL_DELETING)
            return self._post_draft(token, fields, clip)

    def _post_draft(self, token, fields, clip):
        con = self.store.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                d = dict(con.execute("SELECT * FROM draft WHERE id = 1").fetchone())
                token = token or d["token"]
                done = con.execute("SELECT id FROM posts WHERE token = ?", (token,)).fetchone()
                if done:
                    con.execute("COMMIT")
                    return done["id"]
                if token != d["token"]:
                    raise Problem("This draft is not open any more.")
                if clip is not _ANY and (clip or None) != d["clip_sha"]:
                    raise Changed
                saved = {}
                for k in ("title", "caption"):
                    if k in fields:
                        saved[k] = str(fields[k] or "")[:5000]
                if "platforms" in fields:
                    given = fields["platforms"] if isinstance(fields["platforms"], dict) else {}
                    saved["platforms"] = json.dumps({p.id: p.clean(given.get(p.id)) for p in self.platforms()
                                                     if p.id in given})
                if "later" in fields:
                    saved["later"] = int(bool(fields["later"]))
                if "when" in fields:
                    saved["when_at"] = read_when(fields["when"]) if fields["when"] else None
                if saved:   # what the page shows is what is saved, even if posting then is refused
                    con.execute("UPDATE draft SET " + ", ".join(f"{k} = ?" for k in saved) + " WHERE id = 1",
                                tuple(saved.values()))
                    d.update(saved)
                try:
                    d["when_at"] = clean_when(d["when_at"]) if d["later"] else None
                    if d["later"] and not d["when_at"]:
                        raise Problem("Choose a time first.")
                    chosen = {p.id: p.clean(o) for p in self.platforms()
                              for pid, o in json.loads(d["platforms"]).items() if pid == p.id}
                    self._validate(d, chosen)
                except Problem:
                    con.execute("COMMIT")
                    raise
                cur = con.execute(
                    "INSERT INTO posts (token, title, caption, clip_sha, clip_name, clip_size, when_at, created) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (token, d["title"].strip(), d["caption"], d["clip_sha"], d["clip_name"], d["clip_size"],
                     d["when_at"], now()))
                post_id = cur.lastrowid
                for pid, options in chosen.items():
                    con.execute("INSERT INTO sends (post_id, platform, state, options, updated) "
                                "VALUES (?, ?, 'sending', ?, ?)", (post_id, pid, json.dumps(options), now()))
                con.execute("UPDATE draft SET token = ?, clip_sha = NULL, clip_name = NULL, clip_size = NULL, "
                            "title = '', caption = '', when_at = NULL, later = 0, platforms = '{}' WHERE id = 1",
                            (secrets.token_hex(8),))
                con.execute("COMMIT")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        finally:
            con.close()
        for pid in chosen:
            self._start(post_id, pid)
        return post_id

    def _validate(self, d, chosen):
        if not d["clip_sha"]:
            raise Problem("Choose a video first.")
        if not (d["title"] or "").strip():
            raise Problem("Write a title first.")
        if not chosen:
            raise Problem("Tick at least one platform.")
        post = {"title": d["title"].strip(), "caption": d["caption"]}
        clip = self._clip(d["clip_sha"], d["clip_name"], d["clip_size"])
        for pid, options in chosen.items():
            self.platform(pid).check(post, options, clip, d["when_at"])

    # ----- sending -----
    def _write(self, gen, post_id, platform_id, **values):
        """The one place where a send writes. A send of a generation that has ended never writes again."""
        with self._wlock:
            if gen != self.generation:
                raise Cancelled
            return self.store.update_send(post_id, platform_id, **values)

    WRITE_PAUSE = 1.0   # seconds between tries of a write that fails (disk full, file held by another program)

    def _write_last(self, gen, post_id, platform_id, **values):
        """A write that says how a send ended. If the database refuses it, it is tried again with a pause: until
        it works, the program closes, or everything is deleted (then Cancelled). Never holds a delete up."""
        while True:
            try:
                return self._write(gen, post_id, platform_id, **values)
            except (sqlite3.Error, OSError):
                current_app_logger().error("A write failed, trying again")
                if self.stopping.wait(self.WRITE_PAUSE):
                    raise Cancelled from None   # the program closes or everything is deleted: the next start goes on

    def _start(self, post_id, platform_id):
        key = (post_id, platform_id)
        with self._lock:
            if key in self._running or self.stopping.is_set():
                return
            t = self._running[key] = threading.Thread(target=self._run, args=(*key, self.generation),
                                                      name="send", daemon=True)
        t.start()

    def _run(self, post_id, platform_id, gen):
        try:
            self._send_loop(post_id, platform_id, gen)
        except Cancelled:
            pass   # told to stop: nothing more is written
        finally:
            with self._lock:
                if self._running.get((post_id, platform_id)) is threading.current_thread():
                    del self._running[(post_id, platform_id)]

    def _end_badly(self, gen, post_id, platform_id, message):
        """One rule in one place: after the last piece, nothing but a clear yes gives anything else than unsure."""
        if self._reached_the_end(post_id, platform_id):
            self._write_last(gen, post_id, platform_id, state="unsure", message=UNSURE_TEXT)
        else:
            self._write_last(gen, post_id, platform_id, state="stopped", message=message)

    def _send_loop(self, post_id, platform_id, gen):
        lost = 0
        best = None   # the farthest this upload has ever got: only getting further than that counts as moving on
        while not self.stopping.is_set() and gen == self.generation:
            row = self.store.send(post_id, platform_id)
            platform = self.platform(platform_id)
            if row is None or row["state"] != "sending":
                return
            if platform is None:   # a platform of the other mode is never used
                self._write_last(gen, post_id, platform_id, state="stopped",
                            message="This platform is not available in this mode.")
                return
            post = self.store.query("SELECT * FROM posts WHERE id = ?", (post_id,))[0]
            job = Job(self, row, post, json.loads(row["options"]), gen)
            job.lost = lost
            best = row["sent"] if best is None else best
            try:
                link = platform.send(job)
            except Lost:
                lost = 1 if job.peak > best else lost + 1   # a new address starting again does not count
                best = max(best, job.peak)
                if lost > TRIES:
                    self._end_badly(gen, post_id, platform_id,
                                    "The connection was lost. Try again: it goes on where it stopped.")
                    return
                self._write_last(gen, post_id, platform_id, message="The connection was lost. Trying again.")
                if self.stopping.wait(self.retry_delay * 2 ** min(lost - 1, 6)):
                    return
                continue
            except Unsure:
                self._write_last(gen, post_id, platform_id, state="unsure", message=UNSURE_TEXT)
                return
            except Problem as problem:
                self._end_badly(gen, post_id, platform_id, str(problem))
                return
            except Cancelled:
                return
            except Exception as e:   # only the kind: its text could hold something private
                current_app_logger().error("Sending stopped: %s", type(e).__name__)
                self._end_badly(gen, post_id, platform_id, "Something went wrong in this program. Try again.")
                return
            self._write_last(gen, post_id, platform_id, state="scheduled" if post["when_at"] else "done",
                        percent=100, message="", link=link)
            return

    def _reached_the_end(self, post_id, platform_id):
        """The last piece was sent (the platform says so in extra): a video may exist already."""
        row = self.store.send(post_id, platform_id)
        return bool(row and json.loads(row["extra"] or "{}").get("finishing"))

    DB_WAIT = 2.5   # seconds the database may be waited for in a delete: the answer must not take long

    def _limited(self, work, seconds=None):
        """Runs work() but waits at most that long. Raises sqlite3.Error when it fails or takes too long."""
        box = {}
        def run():
            try:
                box["done"] = work()
            except BaseException as e:
                box["failed"] = e
        t = threading.Thread(target=run, name="database", daemon=True)
        t.start()
        t.join(seconds or self.DB_WAIT)
        if t.is_alive():
            raise sqlite3.OperationalError("the database did not answer in time")
        if "failed" in box:
            raise box["failed"]
        return box.get("done")

    SETTLED = "settled-marks"
    STILL_DELETING = "The program is still finishing the delete. Try again in a moment."

    def _marks(self, mode=None):
        """The marks of a delete that may not be finished, for one mode: {id: file}. Every delete makes new ones."""
        root = self.store.folder.parent
        mode = mode or self.mode
        return {f.name[len(f"deleting-{mode}-"):-len(".mark")]: f for f in root.glob(f"deleting-{mode}-*.mark")}

    @staticmethod
    def _forget(files):
        for f in files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass   # held open by another program: harmless, its id is saved as settled

    def _settle_rows(self, ids):
        """In ONE transaction: every send that is on its way becomes stopped (unsure if its last piece was on its
        way), so that no start finishes it, and these mark ids are saved as settled. True when it worked."""
        def work():
            con = sqlite3.connect(self.store.folder / "app.db", timeout=self.DB_WAIT - 0.5, isolation_level=None)
            try:
                con.execute("BEGIN IMMEDIATE")
                for post_id, platform, extra in con.execute(
                        "SELECT post_id, platform, extra FROM sends WHERE state = 'sending'").fetchall():
                    last = bool(json.loads(extra or "{}").get("finishing"))
                    con.execute("UPDATE sends SET state = ?, message = ?, updated = ? WHERE post_id = ? AND platform = ?",
                                ("unsure" if last else "stopped", UNSURE_TEXT if last else
                                 "This was stopped because everything was being deleted.", now(), post_id, platform))
                row = con.execute("SELECT value FROM settings WHERE key = ?", (self.SETTLED,)).fetchone()
                saved = json.loads(row[0]) if row else []
                con.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                            (self.SETTLED, json.dumps((saved + [i for i in sorted(ids) if i not in saved])[-100:])))
                con.execute("COMMIT")
            finally:
                con.close()
        try:
            self._limited(work)
            return True
        except (sqlite3.Error, OSError, ValueError):
            return False

    def _settle(self):
        """Before anything new is sent: marks of an unfinished delete are settled (old rows stopped, ids saved),
        then their files are removed (an error there is ignored). False = it could not be done: send nothing."""
        with self._settle_lock:
            marks = self._marks()
            if not marks:
                return True
            try:
                saved = set(self._limited(lambda: self.store.setting(self.SETTLED, [])))
            except sqlite3.Error:
                saved = None
            if saved is None or set(marks) - saved:
                if not self._settle_rows(set(marks)):
                    return False
            self._forget(marks.values())
            return True

    def resume(self):
        """After a restart: only uploads that were on their way go on. A delete that was not finished
        (its mark is there) sends nothing: it first stops those uploads for good."""
        if not self._settle():   # a delete that was not finished: its uploads are stopped for good first
            return
        for r in self.store.query("SELECT post_id, platform, address FROM sends WHERE state = 'sending'"):
            with self._lock:
                busy = (r["post_id"], r["platform"]) in self._running
            if busy:
                continue
            if r["address"]:
                self._start(r["post_id"], r["platform"])
            else:   # "post now" that never began is not sent later by itself
                self.store.execute(
                    "UPDATE sends SET state = 'stopped', message = ?, updated = ? "
                    "WHERE post_id = ? AND platform = ? AND state = 'sending' AND address IS NULL",
                    ("This was not sent, because the program was closed before the upload began.", now(),
                     r["post_id"], r["platform"]))

    def again(self, post_id, platform_id, sure=False, attempt=None):
        """Try again. Stopped: always. Unsure: only with sure. Only one caller wins. Returns whether it started.
        attempt: the number the page was showing (engine.post() gives it). An old number changes nothing."""
        match, args = ("", ()) if attempt is None else (" AND attempt = ?", (attempt,))
        if not self._settle():
            raise Problem(self.STILL_DELETING)
        n = 0
        if sure:
            n = self.store.execute(
                "UPDATE sends SET state = 'sending', message = '', percent = 0, sent = 0, address = NULL, extra = '{}', "
                "attempt = attempt + 1, updated = ? WHERE post_id = ? AND platform = ? AND state = 'unsure'" + match,
                (now(), post_id, platform_id, *args))
        if not n:
            n = self.store.execute(
                "UPDATE sends SET state = 'sending', message = '', attempt = attempt + 1, updated = ? "
                "WHERE post_id = ? AND platform = ? AND state = 'stopped'" + match, (now(), post_id, platform_id, *args))
        if n:
            self._start(post_id, platform_id)
        return bool(n)

    def wait_idle(self, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            with self._lock:
                if not self._running:
                    return True
            time.sleep(0.02)
        return False

    def stop_all(self):
        """Stops every upload (they stay as they are and go on after a restart). Returns the ones that did not stop."""
        self.stopping.set()
        for p in self.platforms():
            p.cancel()   # cut the connection instead of waiting for a long piece
        with self._lock:
            threads = list(self._running.values())
        for t in threads:
            t.join(self.STOP_WAIT)
        return [t for t in threads if t.is_alive()]

    def start_again(self):
        self.stopping.clear()

    def delete_everything(self):
        """History, connections and the program's copies of the videos. Everything that writes stops first,
        and nothing starts while this runs. Returns (words for what could not be deleted, [] = all gone;
        whether a video may have been posted because its last piece was on its way).
        The originals and videos already posted are not ours to delete; the pretend side stays."""
        import shutil
        root = self.store.folder.parent
        for p in self.platforms():
            p.cancel()   # first of all: whatever waits for a platform ends now, so nothing holds the gate up
        with self.gate.exclusive():
            ids = secrets.token_hex(4)   # a new id for every delete, so a mark that is held open is never overwritten
            made = [root / f"deleting-{m}-{ids}.mark" for m in ("pretend", "real")]
            try:   # first a small mark: if the database can't be written now, the next start still knows
                for f in made:
                    f.write_text("deleting")
            except OSError:
                self._forget(made)
                return ["everything (the delete could not begin)"], False
            try:
                maybe = any(json.loads(r["extra"] or "{}").get("finishing") for r in self._limited(
                    lambda: self.store.query("SELECT extra FROM sends WHERE state = 'sending'")))
            except sqlite3.Error:
                maybe = True   # it can't be read: a video may be on its way
            with self._wlock:
                self.generation += 1   # every running send is now of an ended generation: it never writes again
            alive = self.stop_all()
            with self._settle_lock:
                rows_safe = self._settle_rows(set(self._marks()))   # no start may finish an upload that was on its way
            previews.halt()
            try:
                words = []
                try:
                    self._limited(self.store.remember_numbers)
                except (sqlite3.Error, OSError):
                    words.append("the history")
                for _ in range(3):
                    for name in ("pretend", "real"):
                        shutil.rmtree(root / name, ignore_errors=True)
                    if not self._left(root):
                        break
                    time.sleep(0.2)
                left = self._left(root)
                def gone(m):
                    db = root / m / "app.db"
                    return not db.exists() or db.stat().st_size == 0
                other = "real" if self.mode == "pretend" else "pretend"   # never read or written from here
                rows_safe = rows_safe or gone(self.mode)   # the rows are changed or gone
                if gone(other):
                    self._forget(self._marks(other).values())   # else it stays: that mode settles it at its next start
                own = set(self._marks())
                try:
                    self.store = self._limited(lambda: Store(root / self.mode))   # an empty start for the next post
                    if rows_safe:   # marks that can't be removed are settled in the new store
                        self._limited(lambda: self.store.set_setting(self.SETTLED, sorted(own)))
                except (sqlite3.Error, OSError):
                    left.append("the history")   # the old one stays in use until the other program lets go
                if alive:
                    left.append("an upload that is still stopping")
                if rows_safe:
                    self._forget(self._marks().values())
                return list(dict.fromkeys(left + words)), maybe
            finally:
                previews.go()
                self.start_again()

    @staticmethod
    def _left(root):
        """What is still there, in words (never file names). Anything in the two folders counts, except an
        empty app.db (a tab that asked for data made it; the new store takes it over)."""
        names = {"app.db": "the history", "media": "the video copies", "pieces": "the video copies",
                 "connection.json": "the saved connection", "saved-connections.key": "the saved connection",
                 "google-client.json": "the Google key file", "running.json": None, "running.lock": None}
        words = []
        for name in ("pretend", "real"):
            folder = root / name
            if not folder.exists():
                continue
            for item in folder.rglob("*"):
                if item.is_dir():
                    continue
                top = item.relative_to(folder).parts[0]
                if top == "app.db" and item.stat().st_size == 0:
                    continue
                words.append(names.get(top, "other files of the program"))
        return list(dict.fromkeys(w for w in words if w))

    # ----- reading -----
    def _post(self, p):
        rows = self.store.query("SELECT * FROM sends WHERE post_id = ? ORDER BY rowid", (p["id"],))
        out = []
        for s in rows:
            pl = self.platform(s["platform"])
            out.append({"id": s["platform"], "label": pl.label if pl else s["platform"],
                        "pretend": bool(pl.pretend) if pl else True, "state": s["state"], "percent": s["percent"],
                        "message": s["message"], "link": s["link"], "when": p["when_at"],
                        "attempt": s["attempt"], "can_retry": s["state"] == "stopped", "can_send_anyway": s["state"] == "unsure"})
        return {"id": p["id"], "title": p["title"], "caption": p["caption"], "created": p["created"],
                "clip": self._clip(p["clip_sha"], p["clip_name"], p["clip_size"]), "platforms": out}

    def post(self, post_id):
        rows = self.store.query("SELECT * FROM posts WHERE id = ?", (post_id,))
        return self._post(rows[0]) if rows else None

    def history(self):
        return [self._post(p) for p in self.store.query("SELECT * FROM posts ORDER BY id DESC")]


def current_app_logger():
    try:
        return current_app.logger
    except RuntimeError:
        import logging
        return logging.getLogger("crosspost")


# ----- what the screens call -----
def _e():
    return current_app.extensions["crosspost"]


def draft():
    return _e().draft()


def post(post_id):
    return _e().post(post_id)


def history():
    return _e().history()


def info():
    return _e().info()


def has_real_connection_file():
    """Only looks whether the file is there; never opens it."""
    return (_e().store.folder.parent / "real" / "connection.json").exists()
