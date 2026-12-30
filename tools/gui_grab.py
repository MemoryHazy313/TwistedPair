"""Pictures of the desktop app's pages, dialogs and mini forms, rendered off
screen (no window on the user's display): QT_QPA_PLATFORM=offscreen and
QWidget.grab(). No Spotify Web API calls (tools/offline_spotify.py), no
commands sent, no settings written. Usage:

    set QT_QPA_FONTDIR=C:/Windows/Fonts   (text renders blank without it)
    python tools/gui_grab.py [output folder]   (default: %TEMP%/twistedpair-grabs)
"""
import os
import sys
import tempfile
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
config.save = lambda cfg: None
import webbrowser  # noqa: E402
webbrowser.open = lambda *a, **k: print(f"NOTE  the app wanted to open the browser: {a[:1]} (not done)") or True
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402
from twistedpair.gui import client as cmod, window as wmod  # noqa: E402

offline = OfflineSpotify()
_real = cmod.daemon_call


def guarded(port, method, path, body=None, timeout=5):
    if method != "GET":
        return {"done": True}
    try:
        faked = offline.answer(path, lambda p: _real(port, "GET", p, None, timeout))
    except LiveCall as e:
        raise DaemonError(str(e))
    return faked if faked is not None else _real(port, method, path, body, timeout)


cmod.daemon_call = guarded
cmod.DaemonClient.send = lambda self, name, arg=None: None
cmod.start_daemon = lambda: None
cmod.DaemonClient.start_daemon_again = lambda self: None
QMenu.popup = lambda self, *a, **k: None
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "twistedpair-grabs")
os.makedirs(OUT, exist_ok=True)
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
        time.sleep(0.02)


def grab(name):
    win.grab().save(os.path.join(OUT, name + ".png"))
    print("saved", name)


pump(3.0)
if not win.now():
    win.state = dict(win.state or {})
    win.state["now"] = {"id": "fake", "uri": "spotify:track:fake", "name": "Can You Feel My Heart",
                        "artists": [{"id": None, "name": "Bring Me The Horizon"}],
                        "album": {"name": "Sempiternal", "uri": None, "image": None}, "duration": 227_000,
                        "position": 61_000, "paused": False, "local": True, "volume": 40, "shuffle": True,
                        "repeat_mode": 0, "device_name": "TwistedPair", "liked": True}
    win.nowplaying.show_state(win.state)
t = win.now()
win.lyrics_cache[t["id"]] = {"status": "found", "source": "LRCLIB", "offset_ms": 0, "plain": None,
                             "synced": [[i * 4000, f"Lyric line number {i} of the song"] for i in range(40)]}
win.render_lyric()
win.goto("liked")
pump(2.5)
win.focus_page()
win.roots["liked"].table.select(3)
pump(0.3)
grab("01_liked_framed")
win.apply_layout("desktop", save=False)
pump(0.5)
grab("02_liked_desktop")
win.apply_layout("tabs", save=False)
pump(0.5)
grab("03_liked_tabs")
win.apply_layout("framed", save=False)
win.goto("playlists")
pump(2.5)
win.focus_page()
pl = win.roots["playlists"]
while pl.current() is None and pl.tree.currentItem() is not None:
    pl.move(1)
grab("04_playlists")
win.open_result(pl.open_current())
pump(3.0)
grab("05_playlist_page")
win.action_back()
win.goto("artists")
pump(2.5)
win.focus_page()
win.open_result(win.roots["artists"].open_current())
pump(3.0)
grab("06_artist_page")
win.action_back()
win.goto("home")
pump(2.5)
grab("07_home")
win.goto("queue")
pump(2.0)
grab("08_queue")
win.goto("search")
win.roots["search"].box.setText("bones")
win.roots["search"].run()
pump(3.0)
grab("17_search")
win.action_lyrics_view()
pump(0.5)
win.lyrics_dialog.resize(900, 600)
win.lyrics_dialog.grab().save(os.path.join(OUT, "09_lyrics_view.png"))
print("saved 09_lyrics_view")
win.lyrics_dialog.close()
pump(0.2)
win.enter_mini()
for name, size in (("11_mini_strip", (560, 70)), ("12_mini_card", (560, 132)), ("13_mini_tall", (420, 520))):
    win.resize(*size)
    pump(0.4)
    grab(name)
win.leave_mini()
pump(0.3)
from twistedpair.gui import dialogs  # noqa: E402
dlg = dialogs.KeysDialog(win, win.keymap, wmod.KEY_HELP)
dlg.show()
pump(0.3)
dlg.grab().save(os.path.join(OUT, "14_keys.png"))
dlg.close()
tp = dialogs.ThemePicker(win, list(__import__("twistedpair.gui.theme", fromlist=["all_themes"]).all_themes()),
                         win.colours.name, ["mt-serika_dark"])
tp.show()
pump(0.3)
tp.grab().save(os.path.join(OUT, "15_theme_picker.png"))
tp.close()
win.choose_theme("mt-serika_dark")
win.goto("liked")
pump(1.0)
grab("16_liked_serika")
win.close()
print("done")
