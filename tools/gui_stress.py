"""Try to break the desktop app off screen: thousands of random key presses
over every page, menus, dialogs, layouts, the mini-player and resizes,
while states and lyrics storm in. Guards as tools/gui_test.py: no Spotify
Web API calls, nothing sent, nothing saved. Prints every exception the
app logged and the time the slowest key press took."""
import logging
import os
import random
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from twistedpair import config  # noqa: E402
from twistedpair.client import DaemonError  # noqa: E402
from offline_spotify import LiveCall, OfflineSpotify  # noqa: E402

config.update = lambda **c: None
import webbrowser  # noqa: E402
webbrowser.open = lambda *a, **k: print(f"NOTE  the app wanted to open the browser: {a[:1]} (not done)") or True
config.save = lambda cfg: None
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMenu, QMessageBox  # noqa: E402
from twistedpair.gui import client as cmod, window as wmod  # noqa: E402

offline = OfflineSpotify()
_real = cmod.daemon_call
posts = []


def guarded(port, method, path, body=None, timeout=5):
    if method != "GET":
        posts.append(path)
        return {"done": True}
    try:
        faked = offline.answer(path, lambda p: _real(port, "GET", p, None, timeout))
    except LiveCall as e:
        raise DaemonError(str(e))
    return faked if faked is not None else _real(port, method, path, body, timeout)


cmod.daemon_call = guarded
sent = []
cmod.DaemonClient.send = lambda self, name, arg=None: sent.append(name)
cmod.start_daemon = lambda: None
cmod.DaemonClient.start_daemon_again = lambda self: None
quits = []
wmod.MainWindow.action_quit = lambda self: quits.append("quit")          # the key list's Quit line would end the run
wmod.MainWindow.quit_and_stop = lambda self: quits.append("quit_and_stop")
menus = []


def fake_popup(self, *a, **k):
    menus.append(self)
    acts = [x for x in self.actions() if x.isEnabled() and not x.isSeparator()]
    if acts and random.random() < 0.5:
        a = random.choice(acts)
        if a.text() in ("Quit", "Quit and stop the music", "Stop the background player", "Remove the folder (its playlists stay)") \
                or "Quit" in a.text() or "stop" in a.text().lower():
            return
        a.trigger()


QMenu.popup = fake_popup
QDialog.exec = lambda self: (self.show(), 0)[1]        # no nested loop: the dialog stays open, keys reach it
QMessageBox.question = lambda *a, **k: QMessageBox.StandardButton.No
QInputDialog.getText = lambda *a, **k: ("", False)
errors = []


class Catch(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.ERROR or record.exc_info:
            errors.append(self.format(record))


logging.basicConfig(level=logging.WARNING)
logging.getLogger().addHandler(Catch())
app = QApplication([])
cfg = config.load()
cfg.update(video_on=False, mini_lyrics=True, bar_lyric=True)      # the user's own switches must not steer the checks
win = wmod.MainWindow(cfg)
win.resize(1100, 680)
win.show()


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


# (Qt key, scan code, text)
KEYS = [(Qt.Key.Key_W, 0x11, "w"), (Qt.Key.Key_S, 0x1F, "s"), (Qt.Key.Key_A, 0x1E, "a"), (Qt.Key.Key_D, 0x20, "d"),
        (Qt.Key.Key_Q, 0x10, "q"), (Qt.Key.Key_E, 0x12, "e"), (Qt.Key.Key_R, 0x13, "r"), (Qt.Key.Key_G, 0x22, "g"),
        (Qt.Key.Key_F, 0x21, "f"), (Qt.Key.Key_X, 0x2D, "x"), (Qt.Key.Key_C, 0x2E, "c"), (Qt.Key.Key_H, 0x23, "h"),
        (Qt.Key.Key_Tab, 0x0F, "\t"), (Qt.Key.Key_Escape, 0x01, ""), (Qt.Key.Key_F1, 0x3B, ""),
        (Qt.Key.Key_Up, 0x148, ""), (Qt.Key.Key_Down, 0x150, ""), (Qt.Key.Key_Left, 0x14B, ""),
        (Qt.Key.Key_Right, 0x14D, ""), (Qt.Key.Key_Return, 0x1C, "\r"), (Qt.Key.Key_Backspace, 0x0E, ""),
        (Qt.Key.Key_Comma, 0x33, ","), (Qt.Key.Key_Period, 0x34, "."), (Qt.Key.Key_M, 0x32, "m"),
        (Qt.Key.Key_Semicolon, 0x27, ";"), (Qt.Key.Key_Slash, 0x35, "/"), (Qt.Key.Key_Apostrophe, 0x28, "'"),
        (Qt.Key.Key_L, 0x26, "l"), (Qt.Key.Key_P, 0x19, "p"), (Qt.Key.Key_Backslash, 0x2B, "\\"),
        (Qt.Key.Key_Space, 0x39, " "), (Qt.Key.Key_1, 0x02, "1"), (Qt.Key.Key_Z, 0x2C, "z")]
MODS = [Qt.KeyboardModifier.NoModifier] * 6 + [Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier]


def press(key, scan, text, mods):
    target = app.focusWidget() or app.activeWindow() or win
    app.sendEvent(target, QKeyEvent(QEvent.Type.KeyPress, key, mods, scan, 0, 0, text))
    app.sendEvent(target, QKeyEvent(QEvent.Type.KeyRelease, key, mods, scan, 0, 0, text))


pump(3.0)
try:                                            # the video where the cover is, when the extras are installed
    from twistedpair.video import audio_capture, video_player
    video_player._fetch_playlist = lambda pid=None: []
    video_player._resolve_stream = lambda vid: None
    audio_capture.AudioCapture.start = lambda self: setattr(self, "is_running", True)
    audio_capture.AudioCapture.stop = lambda self: setattr(self, "is_running", False)
    win.action_toggle_video()
    pump(1.0)
except ImportError:
    pass
random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
slow = (0.0, "")
t0 = time.time()
states = 0
for i in range(N):
    key, scan, text = random.choice(KEYS)
    mods = random.choice(MODS)
    if mods == Qt.KeyboardModifier.ControlModifier and text in ("q", "w"):
        continue                                    # quit
    start = time.time()
    try:
        press(key, scan, text, mods)
        app.processEvents()
    except Exception as e:                          # noqa: BLE001
        errors.append(f"press {text!r}: {e!r}")
    took = time.time() - start
    if took > slow[0]:
        slow = (took, f"{text!r} mods={mods.value} page={win.page_key()} mini={win.mini}")
    r = random.random()
    if r < 0.03:                                    # a state change storms in
        st = dict(win.state or {})
        now = dict((st.get("now") or {}) or {"id": "fake", "uri": "spotify:track:fake", "name": "Song",
                                              "artists": [{"id": None, "name": "A"}], "album": {"name": "Al"},
                                              "duration": 120_000, "local": True})
        now["position"] = random.randint(0, 120_000)
        now["paused"] = random.random() < 0.5
        now["volume"] = random.randint(0, 100)
        now["shuffle"] = random.random() < 0.5
        now["repeat_mode"] = random.randint(0, 2)
        if random.random() < 0.3:
            now["id"] = f"fake{random.randint(0, 5)}"
            now["uri"] = f"spotify:track:{now['id']}"
            now["name"] = f"Song {now['id']}"
            win.lyrics_cache[now["id"]] = {"status": "found", "source": "test", "offset_ms": 0, "plain": None,
                                           "synced": [[j * 2000, f"line {j}"] for j in range(random.randint(0, 80))]}
        st["now"] = now if random.random() < 0.9 else None
        st["version"] = (st.get("version") or 0) + 1
        win.on_state(st)
        states += 1
    elif r < 0.05:
        win.resize(random.randint(300, 1400), random.randint(50, 900))
    elif r < 0.06 and not win.mini:
        win.apply_layout(random.choice([k for k, _, _ in wmod.LAYOUTS]), save=False)
    elif r < 0.065:
        win.on_state(None)                          # the daemon vanished
    elif r < 0.07:
        win.action_toggle_video()                   # the video off and on
    if i % 500 == 0:
        pump(0.05)
pump(1.0)
# a sane end: out of every mode, the window still answers
for _ in range(4):
    press(Qt.Key.Key_Escape, 0x01, "", Qt.KeyboardModifier.NoModifier)
    pump(0.05)
if win.mini:
    win.leave_mini()
ok = win.isVisible() and win.middlew.isVisible()
print(f"{N} presses, {states} state storms, {len(menus)} menus, {len(sent)} commands in {time.time() - t0:.1f} s")
print(f"slowest press {slow[0] * 1000:.0f} ms at {slow[1]}")
print(f"POSTs blocked: {len(posts)}; window usable at the end: {ok}; last page {win.page_key()}")
print(f"{len(errors)} errors")
seen = set()
for e in errors:
    head = e.splitlines()[-1]
    if head not in seen:
        seen.add(head)
        print("----\n" + e[-1500:])
win.close()
pump(0.3)
sys.exit(1 if errors or not ok else 0)
