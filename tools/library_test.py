"""Read-only check of the daemon's library routes against Spotify's own totals.

Needs the daemon running. Changes nothing on the account, but it asks the real
Spotify with the user's login: repeated runs have got the app blocked for 1-2
days. So it needs --live: once when it is needed, never in a test round.
Usage: .venv\\Scripts\\python tools\\library_test.py --live
"""

import sys
import time
from pathlib import Path

if "--live" not in sys.argv:
    sys.exit("Not run: this one asks the real Spotify, and repeated runs got the app blocked for 1-2 days. "
             "Add --live to run it once.")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import auth, client, config  # noqa: E402
from twistedpair.webapi import WebAPI  # noqa: E402

PORT = int(config.load()["port"])
api = WebAPI(auth.TokenStore(config.load()["client_id"]))
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:46} {detail}")


def call(path):
    return client.call(PORT, "GET", path, timeout=60)


# wait for the first background refresh
for _ in range(60):
    if call("/api/library/liked")["updated"]:
        break
    time.sleep(1)

totals = {
    "liked": api.get("/me/tracks", {"limit": 1})["total"],
    "playlists": api.get("/me/playlists", {"limit": 1})["total"],
    "albums": api.get("/me/albums", {"limit": 1})["total"],
    "artists": api.get("/me/following", {"type": "artist", "limit": 1})["artists"]["total"],
}
lib = {k: call(f"/api/library/{k}")["items"] for k in totals}
for k, total in totals.items():
    check(f"{k}: count matches Spotify", len(lib[k]) == total, f"{len(lib[k])} / {total}")

t = lib["liked"][0]
check("liked track shape", all(k in t for k in ("id", "uri", "name", "artists", "album", "duration")),
      f"{t['name']} - {t['artists'][0]['name']}")

sample = [x["uri"] for x in lib["liked"][:20]]
check("liked set agrees with /me/library/contains",
      all(api.get("/me/library/contains", {"uris": ",".join(sample)})), f"{len(sample)} sampled")

for p in lib["playlists"]:
    d = call(f"/api/playlist/{p['id']}")
    if p["own"] or p["collaborative"]:
        check(f"own playlist lists fully: {p['name'][:22]}", d["readable"] and len(d["tracks"]) <= (p["total"] or 0)
              and len(d["tracks"]) >= (p["total"] or 0) - 2, f"{len(d['tracks'])} / {p['total']}")
    else:
        check(f"other's playlist reported unreadable: {p['name'][:16]}", d["readable"] is False, "plays as a whole only")

a = lib["albums"][0]
d = call(f"/api/album/{a['id']}")
check("album page", len(d["tracks"]) == d["album"]["total_tracks"], f"{a['name']}: {len(d['tracks'])} tracks")

ar = lib["artists"][0]
d = call(f"/api/artist/{ar['id']}")
check("artist page: discography + tracks", d["albums_total"] >= len(d["albums"]) and len(d["albums"]) <= 10,
      f"{ar['name']}: {d['albums_total']} releases, {len(d['tracks'])} tracks via search")
if d["albums_total"] > 10:
    d2 = call(f"/api/artist/{ar['id']}?offset=10")
    check("artist discography page 2", bool(d2["albums"]) and d2["albums"][0]["id"] != d["albums"][0]["id"])

s1 = call("/api/search?q=slowdive&type=track")
s2 = call("/api/search?q=slowdive&type=track&offset=10")
check("search pages beyond 10", len(s1["items"]) == 10 and s2["items"] and s2["items"][0]["id"] != s1["items"][0]["id"],
      f"total {s1['total']}")
for kind in ("album", "artist", "playlist"):
    r = call(f"/api/search?q=slowdive&type={kind}")
    check(f"search {kind}s", bool(r["items"]), f"{len(r['items'])} of {r['total']}")

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
