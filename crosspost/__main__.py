"""Start: python -m crosspost. A second start only opens the running program."""
import argparse
import json
import sys
import urllib.request
import webbrowser
from pathlib import Path

from werkzeug.serving import BaseWSGIServer, WSGIRequestHandler as Handler

from .app import PORT, create_app


class Quiet(Handler):
    def log(self, *args, **kwargs):   # no request log, ever
        pass

    def log_request(self, *args, **kwargs):
        pass


class Server(BaseWSGIServer):
    allow_reuse_address = False   # on Windows this would let a second copy take the same port


current = []   # the server of this process, so a test can end it


def running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__crosspost", timeout=2) as r:
            return json.load(r).get("program") == "crosspost"
    except Exception:
        return False


def main(argv=None):
    p = argparse.ArgumentParser(prog="crosspost")
    p.add_argument("--data", default=str(Path.home() / ".crosspost"))
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)
    url = f"http://127.0.0.1:{a.port}/"
    if running(a.port):
        if not a.no_browser:
            webbrowser.open(url)
        return 0
    app = create_app(a.data, a.port)
    try:
        server = Server("127.0.0.1", a.port, app, handler=Quiet)
    except (OSError, SystemExit):
        if running(a.port):   # someone else started it a moment ago
            if not a.no_browser:
                webbrowser.open(url)
            return 0
        print(f"Port {a.port} is used by another program. Start with --port and another number.")
        return 2
    current.append(server)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.extensions["crosspost"].stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
