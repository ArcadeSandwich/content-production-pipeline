"""The program: safety for every route, the clip routes, and the data routes. Pages come from pages.py.

Safety lives here and nowhere else:
 - Host must be 127.0.0.1 or localhost with our own port (a page on the internet can't talk to us).
 - Every change is a POST with the program's form key.
 - A strict Content-Security-Policy: nothing from outside, no inline script.
 - No request log, and nothing the person wrote ever goes into any log.
"""
import hmac
import json
import logging
import secrets
from pathlib import Path

from urllib.parse import quote, urlencode

from flask import Flask, g, Response, abort, current_app, jsonify, redirect, request, send_file

from . import engine as engine_module
from . import pieces, previews
from .engine import _ANY, Changed, Engine
from .media import looks_like_video, store_upload, stored_path
from .platforms import Problem

PORT = 8137
MAX_CLIP = 64 * 1024 ** 3
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self'; font-src 'self'; form-action 'self'; base-uri 'none'; "
       "frame-ancestors 'none'; object-src 'none'")


def create_app(data, port=PORT, mode="pretend", step_delay=0.15, retry_delay=1.0, resume=True):
    data = Path(data)
    app = Flask(__name__, static_folder=None)
    app.config.update(PORT=port, MAX_CONTENT_LENGTH=pieces.MAX_PIECE + 1024 * 1024)
    app.config["FORM_KEY"] = secrets.token_urlsafe(32)
    engine = Engine(data / mode, mode, data / "pretend-world", step_delay, retry_delay, port)
    app.extensions["crosspost"] = engine
    # No request log, and nothing the person wrote in any log.
    logging.getLogger("werkzeug").setLevel(logging.CRITICAL)
    app.logger.setLevel(logging.ERROR)

    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.before_request
    def safety():
        if request.host not in hosts:
            abort(421)
        if request.method not in ("GET", "HEAD"):
            given = request.headers.get("X-Form-Key") or request.form.get("form_key") or ""
            if not hmac.compare_digest(given, app.config["FORM_KEY"]):
                abort(403)
            origin = request.headers.get("Origin")
            if origin and origin not in {f"http://{h}" for h in hosts}:
                abort(403)

    @app.before_request
    def gate_in():
        """Everything that writes runs under the shared gate; deleting everything waits for all of it."""
        # not the two that wait for Google (the way back and the disconnect): a slow Google must not hold deleting up.
        # What they save is guarded by the platform itself: an answer after a delete saves nothing.
        if request.method not in ("GET", "HEAD") and request.endpoint not in (
                "delete_everything", "connection_end"):
            g.held = engine.gate.shared()
            g.held.__enter__()

    @app.teardown_request
    def gate_out(_error):
        held = g.pop("held", None)
        if held is not None:
            held.__exit__(None, None, None)

    @app.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = CSP
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.context_processor
    def for_templates():
        return {"form_key": lambda: app.config["FORM_KEY"], "pretend": engine.mode == "pretend",
                "platforms": engine.info,
                "media_notice": engine.media_notice, "notice": engine.notice}

    @app.errorhandler(Exception)
    def broke(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return e
        return jsonify(problem="Something went wrong in this program."), 500   # logged nowhere: it could hold private text

    @app.errorhandler(Problem)
    def problem(e):
        return jsonify(problem=str(e)), 400

    @app.get("/__crosspost")
    def whoami():
        return {"program": "crosspost", "mode": engine.mode}

    # ----- the draft and posting -----
    def open_draft():
        """The draft this request is about. 409 with the post when it has been posted already."""
        token = (request.get_json(silent=True) or {}).get("draft") if request.is_json else None
        token = token or request.form.get("draft") or request.args.get("draft")
        if not token:
            abort(400)
        post_id = engine.post_of_draft(token)
        if post_id:
            abort(Response(json.dumps({"post": post_id}), 409, mimetype="application/json"))
        if token != engine.draft()["id"]:
            abort(Response(json.dumps({"post": None}), 409, mimetype="application/json"))
        return token

    @app.post("/draft")
    def save_draft():
        token = open_draft()
        body = request.get_json(silent=True) or {}
        fields = {k: body[k] for k in ("title", "caption", "when", "platforms", "later") if k in body}
        if not engine.change_draft(token, **fields):
            abort(409)
        return engine.draft()

    def page_fields():
        """What the page shows, from a JSON body or a form. Only what was sent."""
        body = request.get_json(silent=True) if request.is_json else None
        src = body if isinstance(body, dict) else request.form
        out = {}
        for k in ("title", "caption", "when"):
            if k in src:
                out[k] = src[k]
        if "later" in src:
            out["later"] = str(src["later"]).lower() in ("1", "true", "on", "yes")
        if "platforms" in src:
            value = src["platforms"]
            if isinstance(value, str):
                try:
                    value = json.loads(value or "{}")
                except ValueError:
                    value = {}
            out["platforms"] = value if isinstance(value, dict) else {}
        return out, (src["clip"] if "clip" in src else _ANY)

    @app.post("/post")
    def post_it():
        src = request.get_json(silent=True) if request.is_json else None
        src = src if isinstance(src, dict) else request.form
        token = src.get("draft")
        if not token:   # a page that doesn't say which draft it shows posts nothing
            abort(400)
        fields, clip = page_fields()
        wants_json = request.is_json or request.headers.get("Accept", "").startswith("application/json")
        try:
            post_id = engine.post_draft(token, fields, clip)
        except Changed:
            return jsonify(changed=True), 409
        except Problem as p:
            if wants_json:
                return jsonify(problem=str(p)), 400
            engine.set_notice("problem", str(p))
            return redirect("/", 303)
        return redirect(f"/post/{post_id}", 303)

    @app.get("/post/<int:post_id>/state")
    def post_state(post_id):
        p = engine.post(post_id)
        if p is None:
            abort(404)
        return jsonify(p)

    @app.post("/post/<int:post_id>/<platform>/again")
    def again(post_id, platform):
        # the page says which attempt it was showing; an old page (or none) changes nothing
        try:
            engine.again(post_id, platform, sure=request.form.get("sure") == "1",
                         attempt=request.form.get("attempt", type=int, default=-1))
        except Problem as p:
            engine.set_notice("problem", str(p))
        return redirect(f"/post/{post_id}", 303)

    # ----- the clip, in pieces -----
    @app.post("/clip/piece")
    def clip_piece():
        open_draft()
        if (request.content_length or 0) > pieces.MAX_PIECE:
            abort(413)
        data_ = request.stream.read(pieces.MAX_PIECE)
        if len(data_) != request.content_length:
            abort(400)
        result = pieces.add(engine.store.pieces, request.args.get("id"), request.args.get("at", type=int),
                            data_, MAX_CLIP)
        if result is None:
            abort(400)
        return {"have": result[1]}, 200 if result[0] else 409

    @app.post("/clip/done")
    def clip_done():
        token = open_draft()
        body = request.get_json(silent=True) or {}
        uploads, broken = pieces.collect(engine.store.pieces, [json.dumps(
            {"id": body.get("id"), "name": body.get("name"), "size": body.get("size")})])
        if broken or not uploads:
            return jsonify(problem="The video did not arrive completely. Choose it again."), 400
        up = uploads[0]
        try:
            if up.path.stat().st_size == 0:
                return jsonify(problem="That file is empty."), 400
            if not looks_like_video(up.path, up.filename):
                return jsonify(problem="That file is not a video."), 400
            sha, size, path = store_upload(up, engine.store.media)
        finally:
            up.done()
        previews.state(path)
        engine.change_draft(token, clip_sha=sha, clip_name=up.filename, clip_size=size)
        return engine.draft()

    @app.post("/clip/remove")
    def clip_remove():
        token = open_draft()
        engine.change_draft(token, clip_sha=None, clip_name=None, clip_size=None)
        return engine.draft()

    def clip_file(sha, kind):
        for name in (r["clip_name"] for r in engine.store.query(
                "SELECT clip_name FROM draft WHERE clip_sha = ? UNION SELECT clip_name FROM posts WHERE clip_sha = ?",
                (sha, sha))):
            path = stored_path(engine.store.media, sha, name)
            target = previews.picture(path) if kind == "picture" else previews.copy(path)
            if target.exists():
                return send_file(target, conditional=True)
        abort(404)

    @app.get("/clip/<sha>/picture")
    def clip_picture(sha):
        return clip_file(sha, "picture")

    @app.get("/clip/<sha>/preview")
    def clip_preview(sha):
        return clip_file(sha, "preview")

    # ----- settings and deleting -----
    @app.post("/settings/pretend")
    def settings_pretend():
        engine.set_behaviour(request.form.get("platform"), request.form.get("behaviour"))
        return redirect("/settings", 303)

    @app.post("/delete-everything")
    def delete_everything():
        if request.form.get("sure") != "1":
            abort(400)
        had_real = engine_module.has_real_connection_file()
        left, maybe = engine.delete_everything()
        query = [("real", "1")] if had_real else []
        if maybe:   # the last piece was on its way: the video may be posted
            query.append(("maybe_posted", "1"))
        if left:   # not everything is gone: the page says what is left and offers to try again
            query.append(("left", ", ".join(left)))
        return redirect("/deleted" + ("?" + urlencode(query) if query else ""), 303)

    if mode != "pretend":   # in pretend mode these routes don't exist
        @app.post("/connection/<platform>/start")
        def connection_start(platform):
            try:
                return redirect(engine.connect_start(platform), 303)
            except Problem as p:
                engine.set_notice("problem", str(p))
                return redirect("/settings", 303)

        @app.get("/connection/<platform>/back")
        def connection_back(platform):
            """The only GET that changes something. Only a one-time value we made ourselves is accepted."""
            try:
                name = engine.connect_back(platform, request.args)
            except PermissionError:
                abort(403)
            except Problem as p:
                engine.set_notice("problem", str(p))
                return redirect("/settings", 303)
            engine.set_notice("ok", f"{name} is connected.")
            return redirect("/settings", 303)

        @app.post("/connection/<platform>/end")
        def connection_end(platform):
            try:
                told = engine.connect_end(platform)
            except Problem as p:
                engine.set_notice("problem", str(p))
                return redirect("/settings", 303)
            if not told:
                engine.set_notice("not_told", "The connection was removed here, but Google could not be told. "
                                  "End the access at Google yourself.")
            return redirect("/settings", 303)

    try:
        from . import pages
        app.register_blueprint(pages.bp)
    except ImportError:
        @app.get("/")
        @app.get("/history")
        @app.get("/settings")
        @app.get("/post/<int:post_id>")
        @app.get("/deleted")
        def stand_in(post_id=None):
            tag = "PRETEND MODE. " if engine.mode == "pretend" else ""
            return Response(f"<!doctype html><title>Crosspost</title><p>{tag}The screens are not here yet.</p>",
                            mimetype="text/html")

    if resume:
        engine.resume()
    return app
