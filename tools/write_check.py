"""Find which Spotify write endpoints work for this app, reversibly.

Creates a private playlist "TwistedPair test", adds two tracks, reorders,
removes one, renames it, then unfollows it (which removes it from the
library). Likes a track that is not liked and unlikes it again. For each step
the candidate endpoint shapes are tried in order; the first that works is
reported. Cleanup runs even if a step fails.

Usage: .venv\\Scripts\\python tools\\write_check.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import auth, config  # noqa: E402
from twistedpair.webapi import WebAPI, WebAPIError  # noqa: E402

api = WebAPI(auth.TokenStore(config.load()["client_id"]))
me = api.get("/me")


def attempt(step, candidates):
    """candidates: [(label, callable)]. Returns (label, result) of the first that works."""
    for label, fn in candidates:
        try:
            result = fn()
            print(f"OK   {step:22} {label}")
            return label, result
        except WebAPIError as e:
            print(f"     {step:22} {label} -> {e.status} {e.text[:90]}")
    print(f"FAIL {step:22} no candidate worked")
    return None, None


def items(pid):
    d = api.get(f"/playlists/{pid}/items", {"limit": 50})
    return [x["item"]["uri"] for x in d["items"]], d.get("snapshot_id")


hits = api.get("/search", {"q": "slowdive souvlaki", "type": "track", "limit": 10})["tracks"]["items"]
liked = api.get("/me/library/contains", {"uris": ",".join(t["uri"] for t in hits)})
free = [t for t, l in zip(hits, liked) if not l]
t1, t2 = free[0]["uri"], free[1]["uri"]
print(f"test tracks: {free[0]['name']} | {free[1]['name']} (neither liked)")

pid = None
try:
    _, pl = attempt("create playlist", [
        ("POST /me/playlists", lambda: api.post("/me/playlists", body={"name": "TwistedPair test", "public": False})),
        ("POST /users/{id}/playlists", lambda: api.post(f"/users/{me['id']}/playlists",
                                                       body={"name": "TwistedPair test", "public": False})),
    ])
    if pl:
        pid = pl["id"]
        attempt("add items", [
            ("POST /playlists/{id}/items", lambda: api.post(f"/playlists/{pid}/items", body={"uris": [t1, t2]})),
            ("POST /playlists/{id}/tracks", lambda: api.post(f"/playlists/{pid}/tracks", body={"uris": [t1, t2]})),
        ])
        print(f"     order now: {items(pid)[0] == [t1, t2] and 't1,t2' or items(pid)[0]}")
        attempt("reorder", [
            ("PUT /playlists/{id}/items range", lambda: api.put(f"/playlists/{pid}/items",
                                                               body={"range_start": 1, "insert_before": 0})),
            ("PUT /playlists/{id}/tracks range", lambda: api.put(f"/playlists/{pid}/tracks",
                                                                body={"range_start": 1, "insert_before": 0})),
        ])
        print(f"     order now: {'t2,t1' if items(pid)[0] == [t2, t1] else items(pid)[0]}")
        attempt("remove item", [
            ("DELETE /playlists/{id}/items {items}", lambda: api.delete(f"/playlists/{pid}/items",
                                                                       body={"items": [{"uri": t1}]})),
            ("DELETE /playlists/{id}/items {tracks}", lambda: api.delete(f"/playlists/{pid}/items",
                                                                        body={"tracks": [{"uri": t1}]})),
            ("DELETE /playlists/{id}/tracks {tracks}", lambda: api.delete(f"/playlists/{pid}/tracks",
                                                                         body={"tracks": [{"uri": t1}]})),
        ])
        print(f"     items now: {'t2 only' if items(pid)[0] == [t2] else items(pid)[0]}")
        attempt("insert at position", [
            ("POST /playlists/{id}/items position", lambda: api.post(f"/playlists/{pid}/items",
                                                                    body={"uris": [t1], "position": 0})),
        ])
        print(f"     order now: {'t1,t2 (restored to the front)' if items(pid)[0] == [t1, t2] else items(pid)[0]}")
        attempt("rename", [
            ("PUT /playlists/{id}", lambda: api.put(f"/playlists/{pid}", body={"name": "TwistedPair test renamed"})),
        ])
        print(f"     name now: {api.get(f'/playlists/{pid}')['name']}")

    attempt("like track", [
        ("PUT /me/library?uris", lambda: api.put("/me/library", params={"uris": t1})),
        ("PUT /me/tracks?ids", lambda: api.put("/me/tracks", params={"ids": t1.split(":")[-1]})),
    ])
    print(f"     liked now: {api.get('/me/library/contains', {'uris': t1})}")
    attempt("unlike track", [
        ("DELETE /me/library?uris", lambda: api.delete("/me/library", params={"uris": t1})),
        ("DELETE /me/tracks?ids", lambda: api.delete("/me/tracks", params={"ids": t1.split(":")[-1]})),
    ])
    print(f"     liked now: {api.get('/me/library/contains', {'uris': t1})}")
finally:
    if pid:
        attempt("unfollow (cleanup)", [
            ("DELETE /me/library?uris=playlist", lambda: api.delete("/me/library", params={"uris": f"spotify:playlist:{pid}"})),
            ("DELETE /playlists/{id}/followers", lambda: api.delete(f"/playlists/{pid}/followers")),
        ])
        still = [p["id"] for p in api.get("/me/playlists", {"limit": 50})["items"] if p and p["id"] == pid]
        print(f"     test playlist still in library: {bool(still)}")
