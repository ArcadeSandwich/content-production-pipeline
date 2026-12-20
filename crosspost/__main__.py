"""Start: python -m crosspost. A second start only opens the running program."""
import argparse
import json
import sys
import urllib.request
import webbrowser
from pathlib import Path

from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler as Handler

from .app import PORT, create_app


class Quiet(Handler):
    def log(self, *args, **kwargs):   # no request log, ever
        pass

    def log_request(self, *args, **kwargs):
        pass


class Server(ThreadedWSGIServer):
    """Several requests at once: one silent connection or one slow request never freezes the pages."""
    allow_reuse_address = False   # on Windows this would let a second copy take the same port
    daemon_threads = True


current = []   # the server of this process, so a test can end it


def running(port):
    """The mode of the Crosspost that answers on this port, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__crosspost", timeout=2) as r:
            answer = json.load(r)
            return answer.get("mode", "pretend") if answer.get("program") == "crosspost" else None
    except Exception:
        return None


class Wait:
    """What the port answers for a moment, before the program is ready."""
    def __call__(self, environ, respond):
        respond("503 Service Unavailable", [("Content-Type", "text/plain"), ("Retry-After", "1")])
        return [b"Starting."]


held = []   # the locks of this process


def hold_folder(folder, port, mode):
    """A lock on the data folder that the running process holds and that is gone when it dies.
    Returns the open lock, or None when another copy has the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    f = open(folder / "running.lock", "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    (folder / "running.json").write_text(json.dumps({"port": port, "mode": mode}))
    held.append(f)
    return f


def other_copy(folder, mode, no_browser):
    """Another copy has this data folder (on another port): open it, or say so."""
    try:
        info = json.loads((folder / "running.json").read_text())
        port = int(info["port"])
        done = already(port, mode, f"http://127.0.0.1:{port}/", not no_browser)
        if done is not None:
            return done
    except (OSError, ValueError, KeyError, TypeError):
        pass
    print("Crosspost is already running with this data folder. Close it first, then start again.")
    return 2


def already(port, mode, url, browser):
    """A second start. Same mode: open the running one. Other mode: say so. Returns an exit code or None."""
    there = running(port)
    if there is None:
        return None
    if there != mode:
        print(f"Crosspost is already running in {there} mode on this port. Close it first, then start again.")
        return 3
    if browser:
        webbrowser.open(url)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="crosspost")
    p.add_argument("--data", default=str(Path.home() / ".crosspost"))
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--real", action="store_true", help="real mode (the default is pretend mode)")
    a = p.parse_args(argv)
    url = f"http://127.0.0.1:{a.port}/"
    mode = "real" if a.real else "pretend"
    done = already(a.port, mode, url, not a.no_browser)
    if done is not None:
        return done
    try:   # first the port, so a second copy never gets as far as sending anything
        server = Server("127.0.0.1", a.port, Wait(), handler=Quiet)
    except (OSError, SystemExit):
        done = already(a.port, mode, url, not a.no_browser)   # someone else started it a moment ago
        if done is not None:
            return done
        print(f"Port {a.port} is used by another program. Start with --port and another number.")
        return 2
    lock = hold_folder(Path(a.data), a.port, mode)
    if lock is None:   # then the data folder: one running copy per folder
        server.server_close()
        return other_copy(Path(a.data), mode, a.no_browser)
    app = create_app(a.data, a.port, mode, resume=False)
    server.app = app   # from here the pages answer
    current.append(server)
    if not a.no_browser:
        webbrowser.open(url)
    app.extensions["crosspost"].resume()   # only now: the port and the folder are ours
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.extensions["crosspost"].stop_all()
        held.remove(lock)
        lock.close()   # the lock goes with the process anyway; this is for tests that start it twice
    return 0


if __name__ == "__main__":
    sys.exit(main())
