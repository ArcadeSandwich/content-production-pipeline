"""Run the website and keep it up to date with GitHub: python -m website.autoupdate

Looks at GitHub once a minute. When there is something new it downloads it, checks that it
loads, and restarts the website. If the new version does not load, the old one keeps running.
It also starts the website again if it stops. Extra options go to the website, e.g. --port 8080.
"""
import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # never wait for a password


def run(*cmd):
    return subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=600)


def say(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


def update(branch, options):
    """Download a new version if there is one. True = the website should restart."""
    got = run("git", "fetch", "-q", "origin", branch)
    if got.returncode:
        say("Could not reach GitHub: " + got.stderr.strip()[-300:])
        return False
    old = run("git", "rev-parse", "HEAD").stdout.strip()
    new = run("git", "rev-parse", f"origin/{branch}").stdout.strip()
    if run("git", "merge-base", "--is-ancestor", new, old).returncode == 0:
        return False
    changed = run("git", "diff", "--name-only", old, new).stdout.split()
    got = run("git", "merge", "-q", "--ff-only", new)
    if got.returncode:
        say("Could not update, files on this machine were changed: " + got.stderr.strip()[-300:])
        return False
    if "requirements.txt" in changed:
        got = run(sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt")
        if got.returncode:
            say("Could not install the libraries: " + got.stderr.strip()[-300:])
    got = run(sys.executable, "-m", "website", "--check", *options)
    if got.returncode:
        say(f"Version {new[:7]} does not load, keeping the old one running:\n" + got.stderr.strip()[-1500:])
        return False
    say(f"Updated from {old[:7]} to {new[:7]}.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--every", type=float, default=60, help="seconds between looks at GitHub")
    parser.add_argument("--branch", default="main")
    args, options = parser.parse_known_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    def start():
        return subprocess.Popen([sys.executable, "-m", "website", *options], cwd=ROOT)

    site = start()
    say("The website is running.")
    try:
        while True:
            time.sleep(args.every)
            try:
                restart = update(args.branch, options)
            except (OSError, subprocess.SubprocessError) as problem:
                say(f"Update failed: {problem}")
                restart = False
            if restart:
                site.terminate()
                site.wait()
            if site.poll() is not None:
                if not restart:
                    say("The website had stopped. Starting it again.")
                site = start()
    except KeyboardInterrupt:
        pass
    finally:
        site.terminate()
        site.wait()


if __name__ == "__main__":
    main()
