"""Tests for the lyrics module.

Offline by default: LRC parsing, the fuzzy matcher, hit ranking, the cache
(in a temporary folder) and the daemon's lyrics routes, called in-process on a
Daemon object that is never started (no server, no audio shell, the running
daemon and playback are not touched).
With --live it also looks real songs up in LRCLIB and YouTube Music
(read-only requests; results go to a temporary folder, not the app's cache).

Usage: .venv\\Scripts\\python tools\\lyrics_test.py [--live]
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config, lyrics  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:58} {detail}")


# ---------- LRC ----------
lrc = "[ar: x]\n[00:01.50]one\n[00:02.250]two\n[00:03]three\n[00:10.00][00:20.00]chorus\n[00:04.00]\n[00:05.00]  "
got = lyrics.parse_lrc(lrc)
check("LRC: 2- and 3-digit fractions, none, tags skipped",
      got[:3] == [(1500, "one"), (2250, "two"), (3000, "three")], f"{got[:3]}")
check("LRC: a line with two time stamps appears twice", [t for t, x in got if x == "chorus"] == [10000, 20000])
check("tidy: empty lines collapse to one break, none at the ends",
      lyrics.tidy([(0, ""), (1, "a"), (2, ""), (3, "♪"), (4, "b"), (5, "")]) == [[1, "a"], [2, ""], [4, "b"]])

# ---------- matching ----------
check("token_set_ratio: same words in any order", lyrics.token_set_ratio("a b c", "c b a") == 100)
check("norm drops Spotify's ' - Remastered 2011'", lyrics.norm("Bohemian Rhapsody - Remastered 2011") == "bohemian rhapsody")
check("clean_title drops brackets and dash parts", lyrics.clean_title("Song (feat. X) - Live") == "Song")
song = {"id": "abc", "name": "Mr. Brightside", "artists": ["The Killers"], "album": "Hot Fuss", "duration": 222973}
hits = [("Mr. Brightside (Live)", ["The Killers"], 240, "live"),
        ("Mr Brightside", ["Some Cover Band"], 223, "cover"),
        ("Mr. Brightside", ["The Killers"], 260, "other cut"),
        ("Mr. Brightside", ["The Killers"], 223, "studio")]
ranked = [h[3] for h in lyrics.rank(song, hits)]
check("rank: wrong artist rejected, studio and right length first",
      ranked == ["studio", "other cut", "live"], f"{ranked}")
check("an artist inside 'BONES;grayera' or 'A feat. B' matches",
      lyrics.match_score("Seiko", ["BONES"], "Seiko (Explicit)", ["BONES;grayera"]) == 100
      and lyrics.match_score("X", ["B"], "X", ["A feat. B"]) == 100)
check("rank: nothing matching gives nothing", lyrics.rank(song, [("Other", ["Nobody"], 223, 1)]) == [])

# ---------- cache ----------
tmp = Path(tempfile.mkdtemp(prefix="lyrics_test_"))
store = lyrics.LyricsStore(tmp)
calls = []
answer = {"status": "found", "source": "test", "synced": [[0, "x"]], "plain": ["x"]}


def fake_find(s):
    calls.append(s["id"])
    time.sleep(0.3)
    return dict(answer)


real_find, lyrics.find = lyrics.find, fake_find
try:
    store.get({**song, "id": "t1"}, wait=False)                     # prefetch...
    e = store.get({**song, "id": "t1"})                             # ...and a caller asking meanwhile
    check("a lookup in progress is shared, not repeated", calls == ["t1"] and e["status"] == "found", f"{calls}")
    store.get({**song, "id": "t1"})
    check("a cached result is not looked up again", calls == ["t1"])
    store.set_offset("t1", 750)
    old = json.loads((tmp / "t1.json").read_text(encoding="utf-8"))
    old["fetched_at"] = 0
    old["synced"] = None                                             # plain-only and old: asked again
    (tmp / "t1.json").write_text(json.dumps(old), encoding="utf-8")
    e = store.get({**song, "id": "t1"})
    check("a refreshed result keeps the timing nudge", calls == ["t1", "t1"] and e["offset_ms"] == 750)
    answer = {"status": "error", "source": None, "synced": None, "plain": None}
    store.get({**song, "id": "t2"})
    check("a failed lookup is not cached", not (tmp / "t2.json").exists())
    for bad in ("..\\config", "a/b", "", "x" * 65):
        try:
            store.get({**song, "id": bad})
            ok = False
        except ValueError:
            ok = True
        check(f"track id {bad[:12]!r} refused", ok)

    # ---------- daemon routes, in-process ----------
    from twistedpair.daemon import Daemon
    d = Daemon({**config.DEFAULTS, "port": 5999, "tray": False})
    d.lyrics = store
    answer = {"status": "found", "source": "test", "synced": [[0, "y"]], "plain": ["y"]}
    headers = {"Host": "127.0.0.1:5999", KEY_HEADER: d.api_key}
    q = {"id": "t3", "name": "Song", "artists": json.dumps(["A", "B"]), "album": "Al", "duration": "1000"}
    status, body, _ = d.handle("GET", "/api/lyrics", q, b"", headers)
    check("GET /api/lyrics answers with the lyrics", status == 200 and json.loads(body)["source"] == "test",
          f"{status} {body[:80]}")
    status, _, _ = d.handle("GET", "/api/lyrics", q, b"", {"Host": "127.0.0.1:5999"})
    check("GET /api/lyrics without the key is refused", status == 403)
    status, _, _ = d.handle("POST", "/api/lyrics/offset", {}, b'{"id": "t3", "offset_ms": -500}', headers)
    check("POST /api/lyrics/offset saves the nudge", status == 200 and store.cached("t3")["offset_ms"] == -500)
    status, _, _ = d.handle("POST", "/api/lyrics/offset", {}, b'{"id": "nope", "offset_ms": 1}', headers)
    check("...and refuses a track without lyrics", status == 400)
    status, _, _ = d.handle("GET", "/api/lyrics", {**q, "artists": '"A"'}, b"", headers)
    check("artists that are not a list are refused", status == 400)
    status, body, _ = d.handle("GET", "/api/state", {}, b"", headers)
    check("state carries state_age for exact lyric timing", "state_age" in json.loads(body))
finally:
    lyrics.find = real_find

# ---------- live sources (read-only) ----------
if "--live" in sys.argv:
    live = [
        ({"name": "Mr. Brightside", "artists": ["The Killers"], "album": "Hot Fuss", "duration": 222973}, "synced"),
        ({"name": "Bohemian Rhapsody - Remastered 2011", "artists": ["Queen"],
          "album": "A Night At The Opera (2011 Remaster)", "duration": 354320}, "synced"),
        ({"name": "Группа крови", "artists": ["КИНО"], "album": "Группа крови", "duration": 286000}, "synced"),
        ({"name": "Clair de lune", "artists": ["Claude Debussy"], "album": "", "duration": 300000}, "instrumental"),
        ({"name": "Zzyzx Quantum Marmalade", "artists": ["Nobody Whatsoever"], "album": "", "duration": 200000}, "none"),
    ]
    for s, want in live:
        t0 = time.time()
        r = lyrics.find(s)
        kind = "synced" if r.get("synced") else r["status"]
        check(f"live: {s['name'][:30]} -> {want}", kind == want, f"{kind} from {r['source']} in {time.time() - t0:.1f}s")
    for name, fn in lyrics.SOURCES:
        r = fn(live[0][0], "Mr. Brightside", "The Killers", False)
        check(f"live source {name} finds synced lyrics", bool(r and r.get("synced")))

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
