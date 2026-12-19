"""Start all prototypes on one address: python -m website [--port 8080]"""
import argparse
from pathlib import Path

from werkzeug.serving import run_simple

from . import create_site

parser = argparse.ArgumentParser(description="All prototypes on one website")
parser.add_argument("--host", default="127.0.0.1", help="127.0.0.1 = only this machine and its proxy (default)")
parser.add_argument("--port", type=int, default=8080)
parser.add_argument("--require-login", action="store_true", help="show the sign-in screens of Prototypes 1 to 3 (3.1 always has profiles)")
parser.add_argument("--prototype2-data", help="another data folder for Prototype 2")
parser.add_argument("--old-prototypes", action="store_true",
                    help="also run Prototypes 1 to 3 and the bar to switch; only for private testing")
parser.add_argument("--google-dir", default=str(Path.home() / ".content-pipeline"),
                    help="private folder with google-client.json; the YouTube connections are kept there too")
parser.add_argument("--check", action="store_true", help="only check that everything loads, then stop")
args = parser.parse_args()

site = create_site({"/prototype2": args.prototype2_data} if args.prototype2_data else None, args.require_login,
                   args.old_prototypes, args.google_dir, background=not args.check)
if args.check:
    print("The website loads.")
else:
    print(f"Open http://{args.host}:{args.port}", flush=True)
    run_simple(args.host, args.port, site, threaded=True)
