"""Check the daemon's access control from the outside.

Every request here imitates something an attacker could send: no key, a
wrong key, a website's Origin, a rebinding Host header, a browser's "simple"
cross-site POST. Each must be refused (403). The last two are the legitimate
cases: the open player page, and a request with the real key.

Usage: python tools/access_test.py [port]
"""

import http.client
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5173
KEY = client._read_key()
HOST = f"127.0.0.1:{PORT}"


def status(method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    h = {"Host": HOST}
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    r.read()
    conn.close()
    return r.status


CASES = [
    ("token, no key", "GET", "/token", {}, None, 403),
    ("state, no key", "GET", "/api/state", {}, None, 403),
    ("events, no key", "GET", "/api/events?since=0&wait=0", {}, None, 403),
    ("token, wrong key", "GET", "/token", {client.KEY_HEADER: "x" * 43}, None, 403),
    ("command, website-style simple POST", "POST", "/api/cmd",
     {"Content-Type": "text/plain", "Origin": "https://evil.example"}, b'{"name":"pause"}', 403),
    ("shutdown, website-style simple POST", "POST", "/api/shutdown",
     {"Content-Type": "text/plain", "Origin": "https://evil.example"}, b"", 403),
    ("token, right key but website Origin", "GET", "/token",
     {client.KEY_HEADER: KEY, "Origin": "https://evil.example"}, None, 403),
    ("token, right key but rebinding Host", "GET", "/token",
     {client.KEY_HEADER: KEY, "Host": f"evil.example:{PORT}"}, None, 403),
    ("queue, no key", "GET", "/api/queue", {}, None, 403),
    ("queue change, website-style simple POST", "POST", "/api/queue/action",
     {"Content-Type": "text/plain", "Origin": "https://evil.example"}, b'{"op":"clear"}', 403),
    ("sleep timer, no key", "POST", "/api/sleep", {}, b'{"set":"off"}', 403),
    ("settings, no key", "POST", "/api/settings", {}, b'{"media_keys":false}', 403),
    ("library change, no key", "POST", "/api/library/action", {}, b'{"op":"unsave"}', 403),
    ("log out, no key", "POST", "/api/logout", {}, b"{}", 403),
    ("log out, website-style simple POST", "POST", "/api/logout",
     {"Content-Type": "text/plain", "Origin": "https://evil.example"}, b"{}", 403),
    ("log in (opens the browser), no key", "GET", "/api/login", {}, None, 403),
    ("kept album, no key", "GET", "/api/album/6MH3CAXp8AN8ELrbex18dM/kept", {}, None, 403),
    ("kept artist, no key", "GET", "/api/artist/6MH3CAXp8AN8ELrbex18dM/kept", {}, None, 403),
    ("lyrics, no key", "GET", "/api/lyrics?id=x&name=x", {}, None, 403),
    ("play history, no key", "GET", "/api/history", {}, None, 403),
    ("home, no key", "GET", "/api/home", {}, None, 403),
    ("song lookup, no key", "GET", "/api/track/6MH3CAXp8AN8ELrbex18dM", {}, None, 403),
    ("credits, no key", "GET", "/api/credits/6MH3CAXp8AN8ELrbex18dM", {}, None, 403),
    ("podcasts, no key", "GET", "/api/shows?type=show", {}, None, 403),
    ("a podcast, no key", "GET", "/api/show/6MH3CAXp8AN8ELrbex18dM?type=show", {}, None, 403),
    ("mixes, no key", "GET", "/api/mixes", {}, None, 403),
    ("a radio, no key", "GET", "/api/radio/6MH3CAXp8AN8ELrbex18dM", {}, None, 403),
    ("this week, no key", "GET", "/api/week", {}, None, 403),
    ("kept playlist songs, no key", "GET", "/api/playlist/37i9dQZF1DXcBWIGoYBM5M/kept", {}, None, 403),
    ("short link resolve, no key", "GET", "/api/resolve?url=https://spotify.link/abc123", {}, None, 403),
    ("short link resolve, other host (real key)", "GET", "/api/resolve?url=https://evil.example/abc123",
     {client.KEY_HEADER: KEY}, None, 400),
    ("top lists, website Origin", "GET", "/api/top", {client.KEY_HEADER: KEY, "Origin": "https://evil.example"},
     None, 403),
    ("lyrics timing, website-style simple POST", "POST", "/api/lyrics/offset",
     {"Content-Type": "text/plain", "Origin": "https://evil.example"}, b'{"id":"x","offset_ms":1}', 403),
    ("lyrics with a path in the id (real key)", "GET", "/api/lyrics?id=..%5C..%5Cconfig&name=x",
     {client.KEY_HEADER: KEY}, None, 400),
    ("token with the API key (the page's route only)", "GET", "/token", {client.KEY_HEADER: KEY}, None, 403),
    ("player state with the API key (the page's route only)", "POST", "/bridge/state",
     {client.KEY_HEADER: KEY}, b"{}", 403),
    ("player page (must stay open)", "GET", "/", {}, None, 200),
    ("state with the real key", "GET", "/api/state", {client.KEY_HEADER: KEY}, None, 200),
]

failed = 0
for label, method, path, headers, body, expected in CASES:
    got = status(method, path, headers, body)
    ok = got == expected
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:42} -> {got} (expected {expected})")
print("all access checks passed" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
