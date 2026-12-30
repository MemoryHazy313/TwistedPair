"""Stand-in answers for the daemon routes that ask Spotify's Web API, built
from the library the daemon already has cached (GET /api/library/*, which
never calls Spotify). Headless UI tests use it so a test run makes no Web API
calls: each full run used to make dozens of live searches and artist lookups,
enough to get the app rate-limited for hours (2026-11-12).

    answer(path, local_get) -> response dict, or None for a route served
    locally (state, library cache, play log, lyrics, covers), which the
    caller passes through to the real daemon.

A route that is neither faked here nor known to be local raises LiveCall,
so a new Spotify-backed route cannot slip into the tests unnoticed.
"""

import re
from urllib.parse import parse_qs, urlsplit

SEARCH_LIMIT = 10                       # library.SEARCH_LIMIT
LOCAL = ("/api/state", "/api/events", "/api/library/", "/api/home", "/api/history", "/api/top", "/api/week", "/api/mixes", "/api/lyrics",
         "/api/cover", "/api/log")


class LiveCall(Exception):
    pass


class OfflineSpotify:
    def __init__(self):
        self.lib = None
        self.calls = []                 # (path) answered here, for the summary

    def load(self, local_get) -> dict:
        if self.lib is None:
            self.lib = {k: local_get(f"/api/library/{k}").get("items") or []
                        for k in ("liked", "playlists", "albums", "artists")}
            # albums and artists named by the liked songs, so pages have something to show
            albums = {a["id"]: a for a in self.lib["albums"]}
            for t in self.lib["liked"]:
                alb = t.get("album") or {}
                if alb.get("id") and alb["id"] not in albums:
                    albums[alb["id"]] = {"id": alb["id"], "uri": alb.get("uri"), "name": alb.get("name") or "",
                                         "artists": t["artists"], "year": alb.get("year") or "",
                                         "total_tracks": 0, "type": "album", "image": alb.get("image"),
                                         "added_at": None}
            self.lib["all_albums"] = list(albums.values())
        return self.lib

    def answer(self, path: str, local_get):
        if path.startswith("/api/login"):       # the daemon would open the browser: never from a test
            self.calls.append(path)
            return {"error": "no login from a test"}
        if path.startswith("/api/lyrics?"):     # a test's pretended song: no lookup at LRCLIB, nothing cached
            tid = parse_qs(urlsplit(path).query).get("id", [""])[0]
            if not re.fullmatch(r"[0-9A-Za-z]{22}", tid):
                return {"status": "none", "source": None, "synced": None, "plain": None, "offset_ms": 0}
        parts = urlsplit(path)
        route, q = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        if route.startswith(LOCAL):
            return None
        lib = self.load(local_get)
        self.calls.append(route)
        segs = route.strip("/").split("/")
        if route == "/api/search":
            kind = q.get("type", "track")
            pool = {"track": lib["liked"], "album": lib["all_albums"], "artist": lib["artists"],
                    "playlist": lib["playlists"]}[kind]
            offset = int(q.get("offset") or 0)
            return {"items": pool[offset:offset + SEARCH_LIMIT], "total": len(pool), "offset": offset}
        if len(segs) == 3 and segs[1] == "track":
            known = next((t for t in lib["liked"] if t["id"] == segs[2]), None)
            return known or {**lib["liked"][0], "id": segs[2], "uri": f"spotify:track:{segs[2]}"}
        if len(segs) == 4 and segs[1] in ("album", "artist") and segs[3] == "kept":
            return {}                           # nothing kept: the page waits for the answer, as the first time
        if len(segs) == 3 and segs[1] == "album":
            album = next((a for a in lib["all_albums"] if a["id"] == segs[2]), None) or lib["all_albums"][0]
            tracks = [t for t in lib["liked"] if (t.get("album") or {}).get("id") == album["id"]] or lib["liked"][:5]
            return {"album": album, "tracks": tracks}
        if len(segs) == 3 and segs[1] == "artist":
            artist = next((a for a in lib["artists"] if a["id"] == segs[2]), None) or lib["artists"][0]
            mine = lambda x: any(a.get("id") == artist["id"] for a in x.get("artists") or [])  # noqa: E731
            albums = [a for a in lib["all_albums"] if mine(a)]
            offset = int(q.get("offset") or 0)
            if q.get("part") == "songs":
                return {"artist": artist, "part": "songs", "tracks": [t for t in lib["liked"] if mine(t)][:SEARCH_LIMIT]}
            if q.get("part") == "releases":
                return {"artist": artist, "part": "releases", "albums": albums[:SEARCH_LIMIT], "albums_total": len(albums),
                        "albums_offset": 0, "albums_limited": None}
            return {"artist": artist, "albums": albums[offset:offset + SEARCH_LIMIT], "albums_total": len(albums),
                    "albums_offset": offset, "tracks": [t for t in lib["liked"] if mine(t)][:SEARCH_LIMIT] if not offset
                    else [], "albums_limited": None}
        if len(segs) in (3, 4) and segs[1] == "playlist" and segs[3:] in ([], ["kept"]):
            # .../kept is the daemon's last read (no Spotify call); answered here too, the same
            # songs, so a test sees the kept copy first whatever daemon is running
            kept = {"kept": True} if segs[3:] else {}
            meta = next((p for p in lib["playlists"] if p["id"] == segs[2]), None)
            if meta is None:
                return {} if kept else {"error": "no such playlist"}
            if not meta.get("own") and not meta.get("collaborative"):
                return {"playlist": meta, "readable": False, "tracks": [], **kept}     # Spotify refuses others' (403)
            return {"playlist": meta, "readable": True, "tracks": lib["liked"][:40], **kept}
        if route == "/api/devices":
            return {"devices": [{"id": "offline-test-device", "name": "TwistedPair", "type": "Computer",
                                 "is_active": True, "volume_percent": 50, "supports_volume": True}]}
        if route == "/api/queue":
            return {"handed_over": None, "items": [], "now": local_get("/api/state").get("now"), "then": []}
        raise LiveCall(f"{route} would ask Spotify; add a stand-in to tools/offline_spotify.py")
