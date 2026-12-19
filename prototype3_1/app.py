"""Content pipeline web app: prototype 3.2. Built on 3.1, so its folder and web address still say 3.1.

Workflow: upload -> library -> draft -> send for review -> artist approves
-> publish (simulated) or save to phone.
Added from prototype 2: Home dashboard, campaigns, schedule calendar, notifications,
activity log, video rights (blocks publishing), and "what changed" between versions.
"""
import calendar
import difflib
import functools
import json
import secrets
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (Flask, current_app, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash

from . import db as dbmod
from . import profiles as prof
from . import youtube
from .db import get_db
from . import clock, pieces, posting, previews
from .media import probe, store_upload, stored_path
from .platforms import PLATFORMS, read_platform_form

OSLO = ZoneInfo("Europe/Oslo")
STATUS_LABEL = {
    "draft": "Draft", "in_review": "Waiting for approval",
    "changes_requested": "Changes requested", "approved": "Approved",
    "scheduled": "Scheduled", "published": "Published",
}
PROFILE_STATUSES = ("draft", "scheduled", "published")   # with profiles nobody approves anything
ARTIST_VISIBLE = ("in_review", "changes_requested", "approved", "published")
RIGHTS_LABEL = {"unchecked": "Rights not checked", "ok": "OK to use", "dont": "Don't use"}


class BadTime(Exception):
    """Not a date and time that can be used."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_oslo(iso):
    if not iso:
        return ""
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime("%d %b %Y %H:%M")


def oslo_input_to_utc(value):
    """'2026-12-10T18:00' typed in Oslo time -> UTC ISO string."""
    if not value:
        return None
    try:
        local = datetime.fromisoformat(value).replace(tzinfo=OSLO)
        if not 2000 <= local.year <= 2100:
            raise ValueError
    except ValueError:
        raise BadTime from None
    return local.astimezone(timezone.utc).isoformat(timespec="seconds")


def oslo_today():
    return datetime.now(OSLO).date()


def oslo_time(iso):
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime("%H:%M") if iso else ""


def utc_to_oslo_input(iso):
    if not iso:
        return ""
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime("%Y-%m-%dT%H:%M")


def media_dir():
    return str(prof.folder() / "media") if current_app.config["PROFILES"] else current_app.config["MEDIA_DIR"]


def create_app(instance_dir=None, require_login=True, profiles=False, google_dir=None):
    """require_login=False is the prototype test mode: no sign-in screen, every visitor
    acts as the first manager and can switch user from the header. The sign-in code
    stays in place; start with --require-login to use it again.

    profiles=True is how the website runs: everyone makes their own profile and only sees
    their own things (see profiles.py). The old roles and shared data are not used then.

    google_dir is the private folder with the Google key and the YouTube connections (see youtube.py).
    Without it, YouTube can't be connected."""
    app = Flask(__name__, instance_path=str(Path(instance_dir).resolve()) if instance_dir else None,
                instance_relative_config=True)
    inst = Path(app.instance_path)
    inst.mkdir(parents=True, exist_ok=True)
    key_file = inst / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
    app.config.update(
        SECRET_KEY=key_file.read_text().strip(),
        DATABASE=str(inst / "app.db"),
        MEDIA_DIR=str(inst / "media"),
        MAX_CONTENT_LENGTH=8 * 1024 ** 3,  # 8 GB per upload
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_NAME="p31_session",  # own cookie: the other prototypes run on the same host
        SESSION_COOKIE_SAMESITE="Lax",
        REQUIRE_LOGIN=require_login or profiles,
        PROFILES=profiles,
        GOOGLE_DIR=str(google_dir) if google_dir else None,
    )
    if profiles:
        prof.setup(app)
    else:
        dbmod.init_db(app.config["DATABASE"])
        seed_first_manager(app)
    app.teardown_appcontext(dbmod.close_db)
    app.jinja_env.globals.update(
        to_oslo=to_oslo, oslo_time=oslo_time, STATUS_LABEL=STATUS_LABEL, PLATFORMS=PLATFORMS,
        RIGHTS_LABEL=RIGHTS_LABEL, csrf_token=csrf_token)
    register_routes(app)
    return app


def seed_first_manager(app):
    """On first start, create one manager and a demo client. The login goes to a local file."""
    import sqlite3
    con = sqlite3.connect(app.config["DATABASE"])
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        password = secrets.token_urlsafe(12)
        con.execute("INSERT INTO clients (name, created) VALUES (?, ?)", ("Demo client", now()))
        con.execute(
            "INSERT INTO users (email, name, pw_hash, role, created) VALUES (?,?,?,?,?)",
            ("admin@local", "Admin", generate_password_hash(password), "manager", now()))
        con.commit()
        (Path(app.instance_path) / "first-login.txt").write_text(
            "First manager login for the local prototype.\n"
            f"Email: admin@local\nPassword: {password}\n")
    con.close()


# ---------- security helpers ----------

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def current_user():
    if "user" not in g:
        g.user = None
        if current_app.config["PROFILES"]:
            if prof.current():
                g.user = get_db().execute("SELECT * FROM users ORDER BY id LIMIT 1").fetchone()
            return g.user
        uid = session.get("uid")
        if uid:
            g.user = get_db().execute(
                "SELECT * FROM users WHERE id = ? AND active = 1", (uid,)).fetchone()
        if g.user is None and not current_app.config["REQUIRE_LOGIN"]:
            # Test mode: no sign-in, act as the first active manager.
            g.user = get_db().execute(
                "SELECT * FROM users WHERE role = 'manager' AND active = 1 ORDER BY id LIMIT 1").fetchone()
            if g.user:
                session["uid"] = g.user["id"]
    return g.user


def login_required(roles=None):
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return redirect(url_for("login", next=request.script_root + request.path)
                                if request.method == "GET" else url_for("login"))
            if roles and user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return deco


STAFF = ("manager", "editor")


def is_staff(user):
    return user["role"] in STAFF


def check_client_access(client_id):
    user = current_user()
    if user["role"] == "artist" and user["client_id"] != client_id:
        abort(404)


def load_post(post_id):
    post = get_db().execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if post is None:
        abort(404)
    check_client_access(post["client_id"])
    if current_user()["role"] == "artist" and post["status"] not in ARTIST_VISIBLE:
        abort(404)
    return post


def current_review(post_id):
    return get_db().execute(
        "SELECT * FROM reviews WHERE post_id = ? AND outdated = 0 ORDER BY id DESC LIMIT 1",
        (post_id,)).fetchone()


def version_row(version_id):
    return get_db().execute(
        """SELECT v.*, a.title AS asset_title, a.orientation, a.client_id
           FROM versions v JOIN assets a ON a.id = v.asset_id WHERE v.id = ?""",
        (version_id,)).fetchone()


def use_client(client_id=None):
    """Set the client the staff member is working in.

    Order: an explicit id (e.g. the post's own client), ?client= in the URL,
    the last client used in this session, the first client. Returns the id or None.
    """
    db = get_db()
    cid = client_id or request.args.get("client", type=int) or session.get("client")
    if cid is None or db.execute("SELECT 1 FROM clients WHERE id = ?", (cid,)).fetchone() is None:
        row = db.execute("SELECT id FROM clients ORDER BY name LIMIT 1").fetchone()
        cid = row["id"] if row else None
    session["client"] = cid
    g.client_id = cid
    return cid


# ---------- activity log and notifications ----------

def bare(link):
    """Saved links leave out the page the app sits under (/prototype3), so they work anywhere."""
    root = request.script_root
    return link[len(root):] if link and root and link.startswith(root + "/") else link


def log_activity(text, client_id=None, link=None):
    """Write one line to the activity log. text is what the user did, e.g. 'sent "X" for review'."""
    user = current_user()
    get_db().execute("INSERT INTO activity (user_id, client_id, text, link, created) VALUES (?,?,?,?,?)",
                     (user["id"] if user else None, client_id, text, bare(link), now()))


def notify(user_ids, text, link):
    """Put a notification in each user's bell, except the person who did it."""
    me = current_user()["id"]
    for uid in {u for u in user_ids if u and u != me}:
        get_db().execute("INSERT INTO notifications (user_id, text, link, created) VALUES (?,?,?,?)",
                         (uid, text, bare(link), now()))


def managers():
    return [r["id"] for r in get_db().execute("SELECT id FROM users WHERE role = 'manager' AND active = 1")]


def artists_of(client_id):
    return [r["id"] for r in get_db().execute(
        "SELECT id FROM users WHERE role = 'artist' AND client_id = ? AND active = 1", (client_id,))]


# ---------- rights and changes ----------

def rights_problem(version_id):
    """Why this video may not be posted yet, or None if it may.

    With profiles nobody approves for anyone else: the person says yes when they press Post."""
    a = get_db().execute("SELECT a.rights, a.not_before FROM versions v JOIN assets a ON a.id = v.asset_id "
                         "WHERE v.id = ?", (version_id,)).fetchone()
    if a is None:
        return "The post has no video."
    if a["rights"] == "dont":
        return "The video is marked \u201cDon't use\u201d."
    if a["rights"] == "unchecked" and not current_app.config["PROFILES"]:
        return "Nobody has checked the rights for this video yet (see the video's Rights box)."
    if a["not_before"] and a["not_before"] > oslo_today().isoformat():
        return f"The video can't be posted before {a['not_before']}."
    return None


def snapshot_of(post):
    v = version_row(post["version_id"]) if post["version_id"] else None
    return {"title": post["title"], "caption": post["caption"], "version_id": post["version_id"],
            "version_number": v["number"] if v else None, "asset_title": v["asset_title"] if v else "",
            "platforms": json.loads(post["platforms"]), "publish_at": post["publish_at"]}


def word_diff(old, new):
    """Old and new text with removed words struck through and added words highlighted."""
    a, b = (old or "").split(), (new or "").split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op == "equal":
            out.append(escape(" ".join(a[i1:i2])))
        if op in ("delete", "replace"):
            out.append(Markup("<del>%s</del>") % " ".join(a[i1:i2]))
        if op in ("insert", "replace"):
            out.append(Markup("<ins>%s</ins>") % " ".join(b[j1:j2]))
    return Markup(" ").join(out)


def describe_changes(old, new):
    """List of (what, how) for everything that differs between two post snapshots."""
    def vlabel(s):
        n = s.get("version_number")
        return f"{s.get('asset_title', '')} \u00b7 {'RAW' if n == 0 else 'V' + str(n)}"
    out = []
    if old["title"] != new["title"]:
        out.append(("Title", word_diff(old["title"], new["title"])))
    if old["caption"] != new["caption"]:
        out.append(("Caption", word_diff(old["caption"], new["caption"])))
    if old["version_id"] != new["version_id"]:
        out.append(("Video", f"{vlabel(old)} \u2192 {vlabel(new)}"))
    if old["publish_at"] != new["publish_at"]:
        out.append(("Publish time", f"{to_oslo(old['publish_at']) or 'not set'} \u2192 "
                                    f"{to_oslo(new['publish_at']) or 'not set'}"))
    po, pn = old["platforms"], new["platforms"]
    added = [PLATFORMS[k]["label"] for k in pn if k not in po]
    removed = [PLATFORMS[k]["label"] for k in po if k not in pn]
    changed = [PLATFORMS[k]["label"] for k in pn if k in po and po[k] != pn[k]]
    if added:
        out.append(("Platforms added", ", ".join(added)))
    if removed:
        out.append(("Platforms removed", ", ".join(removed)))
    if changed:
        out.append(("Platform settings changed", ", ".join(changed)))
    return out


CLIENT_PAGES = ("library", "asset", "posts", "post", "edit_post", "new_post", "campaigns", "campaign")


def register_routes(app):

    @app.context_processor
    def sidebar():
        user = current_user()
        if not user:
            return {}
        db = get_db()
        unread = db.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read = 0",
                            (user["id"],)).fetchone()[0]
        if not is_staff(user):
            return {"unread": unread}
        clients = db.execute("SELECT id, name FROM clients ORDER BY name").fetchall()
        cid = g.get("client_id") or session.get("client")
        current = next((c for c in clients if c["id"] == cid), None)
        return {"side_clients": clients, "cur_client": current, "unread": unread,
                "in_client": request.endpoint in CLIENT_PAGES}

    @app.before_request
    def check_csrf():
        if app.config["PROFILES"] and not current_user():
            # Before logging in, only the two small login forms are read. Anything else, such as a
            # big upload, is turned away without reading it, so strangers can't fill the disk.
            if request.endpoint not in ("login", "new_profile"):
                if request.headers.get("X-CSRF"):
                    abort(401)   # a button working in the background: the page then shows "Could not save"
                return redirect(url_for("login")) if request.method == "POST" else None
            request.max_content_length = 64 * 1024
        if request.method == "POST":
            token = request.form.get("csrf") or request.headers.get("X-CSRF")
            if not token or token != session.get("csrf"):
                abort(400, "Form expired. Go back, reload the page and try again.")

    @app.after_request
    def keep_private(response):
        # Pages are not kept by the browser, so the next person on this computer can't go back to them.
        if app.config["PROFILES"] and not response.direct_passthrough:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def profile_mode():
        return {"profiles": app.config["PROFILES"],
                "statuses": PROFILE_STATUSES if app.config["PROFILES"] else [s for s in STATUS_LABEL if s != "scheduled"]}

    @app.errorhandler(BadTime)
    def bad_time(_problem):
        flash("The publish time could not be read, so nothing was saved. Choose a date and a time.")
        return redirect(request.url)

    # ---------- sign-in ----------

    def after_login():
        nxt = request.args.get("next", "")
        inside = nxt.startswith(request.script_root + "/") and not nxt.startswith("//") and "\\" not in nxt
        return redirect(nxt if inside else url_for("home"))

    @app.route("/profile/new", methods=["GET", "POST"])
    def new_profile():
        if not app.config["PROFILES"]:
            abort(404)
        if current_user():
            return redirect(url_for("home"))
        name = request.form.get("name", "")
        if request.method == "POST":
            problem = prof.create(name, request.form.get("password", ""), request.form.get("again", ""),
                                  request.remote_addr)
            if problem is None:
                return redirect(url_for("home"))
            flash(problem)
        return render_template("profile.html", new=True, name=name)

    @app.route("/")
    @login_required()
    def home():
        db = get_db()
        user = current_user()
        if not is_staff(user):
            rows = db.execute(
                "SELECT * FROM posts WHERE client_id = ? AND status IN ({}) ORDER BY updated DESC".format(
                    ",".join("?" * len(ARTIST_VISIBLE))), (user["client_id"], *ARTIST_VISIBLE)).fetchall()
            return render_template("home_artist.html", to_review=[r for r in rows if r["status"] == "in_review"],
                                   earlier=[r for r in rows if r["status"] != "in_review"])
        open_posts = db.execute(
            "SELECT p.*, c.name AS client_name FROM posts p JOIN clients c ON c.id = p.client_id "
            "WHERE p.status != 'published'").fetchall()
        nowu = datetime.now(timezone.utc)
        attention = []
        if app.config["PROFILES"]:
            stuck = {r["post_id"]: r for r in db.execute(
                "SELECT * FROM youtube_posts WHERE status IN ('stopped', 'unsure')").fetchall()}
            for p in open_posts:
                t = datetime.fromisoformat(p["publish_at"]) if p["publish_at"] else None
                if p["id"] in stuck:
                    s = stuck[p["id"]]
                    attention.append((p, s["message"] + (" The website keeps trying." if s["later"] else ""), "warn"))
                elif p["status"] == "draft" and t and t <= nowu:
                    attention.append((p, f"Not posted. Its time was {to_oslo(p['publish_at'])}", "warn"))
                elif p["status"] == "draft" and t and t - nowu < timedelta(hours=48):
                    attention.append((p, f"Should go out {to_oslo(p['publish_at'])}, but is not scheduled yet", "warn"))
        for p in [] if app.config["PROFILES"] else open_posts:
            t = datetime.fromisoformat(p["publish_at"]) if p["publish_at"] else None
            soon = t is not None and t - nowu < timedelta(hours=48)
            when = to_oslo(p["publish_at"])
            problem = rights_problem(p["version_id"]) if p["status"] == "approved" else None
            if p["status"] == "changes_requested":
                attention.append((p, "The artist asked for changes", "warn"))
            elif p["status"] == "approved" and t is None:
                attention.append((p, "Approved, but no publish time is set", "info"))
            elif p["status"] == "approved" and problem:
                attention.append((p, "Approved, but: " + problem, "warn"))
            elif p["status"] == "approved" and t <= nowu:
                attention.append((p, "Approved and due: publish it", "go"))
            elif p["status"] == "draft" and soon:
                attention.append((p, f"Goes out {when}, but is not sent for review yet", "warn"))
            elif p["status"] == "in_review" and soon:
                attention.append((p, f"Goes out {when}, still waiting for the artist", "warn"))
        waiting = sorted([p for p in open_posts if p["status"] == "in_review"], key=lambda p: p["updated"])
        if app.config["PROFILES"]:
            waiting = sorted([p for p in open_posts if p["status"] == "scheduled"], key=lambda p: p["publish_at"])
        today = oslo_today()
        days = [today + timedelta(days=i) for i in range(7)]
        week = defaultdict(list)
        for p in sorted([p for p in open_posts if p["publish_at"]], key=lambda p: p["publish_at"]):
            d = datetime.fromisoformat(p["publish_at"]).astimezone(OSLO).date()
            if today <= d <= days[-1]:
                week[d].append(p)
        cards = []
        for c in db.execute("SELECT * FROM clients ORDER BY name").fetchall():
            nxt = db.execute("SELECT title, publish_at FROM posts WHERE client_id = ? AND status != 'published' "
                             "AND publish_at >= ? ORDER BY publish_at LIMIT 1",
                             (c["id"], nowu.isoformat(timespec="seconds"))).fetchone()
            cards.append({
                "c": c,
                "videos": db.execute("SELECT COUNT(*) FROM assets WHERE client_id = ? AND archived = 0",
                                     (c["id"],)).fetchone()[0],
                "review": db.execute("SELECT COUNT(*) FROM posts WHERE client_id = ? AND status = 'in_review'",
                                     (c["id"],)).fetchone()[0],
                "next": nxt})
        recent = db.execute(
            "SELECT a.*, u.name FROM activity a LEFT JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 8"
        ).fetchall()
        return render_template("home.html", attention=attention, waiting=waiting, days=days, week=week,
                               cards=cards, recent=recent)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not app.config["REQUIRE_LOGIN"]:
            return redirect(url_for("home"))
        if app.config["PROFILES"]:
            if current_user():
                return redirect(url_for("home"))
            name = request.form.get("name", "")
            if "pick" in request.form:
                problem = prof.pick(request.form.get("pick", type=int))
                if problem is None:
                    return after_login()
                flash(problem)
            elif request.method == "POST":
                if "X-Forwarded-For" not in request.headers:
                    app.logger.warning("Login without X-Forwarded-For. If a proxy is in front, it must pass "
                                       "this on, or wrong passwords count for all visitors together.")
                problem = prof.log_in(name, request.form.get("password", ""), request.remote_addr)
                if problem is None:
                    return after_login()
                flash(problem)
            return render_template("profile.html", new=False, name=name, open_profiles=prof.open_profiles())
        if request.method == "POST":
            user = get_db().execute(
                "SELECT * FROM users WHERE email = ? AND active = 1",
                (request.form.get("email", "").strip().lower(),)).fetchone()
            if user and check_password_hash(user["pw_hash"], request.form.get("password", "")):
                session.clear()
                session["uid"] = user["id"]
                return after_login()
            flash("Wrong email or password.")
        return render_template("login.html")

    @app.route("/act-as", methods=["POST"])
    def act_as():
        """Test mode only: switch which user you are acting as."""
        if app.config["REQUIRE_LOGIN"]:
            abort(404)
        user = get_db().execute("SELECT id FROM users WHERE id = ? AND active = 1",
                                (request.form.get("user_id", type=int),)).fetchone()
        if user:
            session["uid"] = user["id"]
            session.pop("client", None)
        return redirect(url_for("home"))

    @app.context_processor
    def acting_as():
        if app.config["REQUIRE_LOGIN"] or not current_user():
            return {"test_mode": False}
        users = get_db().execute(
            """SELECT u.id, u.name, u.role, c.name AS client_name FROM users u
               LEFT JOIN clients c ON c.id = u.client_id WHERE u.active = 1 ORDER BY u.id""").fetchall()
        return {"test_mode": True, "act_users": users}

    @app.route("/logout", methods=["POST"])
    def logout():
        if app.config["PROFILES"]:
            prof.end()
        session.clear()
        return redirect(url_for("login"))

    # ---------- settings: YouTube, password, other devices ----------

    def profile_page(view):
        """Only for someone logged in to a profile; these pages don't exist in the old test mode."""
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if not app.config["PROFILES"]:
                abort(404)
            return view(*args, **kwargs)
        return login_required()(wrapped)

    @app.route("/settings")
    @profile_page
    def settings():
        return render_template("settings.html", profile_name=prof.current()["name"], is_open=prof.current()["open"], others=prof.other_logins(),
                               yt=youtube.for_page(prof.folder()), yt_ready=youtube.ready())

    @app.route("/settings/password", methods=["POST"])
    @profile_page
    def change_password():
        problem = prof.change_password(*(request.form.get(k, "") for k in ("old", "new", "again")))
        flash(problem or "Your password is changed, and your other devices are logged out.")
        return redirect(url_for("settings"))

    @app.route("/settings/open", methods=["POST"])
    @profile_page
    def open_profile():
        on = request.form.get("on") == "1"
        problem = prof.set_open(on, request.form.get("password", ""))
        flash(problem or ("This profile is on the login page now and opens without a password." if on else
                          "This profile needs its password again, and your other devices are logged out."))
        return redirect(url_for("settings"))

    @app.route("/settings/log-out-others", methods=["POST"])
    @profile_page
    def log_out_others():
        prof.end_others()
        flash("Your other devices are logged out.")
        return redirect(url_for("settings"))

    @app.route("/youtube/connect", methods=["POST"])
    @profile_page
    def youtube_connect():
        try:
            page, session["youtube"] = youtube.start(url_for("youtube_callback", _external=True))
        except youtube.Problem as problem:
            flash(str(problem))
            return redirect(url_for("settings"))
        return redirect(page)

    @app.route("/youtube/callback")   # this address is registered at Google
    @profile_page
    def youtube_callback():
        try:
            channel = youtube.finish(prof.folder(), session.pop("youtube", None), request.args)
            log_activity(f"connected the YouTube channel \u201c{channel}\u201d", link=url_for("settings"))
            get_db().commit()
            flash(f"YouTube is connected: {channel}.")
        except youtube.Problem as problem:
            flash(str(problem))
        return redirect(url_for("settings"))

    @app.route("/youtube/check", methods=["POST"])
    @profile_page
    def youtube_check():
        try:
            flash(f"The connection to {youtube.check(prof.folder())} works.")
        except youtube.Problem as problem:
            flash(str(problem))
        return redirect(url_for("settings"))

    @app.route("/youtube/disconnect", methods=["POST"])
    @profile_page
    def youtube_disconnect():
        told = youtube.disconnect(prof.folder())
        log_activity("disconnected YouTube", link=url_for("settings"))
        get_db().commit()
        flash("YouTube is disconnected." if told else
              "YouTube is disconnected here, but Google could not be told. Remove the access at "
              "myaccount.google.com/permissions too.")
        return redirect(url_for("settings"))

    @app.route("/invite/<token>", methods=["GET", "POST"])
    def accept_invite(token):
        if app.config["PROFILES"]:
            abort(404)
        db = get_db()
        inv = db.execute("SELECT * FROM invites WHERE token = ? AND used_by IS NULL", (token,)).fetchone()
        if inv is None:
            return render_template("message.html", title="Invite not valid",
                                   text="This invite link was already used or does not exist.")
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            name = request.form.get("name", "").strip()
            pw = request.form.get("password", "")
            if not email or not name or len(pw) < 10:
                flash("Fill in all fields. The password needs at least 10 characters.")
            elif db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                flash("That email already has an account.")
            else:
                cur = db.execute(
                    "INSERT INTO users (email, name, pw_hash, role, client_id, created) VALUES (?,?,?,?,?,?)",
                    (email, name, generate_password_hash(pw), inv["role"], inv["client_id"], now()))
                db.execute("UPDATE invites SET used_by = ? WHERE token = ?", (cur.lastrowid, token))
                db.commit()
                session.clear()
                session["uid"] = cur.lastrowid
                return redirect(url_for("home"))
        client = db.execute("SELECT name FROM clients WHERE id = ?", (inv["client_id"],)).fetchone()
        return render_template("invite.html", inv=inv, client=client)

    # ---------- team (managers) ----------

    @app.route("/team", methods=["GET", "POST"])
    @login_required(roles=("manager",))
    def team():
        db = get_db()
        if request.method == "POST":
            action = request.form.get("action")
            if app.config["PROFILES"] and action != "client":
                abort(404)
            if action == "client":
                name = request.form.get("name", "").strip()
                if name:
                    try:
                        cur = db.execute("INSERT INTO clients (name, created) VALUES (?, ?)", (name, now()))
                        log_activity(f"added the client \u201c{name}\u201d", cur.lastrowid,
                                     url_for("library", client=cur.lastrowid))
                        db.commit()
                    except Exception:
                        flash("A client with that name already exists.")
            elif action == "invite":
                role = request.form.get("role")
                client_id = request.form.get("client_id", type=int) if role == "artist" else None
                if role not in ("manager", "editor", "artist") or (role == "artist" and not client_id):
                    flash("Pick a role, and a client for artists.")
                else:
                    token = secrets.token_urlsafe(24)
                    db.execute(
                        "INSERT INTO invites (token, role, client_id, created_by, created) VALUES (?,?,?,?,?)",
                        (token, role, client_id, current_user()["id"], now()))
                    log_activity(f"created an invite link for a new {role}", client_id)
                    db.commit()
                    flash("Invite link created. Copy it from the list below and send it to the person.")
            elif action == "deactivate":
                uid = request.form.get("user_id", type=int)
                if uid and uid != current_user()["id"]:
                    db.execute("UPDATE users SET active = 0 WHERE id = ?", (uid,))
                    db.commit()
            return redirect(url_for("team"))
        users = db.execute(
            """SELECT u.*, c.name AS client_name FROM users u
               LEFT JOIN clients c ON c.id = u.client_id ORDER BY u.active DESC, u.role, u.name""").fetchall()
        invites = db.execute(
            """SELECT i.*, c.name AS client_name FROM invites i
               LEFT JOIN clients c ON c.id = i.client_id WHERE i.used_by IS NULL ORDER BY i.created DESC""").fetchall()
        clients = db.execute("SELECT * FROM clients ORDER BY name").fetchall()
        return render_template("team.html", users=users, invites=invites, clients=clients)

    # ---------- media library (staff) ----------

    @app.route("/library")
    @login_required(roles=STAFF)
    def library():
        db = get_db()
        client_id = use_client()
        tab = request.args.get("tab", "horizontal")
        q = request.args.get("q", "").strip()
        sql = """SELECT a.*, COUNT(v.id) AS n_versions, MAX(v.created) AS last_edit,
                        (SELECT id FROM versions WHERE asset_id = a.id ORDER BY number DESC LIMIT 1) AS latest_id,
                        (SELECT number FROM versions WHERE asset_id = a.id ORDER BY number DESC LIMIT 1) AS latest_no
                 FROM assets a JOIN versions v ON v.asset_id = a.id
                 WHERE a.client_id = ? AND a.orientation = ? AND a.archived = 0"""
        params = [client_id, tab]
        if q:
            sql += " AND (a.title LIKE ? OR a.tags LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        sql += " GROUP BY a.id"
        rows = db.execute(sql, params).fetchall()
        # Sorting rule from the board: videos in production first (newest edit on top), then untouched.
        in_prod = sorted([r for r in rows if r["n_versions"] > 1], key=lambda r: r["last_edit"], reverse=True)
        untouched = sorted([r for r in rows if r["n_versions"] <= 1], key=lambda r: r["created"], reverse=True)
        return render_template("library.html", assets=in_prod + untouched,
                               client_id=client_id, tab=tab, q=q)

    def pieces_dir():
        return Path(media_dir()).parent / "uploads"

    @app.route("/upload/piece", methods=["POST"])
    @login_required(roles=STAFF)
    def upload_piece():
        """One piece of a big file; see pieces.py. Answers how much has arrived, so the page can go on from there."""
        if (request.content_length or 0) > pieces.MAX_PIECE:
            abort(413)
        data = request.stream.read(pieces.MAX_PIECE)
        if len(data) != request.content_length:
            abort(400)   # the connection broke; the page sends this piece again
        result = pieces.add(pieces_dir(), request.args.get("id"), request.args.get("at", type=int), data,
                            app.config["MAX_CONTENT_LENGTH"])
        if result is None:
            abort(400)
        return {"have": result[1]}, 200 if result[0] else 409

    def uploaded_files():
        """The files in this form, whether they came along with it or in pieces before it."""
        whole = [f for f in request.files.getlist("file") if f and f.filename]
        sent, broken = pieces.collect(pieces_dir(), request.form.getlist("piece"))
        for f in list(whole):
            if not f.stream.read(1):
                whole.remove(f)
                flash(f"{f.filename} is empty, so it was not saved.")
            f.stream.seek(0)
        if broken:
            flash(f"{', '.join(broken)} did not arrive completely. Upload it again.")
        return whole + sent, bool(broken)

    def keep(f):
        """Store an uploaded file for good. Returns (sha256, size, path)."""
        stored = store_upload(f, media_dir())
        if isinstance(f, pieces.Upload):
            f.done()
        previews.state(stored[2])   # starts making the picture and the light copy
        return stored

    @app.route("/library/upload", methods=["POST"])
    @login_required(roles=STAFF)
    def upload_asset():
        db = get_db()
        client_id = request.form.get("client_id", type=int)
        if client_id and not db.execute("SELECT 1 FROM clients WHERE id = ?", (client_id,)).fetchone():
            abort(404)
        files, broken = uploaded_files()
        fallback = request.form.get("fallback", "horizontal")
        if not files or not client_id:
            if not broken:
                flash("Choose a video file.")
            return redirect(url_for("library"))
        landed = {"horizontal": 0, "vertical": 0}
        unknown = []
        for f in files:
            sha, size, path = keep(f)
            info = probe(path) or {}
            if info:
                orientation = "vertical" if info["height"] > info["width"] else "horizontal"
            else:
                orientation = fallback if fallback in landed else "horizontal"
                unknown.append(f.filename)
            landed[orientation] += 1
            cur = db.execute(
                "INSERT INTO assets (client_id, title, orientation, created_by, created) VALUES (?,?,?,?,?)",
                (client_id, Path(f.filename).stem, orientation, current_user()["id"], now()))
            db.execute(
                """INSERT INTO versions (asset_id, number, sha256, filename, size, width, height, duration,
                                         note, uploaded_by, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (cur.lastrowid, 0, sha, f.filename, size, info.get("width"), info.get("height"),
                 info.get("duration"), "RAW", current_user()["id"], now()))
        log_activity(f"uploaded {len(files)} video{'s' if len(files) > 1 else ''}", client_id,
                     url_for("library", client=client_id))
        db.commit()
        parts = [f"{n} {o}" for o, n in landed.items() if n]
        flash(f"Uploaded {len(files)} video{'s' if len(files) > 1 else ''} as RAW: {', '.join(parts)}.")
        if unknown:
            flash(f"Couldn't read the shape of {', '.join(unknown)}, so it was put under {fallback}.")
        tab = "vertical" if landed["vertical"] and not landed["horizontal"] else (
            "horizontal" if landed["horizontal"] and not landed["vertical"] else fallback)
        return redirect(url_for("library", client=client_id, tab=tab))

    @app.route("/asset/<int:asset_id>", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def asset(asset_id):
        db = get_db()
        a = db.execute("SELECT a.*, c.name AS client_name FROM assets a JOIN clients c ON c.id = a.client_id "
                       "WHERE a.id = ?", (asset_id,)).fetchone()
        if a is None:
            abort(404)
        use_client(a["client_id"])
        if request.method == "POST":
            action = request.form.get("action")
            if action == "version":
                for f in uploaded_files()[0][:1]:
                    sha, size, path = keep(f)
                    info = probe(path) or {}
                    n = db.execute("SELECT MAX(number) FROM versions WHERE asset_id = ?",
                                   (asset_id,)).fetchone()[0] + 1
                    db.execute(
                        """INSERT INTO versions (asset_id, number, sha256, filename, size, width, height,
                                                 duration, note, uploaded_by, created)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (asset_id, n, sha, f.filename, size, info.get("width"), info.get("height"),
                         info.get("duration"), request.form.get("note", "").strip(),
                         current_user()["id"], now()))
                    log_activity(f"uploaded version V{n} of \u201c{a['title']}\u201d", a["client_id"],
                                 url_for("asset", asset_id=asset_id))
            elif action == "details":
                db.execute("UPDATE assets SET title = ?, tags = ? WHERE id = ?",
                           (request.form.get("title", a["title"]).strip() or a["title"],
                            request.form.get("tags", "").strip(), asset_id))
            elif action == "rights":
                if current_user()["role"] != "manager":
                    abort(403)
                rights = request.form.get("rights")
                if rights in RIGHTS_LABEL:
                    db.execute("UPDATE assets SET rights = ?, not_before = ?, rights_note = ? WHERE id = ?",
                               (rights, request.form.get("not_before") or None,
                                request.form.get("rights_note", "").strip(), asset_id))
                    log_activity(f"set the rights of \u201c{a['title']}\u201d to \u201c{RIGHTS_LABEL[rights]}\u201d",
                                 a["client_id"], url_for("asset", asset_id=asset_id))
            elif action == "archive":
                db.execute("UPDATE assets SET archived = 1 WHERE id = ?", (asset_id,))
                db.commit()
                flash("Archived. Posts that already use this video keep their exact file.")
                return redirect(url_for("library", client=a["client_id"], tab=a["orientation"]))
            db.commit()
            return redirect(url_for("asset", asset_id=asset_id))
        versions = db.execute(
            "SELECT v.*, u.name AS uploader, (SELECT COUNT(*) FROM marks m WHERE m.version_id = v.id) AS n_marks "
            "FROM versions v JOIN users u ON u.id = v.uploaded_by "
            "WHERE asset_id = ? ORDER BY number", (asset_id,)).fetchall()
        # The player shows one version (?v=<id>), the latest by default.
        shown = next((v for v in versions if v["id"] == request.args.get("v", type=int)), versions[-1])
        return render_template("asset.html", a=a, versions=versions, shown=shown,
                               marks=marks_for(shown["id"]))

    # ---------- revision marks (staff) ----------

    def marks_for(version_id):
        rows = get_db().execute(
            "SELECT m.id, m.t, m.note, u.name FROM marks m JOIN users u ON u.id = m.user_id "
            "WHERE m.version_id = ? ORDER BY m.t, m.id", (version_id,)).fetchall()
        return [dict(r) for r in rows]

    def mark_or_404(mark_id):
        m = get_db().execute("SELECT * FROM marks WHERE id = ?", (mark_id,)).fetchone()
        if m is None:
            abort(404)
        return m

    @app.route("/version/<int:version_id>/marks", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def marks(version_id):
        v = version_row(version_id)
        if v is None:
            abort(404)
        if request.method == "POST":
            data = request.get_json(force=True)
            t = float(data.get("t", 0))
            if v["duration"]:
                t = min(max(t, 0.0), float(v["duration"]))
            db = get_db()
            db.execute("INSERT INTO marks (version_id, t, note, user_id, created, updated) VALUES (?,?,?,?,?,?)",
                       (version_id, round(t, 2), "", current_user()["id"], now(), now()))
            db.commit()
        return {"marks": marks_for(version_id)}

    @app.route("/mark/<int:mark_id>", methods=["POST"])
    @login_required(roles=STAFF)
    def update_mark(mark_id):
        m = mark_or_404(mark_id)
        data = request.get_json(force=True)
        db = get_db()
        if data.get("delete"):
            db.execute("DELETE FROM marks WHERE id = ?", (mark_id,))
        else:
            db.execute("UPDATE marks SET note = ?, updated = ? WHERE id = ?",
                       (str(data.get("note", ""))[:5000], now(), mark_id))
        db.commit()
        return {"marks": marks_for(m["version_id"])}

    def video_file(version_id):
        """(version, path of the original), or 404 if this person may not see it."""
        v = version_row(version_id)
        if v is None:
            abort(404)
        check_client_access(v["client_id"])
        if current_user()["role"] == "artist":
            # Artists only get files that are part of a post shared with them.
            shared = get_db().execute(
                f"SELECT 1 FROM posts WHERE version_id = ? AND client_id = ? AND status IN "
                f"({','.join('?' * len(ARTIST_VISIBLE))})",
                (version_id, v["client_id"], *ARTIST_VISIBLE)).fetchone()
            if not shared:
                abort(404)
        return v, stored_path(media_dir(), v["sha256"], v["filename"])

    @app.route("/media/<int:version_id>")
    @login_required()
    def media(version_id):
        v, path = video_file(version_id)
        return send_file(path, as_attachment=request.args.get("download") == "1",
                         download_name=v["filename"], conditional=True)

    @app.route("/media/<int:version_id>/state")
    @login_required()
    def media_state(version_id):
        """Is there a picture and a light copy to watch yet? Asking starts the work."""
        s = previews.state(video_file(version_id)[1])
        return {"working": s["working"], "percent": s["percent"],
                "picture": url_for("media_picture", version_id=version_id) if s["picture"] else None,
                "video": url_for("media_copy", version_id=version_id) if s["copy"] else None,
                "original": url_for("media", version_id=version_id)}

    @app.route("/media/<int:version_id>/picture")
    @login_required()
    def media_picture(version_id):
        path = previews.picture(video_file(version_id)[1])
        return send_file(path, conditional=True) if path.exists() else abort(404)

    @app.route("/media/<int:version_id>/copy")
    @login_required()
    def media_copy(version_id):
        path = previews.copy(video_file(version_id)[1])
        return send_file(path, conditional=True) if path.exists() else abort(404)

    @app.route("/save/<int:version_id>")
    @login_required()
    def save_to_phone(version_id):
        v = version_row(version_id)
        if v is None:
            abort(404)
        check_client_access(v["client_id"])
        return render_template("save.html", v=v)

    # ---------- posts ----------

    @app.route("/posts")
    @login_required()
    def posts():
        db = get_db()
        user = current_user()
        sql = """SELECT p.*, c.name AS client_name FROM posts p JOIN clients c ON c.id = p.client_id WHERE 1=1"""
        params = []
        if user["role"] == "artist":
            sql += f" AND p.client_id = ? AND p.status IN ({','.join('?' * len(ARTIST_VISIBLE))})"
            params += [user["client_id"], *ARTIST_VISIBLE]
        else:
            sql += " AND p.client_id = ?"
            params.append(use_client())
        if request.args.get("status"):
            sql += " AND p.status = ?"
            params.append(request.args["status"])
        if request.args.get("campaign", type=int):
            sql += " AND p.campaign_id = ?"
            params.append(request.args.get("campaign", type=int))
        rows = db.execute(sql, params).fetchall()
        platform = request.args.get("platform")
        if platform:
            rows = [r for r in rows if platform in json.loads(r["platforms"])]
        scheduled = sorted([r for r in rows if r["publish_at"]], key=lambda r: r["publish_at"])
        unscheduled = sorted([r for r in rows if not r["publish_at"]], key=lambda r: r["updated"], reverse=True)
        view = "calendar" if request.args.get("view") == "calendar" and is_staff(user) else "list"
        cal = None
        if view == "calendar":
            today = oslo_today()
            try:
                y, m = (int(x) for x in request.args.get("m", "").split("-"))
                if not 2000 <= date(y, m, 1).year <= 2100:
                    raise ValueError
            except ValueError:
                y, m = today.year, today.month
            by_day = defaultdict(list)
            for r in scheduled:
                by_day[datetime.fromisoformat(r["publish_at"]).astimezone(OSLO).date()].append(r)
            first = date(y, m, 1)
            cal = {"weeks": calendar.Calendar(0).monthdatescalendar(y, m), "month": m,
                   "title": first.strftime("%B %Y"), "by_day": by_day, "today": today,
                   "prev": (first - timedelta(days=1)).strftime("%Y-%m"),
                   "next": (first + timedelta(days=32)).strftime("%Y-%m")}
        campaigns = get_db().execute("SELECT id, name FROM campaigns WHERE client_id = ? ORDER BY name",
                                     (g.get("client_id") or user["client_id"],)).fetchall()
        return render_template("posts.html", scheduled=scheduled, unscheduled=unscheduled,
                               args=request.args, view=view, cal=cal, campaigns=campaigns)

    def save_post_form(post=None):
        db = get_db()
        v = version_row(request.form.get("version_id", type=int))
        version_id = v["id"] if v else (post["version_id"] if post else None)
        client_id = v["client_id"] if v else (post["client_id"] if post else request.form.get("client_id", type=int))
        values = (request.form.get("title", "").strip() or "Untitled post",
                  request.form.get("caption", "").strip(),
                  version_id,
                  json.dumps(read_platform_form(request.form)),
                  oslo_input_to_utc(request.form.get("publish_at")))
        # The campaign is an internal field: changing it needs no new approval.
        campaign_id = request.form.get("campaign_id", type=int)
        if campaign_id and not db.execute("SELECT 1 FROM campaigns WHERE id = ? AND client_id = ?",
                                          (campaign_id, client_id)).fetchone():
            campaign_id = None
        if post is None:
            cur = db.execute(
                """INSERT INTO posts (client_id, title, caption, version_id, platforms, publish_at,
                                      created_by, created, updated, campaign_id) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (client_id, *values, current_user()["id"], now(), now(), campaign_id))
            log_activity(f"created the post \u201c{values[0]}\u201d", client_id,
                         url_for("post", post_id=cur.lastrowid))
            db.commit()
            return cur.lastrowid
        changed = (post["title"], post["caption"], post["version_id"], post["platforms"],
                   post["publish_at"]) != values
        status = post["status"]
        if changed and status in ("in_review", "approved", "changes_requested"):
            # Any change needs fresh approval; the old review link becomes outdated.
            db.execute("UPDATE reviews SET outdated = 1 WHERE post_id = ?", (post["id"],))
            status = "draft"
            flash("The post changed, so it needs a new approval. Send it for review again.")
        db.execute(
            """UPDATE posts SET title=?, caption=?, version_id=?, platforms=?, publish_at=?,
                                status=?, updated=?, campaign_id=? WHERE id=?""",
            (*values, status, now(), campaign_id, post["id"]))
        if changed:
            log_activity(f"edited the post \u201c{values[0]}\u201d", client_id,
                         url_for("post", post_id=post["id"]))
        db.commit()
        return post["id"]

    def version_choices(client_id=None):
        sql = """SELECT v.id, v.number, a.title, a.orientation, c.name AS client_name, a.client_id
                 FROM versions v JOIN assets a ON a.id = v.asset_id JOIN clients c ON c.id = a.client_id
                 WHERE a.archived = 0"""
        params = []
        if client_id:
            sql += " AND a.client_id = ?"
            params.append(client_id)
        return get_db().execute(sql + " ORDER BY c.name, a.title, v.number DESC", params).fetchall()

    def campaigns_of(client_id):
        return get_db().execute("SELECT id, name FROM campaigns WHERE client_id = ? ORDER BY name",
                                (client_id,)).fetchall()

    @app.route("/post/new", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def new_post():
        if request.method == "POST":
            if not version_row(request.form.get("version_id", type=int)):
                flash("Choose a video for the post.")
            else:
                return redirect(url_for("post", post_id=save_post_form()))
        pre = request.args.get("version", type=int)
        pre_row = version_row(pre) if pre else None
        cid = use_client(pre_row["client_id"] if pre_row else None)
        return render_template("post_form.html", post=None,
                               chosen={"youtube": {}} if app.config["PROFILES"] else {}, versions=version_choices(cid),
                               preselect=pre, publish_input="", campaigns=campaigns_of(cid),
                               campaign_pre=request.args.get("campaign", type=int))

    @app.route("/post/<int:post_id>/edit", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def edit_post(post_id):
        p = load_post(post_id)
        use_client(p["client_id"])
        if p["status"] in ("published", "scheduled"):
            flash("It is on YouTube already. Change it in YouTube Studio." if app.config["PROFILES"] else
                  "Published posts can't be edited.")
            return redirect(url_for("post", post_id=post_id))
        if app.config["PROFILES"] and (posting.state(prof.folder(), post_id) or {}).get("status") == "sending":
            flash("This post is on its way to YouTube, so it can't be changed now.")
            return redirect(url_for("post", post_id=post_id))
        if request.method == "POST":
            save_post_form(p)
            if app.config["PROFILES"]:
                posting.give_up(prof.folder(), post_id)
            return redirect(url_for("post", post_id=post_id))
        return render_template("post_form.html", post=p, chosen=json.loads(p["platforms"]),
                               versions=version_choices(p["client_id"]), preselect=p["version_id"],
                               publish_input=utc_to_oslo_input(p["publish_at"]),
                               campaigns=campaigns_of(p["client_id"]), campaign_pre=p["campaign_id"])

    @app.route("/post/<int:post_id>")
    @login_required()
    def post(post_id):
        p = load_post(post_id)
        if is_staff(current_user()):
            use_client(p["client_id"])
        db = get_db()
        user = current_user()
        review = current_review(post_id)
        snapshot = json.loads(review["snapshot"]) if review else None
        decisions = db.execute(
            """SELECT d.*, u.name, r.id AS rid FROM decisions d JOIN users u ON u.id = d.user_id
               JOIN reviews r ON r.id = d.review_id WHERE r.post_id = ? ORDER BY d.id""", (post_id,)).fetchall()
        sql = """SELECT cm.*, u.name, u.role FROM comments cm JOIN users u ON u.id = cm.user_id
                 WHERE cm.post_id = ?"""
        if not is_staff(user):
            sql += " AND cm.internal = 0"
        comments = db.execute(sql + " ORDER BY cm.id", (post_id,)).fetchall()
        log = db.execute("SELECT * FROM publish_log WHERE post_id = ? ORDER BY id", (post_id,)).fetchall()
        reviews = db.execute("SELECT * FROM reviews WHERE post_id = ? ORDER BY id DESC", (post_id,)).fetchall()
        # Artists see the approved/under-review snapshot, staff see the live draft.
        shown = snapshot if (user["role"] == "artist" and snapshot) else {
            "title": p["title"], "caption": p["caption"], "version_id": p["version_id"],
            "platforms": json.loads(p["platforms"]), "publish_at": p["publish_at"]}
        v = version_row(shown["version_id"]) if shown["version_id"] else None
        client = db.execute("SELECT name FROM clients WHERE id = ?", (p["client_id"],)).fetchone()
        # What changed: staff compare the last version sent with the draft; the artist compares
        # the version they're reviewing with the one they saw before.
        changes, changes_title = [], ""
        if is_staff(user) and reviews:
            changes = describe_changes(json.loads(reviews[0]["snapshot"]), snapshot_of(p))
            changes_title = "Changed since it was last sent to the artist"
        elif not is_staff(user) and review and len(reviews) > 1:
            changes = describe_changes(json.loads(reviews[1]["snapshot"]), snapshot)
            changes_title = "What changed since the last version you saw"
        campaign = db.execute("SELECT id, name FROM campaigns WHERE id = ?",
                              (p["campaign_id"],)).fetchone() if p["campaign_id"] else None
        rights = rights_problem(p["version_id"]) if is_staff(user) and p["status"] not in ("published", "scheduled") else None
        return render_template("post_view.html", p=p, shown=shown, v=v, review=review, reviews=reviews,
                               decisions=decisions, comments=comments, log=log, client=client,
                               changes=changes, changes_title=changes_title, campaign=campaign,
                               rights=rights, **youtube_box(p))

    def youtube_box(p):
        """What the YouTube box on a post's page shows. Only with profiles."""
        if not app.config["PROFILES"] or "youtube" not in json.loads(p["platforms"]):
            return {}
        return {"yt_box": True, "yt": posting.state(prof.folder(), p["id"]),
                "yt_channel": youtube.for_page(prof.folder())}

    @app.route("/post/<int:post_id>/youtube", methods=["POST"])
    @profile_page
    def post_to_youtube(post_id):
        p = load_post(post_id)
        back = redirect(url_for("post", post_id=post_id))
        try:
            if "youtube" not in json.loads(p["platforms"]) or not p["version_id"]:
                raise youtube.Problem("Choose a video and tick YouTube first.")
            problem = rights_problem(p["version_id"])
            if problem:
                raise youtube.Problem(problem)
            channel = youtube.for_page(prof.folder())
            if not channel or channel["ended"]:
                raise youtube.Problem("Connect YouTube in Settings first.")
            before = posting.state(prof.folder(), post_id)
            if p["status"] in ("published", "scheduled") and (before or {}).get("status") not in ("stopped", "unsure"):
                raise youtube.Problem("This post is already posted.")
            v, path = video_file(p["version_id"])
            what = posting.details(p, v, path, scheduled=request.form.get("when") == "schedule")
            if not posting.start(prof.folder(), post_id, what, current_user()["id"],
                                 again=request.form.get("again") == "1"):
                raise youtube.Problem("This post is already on its way or posted.")
        except youtube.Problem as problem:
            flash(str(problem))
        return back

    @app.route("/post/<int:post_id>/youtube/check", methods=["POST"])
    @profile_page
    def check_on_youtube(post_id):
        load_post(post_id)
        try:
            posting.look_at_youtube(prof.folder(), post_id)
            flash("Checked with YouTube just now.")
        except youtube.Problem as problem:
            flash(str(problem))
        return redirect(url_for("post", post_id=post_id))

    @app.route("/clock/check", methods=["POST"])
    @profile_page
    def check_clock():
        try:
            real, agreed = clock.check(max_age=0)
            off = datetime.now(timezone.utc).timestamp() - real
            flash(f"{agreed} clocks on the internet agree: it is "
                  f"{datetime.fromtimestamp(real, OSLO).strftime('%H:%M:%S')} in Oslo. "
                  + ("The website's computer has the right time." if abs(off) < 2 else
                     f"The website's computer is {abs(off):.0f} seconds {'ahead' if off > 0 else 'behind'}. "
                     "That does no harm: schedules use the internet's time."))
        except clock.NoClock:
            flash("The clocks on the internet can't be reached. Until they can, nothing can be scheduled.")
        return redirect(url_for("settings"))

    @app.route("/post/<int:post_id>/youtube/state")
    @profile_page
    def post_to_youtube_state(post_id):
        load_post(post_id)
        s = posting.state(prof.folder(), post_id) or abort(404)
        return {"status": s["status"], "percent": s["percent"]}

    @app.route("/post/<int:post_id>/send", methods=["POST"])
    @login_required(roles=STAFF)
    def send_for_review(post_id):
        p = load_post(post_id)
        if p["status"] not in ("draft", "changes_requested"):
            flash("Only drafts can be sent for review.")
            return redirect(url_for("post", post_id=post_id))
        snapshot = snapshot_of(p)
        db = get_db()
        db.execute("UPDATE reviews SET outdated = 1 WHERE post_id = ?", (post_id,))
        cur = db.execute("INSERT INTO reviews (post_id, snapshot, sent_by, sent) VALUES (?,?,?,?)",
                         (post_id, json.dumps(snapshot), current_user()["id"], now()))
        db.execute("UPDATE posts SET status = 'in_review', updated = ? WHERE id = ?", (now(), post_id))
        link = url_for("post", post_id=post_id)
        notify(artists_of(p["client_id"]), f"\u201c{p['title']}\u201d is waiting for your approval", link)
        log_activity(f"sent \u201c{p['title']}\u201d for review", p["client_id"], link)
        db.commit()
        flash("Ready. You can approve it below." if app.config["PROFILES"] else
              "Sent for review. Send this link to the artist: "
              + url_for("post", post_id=post_id, _external=True))
        return redirect(url_for("post", post_id=post_id, r=cur.lastrowid))

    @app.route("/post/<int:post_id>/decide", methods=["POST"])
    @login_required(roles=("artist", "manager"))
    def decide(post_id):
        p = load_post(post_id)
        review = current_review(post_id)
        decision = request.form.get("decision")
        if p["status"] != "in_review" or review is None or str(review["id"]) != request.form.get("review_id"):
            flash("This review is outdated. Reload the page to see the latest version.")
            return redirect(url_for("post", post_id=post_id))
        if decision not in ("approved", "changes_requested"):
            abort(400)
        db = get_db()
        db.execute("INSERT INTO decisions (review_id, user_id, decision, created) VALUES (?,?,?,?)",
                   (review["id"], current_user()["id"], decision, now()))
        note = request.form.get("note", "").strip()
        if note:
            db.execute("INSERT INTO comments (post_id, review_id, user_id, body, internal, created) "
                       "VALUES (?,?,?,?,0,?)", (post_id, review["id"], current_user()["id"], note, now()))
        db.execute("UPDATE posts SET status = ?, updated = ? WHERE id = ?", (decision, now(), post_id))
        link = url_for("post", post_id=post_id)
        did = "approved" if decision == "approved" else "asked for changes on"
        notify([p["created_by"], *managers()], f"{current_user()['name']} {did} \u201c{p['title']}\u201d", link)
        log_activity(f"{did} \u201c{p['title']}\u201d", p["client_id"], link)
        db.commit()
        return redirect(url_for("post", post_id=post_id))

    @app.route("/post/<int:post_id>/comment", methods=["POST"])
    @login_required()
    def comment(post_id):
        p = load_post(post_id)
        body = request.form.get("body", "").strip()
        if body:
            internal = 1 if (is_staff(current_user()) and request.form.get("internal") == "on") else 0
            review = current_review(post_id)
            db = get_db()
            db.execute("INSERT INTO comments (post_id, review_id, user_id, body, internal, created) "
                       "VALUES (?,?,?,?,?,?)",
                       (post_id, review["id"] if review else None, current_user()["id"], body, internal, now()))
            link = url_for("post", post_id=post_id) + "#comments"
            who = [p["created_by"], *managers()] + ([] if internal else artists_of(p["client_id"]))
            notify(who, f"{current_user()['name']} commented on \u201c{p['title']}\u201d", link)
            db.commit()
        return redirect(url_for("post", post_id=post_id) + "#comments")

    @app.route("/post/<int:post_id>/publish", methods=["POST"])
    @login_required(roles=("manager",))
    def publish(post_id):
        p = load_post(post_id)
        if app.config["PROFILES"]:   # this one only pretends; with profiles posting is real
            flash("Use \u201cPost to YouTube now\u201d on the post.")
            return redirect(url_for("post", post_id=post_id))
        review = current_review(post_id)
        approved = review and get_db().execute(
            "SELECT 1 FROM decisions WHERE review_id = ? AND decision = 'approved'", (review["id"],)).fetchone()
        if p["status"] != "approved" or not approved:
            flash("Only an approved, unchanged post can be published.")
            return redirect(url_for("post", post_id=post_id))
        snapshot = json.loads(review["snapshot"])
        problem = rights_problem(snapshot["version_id"])
        if problem:
            flash("Can't publish yet. " + problem)
            return redirect(url_for("post", post_id=post_id))
        db = get_db()
        for key in snapshot["platforms"]:
            spec = PLATFORMS[key]
            result = ("Simulated: the platform connection is not built yet. Nothing was posted."
                      if spec["route"] == "api" else
                      "Via phone: the client saves the file and posts it themselves.")
            db.execute("INSERT INTO publish_log (post_id, review_id, platform, result, created) VALUES (?,?,?,?,?)",
                       (post_id, review["id"], key, result, now()))
        db.execute("UPDATE posts SET status = 'published', updated = ? WHERE id = ?", (now(), post_id))
        link = url_for("post", post_id=post_id)
        notify([p["created_by"], *artists_of(p["client_id"])], f"\u201c{p['title']}\u201d was published", link)
        log_activity(f"published \u201c{p['title']}\u201d (simulated)", p["client_id"], link)
        db.commit()
        return redirect(url_for("post", post_id=post_id))

    # ---------- campaigns (staff) ----------

    @app.route("/campaigns", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def campaigns():
        db = get_db()
        cid = use_client()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if name:
                cur = db.execute("INSERT INTO campaigns (client_id, name, brief, starts, ends, created_by, created) "
                                 "VALUES (?,?,?,?,?,?,?)",
                                 (cid, name, request.form.get("brief", "").strip(),
                                  request.form.get("starts") or None, request.form.get("ends") or None,
                                  current_user()["id"], now()))
                log_activity(f"created the campaign \u201c{name}\u201d", cid,
                             url_for("campaign", campaign_id=cur.lastrowid))
                db.commit()
                return redirect(url_for("campaign", campaign_id=cur.lastrowid))
        rows = db.execute(
            """SELECT k.*, COUNT(p.id) AS n_posts,
                      COALESCE(SUM(p.status = 'published'), 0) AS n_published,
                      COALESCE(SUM(p.status = 'in_review'), 0) AS n_review
               FROM campaigns k LEFT JOIN posts p ON p.campaign_id = k.id
               WHERE k.client_id = ? GROUP BY k.id ORDER BY COALESCE(k.starts, k.created) DESC""",
            (cid,)).fetchall()
        return render_template("campaigns.html", campaigns=rows)

    @app.route("/campaign/<int:campaign_id>", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def campaign(campaign_id):
        db = get_db()
        k = db.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if k is None:
            abort(404)
        use_client(k["client_id"])
        if request.method == "POST":
            db.execute("UPDATE campaigns SET name = ?, brief = ?, starts = ?, ends = ? WHERE id = ?",
                       (request.form.get("name", "").strip() or k["name"], request.form.get("brief", "").strip(),
                        request.form.get("starts") or None, request.form.get("ends") or None, campaign_id))
            log_activity(f"edited the campaign \u201c{k['name']}\u201d", k["client_id"],
                         url_for("campaign", campaign_id=campaign_id))
            db.commit()
            flash("Campaign saved.")
            return redirect(url_for("campaign", campaign_id=campaign_id))
        posts_ = db.execute("SELECT * FROM posts WHERE campaign_id = ? ORDER BY publish_at IS NULL, publish_at",
                            (campaign_id,)).fetchall()
        return render_template("campaign.html", k=k, posts=posts_)

    # ---------- notifications (everyone) ----------

    @app.route("/notifications")
    @login_required()
    def notifications():
        rows = get_db().execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                                (current_user()["id"],)).fetchall()
        return render_template("notifications.html", rows=rows)

    @app.route("/notification/<int:nid>")
    @login_required()
    def open_notification(nid):
        db = get_db()
        n = db.execute("SELECT * FROM notifications WHERE id = ? AND user_id = ?",
                       (nid, current_user()["id"])).fetchone()
        if n is None:
            abort(404)
        db.execute("UPDATE notifications SET read = 1 WHERE id = ?", (nid,))
        db.commit()
        return redirect(request.script_root + n["link"] if n["link"].startswith("/") and not n["link"].startswith("//")
                        else url_for("home"))

    @app.route("/notifications/read", methods=["POST"])
    @login_required()
    def read_all():
        db = get_db()
        db.execute("UPDATE notifications SET read = 1 WHERE user_id = ?", (current_user()["id"],))
        db.commit()
        return redirect(url_for("notifications"))

    # ---------- activity log (managers) ----------

    @app.route("/activity")
    @login_required(roles=("manager",))
    def activity():
        db = get_db()
        sql = """SELECT a.*, u.name, c.name AS client_name FROM activity a LEFT JOIN users u ON u.id = a.user_id
                 LEFT JOIN clients c ON c.id = a.client_id"""
        params = []
        only = request.args.get("only", type=int)
        if only:
            sql += " WHERE a.client_id = ?"
            params.append(only)
        rows = db.execute(sql + " ORDER BY a.id DESC LIMIT 300", params).fetchall()
        clients = db.execute("SELECT id, name FROM clients ORDER BY name").fetchall()
        return render_template("activity.html", rows=rows, clients=clients, only=only)
