"""Receive Open-Span-03 alerts: check the signature, print the alert.   python webhook_receiver.py WHSEC_SECRET [PORT]"""
import hashlib, hmac, json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET, PORT = sys.argv[1].encode(), int(sys.argv[2]) if len(sys.argv) > 2 else 9000
WINDOW_S, MAX_BODY, SEEN = 300, 1 << 20, {}  # replay window, body cap, delivery ids seen -> time

def signed(header: str, body: bytes) -> bool:
    """`t=<unix seconds>,v1=<hex>`: HMAC-SHA256 of "<t>." + body, in constant time, inside the window."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
        t = int(parts["t"])
        got = parts["v1"].encode("ascii")
    except (KeyError, ValueError, UnicodeError):
        return False
    if abs(time.time() - t) > WINDOW_S:
        return False
    want = hmac.new(SECRET, str(t).encode() + b"." + body, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(got, want)

class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:  # never read what a stranger says is coming
            self.send_response(413); self.end_headers(); return
        body = self.rfile.read(length)
        good = signed(self.headers.get("X-OpenSpan03-Signature", ""), body)
        delivery, now = self.headers.get("X-OpenSpan03-Delivery", ""), time.time()
        for old in [d for d, at in SEEN.items() if now - at > WINDOW_S]:
            del SEEN[old]
        repeat = good and delivery in SEEN  # a retry or a replay inside the window: acknowledge, do not act twice
        if good:
            SEEN[delivery] = now
        self.send_response(204 if good else 401); self.end_headers()
        if good and not repeat:
            print(self.headers.get("X-OpenSpan03-Event"), json.dumps(json.loads(body)), flush=True)
    log_message = lambda *args: None  # noqa: E731

HTTPServer(("0.0.0.0", PORT), Hook).serve_forever()
