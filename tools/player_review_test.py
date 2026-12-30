"""What the code review of the player side found (2026-12-30), each as a
check. Everything is made up: no daemon, no Spotify, a folder of its own.

Usage: .venv\\Scripts\\python tools\\player_review_test.py
"""

import json
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-review-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import auth, config, daemon as dmod, library, secretstore, webapi  # noqa: E402

assert "twistedpair-review-" in str(config.APP_DIR), config.APP_DIR
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:84} {detail if not ok else ''}")


class Tokens:
    def access_token(self):
        return "t"

    def force_refresh(self, used=None):
        return "t"


def unsure(method, fault):
    def no(req, timeout=None):
        raise fault(req)
    webapi.urlopen, real = no, webapi.urlopen
    try:
        webapi.WebAPI(Tokens()).request(method, "/playlists/x")
    except webapi.WebAPIError as e:
        return e.unsure
    finally:
        webapi.urlopen = real


def answer(code):
    import io
    return lambda req: urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b""))


check("a look Spotify did not answer has changed nothing", unsure("GET", answer(503)) is False
      and unsure("GET", lambda r: TimeoutError()) is False)
check("a change it did not answer may have been made", unsure("PUT", answer(503)) is True
      and unsure("POST", lambda r: TimeoutError()) is True)

# ---------- the login file ----------
config.APP_DIR.mkdir(parents=True, exist_ok=True)
login = {"access_token": "a", "refresh_token": "r", "expires_at": 0}
secretstore.save_json(config.TOKEN_FILE, login)
real_load, tries = secretstore.load_json, []


def held(path):
    tries.append(1)
    if len(tries) < 4:
        raise PermissionError(13, "in use", str(path))
    return real_load(path)


secretstore.load_json = held
store = auth.TokenStore("cid")
check("a login file held for a moment at the start is read again", store.logged_in and len(tries) == 4, len(tries))
tries.clear()
auth.WRITE_AGAIN_S, was = 0.2, auth.WRITE_AGAIN_S
secretstore.load_json = lambda path: (_ for _ in ()).throw(PermissionError(13, "in use", str(path)))
store = auth.TokenStore("cid")
check("held for longer, it is not a login that has ended", not store.logged_in and not store.needs_login)
secretstore.load_json = real_load
time.sleep(0.6)
check("...and is there as soon as the file opens", store.logged_in)
secretstore.load_json = lambda path: (_ for _ in ()).throw(PermissionError("DPAPI says no"))
check("a file that cannot be decrypted is one", auth.TokenStore("cid").needs_login == "login")
secretstore.load_json = real_load

store = auth.TokenStore("cid")
with open(config.TOKEN_FILE, "rb"):                     # a virus scanner
    store.clear()
    kept = config.TOKEN_FILE.exists()
check("logged out while the file is held: it goes as soon as it can", kept and not store.logged_in)
time.sleep(0.6)
check("...and no login is left for the next start", not config.TOKEN_FILE.exists() and not auth.TokenStore("cid").logged_in)
secretstore.save_json(config.TOKEN_FILE, login)
store = auth.TokenStore("cid")
auth.WRITE_AGAIN_S = 60
with open(config.TOKEN_FILE, "rb"):
    store.clear()
store.finish()
check("...or when the player stops", not config.TOKEN_FILE.exists())
auth.WRITE_AGAIN_S = was

# ---------- files written late ----------
path = config.APP_DIR / "late.json"
late = library.LateFile(lambda: path, lambda: {"a": [1]}, 0.1)
path.write_text("{}", encoding="utf-8")
with open(path, "rb"):
    late.now()
    first = json.loads(path.read_text(encoding="utf-8"))
end = time.time() + 5
while time.time() < end and late.read() != {"a": [1]}:
    time.sleep(0.05)
check("a file that could not be written is written later", first == {} and late.read() == {"a": [1]}, first)
late.drop()

# ---------- likes ----------


class Api:
    online = True

    def __init__(self, bad):
        self.bad, self.calls = bad, []


bad = "spotify:track:" + "7".zfill(22)
uris = ["spotify:track:" + str(i).zfill(22) for i in range(40)]
lib = library.Library(Api(bad))


def some(us, saved, items):
    lib.api.calls.append(list(us))
    if bad in us:
        raise webapi.WebAPIError(400, "no")


lib._set_some = some
try:
    lib.set_many(uris, True)
    err = None
except webapi.WebAPIError as e:
    err = e
check("one song Spotify refuses costs a few requests, not one per song", len(lib.api.calls) <= 13, len(lib.api.calls))
check("...the others are all liked, the first on top", err is not None and err.left == [bad]
      and err.part["done"] == [u for u in reversed(uris) if u != bad] or
      sorted(err.part["done"]) == sorted(u for u in uris if u != bad), err)

# ---------- the library's numbers ----------
lib = library.Library(Api(None))
own = [{"id": p, "own": True, "name": p, "uri": p} for p in ("p", "q")]
lib.data["playlists"] = own
lib.playlists_kept.update({p["id"]: {"tracks": [], "playlist": p} for p in own})
lib.by_playlist = {"p": [], "q": []}
lib.me = {"id": "me"}
lib.fingerprint = lambda kind: None
lib.read_me = lambda: None
lib.fetch = lambda kind: {"playlists": own[:1]}.get(kind, [])
before, over = lib.changed["in_playlists"], lib.refreshes
lib.library_file.now = lambda: None
lib.refresh(kinds=("playlists",))
check("a playlist removed elsewhere takes its songs out of the search", lib.changed["in_playlists"] > before)
check("a refresh that changed nothing is over all the same", lib.refreshes > over and "refreshes" in lib.get("liked"))

# ---------- the player ----------
check("a daemon waits longer for the port than one that is ending may need",
      dmod.OTHER_DAEMON_WAIT > 2 * dmod.LAST_CHANGE_WAIT)
script = (Path(__file__).resolve().parent / "restart_daemon.ps1").read_text(encoding="utf-8")
check("and the restart script does not cut it off", "-lt 90; $i++" in script)
d = dmod.Daemon({**config.DEFAULTS, "client_id": "cid", "port": 5999, "tray": False})
d.note_change = lambda: None
d.shell = type("Shell", (), {"is_alive": lambda self: False, "proc": None, "stop": lambda self: None,
                             "start": lambda self: (_ for _ in ()).throw(OSError("blocked"))})()
dmod.widevine_ready = lambda folder: False
d.started = time.time() - 300
d.start_shell()
check("a browser that did not start is tried again, download or not", d.trouble_words == "browser_failed" and d.restart_due())
d.last_restart = time.time()
check("...after a pause", not d.restart_due())
d.trouble = d.trouble_words = None
d.last_restart = time.time()
check("a browser just chosen is left alone while it starts", not d.restart_due())

# ---------- the second review ----------
secretstore.save_json(config.TOKEN_FILE, login)
store = auth.TokenStore("cid")
auth.WRITE_AGAIN_S = 60
with open(config.TOKEN_FILE, "rb"):
    store.clear()
    store.set({"access_token": "b", "refresh_token": "r3", "expires_in": 3600})
store.finish()
check("a login made after a logout that could not delete the file is kept", secretstore.load_json(config.TOKEN_FILE)
      ["refresh_token"] == "r3")
came = []
auth.WRITE_AGAIN_S = 0.2
secretstore.load_json = lambda path: (_ for _ in ()).throw(PermissionError(13, "in use", str(path)))
store = auth.TokenStore("cid")
store.on_read = lambda: came.append(store.logged_in)
check("a login that cannot be read yet is said to be on its way", store.reading and not store.logged_in)
secretstore.load_json = real_load
time.sleep(0.6)
check("...and the player hears when it is there", came and came[-1] and not store.reading, came)
auth.WRITE_AGAIN_S = was

import socket       # noqa: E402
holder = socket.socket()
holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
holder.bind(("127.0.0.1", 0))
holder.listen(1)
port = holder.getsockname()[1]
real_call, dmod.RUNNING_DAEMON_WAIT, dmod.OTHER_DAEMON_WAIT = dmod.client.call, 0.5, 5.0
dmod.client.call = lambda *a, **k: {"logged_in": True}
t0 = time.time()
check("behind a player that runs, a second one gives up soon", not dmod.wait_for_port(port) and time.time() - t0 < 2)
dmod.client.call = lambda *a, **k: {"ending": True}
import threading    # noqa: E402
threading.Timer(1.2, holder.close).start()
t0 = time.time()
check("behind one that is ending it waits, and reads nothing before that", dmod.wait_for_port(port)
      and 1.0 < time.time() - t0 < 4, f"{time.time() - t0:.1f}")
dmod.client.call = real_call

# ---------- the songs "previous" goes back through (the log had 141 failed writes on 31 days) ----------
import logging      # noqa: E402
import threading    # noqa: E402
words = []
dmod.log.addHandler(type("H", (logging.Handler,), {"emit": lambda self, r: words.append(r.getMessage())})())
r = dmod.Daemon({**config.DEFAULTS, "client_id": "cid", "port": 5998, "tray": False})
r.note_change = r.refresh_upcoming = r.notify_song = lambda: None
r.queue.observe = lambda *a: None
r.plays.observe = lambda *a: None
r.history.clear()
for n in range(40):                             # two reports of each song at the same moment, as the page sends them
    song = {"uri": f"spotify:track:{n:022}", "id": f"{n:022}", "name": str(n), "position": 1, "duration": 100_000}
    both = [threading.Thread(target=r.on_playback, args=(song,)) for _ in range(2)]
    [t.start() for t in both]
    [t.join() for t in both]
names = [h["name"] for h in r.history]
check("two reports at once are one song change", names == [str(n) for n in range(39)], names[-6:])
r.write_recent()
check("the songs are saved without a failure", [h["name"] for h in dmod.Daemon.load_recent()] == names
      and not any("recent songs" in w for w in words), words[:2])
for t in (r.upcoming_timer, r.notify_timer):
    t.cancel()

# ---------- music starts only when somebody asks for it ----------
asked = []
d.api_cmd = lambda body: asked.append(body)
playing = {"page_id": "a", "ready": True, "device_id": "x", "state": {"uri": "spotify:track:1", "paused": False,
                                                                    "position": 1, "duration": 9}}
paused = {**playing, "state": {**playing["state"], "paused": True}}
d.on_playback = lambda s: None
for name, page, said in (("paused", paused, False), ("playing", playing, True)):
    d.trouble = d.trouble_words = None
    d.page = page
    d.was_playing = d.plays_here()                      # as the watchdog does when the page went quiet
    d.page = {}
    d.commands.clear()
    d.page_report({"page_id": "b", "ready": True, "device_id": "y", "state": None})
    time.sleep(0.1)
    check(f"a player started again while {name} does not start the music", not asked and not d.commands, f"{asked}")
    check("...and says so only when music had played", (d.trouble_words == "player_restarted") == said, d.trouble_words)
real_api = dmod.Daemon.api_cmd
sent = []
d.wait_for_player = lambda name, body: None
d.play_context = lambda arg: sent.append(arg)
d.verify_handed = lambda: None
nothing = {**playing, "state": None}
other = {**playing, "state": {**playing["state"], "uri": "spotify:track:2"}}


probes = []
d.tokens = type("In", (), {"logged_in": True, "reading": False, "needs_login": None})()
d.probe_spotify = lambda: probes.append(1)


def answered():
    """Spotify has answered something since the PC woke up."""
    d.api.online, d.api.answered_at = True, time.monotonic()


def names_of():
    return [c["name"] for c in d.commands]


def sleep_in(state, asked_before=3600.0, left=()):
    """The PC slept for an hour while the page said this."""
    d.hush = d.hush_pause = None
    d.was_playing, d.page, d.commands[:] = False, state, [{"name": n, "arg": None} for n in left]
    d.asked_at = time.time() - 3600 - asked_before
    d.looked_at = time.time() - 3600


def report(page):
    d.commands.clear()                                  # collected by the page
    d.page_report(page)
    return names_of()


sleep_in(playing, left=("transfer", "volume"))
d.slept()
check("the PC wakes up in the middle of a song: it is paused, nothing else starts", names_of() == ["volume", "pause"], names_of())
sleep_in(paused, left=("toggle", "next", "volume"))
d.slept()
check("a paused one is left alone, and what was pressed before the sleep is dropped", names_of() == ["volume"], names_of())
sleep_in(playing)
check("the page speaks first, with nothing playing yet: paused all the same", report(nothing) == ["pause"])
check("...and again when Spotify's player goes on by itself", report(playing) == ["pause"])
sleep_in(playing)
d.api.online = True                                     # as it was before the sleep: nobody has asked Spotify since
report(paused)
for _ in range(3):
    report(paused)
check("ready and online from before the sleep is no proof: the guard stands, and Spotify is asked", d.hush["back_at"] is None
      and probes, d.hush)
check("...so music that comes back with the network minutes later is paused", report(playing) == ["pause"])
d.hush["probe_at"] = 0.0
n = len(probes)
waits = []
for _ in range(8):                                      # hours without a network
    d.hush["probe_at"] = 0.0
    report(paused)
    waits.append(d.hush["wait"])
time.sleep(0.05)
check("Spotify is asked more and more rarely", waits == sorted(waits) and waits[-1] == dmod.PROBE_MAX, waits)
answered()
n = len(probes)
for _ in range(5):                                      # Spotify is there, this PC's player is not
    d.hush["probe_at"] = 0.0
    report({**paused, "ready": False})
time.sleep(0.05)
check("...and not at all once it has answered, whatever the player does", len(probes) == n and d.hush is not None, len(probes) - n)
report(paused)
d.hush["back_at"] -= dmod.QUIET_FOR + 1
report(paused)
check("connected and quiet for a while, the guard goes", d.hush is None and report(playing) == [])
sleep_in(playing)
report(nothing)
d.looked_at = time.time() - 600                         # awake for a moment, and asleep again
check("woken twice: the song from before the first sleep is still not let go on", report(playing) == ["pause"], names_of())
coming = {**playing, "state": {**playing["state"], "next": [{"uri": "spotify:track:next"}]}}
sleep_in(coming)
d.slept()
check("the next song of the list is the same music going on", report({**playing, "state": {
    **playing["state"], "uri": "spotify:track:next"}}) == ["pause"])
sleep_in(paused)
d.slept()
check("a song paused before the sleep can be resumed from the phone", d.hush is None and report(playing) == [])
sleep_in(playing)
d.slept()
got = []
for _ in range(4):
    report(paused)
    got.append(report(playing))
check("somebody who presses play on the phone again and again gets the music", got[-1] == [] and got[0] == ["pause"], got)
sleep_in(playing)
d.slept()
report(nothing)
d.remote, calls_ = {"uri": "spotify:track:5", "paused": False, "device_id": "phone", "is_playing": True}, []
d.api.put = lambda path, **k: calls_.append(path)
real_api(d, {"name": "toggle"})
check("pause pressed for music on another device pauses it there", calls_ == ["/me/player/pause"], calls_)
d.remote = None
sleep_in(nothing)
d.asked_at = 0.0
d.looked_at, d.page = time.time(), playing
real_api(d, {"name": "toggle"})
check("a toggle that pauses is no wish for music", d.asked_at == 0.0)
wrong = []
for _ in range(300):                                    # a play asked for while a report is looked at
    sleep_in(playing)
    d.slept()
    d.commands.clear()
    both = [threading.Thread(target=d.page_report, args=(playing,)),
            threading.Thread(target=real_api, args=(d, {"name": "play"}))]
    [t.start() for t in both]
    [t.join(5) for t in both]
    if any(t.is_alive() for t in both) or names_of()[-1:] != ["play"]:
        wrong.append(names_of())
check("a play asked for at the same moment is never followed by the guard's pause", not wrong, wrong[:3])

sleep_in(playing)
status = real_api(d, {"name": "play_context", "arg": {"uris": ["spotify:track:9"], "offset": 0}})[0]
check("a song chosen right after waking, before anything else is heard, plays and is not paused",
      status == 200 and sent and names_of() == [] and report(other) == [] and d.hush is None, (status, names_of()))
sleep_in(playing)
d.slept()
real_api(d, {"name": "play_context", "arg": {"uris": ["spotify:track:9"], "offset": 0}})
check("...and the guard's own pause does not stop it later", names_of() == [], names_of())
sleep_in(playing)
d.slept()
d.commands.clear()
real_api(d, {"name": "toggle"})
check("pause pressed while the window still shows it playing pauses", names_of() == ["pause"] and d.hush is not None, names_of())
report(paused)
real_api(d, {"name": "toggle"})
check("play pressed when it is paused plays", names_of() == ["play"] and d.hush is None, names_of())
sleep_in(paused, asked_before=2)
d.slept()
check("a play pressed just before the lid closed does not start the music on waking", report(playing) == ["pause"]
      and report(other) == ["pause"])
sleep_in(playing)
d.slept()
check("another song started from the phone after waking is left alone", report(other) == [] and report(other) == [])
sleep_in(playing)
d.slept()
real_api(d, {"name": "play"})
check("a play of the same song from here goes through", names_of() == ["play"] and report(playing) == [])
d.looked_at = time.time()
d.play_ticket, d.waiting_play, d.hush = 7, 7, None
asked.clear()
d.page = {**playing, "ready": False}
d.api_cmd = lambda body: asked.append(body) or d.json(200, {})
real_ready, ready = d.player_ready, []
d.player_ready = lambda: bool(ready)
runner = threading.Thread(target=d.play_when_ready, args=({"name": "play_context"}, 7))
runner.start()
time.sleep(0.1)
d.looked_at = time.time() - 3600                        # it slept while the play waited
ready.append(1)
with d.ready_cond:
    d.ready_cond.notify_all()
runner.join(5)
d.player_ready = real_ready
check("a play that waited through the sleep is dropped", not asked, f"{asked}")
d.looked_at = time.time()
d.hush = None
d.page, d.waiting_play, d.play_ticket = {**nothing, "ready": False}, 9, 9
d.page_ts = time.time() - 31
d.page_report(nothing)
check("a page that was silent for a while without any sleep costs no play that waits", d.waiting_play == 9)
d.waiting_play = None
d.trouble = d.trouble_words = None
d.page, d.page_ts, d.leaving_page, d.was_playing = playing, time.time(), (None, 0.0), False
d.page_report({"page_id": "zz", "ready": True, "device_id": "y", "state": None})
check("a page that loaded again by itself in a song says so", d.trouble_words == "player_restarted", d.trouble_words)
html = (Path(dmod.__file__).parent / "web" / "player.html").read_text(encoding="utf-8")
check("the player page takes nothing back by itself either", "transfer" not in html and "resume playback" not in html
      and "transfer" not in dmod.PAGE_ACTIONS)

print("ALL PASSED" if not failed else f"{failed} FAILED", flush=True)
os._exit(1 if failed else 0)
