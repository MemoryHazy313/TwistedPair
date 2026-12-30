r"""Offline checks that the app asks Spotify as little as it can:
- a long 429 is remembered per endpoint and nothing is sent until it ends,
- the library refresh re-reads only the lists whose size or newest entry
  changed (everything when forced).
Usage: .venv\Scripts\python tools\quota_test.py
"""
import io
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import library, webapi  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


class Tokens:
    def access_token(self):
        return "t"

    def force_refresh(self, used=None):
        pass


sent = []


def fake_urlopen(req, timeout=15):
    sent.append(req.full_url)
    raise HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "5000"}, io.BytesIO(b""))


webapi.urlopen = fake_urlopen
api = webapi.WebAPI(Tokens())
aid = "6XVOloBtqazlT9fufDyyZV"
for _ in range(3):
    try:
        api.get(f"/artists/{aid}/albums", background=True)
    except webapi.WebAPIError as e:
        last = e
check("a long 429 is asked once, then refused without asking", len(sent) == 1 and last.status == 429, f"{len(sent)} sent")
check("...for every id of that endpoint", api.blocked_for("/artists/1VPmR4DJC1PlOtd0IADAO0/albums") > 4000)
check("other endpoints are still asked", api.blocked_for("/me/tracks") == 0)
api.blocked[webapi.endpoint(f"/artists/{aid}/albums")] = time.time() - 1
check("the block ends when Spotify said", api.blocked_for(f"/artists/{aid}/albums") == 0)


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.liked_total = 3

    def get(self, path, params=None, background=False):
        self.calls.append(path)
        if path == "/me/tracks":
            return {"total": self.liked_total, "items": [{"added_at": "x", "track": {"id": "t1"}}]}
        if path == "/me/albums":
            return {"total": 1, "items": [{"added_at": "y", "album": {"id": "a1"}}]}
        if path == "/me/following":
            return {"artists": {"total": 2, "items": [{"id": "r1"}], "next": None}}
        if path == "/me":
            return {"id": "me"}
        raise AssertionError(path)

    def pages(self, path, params=None, limit=50, key=None, max_items=None, background=False, strict=False):
        self.calls.append(path + " (all)")
        return []


# the library must not read or write the user's caches
tmp = Path(tempfile.mkdtemp())
library.config.LIBRARY_CACHE = tmp / "library.json"
library.config.RELEASES_CACHE = tmp / "releases.json"
library.config.PLAYLISTS_CACHE = tmp / "playlists.json"
fake = FakeAPI()
lib = library.Library(fake)
lib.refresh()
first = list(fake.calls)
check("the first refresh reads every list", all(f"{p} (all)" in first for p in ("/me/tracks", "/me/albums",
                                                                                "/me/playlists")), first)
fake.calls.clear()
lib.refresh()
check("nothing changed: one small request per list, only playlists re-read",
      fake.calls == ["/me/tracks", "/me/playlists (all)", "/me/albums", "/me/following"], fake.calls)
fake.calls.clear()
fake.liked_total = 4
lib.refresh()
check("a new liked song: liked songs re-read, nothing else",
      "/me/tracks (all)" in fake.calls and "/me/albums (all)" not in fake.calls, fake.calls)
fake.calls.clear()
lib.refresh(force=True)
check("forced (the user asked): everything re-read", "/me/albums (all)" in fake.calls and
      "/me/tracks (all)" in fake.calls, fake.calls)


# ---------- playlists: kept by snapshot_id, read again only when they changed ----------
class PlaylistAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        self.snapshot = "s1"

    def get(self, path, params=None, background=False):
        if path == "/playlists/p1":
            self.calls.append(path)
            return {"id": "p1", "uri": "spotify:playlist:p1", "name": "One", "owner": {"id": "me"},
                    "snapshot_id": self.snapshot, "items": {"total": 1}}
        return super().get(path, params, background)

    def pages(self, path, params=None, limit=50, key=None, max_items=None, background=False, strict=False):
        self.calls.append(path + " (all)")
        if path == "/me/playlists":
            return [{"id": "p1", "uri": "spotify:playlist:p1", "name": "One", "owner": {"id": "me"},
                     "snapshot_id": self.snapshot, "items": {"total": 1}}]
        if path == "/playlists/p1/items":
            return [{"added_at": "z", "item": {"type": "track", "uri": f"spotify:track:{self.snapshot}",
                                               "id": self.snapshot, "name": "Song"}}]
        return []


fake = PlaylistAPI()
lib = library.Library(fake)
check("a playlist never read has no kept copy", lib.kept_playlist("p1") == {})
first = lib.playlist("p1")
check("the first open reads the playlist and its songs", fake.calls == ["/playlists/p1", "/playlists/p1/items (all)"]
      and first["tracks"][0]["id"] == "s1", fake.calls)
fake.calls.clear()
again = lib.playlist("p1")
check("opened again unchanged: one request, the kept songs", fake.calls == ["/playlists/p1"]
      and again["tracks"] == first["tracks"], fake.calls)
check("the kept copy is there without asking Spotify", lib.kept_playlist("p1").get("tracks") == first["tracks"])
lib.flush_playlists()            # the write waits for a burst of reads; a stop does it at once
check("...and is kept on disk for the next start", library.Library(fake).kept_playlist("p1").get("snapshot_id") == "s1")
fake.calls.clear()
fake.snapshot = "s2"
changed = lib.playlist("p1")
check("changed elsewhere (a new snapshot): the songs are read again", "/playlists/p1/items (all)" in fake.calls
      and changed["tracks"][0]["id"] == "s2", fake.calls)
lib.forget_playlist("p1")
check("a change made here forgets the kept songs", lib.kept_playlist("p1") == {})
lib.refresh()
fake.calls.clear()
stop = __import__("threading").Event()
library.PLAYLIST_READ_STEP = 0
lib.read_playlists_ahead(stop)
check("the read-ahead reads a playlist whose kept copy is missing or old", fake.calls == ["/playlists/p1/items (all)"]
      and lib.kept_playlist("p1").get("snapshot_id") == "s2", fake.calls)
fake.calls.clear()
lib.read_playlists_ahead(stop)
check("...and nothing when every kept copy is current", fake.calls == [], fake.calls)
shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASSED" if not failed else f"{failed} FAILED")
