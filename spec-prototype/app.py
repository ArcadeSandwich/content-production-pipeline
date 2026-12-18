"""Artist Content Workspace: P0 prototype (first sprint path).

manager uploads a clip -> drafts a post -> sends it to the artist -> gets a change request
-> submits version 2 -> receives approval -> downloads the publishing packet.

Run:  python spec-prototype/app.py   (http://127.0.0.1:8090)
"""
import difflib
import functools
import hashlib
import json
import mimetypes
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

HERE = Path(__file__).resolve().parent
OSLO = ZoneInfo("Europe/Oslo")
MEDIA_LINK_SECONDS = 300          # temporary media links expire after 5 minutes
FFMPEG_DIR = os.environ.get(
    "FFMPEG_DIR", r"E:\oak-world-tts-test\ffmpeg\ffmpeg-9.0.2-essentials_build\bin")


def ff_tool(name):
    """ffmpeg/ffprobe: FFMPEG_DIR first, then whatever is on PATH. None if neither has it."""
    for cand in (Path(FFMPEG_DIR) / f"{name}.exe", Path(FFMPEG_DIR) / name):
        if cand.exists():
            return cand
    found = shutil.which(name)
    return Path(found) if found else None

CHANNELS = ["Instagram", "TikTok", "YouTube", "Facebook", "X", "LinkedIn", "Snapchat", "Other"]
EDITORIAL = {"draft": "Draft", "in_review": "In review", "changes_requested": "Changes requested",
             "approved": "Approved"}
DELIVERY = {"not_scheduled": "Not scheduled", "handoff_scheduled": "Handoff scheduled",
            "awaiting_confirmation": "Awaiting confirmation", "published": "Published",
            "failed": "Failed"}
CLEARANCE = {"unreviewed": "Unreviewed", "cleared": "Cleared", "do_not_use": "Do not use"}
# Client-visible fields: changing any of these after review needs a new version and fresh approval.
CLIENT_FIELDS = ("channel", "account", "caption", "media", "cover", "publish_notes", "release_window")


# ---------------------------------------------------------------- time helpers

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def oslo(iso, fmt="%a %d %b %Y %H:%M"):
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime(fmt) if iso else ""


def from_oslo_input(value):
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=OSLO).astimezone(timezone.utc).isoformat(timespec="seconds")


def to_oslo_input(iso):
    return datetime.fromisoformat(iso).astimezone(OSLO).strftime("%Y-%m-%dT%H:%M") if iso else ""


# ---------------------------------------------------------------- app + db

def create_app(instance_dir=None, auto_login=False):
    app = Flask(__name__, template_folder=str(HERE / "templates"), static_folder=str(HERE / "static"))
    inst = Path(instance_dir or HERE / "instance").resolve()   # absolute: send_file resolves relative paths oddly
    (inst / "files").mkdir(parents=True, exist_ok=True)
    (inst / "thumbs").mkdir(exist_ok=True)
    key = inst / "secret_key"
    if not key.exists():
        key.write_text(secrets.token_hex(32))
    app.config.update(SECRET_KEY=key.read_text().strip(), DB=str(inst / "app.db"), INST=str(inst),
                      MAX_CONTENT_LENGTH=4 * 1024 ** 3, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", AUTO_LOGIN=auto_login)
    con = sqlite3.connect(app.config["DB"])
    con.executescript((HERE / "schema.sql").read_text())
    seed(con, inst)
    con.close()
    @app.teardown_appcontext
    def close_db(_exc):
        con = g.pop("db", None)
        if con is not None:
            con.close()
    app.jinja_env.globals.update(oslo=oslo, EDITORIAL=EDITORIAL, DELIVERY=DELIVERY, CLEARANCE=CLEARANCE,
                                 CHANNELS=CHANNELS, csrf=csrf_token, to_oslo_input=to_oslo_input,
                                 media_url=media_url, loads=json.loads)
    app.jinja_env.filters["reject_view"] = lambda d: {k: v for k, v in d.items() if k != "view"}
    routes(app)
    return app


def seed(con, inst):
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return
    pw = secrets.token_urlsafe(12)
    t = now()
    con.execute("INSERT INTO users (email, name, pw_hash, created) VALUES (?,?,?,?)",
                ("manager@local", "Manager", generate_password_hash(pw), t))
    for artist in ("Artist A", "Artist B"):
        ws = con.execute("INSERT INTO workspaces (artist_name, created) VALUES (?,?)", (artist, t)).lastrowid
        con.execute("INSERT INTO memberships (workspace_id, user_id, role, can_approve, created) "
                    "VALUES (?,1,'manager',0,?)", (ws, t))
    con.commit()
    (inst / "first-login.txt").write_text(
        f"Local prototype first login (manager in both test workspaces)\nEmail: manager@local\nPassword: {pw}\n")


def db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app_config("DB"))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def current_app_config(key):
    from flask import current_app
    return current_app.config[key]


def q1(sql, *args):
    return db().execute(sql, args).fetchone()


def qa(sql, *args):
    return db().execute(sql, args).fetchall()


def audit(ws_id, kind, post_id=None, version_id=None, detail=""):
    db().execute("INSERT INTO audit_events (workspace_id, user_id, kind, post_id, version_id, detail, created) "
                 "VALUES (?,?,?,?,?,?,?)", (ws_id, session.get("uid"), kind, post_id, version_id, detail, now()))


def bare(link):
    """Saved links leave out the page the app sits under (/prototype3), so they work anywhere."""
    root = request.script_root
    return link[len(root):] if link and root and link.startswith(root + "/") else link


def notify(ws_id, user_ids, kind, text, link, key):
    """One notification per user per event; repeats of the same event are dropped."""
    for uid in set(user_ids):
        db().execute("INSERT OR IGNORE INTO notifications (workspace_id, user_id, kind, text, link, dedupe_key, "
                     "created) VALUES (?,?,?,?,?,?,?)", (ws_id, uid, kind, text, bare(link), f"{key}:{uid}", now()))


# ---------------------------------------------------------------- access control

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def user():
    if "user" not in g:
        g.user = q1("SELECT * FROM users WHERE id = ?", session.get("uid")) if session.get("uid") else None
    return g.user


def member_of(ws_id, uid=None):
    return q1("SELECT m.*, w.artist_name FROM memberships m JOIN workspaces w ON w.id = m.workspace_id "
              "WHERE m.workspace_id = ? AND m.user_id = ? AND m.revoked = 0", ws_id, uid or session.get("uid"))


def ws_route(roles=None):
    """Every workspace page checks a live, unrevoked membership on the server.
    No membership -> 404, so another artist's links reveal nothing."""
    def deco(view):
        @functools.wraps(view)
        def wrapped(ws_id, *a, **kw):
            if not user():
                return redirect(url_for("login", next=request.script_root + request.full_path.rstrip("?")))
            m = member_of(ws_id)
            if m is None or (roles and m["role"] not in roles):
                abort(404)
            g.m = m
            return view(ws_id, *a, **kw)
        return wrapped
    return deco


STAFF = ("manager", "editor")


def get_post(ws_id, post_id):
    p = q1("SELECT * FROM posts WHERE id = ? AND workspace_id = ?", post_id, ws_id)
    if p is None:
        abort(404)
    return p


def get_version(ws_id, version_id):
    v = q1("SELECT pv.*, p.workspace_id FROM post_versions pv JOIN posts p ON p.id = pv.post_id "
           "WHERE pv.id = ? AND p.workspace_id = ?", version_id, ws_id)
    if v is None:
        abort(404)
    return v


# ---------------------------------------------------------------- media files

def media_url(ws_id, av_id, kind="file", download=False):
    """A short-lived signed link, bound to user and workspace. Re-checked on every request."""
    s = URLSafeTimedSerializer(current_app_config("SECRET_KEY"), salt="media")
    tok = s.dumps({"w": ws_id, "a": av_id, "u": session.get("uid"), "k": kind})
    return url_for("media", token=tok, dl=1 if download else None)


def client_may_see(ws_id, av_id):
    """Clients only see files that are part of a version shared with them."""
    for row in qa("SELECT pv.content FROM post_versions pv JOIN posts p ON p.id = pv.post_id "
                  "WHERE p.workspace_id = ? AND pv.sent = 1", ws_id):
        c = json.loads(row["content"])
        if av_id in c["media"] or av_id == c.get("cover"):
            return True
    return False


def store_file(fs, inst):
    digest, size = hashlib.sha256(), 0
    fd, tmp = tempfile.mkstemp(dir=Path(inst) / "files", suffix=".part")
    with os.fdopen(fd, "wb") as out:
        while chunk := fs.stream.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
            size += len(chunk)
    sha = digest.hexdigest()
    final = Path(inst) / "files" / sha
    if final.exists():
        os.remove(tmp)            # identical file already stored: never overwrite
    else:
        os.replace(tmp, final)
    return sha, size, final


def probe(path):
    exe = ff_tool("ffprobe")
    if not exe:
        return {}
    try:
        out = subprocess.run([str(exe), "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=width,height:format=duration", "-of", "json", str(path)],
                             capture_output=True, text=True, timeout=60, check=True).stdout
        d = json.loads(out)
        s = d["streams"][0]
        dur = d.get("format", {}).get("duration")
        return {"width": int(s["width"]), "height": int(s["height"]),
                "duration": float(dur) if dur not in (None, "N/A") else None}
    except Exception:
        return {}


def make_thumb(path, dest, is_video):
    exe = ff_tool("ffmpeg")
    if not exe:
        return False
    cmd = [str(exe), "-v", "error", "-y"] + (["-ss", "1"] if is_video else []) + [
        "-i", str(path), "-frames:v", "1", "-vf", "scale=360:-2", str(dest)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60, check=True)
        if not dest.exists() and is_video:  # clip shorter than 1 s
            subprocess.run([str(exe), "-v", "error", "-y", "-i", str(path), "-frames:v", "1",
                            "-vf", "scale=360:-2", str(dest)], capture_output=True, timeout=60, check=True)
        return dest.exists()
    except Exception:
        return False


def av_info(av_id):
    return q1("SELECT av.*, a.title, a.clearance, a.embargo_until, a.workspace_id, a.archived, a.id AS asset_id "
              "FROM asset_versions av JOIN assets a ON a.id = av.asset_id WHERE av.id = ?", av_id)


# ---------------------------------------------------------------- post logic

def draft_content(p):
    return {"channel": p["channel"], "account": p["draft_account"], "caption": p["draft_caption"],
            "media": json.loads(p["draft_media"]), "cover": p["draft_cover"],
            "publish_notes": p["draft_publish_notes"], "release_window": p["draft_release_window"]}


def latest_version(post_id):
    return q1("SELECT * FROM post_versions WHERE post_id = ? ORDER BY number DESC LIMIT 1", post_id)


def latest_sent(post_id):
    return q1("SELECT * FROM post_versions WHERE post_id = ? AND sent = 1 ORDER BY number DESC LIMIT 1", post_id)


def decision_for(version_id):
    return q1("SELECT ap.*, u.name FROM approvals ap JOIN users u ON u.id = ap.user_id "
              "WHERE version_id = ? ORDER BY ap.id DESC LIMIT 1", version_id)


def approved_version(p):
    """The version that is approved AND still current. None if the post changed since."""
    lv = latest_version(p["id"])
    if not lv or p["editorial_status"] != "approved":
        return None
    d = decision_for(lv["id"])
    if not d or d["decision"] != "approved":
        return None
    return lv


def last_approved_any(post_id):
    return q1("SELECT pv.* FROM post_versions pv JOIN approvals ap ON ap.version_id = pv.id "
              "WHERE pv.post_id = ? AND ap.decision = 'approved' ORDER BY pv.number DESC LIMIT 1", post_id)


def new_version(p, content, sent):
    lv = latest_version(p["id"])
    if lv and not lv["sent"]:
        # Nobody outside the team has seen this version yet: update it instead of piling up versions.
        db().execute("UPDATE post_versions SET content = ?, sent = ?, created_by = ?, created = ? WHERE id = ?",
                     (json.dumps(content), sent, session["uid"], now(), lv["id"]))
        return lv["id"]
    n = (lv["number"] + 1) if lv else 1
    vid = db().execute("INSERT INTO post_versions (post_id, number, content, sent, created_by, created) "
                       "VALUES (?,?,?,?,?,?)", (p["id"], n, json.dumps(content), sent, session["uid"], now())).lastrowid
    audit(p["workspace_id"], "version_created", p["id"], vid, f"Version {n}")
    return vid


def handoff_blockers(p, content):
    """Everything that must be true before a handoff (packet) can be made available."""
    problems = []
    if not approved_version(p) or draft_content(p) != content:
        problems.append("The current content is not the approved version.")
    if not content["account"]:
        problems.append("No target account is set.")
    when = p["planned_publish"] or now()
    for av_id in content["media"] + ([content["cover"]] if content["cover"] else []):
        a = av_info(av_id)
        if a is None or a["workspace_id"] != p["workspace_id"]:
            problems.append("A selected file does not belong to this workspace.")
            continue
        if a["clearance"] != "cleared":
            problems.append(f"Asset '{a['title']}' is {CLEARANCE[a['clearance']]}, not Cleared.")
        if a["embargo_until"] and a["embargo_until"] > when:
            problems.append(f"Asset '{a['title']}' is under embargo until {oslo(a['embargo_until'])}.")
    if not content["media"]:
        problems.append("No media is selected.")
    return problems


def people(ws_id, role=None, approvers=False):
    sql = "SELECT user_id FROM memberships WHERE workspace_id = ? AND revoked = 0"
    args = [ws_id]
    if role:
        sql += " AND role = ?"
        args.append(role)
    if approvers:
        sql += " AND can_approve = 1"
    return [r["user_id"] for r in db().execute(sql, args)]


def media_diff(a, b):
    """Human-readable media differences between two version contents."""
    out = []
    for av in b["media"]:
        if av not in a["media"]:
            i = av_info(av)
            out.append(f"Added: {i['title']} (file v{i['number']})" if i else "Added a file")
    for av in a["media"]:
        if av not in b["media"]:
            i = av_info(av)
            out.append(f"Removed: {i['title']} (file v{i['number']})" if i else "Removed a file")
    if [m for m in a["media"] if m in b["media"]] != [m for m in b["media"] if m in a["media"]]:
        out.append("Media order changed")
    if a.get("cover") != b.get("cover"):
        out.append("Cover changed")
    for f, label in (("account", "Account"), ("channel", "Channel"), ("release_window", "Release window"),
                     ("publish_notes", "Publishing notes")):
        if a.get(f) != b.get(f):
            out.append(f"{label}: '{a.get(f) or '—'}' → '{b.get(f) or '—'}'")
    return out


def text_diff_html(a, b):
    from markupsafe import escape
    sm = difflib.SequenceMatcher(None, a.split(" "), b.split(" "))
    parts = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        old, new = " ".join(a.split(" ")[i1:i2]), " ".join(b.split(" ")[j1:j2])
        if op == "equal":
            parts.append(str(escape(old)))
        if op in ("delete", "replace"):
            parts.append(f"<del>{escape(old)}</del>")
        if op in ("insert", "replace"):
            parts.append(f"<ins>{escape(new)}</ins>")
    return " ".join(parts)


# ---------------------------------------------------------------- routes

def routes(app):

    @app.before_request
    def auto_sign_in():
        # Prototyping only: no sign-in screen. Everyone is signed in as the first manager and can
        # switch to another test user from the header. Turn off with --require-login.
        if app.config["AUTO_LOGIN"] and not session.get("uid"):
            m = q1("SELECT user_id FROM memberships WHERE role = 'manager' AND revoked = 0 ORDER BY user_id")
            if m:
                session["uid"] = m["user_id"]

    @app.route("/switch-user", methods=["POST"])
    def switch_user():
        if not app.config["AUTO_LOGIN"]:
            abort(404)
        u = q1("SELECT id FROM users WHERE id = ?", request.form.get("uid", type=int))
        if u:
            csrf = session.get("csrf")
            session.clear()
            session["uid"], session["csrf"] = u["id"], csrf
        return redirect(url_for("home"))

    @app.context_processor
    def test_users():
        if not app.config["AUTO_LOGIN"]:
            return {"auto_login": False}
        return {"auto_login": True, "all_users": qa("SELECT id, name, email FROM users ORDER BY id")}

    @app.before_request
    def csrf_check():
        if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
            abort(400, "The form expired. Reload the page and try again.")

    @app.route("/media/<token>")
    def media(token):
        s = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="media")
        try:
            d = s.loads(token, max_age=MEDIA_LINK_SECONDS)
        except SignatureExpired:
            abort(410, "This media link has expired. Reload the page for a fresh one.")
        except BadSignature:
            abort(404)
        if d["u"] != session.get("uid"):
            abort(404)
        m = member_of(d["w"])                      # membership re-checked on every file request
        a = av_info(d["a"])
        if m is None or a is None or a["workspace_id"] != d["w"]:
            abort(404)
        if m["role"] == "client" and not client_may_see(d["w"], d["a"]):
            abort(404)
        if d["k"] == "thumb":
            path = Path(app.config["INST"]) / "thumbs" / f"{d['a']}.jpg"
            return send_file(path, mimetype="image/jpeg", max_age=0) if path.exists() else abort(404)
        return send_file(Path(app.config["INST"]) / "files" / a["sha256"], mimetype=a["mime"],
                         as_attachment=bool(request.args.get("dl")), download_name=a["filename"],
                         conditional=True, max_age=0)

    # ----- sign-in

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if app.config["AUTO_LOGIN"]:
            return redirect(url_for("home"))
        if request.method == "POST":
            u = q1("SELECT * FROM users WHERE email = ?", request.form.get("email", "").strip().lower())
            if u and check_password_hash(u["pw_hash"], request.form.get("password", "")):
                session.clear()
                session["uid"] = u["id"]
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
            flash("Wrong email or password.")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/")
    def home():
        if not user():
            return redirect(url_for("login"))
        rows = qa("SELECT m.*, w.artist_name FROM memberships m JOIN workspaces w ON w.id = m.workspace_id "
                  "WHERE m.user_id = ? AND m.revoked = 0 ORDER BY w.artist_name", user()["id"])
        if len(rows) == 1:
            return redirect(url_for("ws_home", ws_id=rows[0]["workspace_id"]))
        return render_template("home.html", rows=rows)

    @app.route("/invite/<token>", methods=["GET", "POST"])
    def accept_invite(token):
        inv = q1("SELECT i.*, w.artist_name FROM invites i JOIN workspaces w ON w.id = i.workspace_id "
                 "WHERE token = ? AND used = 0", token)
        if inv is None:
            return render_template("message.html", title="Invite not valid",
                                   text="This invite was already used or withdrawn.")
        existing = q1("SELECT * FROM users WHERE email = ?", inv["email"])
        if request.method == "POST":
            pw = request.form.get("password", "")
            if existing:
                if not check_password_hash(existing["pw_hash"], pw):
                    flash("Wrong password for this email.")
                    return render_template("invite.html", inv=inv, existing=existing)
                uid = existing["id"]
            else:
                name = request.form.get("name", "").strip()
                if not name or len(pw) < 10:
                    flash("Enter your name and a password of at least 10 characters.")
                    return render_template("invite.html", inv=inv, existing=existing)
                uid = db().execute("INSERT INTO users (email, name, pw_hash, created) VALUES (?,?,?,?)",
                                   (inv["email"], name, generate_password_hash(pw), now())).lastrowid
            db().execute("INSERT INTO memberships (workspace_id, user_id, role, can_approve, created) "
                         "VALUES (?,?,?,?,?) ON CONFLICT (workspace_id, user_id) DO UPDATE SET "
                         "role = excluded.role, can_approve = excluded.can_approve, revoked = 0",
                         (inv["workspace_id"], uid, inv["role"], inv["can_approve"], now()))
            db().execute("UPDATE invites SET used = 1 WHERE token = ?", (token,))
            session.clear()
            session["uid"] = uid
            audit(inv["workspace_id"], "invite_accepted", detail=inv["email"])
            db().commit()
            return redirect(url_for("ws_home", ws_id=inv["workspace_id"]))
        return render_template("invite.html", inv=inv, existing=existing)

    # ----- workspace home

    @app.route("/w/<int:ws_id>/")
    @ws_route()
    def ws_home(ws_id):
        uid = user()["id"]
        if g.m["role"] == "client":
            waiting = qa("SELECT * FROM posts WHERE workspace_id = ? AND editorial_status = 'in_review' "
                         "ORDER BY review_deadline IS NULL, review_deadline", ws_id)
            done = qa("SELECT * FROM posts WHERE workspace_id = ? AND id IN (SELECT post_id FROM post_versions "
                      "WHERE sent = 1) AND editorial_status != 'in_review' ORDER BY updated DESC LIMIT 20", ws_id)
            return render_template("client_home.html", waiting=waiting, done=done)
        tasks = qa("SELECT t.*, p.title AS post_title, c.title AS camp_title FROM tasks t "
                   "LEFT JOIN posts p ON p.id = t.post_id LEFT JOIN campaigns c ON c.id = t.campaign_id "
                   "WHERE t.workspace_id = ? AND t.assignee_id = ? AND t.done = 0 ORDER BY t.due IS NULL, t.due",
                   ws_id, uid)
        waiting = qa("SELECT * FROM posts WHERE workspace_id = ? AND editorial_status = 'in_review'", ws_id)
        ready = qa("SELECT * FROM posts WHERE workspace_id = ? AND delivery_status IN "
                   "('handoff_scheduled','awaiting_confirmation')", ws_id)
        return render_template("ws_home.html", tasks=tasks, waiting=waiting, ready=ready)

    @app.route("/w/<int:ws_id>/notifications", methods=["GET", "POST"])
    @ws_route()
    def notifications(ws_id):
        if request.method == "POST":
            db().execute("UPDATE notifications SET read = 1 WHERE user_id = ? AND workspace_id = ?",
                         (user()["id"], ws_id))
            db().commit()
            return redirect(url_for("notifications", ws_id=ws_id))
        rows = qa("SELECT * FROM notifications WHERE user_id = ? AND workspace_id = ? ORDER BY id DESC LIMIT 100",
                  user()["id"], ws_id)
        return render_template("notifications.html", rows=rows)

    @app.context_processor
    def unread():
        ws_id = (request.view_args or {}).get("ws_id")
        if ws_id and user():
            n = q1("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND workspace_id = ? AND read = 0",
                   user()["id"], ws_id)
            return {"unread": n["n"], "ws_id": ws_id}
        return {"unread": 0, "ws_id": ws_id}

    # ----- team (managers)

    @app.route("/w/<int:ws_id>/team", methods=["GET", "POST"])
    @ws_route(roles=("manager",))
    def team(ws_id):
        if request.method == "POST":
            act = request.form.get("action")
            if act == "invite":
                email = request.form.get("email", "").strip().lower()
                role = request.form.get("role")
                if "@" not in email or role not in ("manager", "editor", "client"):
                    flash("Enter an email and a role.")
                else:
                    can = 1 if request.form.get("can_approve") == "on" and role in ("manager", "client") else 0
                    tok = secrets.token_urlsafe(24)
                    db().execute("INSERT INTO invites (token, workspace_id, role, can_approve, email, created_by, "
                                 "created) VALUES (?,?,?,?,?,?,?)", (tok, ws_id, role, can, email, user()["id"], now()))
                    audit(ws_id, "invite_created", detail=f"{email} as {role}{' (approver)' if can else ''}")
            elif act in ("revoke", "approver_on", "approver_off"):
                mid = request.form.get("membership_id", type=int)
                m = q1("SELECT * FROM memberships WHERE id = ? AND workspace_id = ?", mid, ws_id)
                if m and m["user_id"] != user()["id"]:
                    if act == "revoke":
                        db().execute("UPDATE memberships SET revoked = 1 WHERE id = ?", (mid,))
                        audit(ws_id, "membership_revoked", detail=f"user {m['user_id']}")
                    elif m["role"] in ("manager", "client"):
                        db().execute("UPDATE memberships SET can_approve = ? WHERE id = ?",
                                     (1 if act == "approver_on" else 0, mid))
                        audit(ws_id, "approver_changed", detail=f"user {m['user_id']} -> {act}")
                elif m and act != "revoke" and m["role"] == "manager":
                    # Managers may grant themselves approval, but it is recorded explicitly.
                    db().execute("UPDATE memberships SET can_approve = ? WHERE id = ?",
                                 (1 if act == "approver_on" else 0, mid))
                    audit(ws_id, "approver_changed", detail=f"self -> {act}")
            db().commit()
            return redirect(url_for("team", ws_id=ws_id))
        members = qa("SELECT m.*, u.name, u.email FROM memberships m JOIN users u ON u.id = m.user_id "
                     "WHERE m.workspace_id = ? ORDER BY m.revoked, m.role, u.name", ws_id)
        invites = qa("SELECT * FROM invites WHERE workspace_id = ? AND used = 0 ORDER BY created DESC", ws_id)
        return render_template("team.html", members=members, invites=invites)

    # ----- library

    @app.route("/w/<int:ws_id>/library")
    @ws_route(roles=STAFF)
    def library(ws_id):
        sql = ("SELECT a.*, av.id AS av_id, av.number, av.filename, av.width, av.height, av.duration, av.mime, "
               "av.has_thumb, av.created AS av_created, u.name AS uploader FROM assets a "
               "JOIN asset_versions av ON av.asset_id = a.id AND av.number = "
               "(SELECT MAX(number) FROM asset_versions WHERE asset_id = a.id) "
               "JOIN users u ON u.id = av.uploaded_by WHERE a.workspace_id = ?")
        args = [ws_id]
        if not request.args.get("archived"):
            sql += " AND a.archived = 0"
        if request.args.get("q"):
            sql += " AND (a.title LIKE ? OR a.tags LIKE ? OR a.credit LIKE ?)"
            args += [f"%{request.args['q']}%"] * 3
        if request.args.get("clearance"):
            sql += " AND a.clearance = ?"
            args.append(request.args["clearance"])
        if request.args.get("campaign"):
            sql += " AND a.campaign_id = ?"
            args.append(request.args.get("campaign", type=int) or 0)
        rows = qa(sql + " ORDER BY av.created DESC", *args)
        camps = qa("SELECT id, title FROM campaigns WHERE workspace_id = ?", ws_id)
        return render_template("library.html", rows=rows, camps=camps, args=request.args)

    @app.route("/w/<int:ws_id>/library/upload", methods=["POST"])
    @ws_route(roles=STAFF)
    def upload(ws_id):
        """Accepts one file. Called by the upload page with progress and retry (JSON reply)."""
        f = request.files.get("file")
        if not f or not f.filename:
            return jsonify(ok=False, error="No file received."), 400
        mime = f.mimetype or mimetypes.guess_type(f.filename)[0] or "application/octet-stream"
        if not (mime.startswith("video/") or mime.startswith("image/")):
            return jsonify(ok=False, error="Only images and videos can be uploaded."), 400
        sha, size, path = store_file(f, app.config["INST"])
        info = probe(path)
        asset_id = request.form.get("asset_id", type=int)
        if asset_id:   # new version of an existing asset
            a = q1("SELECT * FROM assets WHERE id = ? AND workspace_id = ?", asset_id, ws_id)
            if a is None:
                return jsonify(ok=False, error="Asset not found."), 404
            n = q1("SELECT MAX(number) AS n FROM asset_versions WHERE asset_id = ?", asset_id)["n"] + 1
        else:
            camp = request.form.get("campaign_id", type=int)
            if camp and not q1("SELECT 1 FROM campaigns WHERE id = ? AND workspace_id = ?", camp, ws_id):
                camp = None
            asset_id = db().execute(
                "INSERT INTO assets (workspace_id, title, tags, campaign_id, credit, created_by, created) "
                "VALUES (?,?,?,?,?,?,?)",
                (ws_id, request.form.get("title", "").strip() or Path(f.filename).stem,
                 request.form.get("tags", "").strip(), camp, request.form.get("credit", "").strip(),
                 user()["id"], now())).lastrowid
            n = 1
        av_id = db().execute(
            "INSERT INTO asset_versions (asset_id, number, sha256, filename, mime, size, width, height, duration, "
            "uploaded_by, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (asset_id, n, sha, f.filename, mime, size, info.get("width"), info.get("height"),
             info.get("duration"), user()["id"], now())).lastrowid
        if make_thumb(path, Path(app.config["INST"]) / "thumbs" / f"{av_id}.jpg", mime.startswith("video/")):
            db().execute("UPDATE asset_versions SET has_thumb = 1 WHERE id = ?", (av_id,))
        audit(ws_id, "asset_uploaded", detail=f"asset {asset_id} file v{n}")
        db().commit()
        return jsonify(ok=True, url=url_for("asset", ws_id=ws_id, asset_id=asset_id))

    @app.route("/w/<int:ws_id>/asset/<int:asset_id>", methods=["GET", "POST"])
    @ws_route(roles=STAFF)
    def asset(ws_id, asset_id):
        a = q1("SELECT * FROM assets WHERE id = ? AND workspace_id = ?", asset_id, ws_id)
        if a is None:
            abort(404)
        if request.method == "POST":
            act = request.form.get("action")
            if act == "details":
                camp = request.form.get("campaign_id", type=int)
                db().execute("UPDATE assets SET title=?, tags=?, credit=?, usage_notes=?, campaign_id=?, "
                             "embargo_until=? WHERE id=?",
                             (request.form.get("title", "").strip() or a["title"], request.form.get("tags", ""),
                              request.form.get("credit", ""), request.form.get("usage_notes", ""),
                              camp if camp and q1("SELECT 1 FROM campaigns WHERE id=? AND workspace_id=?", camp, ws_id) else None,
                              from_oslo_input(request.form.get("embargo_until")), asset_id))
                audit(ws_id, "asset_edited", detail=f"asset {asset_id}")
            elif act == "clearance" and g.m["role"] == "manager":
                c = request.form.get("clearance")
                if c in CLEARANCE:
                    db().execute("UPDATE assets SET clearance = ? WHERE id = ?", (c, asset_id))
                    audit(ws_id, "asset_clearance", detail=f"asset {asset_id} -> {c}")
            elif act in ("archive", "unarchive"):
                db().execute("UPDATE assets SET archived = ? WHERE id = ?", (1 if act == "archive" else 0, asset_id))
                audit(ws_id, f"asset_{act}d", detail=f"asset {asset_id}")
            db().commit()
            return redirect(url_for("asset", ws_id=ws_id, asset_id=asset_id))
        versions = qa("SELECT av.*, u.name AS uploader FROM asset_versions av JOIN users u ON u.id = av.uploaded_by "
                      "WHERE asset_id = ? ORDER BY number DESC", asset_id)
        used = []
        for p in qa("SELECT * FROM posts WHERE workspace_id = ?", ws_id):
            ids = {v["id"] for v in versions}
            if ids & set(json.loads(p["draft_media"]) + [p["draft_cover"]]):
                used.append(p)
        camps = qa("SELECT id, title FROM campaigns WHERE workspace_id = ?", ws_id)
        return render_template("asset.html", a=a, versions=versions, used=used, camps=camps)

    # ----- campaigns

    @app.route("/w/<int:ws_id>/campaigns", methods=["GET", "POST"])
    @ws_route(roles=STAFF)
    def campaigns(ws_id):
        if request.method == "POST" and g.m["role"] == "manager":
            cid = db().execute(
                "INSERT INTO campaigns (workspace_id, title, owner_id, starts, ends, brief, verified_facts, created) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ws_id, request.form.get("title", "").strip() or "Untitled campaign", user()["id"],
                 request.form.get("starts") or None, request.form.get("ends") or None,
                 request.form.get("brief", ""), request.form.get("verified_facts", ""), now())).lastrowid
            audit(ws_id, "campaign_created", detail=f"campaign {cid}")
            db().commit()
            return redirect(url_for("campaign", ws_id=ws_id, cid=cid))
        rows = qa("SELECT c.*, u.name AS owner, (SELECT COUNT(*) FROM posts WHERE campaign_id = c.id) AS n_posts "
                  "FROM campaigns c LEFT JOIN users u ON u.id = c.owner_id WHERE c.workspace_id = ? "
                  "ORDER BY c.starts DESC", ws_id)
        return render_template("campaigns.html", rows=rows)

    @app.route("/w/<int:ws_id>/campaign/<int:cid>", methods=["GET", "POST"])
    @ws_route(roles=STAFF)
    def campaign(ws_id, cid):
        c = q1("SELECT * FROM campaigns WHERE id = ? AND workspace_id = ?", cid, ws_id)
        if c is None:
            abort(404)
        if request.method == "POST" and g.m["role"] == "manager":
            db().execute("UPDATE campaigns SET title=?, owner_id=?, starts=?, ends=?, brief=?, verified_facts=? "
                         "WHERE id=?", (request.form.get("title") or c["title"],
                                        request.form.get("owner_id", type=int), request.form.get("starts") or None,
                                        request.form.get("ends") or None, request.form.get("brief", ""),
                                        request.form.get("verified_facts", ""), cid))
            db().commit()
            return redirect(url_for("campaign", ws_id=ws_id, cid=cid))
        posts = qa("SELECT * FROM posts WHERE campaign_id = ? ORDER BY planned_publish IS NULL, planned_publish", cid)
        assets = qa("SELECT * FROM assets WHERE campaign_id = ? AND archived = 0", cid)
        tasks = task_rows(ws_id, campaign_id=cid)
        staff = staff_members(ws_id)
        return render_template("campaign.html", c=c, posts=posts, assets=assets, tasks=tasks, staff=staff)

    def staff_members(ws_id):
        return qa("SELECT u.id, u.name FROM memberships m JOIN users u ON u.id = m.user_id "
                  "WHERE m.workspace_id = ? AND m.revoked = 0 AND m.role IN ('manager','editor')", ws_id)

    def task_rows(ws_id, post_id=None, campaign_id=None):
        col, val = ("post_id", post_id) if post_id else ("campaign_id", campaign_id)
        return qa(f"SELECT t.*, u.name AS assignee FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id "
                  f"WHERE t.workspace_id = ? AND t.{col} = ? ORDER BY t.done, t.due IS NULL, t.due", ws_id, val)

    @app.route("/w/<int:ws_id>/tasks", methods=["POST"])
    @ws_route(roles=STAFF)
    def tasks(ws_id):
        act = request.form.get("action")
        back = request.form.get("back") or url_for("ws_home", ws_id=ws_id)
        if act == "add":
            post_id = request.form.get("post_id", type=int)
            camp_id = request.form.get("campaign_id", type=int)
            if post_id:
                get_post(ws_id, post_id)
            if camp_id and not q1("SELECT 1 FROM campaigns WHERE id=? AND workspace_id=?", camp_id, ws_id):
                abort(404)
            assignee = request.form.get("assignee_id", type=int)
            if assignee and not member_of(ws_id, assignee):
                assignee = None
            if request.form.get("title", "").strip():
                db().execute("INSERT INTO tasks (workspace_id, post_id, campaign_id, title, assignee_id, due, created) "
                             "VALUES (?,?,?,?,?,?,?)", (ws_id, post_id, camp_id, request.form["title"].strip(),
                                                        assignee, request.form.get("due") or None, now()))
        elif act == "toggle":
            t = q1("SELECT * FROM tasks WHERE id = ? AND workspace_id = ?", request.form.get("task_id", type=int), ws_id)
            if t and (g.m["role"] == "manager" or t["assignee_id"] == user()["id"]):
                db().execute("UPDATE tasks SET done = ? WHERE id = ?", (0 if t["done"] else 1, t["id"]))
        db().commit()
        return redirect(back if back.startswith("/") else url_for("ws_home", ws_id=ws_id))

    # ----- plan: list + calendar

    @app.route("/w/<int:ws_id>/plan")
    @ws_route(roles=STAFF)
    def plan(ws_id):
        a = request.args
        sql = ("SELECT p.*, c.title AS camp, u.name AS owner FROM posts p LEFT JOIN campaigns c ON c.id = p.campaign_id "
               "LEFT JOIN users u ON u.id = p.owner_id WHERE p.workspace_id = ?")
        args = [ws_id]
        for key, col in (("campaign", "p.campaign_id"), ("channel", "p.channel"), ("owner", "p.owner_id"),
                         ("status", "p.editorial_status"), ("delivery", "p.delivery_status")):
            if a.get(key):
                sql += f" AND {col} = ?"
                args.append(a[key])
        rows = qa(sql + " ORDER BY p.planned_publish IS NULL, p.planned_publish", *args)
        view = a.get("view", "list")
        group = a.get("group", "status")
        groups = {}
        if view == "calendar":
            for r in rows:
                groups.setdefault(oslo(r["planned_publish"], "%A %d %B %Y") if r["planned_publish"]
                                  else "No date yet", []).append(r)
        else:
            for r in rows:
                k = EDITORIAL[r["editorial_status"]] if group == "status" else (r["owner"] or "No owner")
                groups.setdefault(k, []).append(r)
        camps = qa("SELECT id, title FROM campaigns WHERE workspace_id = ?", ws_id)
        return render_template("plan.html", groups=groups, camps=camps, staff=staff_members(ws_id),
                               args=a, view=view, group=group)

    # ----- posts

    @app.route("/w/<int:ws_id>/post/new", methods=["GET", "POST"])
    @ws_route(roles=STAFF)
    def new_post(ws_id):
        if request.method == "POST":
            camp = request.form.get("campaign_id", type=int)
            if camp and not q1("SELECT 1 FROM campaigns WHERE id=? AND workspace_id=?", camp, ws_id):
                camp = None
            channel = request.form.get("channel") if request.form.get("channel") in CHANNELS else "Other"
            pid = db().execute(
                "INSERT INTO posts (workspace_id, campaign_id, title, owner_id, channel, created, updated) "
                "VALUES (?,?,?,?,?,?,?)", (ws_id, camp, request.form.get("title", "").strip() or "Untitled post",
                                           user()["id"], channel, now(), now())).lastrowid
            audit(ws_id, "post_created", pid)
            db().commit()
            return redirect(url_for("edit_post", ws_id=ws_id, post_id=pid))
        camps = qa("SELECT id, title FROM campaigns WHERE workspace_id = ?", ws_id)
        return render_template("post_new.html", camps=camps, pre=request.args.get("campaign", type=int))

    @app.route("/w/<int:ws_id>/post/<int:post_id>/duplicate", methods=["POST"])
    @ws_route(roles=STAFF)
    def duplicate_post(ws_id, post_id):
        p = get_post(ws_id, post_id)
        channel = request.form.get("channel") if request.form.get("channel") in CHANNELS else p["channel"]
        pid = db().execute(
            "INSERT INTO posts (workspace_id, campaign_id, title, owner_id, channel, draft_caption, draft_media, "
            "draft_cover, internal_notes, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ws_id, p["campaign_id"], f"{p['title']} ({channel})", user()["id"], channel, p["draft_caption"],
             p["draft_media"], p["draft_cover"], "", now(), now())).lastrowid
        audit(ws_id, "post_duplicated", pid, detail=f"from post {post_id}")
        db().commit()
        return redirect(url_for("edit_post", ws_id=ws_id, post_id=pid))

    def pickable_files(ws_id, keep_ids):
        """Default picker: latest file of each non-archived asset, plus files the draft already uses."""
        rows = qa("SELECT av.id, av.number, av.has_thumb, av.mime, a.title, a.clearance, a.archived, "
                  "(av.number = (SELECT MAX(number) FROM asset_versions WHERE asset_id = a.id)) AS is_latest "
                  "FROM asset_versions av JOIN assets a ON a.id = av.asset_id WHERE a.workspace_id = ? "
                  "ORDER BY a.title, av.number DESC", ws_id)
        return [r for r in rows if (r["is_latest"] and not r["archived"]) or r["id"] in keep_ids]

    @app.route("/w/<int:ws_id>/post/<int:post_id>/edit", methods=["GET", "POST"])
    @ws_route(roles=STAFF)
    def edit_post(ws_id, post_id):
        p = get_post(ws_id, post_id)
        if request.method == "POST":
            valid = {r["id"] for r in qa("SELECT av.id FROM asset_versions av JOIN assets a ON a.id = av.asset_id "
                                         "WHERE a.workspace_id = ?", ws_id)}
            picked = []
            for av in request.form.getlist("media", type=int):
                if av in valid:
                    picked.append((request.form.get(f"order_{av}", type=int) or 99, av))
            media = [av for _o, av in sorted(picked)]
            cover = request.form.get("cover", type=int)
            cover = cover if cover in valid else None
            camp = request.form.get("campaign_id", type=int)
            if camp and not q1("SELECT 1 FROM campaigns WHERE id=? AND workspace_id=?", camp, ws_id):
                camp = None
            channel = request.form.get("channel") if request.form.get("channel") in CHANNELS else p["channel"]
            before = draft_content(p)
            db().execute(
                "UPDATE posts SET title=?, campaign_id=?, channel=?, draft_account=?, draft_caption=?, draft_media=?, "
                "draft_cover=?, draft_publish_notes=?, draft_release_window=?, internal_notes=?, work_deadline=?, "
                "review_deadline=?, planned_publish=?, owner_id=?, updated=? WHERE id=?",
                (request.form.get("title", "").strip() or p["title"], camp, channel,
                 request.form.get("account", "").strip(), request.form.get("caption", ""), json.dumps(media), cover,
                 request.form.get("publish_notes", ""), from_oslo_input(request.form.get("release_window")),
                 request.form.get("internal_notes", ""), from_oslo_input(request.form.get("work_deadline")),
                 from_oslo_input(request.form.get("review_deadline")),
                 from_oslo_input(request.form.get("planned_publish")),
                 request.form.get("owner_id", type=int) or p["owner_id"], now(), post_id))
            p = get_post(ws_id, post_id)
            after = draft_content(p)
            ls = latest_sent(post_id)
            if after != before and ls and json.loads(ls["content"]) != after:
                # Client-visible change after the client has seen it: new immutable version, fresh approval.
                vid = new_version(p, after, sent=0)
                db().execute("UPDATE posts SET editorial_status = 'draft' WHERE id = ?", (post_id,))
                if p["delivery_status"] in ("handoff_scheduled", "awaiting_confirmation"):
                    db().execute("UPDATE posts SET handoff_held = 1 WHERE id = ?", (post_id,))
                    audit(ws_id, "handoff_held", post_id, vid, "Content changed after the handoff was scheduled.")
                    notify(ws_id, people(ws_id, "manager"), "handoff_held",
                           f"Handoff held: '{p['title']}' changed after approval.",
                           url_for("post", ws_id=ws_id, post_id=post_id), f"held:{vid}")
                flash("This changes what the artist approved or is reviewing. A new version was created and "
                      "needs fresh approval.")
            elif after == before:
                pass  # only internal fields changed: no new version needed
            db().commit()
            return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
        keep = set(json.loads(p["draft_media"]) + ([p["draft_cover"]] if p["draft_cover"] else []))
        files = pickable_files(ws_id, keep)
        camps = qa("SELECT id, title FROM campaigns WHERE workspace_id = ?", ws_id)
        return render_template("post_edit.html", p=p, files=files, media=json.loads(p["draft_media"]),
                               camps=camps, staff=staff_members(ws_id))

    @app.route("/w/<int:ws_id>/post/<int:post_id>")
    @ws_route()
    def post(ws_id, post_id):
        p = get_post(ws_id, post_id)
        if g.m["role"] == "client":
            v = latest_sent(post_id)
            if not v:
                abort(404)
            return redirect(url_for("review", ws_id=ws_id, version_id=v["id"]))
        versions = qa("SELECT pv.*, u.name AS author FROM post_versions pv JOIN users u ON u.id = pv.created_by "
                      "WHERE post_id = ? ORDER BY number DESC", post_id)
        decisions = {v["id"]: decision_for(v["id"]) for v in versions}
        comments = qa("SELECT cm.*, u.name, pv.number AS vnum FROM comments cm JOIN users u ON u.id = cm.user_id "
                      "LEFT JOIN post_versions pv ON pv.id = cm.version_id WHERE cm.post_id = ? ORDER BY cm.id", post_id)
        content = draft_content(p)
        blockers = handoff_blockers(p, content) if p["editorial_status"] == "approved" else []
        av = approved_version(p)
        lv = latest_version(post_id)
        unsent_changes = bool(lv) and json.loads(lv["content"]) != content
        return render_template("post.html", p=p, content=content, versions=versions, decisions=decisions,
                               comments=comments, blockers=blockers, approved=av, lv=lv,
                               unsent_changes=unsent_changes, last_ok=last_approved_any(post_id),
                               tasks=task_rows(ws_id, post_id=post_id), staff=staff_members(ws_id),
                               camp=q1("SELECT * FROM campaigns WHERE id = ?", p["campaign_id"]) if p["campaign_id"] else None,
                               files={i: av_info(i) for i in content["media"] + ([content["cover"]] if content["cover"] else [])})

    @app.route("/w/<int:ws_id>/post/<int:post_id>/send", methods=["POST"])
    @ws_route(roles=STAFF)
    def send_for_review(ws_id, post_id):
        p = get_post(ws_id, post_id)
        content = draft_content(p)
        if not content["media"] and not content["caption"].strip():
            flash("Add a caption or media before sending for review.")
            return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
        if p["editorial_status"] in ("in_review", "approved"):
            flash("This version is already with the artist or approved.")
            return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
        lv = latest_version(post_id)
        if lv and json.loads(lv["content"]) == content:
            if lv["sent"]:
                flash(f"Nothing changed since version {lv['number']}. Make the requested change first.")
                return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
            vid = lv["id"]
            db().execute("UPDATE post_versions SET sent = 1 WHERE id = ?", (vid,))
        else:
            vid = new_version(p, content, sent=1)
        db().execute("UPDATE posts SET editorial_status = 'in_review', updated = ? WHERE id = ?", (now(), post_id))
        v = q1("SELECT number FROM post_versions WHERE id = ?", vid)
        audit(ws_id, "review_requested", post_id, vid, f"Version {v['number']}")
        approvers = people(ws_id, approvers=True)
        notify(ws_id, approvers, "review_request", f"Please review '{p['title']}' (version {v['number']}).",
               url_for("review", ws_id=ws_id, version_id=vid), f"review:{vid}")
        db().commit()
        if not approvers:
            flash("Sent, but nobody in this workspace has approval permission yet. Grant it on the Team page.")
        else:
            flash(f"Version {v['number']} sent for review.")
        return redirect(url_for("post", ws_id=ws_id, post_id=post_id))

    @app.route("/w/<int:ws_id>/review/<int:version_id>")
    @ws_route()
    def review(ws_id, version_id):
        v = get_version(ws_id, version_id)
        p = get_post(ws_id, v["post_id"])
        is_client = g.m["role"] == "client"
        if is_client and not v["sent"]:
            abort(404)
        current = latest_sent(p["id"])
        outdated = current is None or current["id"] != v["id"] or (latest_version(p["id"])["id"] != v["id"])
        content = json.loads(v["content"])
        decision = decision_for(v["id"])
        vis = ("client",) if is_client else ("client", "internal")
        comments = qa(f"SELECT cm.*, u.name, pv.number AS vnum FROM comments cm JOIN users u ON u.id = cm.user_id "
                      f"LEFT JOIN post_versions pv ON pv.id = cm.version_id WHERE cm.post_id = ? AND cm.visibility IN "
                      f"({','.join('?' * len(vis))}) ORDER BY cm.id", p["id"], *vis)
        can_decide = (g.m["can_approve"] and not outdated and p["editorial_status"] == "in_review")
        files = {i: av_info(i) for i in content["media"] + ([content["cover"]] if content["cover"] else [])}
        return render_template("review.html", p=p, v=v, content=content, outdated=outdated, current=current,
                               decision=decision, comments=comments, can_decide=can_decide, files=files,
                               is_client=is_client)

    @app.route("/w/<int:ws_id>/review/<int:version_id>/decide", methods=["POST"])
    @ws_route()
    def decide(ws_id, version_id):
        v = get_version(ws_id, version_id)
        p = get_post(ws_id, v["post_id"])
        if not g.m["can_approve"]:
            abort(403)
        lv = latest_version(p["id"])
        if lv["id"] != v["id"] or not v["sent"] or p["editorial_status"] != "in_review":
            flash("This version is outdated. Open the latest version to review it.")
            return redirect(url_for("review", ws_id=ws_id, version_id=version_id))
        dec = request.form.get("decision")
        reason = request.form.get("reason", "").strip()
        if dec not in ("approved", "changes_requested"):
            abort(400)
        if dec == "changes_requested" and not reason:
            flash("Tell the team what to change.")
            return redirect(url_for("review", ws_id=ws_id, version_id=version_id))
        db().execute("INSERT INTO approvals (version_id, user_id, decision, reason, created) VALUES (?,?,?,?,?)",
                     (version_id, user()["id"], dec, reason, now()))
        if reason:
            db().execute("INSERT INTO comments (post_id, version_id, user_id, visibility, body, created) "
                         "VALUES (?,?,?,'client',?,?)", (p["id"], version_id, user()["id"], reason, now()))
        db().execute("UPDATE posts SET editorial_status = ?, updated = ? WHERE id = ?", (dec, now(), p["id"]))
        audit(ws_id, dec, p["id"], version_id, reason)
        word = "approved" if dec == "approved" else "requested changes to"
        notify(ws_id, [p["owner_id"]] + people(ws_id, "manager"), dec,
               f"{user()['name']} {word} '{p['title']}' (version {v['number']}).",
               url_for("post", ws_id=ws_id, post_id=p["id"]), f"{dec}:{version_id}")
        db().commit()
        return redirect(url_for("review", ws_id=ws_id, version_id=version_id))

    @app.route("/w/<int:ws_id>/post/<int:post_id>/comment", methods=["POST"])
    @ws_route()
    def comment(ws_id, post_id):
        p = get_post(ws_id, post_id)
        body = request.form.get("body", "").strip()
        vis = "internal" if (g.m["role"] != "client" and request.form.get("visibility") == "internal") else "client"
        vid = request.form.get("version_id", type=int)
        if vid:
            v = get_version(ws_id, vid)
            if v["post_id"] != post_id or (g.m["role"] == "client" and not v["sent"]):
                abort(404)
        elif g.m["role"] == "client":
            abort(404)
        if body:
            db().execute("INSERT INTO comments (post_id, version_id, user_id, visibility, body, created) "
                         "VALUES (?,?,?,?,?,?)", (post_id, vid, user()["id"], vis, body, now()))
            db().commit()
        back = request.form.get("back", "")
        return redirect(back if back.startswith("/") else url_for("post", ws_id=ws_id, post_id=p["id"]))

    @app.route("/w/<int:ws_id>/post/<int:post_id>/compare")
    @ws_route(roles=STAFF)
    def compare(ws_id, post_id):
        p = get_post(ws_id, post_id)
        versions = qa("SELECT * FROM post_versions WHERE post_id = ? ORDER BY number", post_id)
        if len(versions) < 2:
            flash("There is only one version so far.")
            return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
        by_n = {v["number"]: v for v in versions}
        a_n = request.args.get("a", type=int) or versions[-2]["number"]
        b_n = request.args.get("b", type=int) or versions[-1]["number"]
        if a_n not in by_n or b_n not in by_n:
            abort(404)
        a, b = json.loads(by_n[a_n]["content"]), json.loads(by_n[b_n]["content"])
        return render_template("compare.html", p=p, versions=versions, a_n=a_n, b_n=b_n,
                               caption=text_diff_html(a["caption"], b["caption"]), changes=media_diff(a, b),
                               approved=approved_version(p), last_ok=last_approved_any(post_id))

    # ----- handoff, packet, publish confirmation

    @app.route("/w/<int:ws_id>/post/<int:post_id>/handoff", methods=["POST"])
    @ws_route(roles=("manager",))
    def handoff(ws_id, post_id):
        p = get_post(ws_id, post_id)
        act = request.form.get("action")
        if act == "schedule":
            content = draft_content(p)
            blockers = handoff_blockers(p, content)
            if not p["planned_publish"]:
                blockers.append("Set a planned publish time first.")
            if blockers:
                flash("Handoff blocked: " + " ".join(blockers))
            else:
                av = approved_version(p)
                db().execute("UPDATE posts SET delivery_status = 'handoff_scheduled', handoff_version_id = ?, "
                             "handoff_held = 0, updated = ? WHERE id = ?", (av["id"], now(), post_id))
                audit(ws_id, "handoff_scheduled", post_id, av["id"], oslo(p["planned_publish"]))
                notify(ws_id, people(ws_id, "manager") + [p["owner_id"]], "handoff_upcoming",
                       f"Publishing handoff for '{p['title']}' at {oslo(p['planned_publish'])}.",
                       url_for("packet", ws_id=ws_id, post_id=post_id), f"handoff:{av['id']}:{p['planned_publish']}")
                flash("Handoff scheduled. The publishing packet is ready.")
        elif act == "cancel":
            db().execute("UPDATE posts SET delivery_status = 'not_scheduled', handoff_version_id = NULL, "
                         "handoff_held = 0, updated = ? WHERE id = ?", (now(), post_id))
            audit(ws_id, "handoff_cancelled", post_id, p["handoff_version_id"])
            flash("Handoff cancelled.")
        elif act == "failed":
            db().execute("UPDATE posts SET delivery_status = 'failed', updated = ? WHERE id = ?", (now(), post_id))
            audit(ws_id, "publish_failed", post_id, p["handoff_version_id"], request.form.get("reason", ""))
        db().commit()
        return redirect(url_for("post", ws_id=ws_id, post_id=post_id))

    @app.route("/w/<int:ws_id>/post/<int:post_id>/packet", methods=["GET", "POST"])
    @ws_route(roles=("manager",))
    def packet(ws_id, post_id):
        p = get_post(ws_id, post_id)
        v = q1("SELECT * FROM post_versions WHERE id = ?", p["handoff_version_id"]) if p["handoff_version_id"] else None
        problems = []
        if p["delivery_status"] not in ("handoff_scheduled", "awaiting_confirmation", "published") or not v:
            problems.append("No handoff is scheduled for this post.")
        else:
            if p["handoff_held"]:
                problems.append("The handoff is held: the post changed after it was scheduled. "
                                "Cancel it, get the new version approved, then schedule again.")
            if p["delivery_status"] != "published":
                problems += handoff_blockers(p, json.loads(v["content"]))
        if request.method == "POST" and not problems and request.form.get("action") == "start":
            if p["delivery_status"] == "handoff_scheduled":
                db().execute("UPDATE posts SET delivery_status = 'awaiting_confirmation' WHERE id = ?", (post_id,))
                audit(ws_id, "publishing_started", post_id, v["id"])
                db().commit()
            return redirect(url_for("packet", ws_id=ws_id, post_id=post_id))
        if request.method == "POST" and not problems:
            url = request.form.get("live_url", "").strip()
            when = from_oslo_input(request.form.get("published_at"))
            if not url.startswith("http") or not when:
                flash("Enter the live post's link and the time it went live.")
            else:
                db().execute("UPDATE posts SET delivery_status = 'published', live_url = ?, published_at = ?, "
                             "updated = ? WHERE id = ?", (url, when, now(), post_id))
                audit(ws_id, "publish_confirmed", post_id, v["id"], url)
                db().commit()
                return redirect(url_for("post", ws_id=ws_id, post_id=post_id))
        content = json.loads(v["content"]) if v else None
        files = {i: av_info(i) for i in (content["media"] + ([content["cover"]] if content["cover"] else []))} if content else {}
        return render_template("packet.html", p=p, v=v, content=content, problems=problems, files=files)

    @app.route("/w/<int:ws_id>/media-link/<int:av_id>")
    @ws_route()
    def fresh_media_link(ws_id, av_id):
        """A new short-lived link for a video whose old link ran out while it was on screen.
        Same checks as the page that showed it: membership, workspace, and client visibility."""
        a = av_info(av_id)
        if a is None or a["workspace_id"] != ws_id:
            abort(404)
        if g.m["role"] == "client" and not client_may_see(ws_id, av_id):
            abort(404)
        return {"url": media_url(ws_id, av_id)}

    @app.route("/w/<int:ws_id>/history")
    @ws_route(roles=("manager",))
    def history(ws_id):
        rows = qa("SELECT e.*, u.name FROM audit_events e LEFT JOIN users u ON u.id = e.user_id "
                  "WHERE e.workspace_id = ? ORDER BY e.id DESC LIMIT 300", ws_id)
        return render_template("history.html", rows=rows)


if __name__ == "__main__":
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8090
    host = "0.0.0.0" if "--lan" in sys.argv else "127.0.0.1"
    inst = sys.argv[sys.argv.index("--instance") + 1] if "--instance" in sys.argv else None
    create_app(inst, auto_login="--require-login" not in sys.argv).run(host=host, port=port, threaded=True)
