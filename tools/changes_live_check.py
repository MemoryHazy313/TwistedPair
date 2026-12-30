"""Once, against the real Spotify: do the changes the app makes really do what
the tests on the made-up Spotify say? Through the running background player.

A private playlist of its own is made, songs are added, moved, removed and
put back in it, and it is taken out of the library again. Two songs that are
not liked are liked together and unliked. About 35 requests, with a pause
between the steps; it stops at the first refusal and cleans up. Nothing is
played. Repeated runs have got the app blocked by Spotify for 1-2 days, so it
needs --live: once when it is needed, never as part of a test round.

Usage: .venv\\Scripts\\python tools\\changes_live_check.py --live
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client, config  # noqa: E402

NAME = "TwistedPair check (can be deleted)"
FRESH_S = 600           # the likes are tried only when the library was read this short a time ago


class Stop(Exception):
    pass


class Check:
    def __init__(self, ask, pause: float = 2.0, settle: float = 32.0, out=print):
        self.ask, self.pause, self.settle, self.out = ask, pause, settle, out
        self.sleep = time.sleep
        self.making = False
        self.failed, self.pid, self.playlist, self.liked = 0, None, None, []

    def say(self, label: str, ok: bool, detail="") -> None:
        self.failed += not ok
        self.out(f"{'PASS' if ok else 'FAIL'}  {label:74} {detail if not ok else ''}")

    def do(self, op: str, **body) -> dict:
        """One change. A refusal ends the run: nothing is tried again here."""
        time.sleep(self.pause)
        try:
            answer = self.ask("POST", "/api/library/action", {"op": op, **body})
        except client.DaemonError as e:
            raise Stop(f"{op}: {e} (kind {e.kind}, status {e.status}, retry after {e.retry_after})") from e
        except client.DaemonDown as e:
            raise Stop(f"{op}: no answer from the player ({e})") from e
        return answer

    def rows(self) -> list:
        time.sleep(self.pause)
        try:
            return [t["uri"] for t in self.ask("GET", f"/api/playlist/{self.pid}")["tracks"]]
        except (client.DaemonError, client.DaemonDown) as e:
            raise Stop(f"reading the playlist: {e}") from e

    def run(self) -> int:
        lib = {k: self.ask("GET", f"/api/library/{k}")["items"] for k in ("liked", "in_playlists")}
        songs = [t for t in lib["liked"] if t.get("uri", "").startswith("spotify:track:")][:6]
        have = {t["uri"] for t in lib["liked"]} | {f"spotify:track:{t.get('liked_id')}" for t in lib["liked"]}
        # only what is surely not liked: by a look at the whole library a moment ago, else a like made on the
        # phone since would be taken away
        fresh = time.time() - (self.ask("GET", "/api/library/liked").get("refreshed_at") or 0) < FRESH_S
        new = list({t["uri"]: t for t in lib["in_playlists"] if t.get("uri", "").startswith("spotify:track:")
                    and t["uri"] not in have and not t.get("is_local")}.values())[:2] if fresh else []
        if len(songs) < 6:
            raise Stop("not enough liked songs to try with")
        a, b, c, d, e, f = songs
        u = [t["uri"] for t in songs]
        try:
            self.making = True
            r = self.do("make_playlist", name=NAME, tracks=[a, b, c, d, e])
            self.playlist = r["playlist"]
            self.pid, self.making = self.playlist["id"], False
            if r.get("left") or r.get("why"):
                raise Stop(f"the playlist was made, its songs were refused: {r.get('why')}")
            self.say("a playlist is made with its songs in one go", len(r["added"]) == 5 and not r.get("left"), r.get("why"))
            self.say("...in their order", self.rows() == u[:5])
            r = self.do("add_rows", id=self.pid, tracks=[a], before={"pos": 2, "uri": u[2], "after": u[1]}, new_only=False)
            self.do("add_rows", id=self.pid, tracks=[f], before=None, new_only=True)
            want = [u[0], u[1], u[0], u[2], u[3], u[4], u[5]]
            self.say("a second copy between two songs, another at the end", self.rows() == want, self.rows())
            r = self.do("add_rows", id=self.pid, tracks=[b], before=None, new_only=True)
            self.say("a song that is there already is not added again", not r["added"] and r["there"] == 1, r)
            r = self.do("take_rows", id=self.pid, rows=[{"uri": u[0], "pos": 2}])
            self.say("one copy of two is taken out", len(r["taken"]) == 1 and not r.get("late"), r)
            self.say("...and the other one stays where it was", self.rows() == u, self.rows())
            taken = r["taken"]
            self.do("put_rows", id=self.pid, rows=[{"pos": t["pos"], "track": t["track"]} for t in taken])
            self.say("undone, it is back at its place", self.rows() == want, self.rows())
            r = self.do("move_rows", id=self.pid, rows=[{"uri": u[3], "pos": 4}, {"uri": u[4], "pos": 5}],
                        before={"pos": 0, "uri": u[0], "after": None})
            self.say("two songs go to the top together", self.rows() == [u[3], u[4], u[0], u[1], u[0], u[2], u[5]], self.rows())
            self.do("move_rows", id=self.pid, rows=[{"uri": m["uri"], "pos": m["to"], "to": m["from"]} for m in r["moved"]],
                    if_there=True)
            self.say("...and back", self.rows() == want, self.rows())
            self.out(f"      waiting {self.settle:.0f} s: then the player compares its copy with Spotify's own list")
            time.sleep(self.settle)
            self.say("Spotify's own list is the same", self.rows() == want, self.rows())
            self.do("remove_playlist", playlist=self.playlist)
            self.do("restore_playlist", playlist={**self.playlist, "at": 0})
            mine = [p["id"] for p in self.ask("GET", "/api/library/playlists")["items"]]
            self.say("a playlist that was removed comes back", self.pid in mine)
            if len(new) == 2:
                self.liked = new                # until the answer says otherwise: whatever ends this, they are taken back
                try:
                    r = self.do("save", uris=[t["uri"] for t in new], items=new)
                except Stop as e:
                    why = e.__cause__
                    if isinstance(why, client.DaemonError) and 400 <= (why.status or 0) < 500:     # a clear refusal
                        done = (why.part or {}).get("done") or []
                        self.liked = [t for t in new if t["uri"] in done]
                    raise
                self.liked = [t for t in new if t["uri"] in r["done"]]
                self.say("two songs are liked in one request", sorted(r["done"]) == sorted(t["uri"] for t in new), r)
                r = self.do("unsave", uris=[t["uri"] for t in new], items=new)
                self.say("...and unliked", sorted(r["done"]) == sorted(t["uri"] for t in new), r)
                self.liked = []
            else:
                self.out("NOTE  likes were not tried: " + ("no two songs that are not liked are known" if fresh else
                                                           "the library was read too long ago to be sure what is liked"))
        finally:
            self.clean_up()
        return self.failed

    def clean_up(self) -> None:
        """What is left of the check, taken back; what cannot be is named."""
        if self.making and self.pid is None:    # asked for, and no answer came: is it there?
            self.sleep(30)
            try:
                found = [p for p in self.ask("GET", "/api/library/playlists")["items"] if p.get("name") == NAME]
            except (client.DaemonError, client.DaemonDown):
                found = []
            if found:
                self.playlist, self.pid = found[0], found[0]["id"]
            else:
                self.failed += 1
                self.out(f"FAIL  it is not known whether the playlist '{NAME}' was made: look for it at Spotify")
        for left, op, body, what in ((bool(self.liked), "unsave", {"uris": [t["uri"] for t in self.liked], "items": self.liked},
                                      "the likes of " + ", ".join(t.get("name") or "?" for t in self.liked)),
                                     (self.pid is not None, "remove_playlist", {"playlist": self.playlist},
                                      f"the playlist '{NAME}'")):
            for again in (True, False) if left else ():
                try:
                    self.do(op, **body)
                    self.out(f"      taken back: {what}")
                    break
                except (Stop, client.DaemonDown) as e:
                    wait = getattr(e.__cause__, "retry_after", None)
                    if again and wait and wait <= 300:      # as long as Spotify asked, and then once: no more than that
                        self.out(f"      waiting {wait:.0f} s, as Spotify asks, to take back {what}")
                        self.sleep(wait + 5)
                        continue
                    self.failed += 1
                    self.out(f"FAIL  LEFT BEHIND: {what} ({e})")
                    break


def main() -> int:
    if "--live" not in sys.argv:
        print("Not run: this one asks the real Spotify, and repeated runs got the app blocked for 1-2 days. "
              "Add --live to run it once.")
        return 2
    port = int(config.load()["port"])

    def ask(method, path, body=None):
        return client.call(port, method, path, body, timeout=120)
    st = ask("GET", "/api/state")
    now = st.get("now") or {}
    if not st.get("logged_in") or not st["library"]["read"] or st.get("online") is False or st["library"].get("owed"):
        print("Not run: the player is not logged in, not online or not ready yet.")
        return 2
    if now.get("uri") and not now.get("paused"):
        print("Not run: music is playing.")
        return 2
    check = Check(ask)
    try:
        failed = check.run()
    except Stop as e:
        print(f"STOPPED at the first refusal: {e}")
        failed = check.failed + 1
    print("ALL PASSED" if not failed else f"{failed} FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
