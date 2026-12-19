"""The website. It runs Prototype 3.1 under /prototype3.1, and the front page opens it.

The old prototypes (/prototype1, /prototype2, /prototype3) are off unless asked for: they have no
login, and on the same address a weak spot in them could reach whoever is logged in to 3.1.
Start it with: python -m website
"""
import importlib.util
import re
import sys
from pathlib import Path

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import redirect

ROOT = Path(__file__).resolve().parent.parent
FRONT = "/prototype3.1/"
SELECTOR = (Path(__file__).resolve().parent / "selector.html").read_text(encoding="utf-8")


def _add_selector(page, app):
    """Put the one shared prototype selector at the top of every page of this prototype."""
    link = f'href="{page}/"'
    bar = SELECTOR.replace(link, link + ' aria-current="page"')

    @app.after_request
    def add(response):
        # Files (videos, uploads) are passed through untouched.
        if response.mimetype == "text/html" and not response.direct_passthrough:
            html = response.get_data(as_text=True)
            response.set_data(re.sub(r"<body[^>]*>", lambda m: m.group(0) + "\n" + bar, html, count=1))
        return response


def _sandbox_files(app):
    """An uploaded file may be a web page in disguise. All prototypes share one address, so without
    this, opening such a file could act as the person who is logged in to 3.1."""
    @app.after_request
    def sandbox(response):
        if response.direct_passthrough:
            response.headers["Content-Security-Policy"] = "sandbox"
        else:
            response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def _prototype2():
    """Prototype 2's folder has a dash in its name, so it cannot be imported the normal way."""
    if "spec_prototype_app" not in sys.modules:
        spec = importlib.util.spec_from_file_location("spec_prototype_app", ROOT / "spec-prototype" / "app.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules["spec_prototype_app"]


def create_site(data_dirs=None, require_login=False, old_prototypes=False, google_dir=None,
                background=False):
    """data_dirs can point a page at another data folder, e.g. {"/prototype2": "some/folder"}.
    google_dir is the private folder with the Google key; without it YouTube can't be connected.
    background=True also looks after scheduled posts when nobody has a page open."""
    from prototype3_1.app import create_app as create_p31

    dirs = {"/prototype1": ROOT / "instance", "/prototype2": ROOT / "spec-prototype" / "instance",
            "/prototype3": ROOT / "prototype3" / "instance", "/prototype3.1": ROOT / "prototype3_1" / "instance"}
    dirs.update(data_dirs or {})
    apps = {"/prototype3.1": create_p31(dirs["/prototype3.1"], profiles=True, google_dir=google_dir)}
    if background:
        from prototype3_1 import posting
        posting.keep_going(apps["/prototype3.1"])
    if old_prototypes:
        from prototype3.app import create_app as create_p3
        from webapp.app import create_app as create_p1
        apps.update({
            "/prototype1": create_p1(dirs["/prototype1"], require_login=require_login),
            "/prototype2": _prototype2().create_app(dirs["/prototype2"], auto_login=not require_login),
            "/prototype3": create_p3(dirs["/prototype3"], require_login=require_login),
        })
    for page, app in apps.items():
        # Own cookie per prototype, so switching does not mix up who you are acting as.
        app.config.update(SESSION_COOKIE_NAME="session_" + page.strip("/").replace(".", "_"),
                          SESSION_COOKIE_PATH=page)
        _sandbox_files(app)
        if old_prototypes:
            _add_selector(page, app)

    def front(environ, start_response):
        # 3.2 lives at 3.1's address, because that one is registered at Google.
        if environ.get("PATH_INFO", "/") in ("", "/", "/prototype3.2", "/prototype3.2/"):
            return redirect(FRONT)(environ, start_response)
        start_response("404 Not Found", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"This page does not exist. The front page is /"]

    # The web address and https come from the proxy in front (Tailscale, Caddy, nginx).
    return ProxyFix(DispatcherMiddleware(front, apps), x_for=1, x_proto=1, x_host=1)
