"""Profiles: a name and a password. Each profile has its own folder with its own database and videos.

Nothing is shared between profiles, so a page can only ever show or post the things of the
profile that is logged in. The list of profiles is in accounts.db, next to the profile folders.
"""
import hashlib
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

from flask import after_this_request, current_app, g, request, session
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from . import db as dbmod

MIN_PASSWORD, MAX_PASSWORD, MAX_NAME = 8, 200, 40
STAY_LOGGED_IN = 30 * 24 * 3600
WINDOW = 15 * 60
# Wrong passwords allowed within 15 minutes: for one name from one address, for one name, from one address.
LIMITS = {"pair": 5, "name": 20, "address": 30}
NEW_PROFILES_PER_WINDOW = 10
TOO_MANY = "Too many tries. Wait 15 minutes, then try again."

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,      -- the name without capitals and extra spaces
    pw_hash TEXT NOT NULL,
    folder TEXT NOT NULL UNIQUE,
    created REAL NOT NULL,
    open INTEGER NOT NULL DEFAULT 0     -- 1 = on the login page, and opens without a password
);
CREATE TABLE IF NOT EXISTS logins (
    token_hash TEXT PRIMARY KEY,        -- logging out deletes the row, so an old cookie stops working
    profile_id INTEGER NOT NULL REFERENCES profiles(id),
    expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tries (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tries_key ON tries (key, at);
"""


class Cookies(SecureCookieSessionInterface):
    """Over https the login cookie is never sent unencrypted."""
    def get_cookie_secure(self, app):
        return request.is_secure


def _connect(app):
    con = sqlite3.connect(Path(app.instance_path) / "accounts.db", timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def accounts():
    if "accounts" not in g:
        g.accounts = _connect(current_app)
    return g.accounts


def close(_exc=None):
    con = g.pop("accounts", None)
    if con is not None:
        con.close()


def setup(app):
    app.session_interface = Cookies()
    app.config["PERMANENT_SESSION_LIFETIME"] = STAY_LOGGED_IN
    app.config["DUMMY_HASH"] = generate_password_hash(secrets.token_hex(16))
    app.teardown_appcontext(close)
    con = _connect(app)
    con.executescript(SCHEMA)
    if "open" not in [c["name"] for c in con.execute("PRAGMA table_info(profiles)")]:   # made before this existed
        con.execute("ALTER TABLE profiles ADD COLUMN open INTEGER NOT NULL DEFAULT 0")
    for row in con.execute("SELECT id, folder FROM profiles"):
        path = _folder(app, row["folder"]) / "app.db"
        # One damaged profile must not stop the website for everyone. Its folder is not made again
        # here: an empty one would hide that the data is gone.
        if not path.exists():
            app.logger.error("The data of profile %s is missing: %s", row["id"], path)
            continue
        try:
            dbmod.init_db(path)   # adds tables from newer versions
        except sqlite3.Error as problem:
            app.logger.error("The data of profile %s can't be opened: %s", row["id"], problem)
    con.close()


def _folder(app, name):
    return Path(app.instance_path) / "profiles" / name


def all_folders(app):
    """Every profile's folder, for work that goes on when nobody is looking."""
    con = _connect(app)
    try:
        folders = [_folder(app, row["folder"]) for row in con.execute("SELECT folder FROM profiles ORDER BY id")]
    finally:
        con.close()
    return [f for f in folders if (f / "app.db").exists()]


def _clean(name):
    return " ".join(unicodedata.normalize("NFKC", name).split())


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def current():
    """The logged-in profile, or None."""
    if "profile" not in g:
        token = session.get("login")
        g.profile = accounts().execute(
            "SELECT p.* FROM logins l JOIN profiles p ON p.id = l.profile_id WHERE l.token_hash = ? AND l.expires > ?",
            (_hash(token), time.time())).fetchone() if token else None
        if g.profile and not (_folder(current_app, g.profile["folder"]) / "app.db").exists():
            g.profile = None
    return g.profile


def folder():
    """The logged-in profile's own folder. Without a login there is none: never fall back to another."""
    profile = current()
    if profile is None:
        raise RuntimeError("No profile is logged in.")
    return _folder(current_app, profile["folder"])


def _allowed(limits):
    """Count a try before it is checked, so many tries at the same moment can't slip past the limit."""
    con, t = accounts(), time.time()
    con.execute("BEGIN IMMEDIATE")
    con.execute("DELETE FROM tries WHERE at < ?", (t - WINDOW,))
    ok = all(con.execute("SELECT COUNT(*) FROM tries WHERE key = ?", (k,)).fetchone()[0] < n
             for k, n in limits.items())
    ids = [con.execute("INSERT INTO tries (key, at) VALUES (?,?)", (k, t)).lastrowid for k in limits] if ok else []
    con.execute("COMMIT")
    return ok, ids


def _start(profile_id):
    end()
    token = secrets.token_urlsafe(32)
    con = accounts()
    con.execute("DELETE FROM logins WHERE expires < ?", (time.time(),))
    con.execute("INSERT INTO logins (token_hash, profile_id, expires) VALUES (?,?,?)",
                (_hash(token), profile_id, time.time() + STAY_LOGGED_IN))
    session["login"] = token
    _remember(profile_id)
    session.permanent = True


def end():
    token = session.get("login")
    if token:
        accounts().execute("DELETE FROM logins WHERE token_hash = ?", (_hash(token),))
    session.clear()
    g.pop("profile", None)
    g.pop("user", None)


# A browser that has logged in to a profile before gets a signed note saying so. With it, other
# people's wrong guesses can't lock the owner out. It does not log anyone in.
KNOWN_COOKIE, KNOWN_FOR = "known_browser", 365 * 24 * 3600


def _known_signer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="known-browser")


def _known():
    """{profile id: random id of this browser for that profile}"""
    try:
        return _known_signer().loads(request.cookies.get(KNOWN_COOKIE, ""), max_age=KNOWN_FOR)
    except BadSignature:
        return {}


def _remember(profile_id):
    known = _known()
    mine = known.pop(str(profile_id), None) or secrets.token_hex(8)
    known = dict([*known.items(), (str(profile_id), mine)][-10:])

    @after_this_request
    def add(response):
        response.set_cookie(KNOWN_COOKIE, _known_signer().dumps(known), max_age=KNOWN_FOR, httponly=True,
                            samesite="Lax", secure=request.is_secure, path=request.script_root or "/")
        return response


def log_in(name, password, address):
    """Returns None when it worked, else the message to show."""
    key = _clean(name).casefold()[:MAX_NAME * 4]
    row = accounts().execute("SELECT * FROM profiles WHERE name_key = ?", (key,)).fetchone()
    browser = _known().get(str(row["id"])) if row else None
    if browser:
        limits = {f"known:{row['id']}:{browser}": LIMITS["pair"]}
    else:
        limits = {f"pair:{address}:{key}": LIMITS["pair"], f"name:{key}": LIMITS["name"],
                  f"address:{address}": LIMITS["address"]}
    ok, ids = _allowed(limits)
    if not ok:
        return TOO_MANY
    # Unknown names take as long as known ones.
    right = check_password_hash(row["pw_hash"] if row else current_app.config["DUMMY_HASH"], password[:MAX_PASSWORD + 1])
    if not (row and right):
        return "Wrong name or password."
    accounts().executemany("DELETE FROM tries WHERE id = ?", [(i,) for i in ids])
    return _enter(row)


def _enter(row):
    if not (_folder(current_app, row["folder"]) / "app.db").exists():
        return "This profile's data is missing on the server, so it can't be opened."
    _start(row["id"])
    return None


def open_profiles():
    """The profiles anyone who can reach the website may use without a password."""
    return accounts().execute("SELECT id, name FROM profiles WHERE open = 1 ORDER BY name_key").fetchall()


def pick(profile_id):
    """Log in to an open profile. Returns None when it worked, else the message to show."""
    row = accounts().execute("SELECT * FROM profiles WHERE id = ? AND open = 1", (profile_id,)).fetchone()
    return _enter(row) if row else "That profile needs its password."


def set_open(on, password):
    """Closing also logs out every other browser. Returns None when it worked, else the message to show."""
    problem = _check_mine(password)   # also when closing: nobody should close a profile they can't open again
    if problem:
        return problem
    accounts().execute("UPDATE profiles SET open = ? WHERE id = ?", (int(on), current()["id"]))
    if not on:
        end_others()
    return None


def _password_problem(password, again):
    if len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"The password is too long. Use at most {MAX_PASSWORD} characters."
    if password != again:
        return "The two passwords are not the same."
    return None


def other_logins():
    """On how many other browsers this profile is logged in."""
    return accounts().execute(
        "SELECT COUNT(*) FROM logins WHERE profile_id = ? AND token_hash != ? AND expires > ?",
        (current()["id"], _hash(session["login"]), time.time())).fetchone()[0]


def end_others():
    accounts().execute("DELETE FROM logins WHERE profile_id = ? AND token_hash != ?",
                       (current()["id"], _hash(session["login"])))


def _check_mine(password):
    """Is this the logged-in profile's password? Returns None if it is, else the message."""
    me = current()
    ok, ids = _allowed({f"change:{me['id']}": LIMITS["pair"]})
    if not ok:
        return TOO_MANY
    if not check_password_hash(me["pw_hash"], password[:MAX_PASSWORD + 1]):
        return "That is not your password now. Nothing was changed."
    accounts().executemany("DELETE FROM tries WHERE id = ?", [(i,) for i in ids])
    return None


def change_password(old, new, again):
    """Also logs out every other browser. Returns None when it worked, else the message to show."""
    me = current()
    problem = _password_problem(new, again) or _check_mine(old)
    if problem:
        return problem
    con, new_hash = accounts(), generate_password_hash(new)
    con.execute("BEGIN IMMEDIATE")
    con.execute("UPDATE profiles SET pw_hash = ? WHERE id = ?", (new_hash, me["id"]))
    end_others()
    con.execute("COMMIT")
    return None


def create(name, password, again, address):
    """Make a profile and log in. Returns None when it worked, else the message to show."""
    name = _clean(name)
    if not name or len(name) > MAX_NAME or not all(
            ch.isalnum() or ch in " ._&'+-" or unicodedata.category(ch).startswith("M") for ch in name):
        return f"Pick a name of up to {MAX_NAME} letters, numbers or spaces."
    problem = _password_problem(password, again)
    if problem:
        return problem
    con, key = accounts(), name.casefold()
    if con.execute("SELECT 1 FROM profiles WHERE name_key = ?", (key,)).fetchone():
        return "That name is taken. Pick another one."
    if not _allowed({f"new:{address}": NEW_PROFILES_PER_WINDOW})[0]:
        return TOO_MANY
    place = secrets.token_hex(16)
    path = _folder(current_app, place)
    path.mkdir(parents=True)
    dbmod.init_db(path / "app.db")
    t = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    own = sqlite3.connect(path / "app.db")
    # The pages still expect a user and a first client inside each database.
    own.execute("INSERT INTO clients (name, created) VALUES (?,?)", (name, t))
    own.execute("INSERT INTO users (email, name, pw_hash, role, created) VALUES ('me', ?, '', 'manager', ?)", (name, t))
    own.commit()
    own.close()
    try:
        pid = con.execute("INSERT INTO profiles (name, name_key, pw_hash, folder, created) VALUES (?,?,?,?,?)",
                          (name, key, generate_password_hash(password), place, time.time())).lastrowid
    except sqlite3.IntegrityError:   # someone took the name a moment ago; the empty folder is unused
        return "That name is taken. Pick another one."
    _start(pid)
    return None
