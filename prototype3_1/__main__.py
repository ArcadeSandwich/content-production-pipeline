"""Start the prototype: python -m prototype3_1 [--host 0.0.0.0] [--port 8110]"""
import argparse
from pathlib import Path

from .app import create_app

parser = argparse.ArgumentParser(description="Content pipeline web app (prototype)")
parser.add_argument("--host", default="127.0.0.1",
                    help="127.0.0.1 = this PC only (default); 0.0.0.0 = also reachable from your network")
parser.add_argument("--port", type=int, default=8110)
parser.add_argument("--require-login", action="store_true",
                    help="show the sign-in screen (default: test mode, no sign-in)")
parser.add_argument("--profiles", action="store_true", help="everyone makes their own profile, like on the website")
args = parser.parse_args()

app = create_app(Path(__file__).resolve().parent / "instance", require_login=args.require_login,
                 profiles=args.profiles)
print(f"Open http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port} in your browser.")
print("Sign-in is on." if args.require_login or args.profiles else "Test mode: no sign-in, you act as the manager.")
app.run(host=args.host, port=args.port, debug=False, threaded=True)
