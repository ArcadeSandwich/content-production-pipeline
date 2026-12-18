"""Content pipeline web app: prototype 1.

Workflow: upload -> library -> draft -> send for review -> artist approves
-> publish (simulated) or save to phone.
"""
import functools
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (Flask, current_app, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import db as dbmod
from .db import get_db
from .media import probe, store_upload, stored_path
from .platforms import PLATFORMS, read_platform_form

OSLO = ZoneInfo("Europe/Oslo")
STATUS_LABEL = {
    "draft": "Draft", "in_review": "Waiting for approval",
    "changes_requested": "Changes requested", "approved": "Approved",
    "published": "Published",
}
ARTIST_VISIBLE = ("in_review", "changes_requested", "approved", "published")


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
    local = datetime.fromisoformat(value).replace(tzinfo=OSLO)
    return local.astimezone(timezone.utc).isoformat(timespec="seconds")


def utc_to_oslo_input(iso):
    if not iso:
        return ""
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime("%Y-%m-%dT%H:%M")


def create_app(instance_dir=None, require_login=True):
    """require_login=False is the prototype test mode: no sign-in screen, every visitor
    acts as the first manager and can switch user from the header. The sign-in code
    stays in place; start with --require-login to use it again."""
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
        SESSION_COOKIE_SAMESITE="Lax",
        REQUIRE_LOGIN=require_login,
    )
    dbmod.init_db(app.config["DATABASE"])
    seed_first_manager(app)
    app.teardown_appcontext(dbmod.close_db)
    app.jinja_env.globals.update(
        to_oslo=to_oslo, STATUS_LABEL=STATUS_LABEL, PLATFORMS=PLATFORMS, csrf_token=csrf_token)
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
        uid = session.get("uid")
        g.user = None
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
                return redirect(url_for("login", next=request.script_root + request.path))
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


def register_routes(app):

    @app.context_processor
    def sidebar():
        user = current_user()
        if not user or not is_staff(user):
            return {}
        clients = get_db().execute("SELECT id, name FROM clients ORDER BY name").fetchall()
        cid = g.get("client_id") or session.get("client")
        current = next((c for c in clients if c["id"] == cid), None)
        return {"side_clients": clients, "cur_client": current}

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            token = request.form.get("csrf") or request.headers.get("X-CSRF")
            if not token or token != session.get("csrf"):
                abort(400, "Form expired. Go back, reload the page and try again.")

    # ---------- sign-in ----------

    @app.route("/")
    @login_required()
    def home():
        if is_staff(current_user()):
            return redirect(url_for("library"))
        return redirect(url_for("posts"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not app.config["REQUIRE_LOGIN"]:
            return redirect(url_for("home"))
        if request.method == "POST":
            user = get_db().execute(
                "SELECT * FROM users WHERE email = ? AND active = 1",
                (request.form.get("email", "").strip().lower(),)).fetchone()
            if user and check_password_hash(user["pw_hash"], request.form.get("password", "")):
                session.clear()
                session["uid"] = user["id"]
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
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
        session.clear()
        return redirect(url_for("login"))

    @app.route("/invite/<token>", methods=["GET", "POST"])
    def accept_invite(token):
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
            if action == "client":
                name = request.form.get("name", "").strip()
                if name:
                    try:
                        db.execute("INSERT INTO clients (name, created) VALUES (?, ?)", (name, now()))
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

    @app.route("/library/upload", methods=["POST"])
    @login_required(roles=STAFF)
    def upload_asset():
        db = get_db()
        files = [f for f in request.files.getlist("file") if f and f.filename]
        client_id = request.form.get("client_id", type=int)
        fallback = request.form.get("fallback", "horizontal")
        if not files or not client_id:
            flash("Choose a video file.")
            return redirect(url_for("library"))
        landed = {"horizontal": 0, "vertical": 0}
        unknown = []
        for f in files:
            sha, size, path = store_upload(f, app.config["MEDIA_DIR"])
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
                f = request.files.get("file")
                if f and f.filename:
                    sha, size, path = store_upload(f, app.config["MEDIA_DIR"])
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
            elif action == "details":
                db.execute("UPDATE assets SET title = ?, tags = ? WHERE id = ?",
                           (request.form.get("title", a["title"]).strip() or a["title"],
                            request.form.get("tags", "").strip(), asset_id))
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

    @app.route("/media/<int:version_id>")
    @login_required()
    def media(version_id):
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
        path = stored_path(app.config["MEDIA_DIR"], v["sha256"], v["filename"])
        return send_file(path, as_attachment=request.args.get("download") == "1",
                         download_name=v["filename"], conditional=True)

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
        rows = db.execute(sql, params).fetchall()
        platform = request.args.get("platform")
        if platform:
            rows = [r for r in rows if platform in json.loads(r["platforms"])]
        scheduled = sorted([r for r in rows if r["publish_at"]], key=lambda r: r["publish_at"])
        unscheduled = sorted([r for r in rows if not r["publish_at"]], key=lambda r: r["updated"], reverse=True)
        return render_template("posts.html", scheduled=scheduled, unscheduled=unscheduled,
                               args=request.args)

    def save_post_form(post=None):
        db = get_db()
        version_id = request.form.get("version_id", type=int)
        v = version_row(version_id) if version_id else None
        client_id = v["client_id"] if v else (post["client_id"] if post else request.form.get("client_id", type=int))
        values = (request.form.get("title", "").strip() or "Untitled post",
                  request.form.get("caption", "").strip(),
                  version_id,
                  json.dumps(read_platform_form(request.form)),
                  oslo_input_to_utc(request.form.get("publish_at")))
        if post is None:
            cur = db.execute(
                """INSERT INTO posts (client_id, title, caption, version_id, platforms, publish_at,
                                      created_by, created, updated) VALUES (?,?,?,?,?,?,?,?,?)""",
                (client_id, *values, current_user()["id"], now(), now()))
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
                                status=?, updated=? WHERE id=?""",
            (*values, status, now(), post["id"]))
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

    @app.route("/post/new", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def new_post():
        if request.method == "POST":
            if not request.form.get("version_id", type=int):
                flash("Choose a video for the post.")
            else:
                return redirect(url_for("post", post_id=save_post_form()))
        pre = request.args.get("version", type=int)
        pre_row = version_row(pre) if pre else None
        cid = use_client(pre_row["client_id"] if pre_row else None)
        return render_template("post_form.html", post=None, chosen={}, versions=version_choices(cid),
                               preselect=pre, publish_input="")

    @app.route("/post/<int:post_id>/edit", methods=["GET", "POST"])
    @login_required(roles=STAFF)
    def edit_post(post_id):
        p = load_post(post_id)
        use_client(p["client_id"])
        if p["status"] == "published":
            flash("Published posts can't be edited.")
            return redirect(url_for("post", post_id=post_id))
        if request.method == "POST":
            save_post_form(p)
            return redirect(url_for("post", post_id=post_id))
        return render_template("post_form.html", post=p, chosen=json.loads(p["platforms"]),
                               versions=version_choices(p["client_id"]), preselect=p["version_id"],
                               publish_input=utc_to_oslo_input(p["publish_at"]))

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
        return render_template("post_view.html", p=p, shown=shown, v=v, review=review, reviews=reviews,
                               decisions=decisions, comments=comments, log=log, client=client)

    @app.route("/post/<int:post_id>/send", methods=["POST"])
    @login_required(roles=STAFF)
    def send_for_review(post_id):
        p = load_post(post_id)
        if p["status"] not in ("draft", "changes_requested"):
            flash("Only drafts can be sent for review.")
            return redirect(url_for("post", post_id=post_id))
        v = version_row(p["version_id"])
        snapshot = {"title": p["title"], "caption": p["caption"], "version_id": p["version_id"],
                    "version_number": v["number"], "asset_title": v["asset_title"],
                    "platforms": json.loads(p["platforms"]), "publish_at": p["publish_at"]}
        db = get_db()
        db.execute("UPDATE reviews SET outdated = 1 WHERE post_id = ?", (post_id,))
        cur = db.execute("INSERT INTO reviews (post_id, snapshot, sent_by, sent) VALUES (?,?,?,?)",
                         (post_id, json.dumps(snapshot), current_user()["id"], now()))
        db.execute("UPDATE posts SET status = 'in_review', updated = ? WHERE id = ?", (now(), post_id))
        db.commit()
        flash("Sent for review. Send this link to the artist: "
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
        db.commit()
        return redirect(url_for("post", post_id=post_id))

    @app.route("/post/<int:post_id>/comment", methods=["POST"])
    @login_required()
    def comment(post_id):
        load_post(post_id)
        body = request.form.get("body", "").strip()
        if body:
            internal = 1 if (is_staff(current_user()) and request.form.get("internal") == "on") else 0
            review = current_review(post_id)
            db = get_db()
            db.execute("INSERT INTO comments (post_id, review_id, user_id, body, internal, created) "
                       "VALUES (?,?,?,?,?,?)",
                       (post_id, review["id"] if review else None, current_user()["id"], body, internal, now()))
            db.commit()
        return redirect(url_for("post", post_id=post_id) + "#comments")

    @app.route("/post/<int:post_id>/publish", methods=["POST"])
    @login_required(roles=("manager",))
    def publish(post_id):
        p = load_post(post_id)
        review = current_review(post_id)
        approved = review and get_db().execute(
            "SELECT 1 FROM decisions WHERE review_id = ? AND decision = 'approved'", (review["id"],)).fetchone()
        if p["status"] != "approved" or not approved:
            flash("Only an approved, unchanged post can be published.")
            return redirect(url_for("post", post_id=post_id))
        snapshot = json.loads(review["snapshot"])
        db = get_db()
        for key in snapshot["platforms"]:
            spec = PLATFORMS[key]
            result = ("Simulated: the platform connection is not built yet. Nothing was posted."
                      if spec["route"] == "api" else
                      "Via phone: the client saves the file and posts it themselves.")
            db.execute("INSERT INTO publish_log (post_id, review_id, platform, result, created) VALUES (?,?,?,?,?)",
                       (post_id, review["id"], key, result, now()))
        db.execute("UPDATE posts SET status = 'published', updated = ? WHERE id = ?", (now(), post_id))
        db.commit()
        return redirect(url_for("post", post_id=post_id))
