"""Start the prototype: python -m webapp [--host 0.0.0.0] [--port 8080]"""
import argparse
from pathlib import Path

from .app import create_app

parser = argparse.ArgumentParser(description="Content pipeline web app (prototype)")
parser.add_argument("--host", default="127.0.0.1",
                    help="127.0.0.1 = this PC only (default); 0.0.0.0 = also reachable from your network")
parser.add_argument("--port", type=int, default=8080)
parser.add_argument("--require-login", action="store_true",
                    help="show the sign-in screen (default: test mode, no sign-in)")
args = parser.parse_args()

app = create_app(Path(__file__).resolve().parent.parent / "instance", require_login=args.require_login)
print(f"Open http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port} in your browser.")
print("Sign-in is on." if args.require_login else "Test mode: no sign-in, you act as the manager.")
app.run(host=args.host, port=args.port, debug=False, threaded=True)
