"""All four prototypes on one website, each under its own page.

/prototype1, /prototype2, /prototype3 and /prototype3.1. The front page opens 3.1.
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


def _prototype2():
    """Prototype 2's folder has a dash in its name, so it cannot be imported the normal way."""
    if "spec_prototype_app" not in sys.modules:
        spec = importlib.util.spec_from_file_location("spec_prototype_app", ROOT / "spec-prototype" / "app.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules["spec_prototype_app"]


def create_site(data_dirs=None, require_login=False):
    """data_dirs can point a page at another data folder, e.g. {"/prototype2": "some/folder"}."""
    from prototype3.app import create_app as create_p3
    from prototype3_1.app import create_app as create_p31
    from webapp.app import create_app as create_p1

    dirs = {"/prototype1": ROOT / "instance", "/prototype2": ROOT / "spec-prototype" / "instance",
            "/prototype3": ROOT / "prototype3" / "instance", "/prototype3.1": ROOT / "prototype3_1" / "instance"}
    dirs.update(data_dirs or {})
    apps = {
        "/prototype1": create_p1(dirs["/prototype1"], require_login=require_login),
        "/prototype2": _prototype2().create_app(dirs["/prototype2"], auto_login=not require_login),
        "/prototype3": create_p3(dirs["/prototype3"], require_login=require_login),
        "/prototype3.1": create_p31(dirs["/prototype3.1"], require_login=require_login),
    }
    for page, app in apps.items():
        # Own cookie per prototype, so switching does not mix up who you are acting as.
        app.config.update(SESSION_COOKIE_NAME="session_" + page.strip("/").replace(".", "_"),
                          SESSION_COOKIE_PATH=page)
        _add_selector(page, app)

    def front(environ, start_response):
        if environ.get("PATH_INFO", "/") in ("", "/"):
            return redirect(FRONT)(environ, start_response)
        start_response("404 Not Found", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"This page does not exist. The front page is /"]

    # The web address and https come from the proxy in front (Tailscale, Caddy, nginx).
    return ProxyFix(DispatcherMiddleware(front, apps), x_for=1, x_proto=1, x_host=1)
