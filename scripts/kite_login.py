"""Daily Zerodha Kite login (about 30 seconds, once per trading day).

  python scripts/kite_login.py           # opens the Kite login page in your browser
  python scripts/kite_login.py --check   # only says whether today's login is still valid

How it works: Kite redirects back to http://127.0.0.1:5000/callback (the redirect URL you set
when creating the app) with a short-lived `request_token`. This script catches it on your own
computer, exchanges it for today's access token and saves that to data/kite_token.json.
The token expires at 06:00 the next day (exchange rule), hence the daily login.

Needs KITE_API_KEY and KITE_API_SECRET in .env. Nothing here can place orders.
"""
import _bootstrap  # noqa: F401
import argparse
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, TokenStore

PORT = 5000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only report whether today's token is valid")
    ap.add_argument("--timeout", type=int, default=300, help="seconds to wait for the browser login")
    a = ap.parse_args()
    cfg = load_config()                     # also loads .env
    store = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file))
    if a.check:
        if not os.environ.get("KITE_API_KEY", "").strip():
            print("kite: not configured (no KITE_API_KEY in .env) - scanner uses Yahoo")
            sys.exit(0)
        ok = store.load() is not None
        print("kite login: valid for today" if ok else "kite login: NOT valid - run python scripts\\kite_login.py")
        sys.exit(0 if ok else 1)

    api_key = os.environ.get("KITE_API_KEY", "").strip()
    api_secret = os.environ.get("KITE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        sys.exit("KITE_API_KEY / KITE_API_SECRET missing in .env (D:\\stock-intelligence\\.env)")
    if store.load() is not None:
        print("kite login: already valid for today - nothing to do")
        return
    try:
        from kiteconnect import KiteConnect
    except ImportError:
        sys.exit("kiteconnect not installed:  pip install kiteconnect")

    got = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path.rstrip("/") == "/callback" and "request_token" in q:
                got["request_token"] = q["request_token"][0]
                got["status"] = q.get("status", [""])[0]
                msg = "Login received - you can close this tab and go back to the scanner window."
                done.set()
            else:
                msg = "Waiting for the Kite login redirect..."
            body = f"<html><body style='font-family:sans-serif;padding:40px'><h3>{msg}</h3></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args):       # keep the console quiet
            pass

    try:
        server = HTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        sys.exit(f"port {PORT} is busy ({exc}); close the other program or a previous login window")
    threading.Thread(target=server.serve_forever, daemon=True).start()

    kite = KiteConnect(api_key=api_key)
    url = kite.login_url()
    print("opening the Kite login page in your browser...")
    print(f"(if it does not open, paste this into the browser: {url})")
    webbrowser.open(url)
    if not done.wait(a.timeout):
        server.shutdown()
        sys.exit("no login received within the time limit - run the script again")
    server.shutdown()
    if got.get("status") not in ("", "success"):
        sys.exit(f"Kite reported login status '{got.get('status')}'")
    try:
        sess = kite.generate_session(got["request_token"], api_secret=api_secret)
    except Exception as exc:
        sys.exit(f"token exchange failed: {exc}  (check API secret / redirect URL in the Kite app settings)")
    login_time = sess.get("login_time") or pd.Timestamp.now(tz=IST)
    store.save(sess["access_token"], login_time, sess.get("user_id", ""))
    print(f"kite login OK for {sess.get('user_id', '')} - valid until 06:00 tomorrow. Token saved (not shown).")


if __name__ == "__main__":
    main()
