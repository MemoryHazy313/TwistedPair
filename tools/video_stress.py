"""Try to break the video window off screen: random clicks on its overlay
words, filter and group cycling, beats, states, resizes, the two lists
opened and closed. No network (yt-dlp stubbed), nothing saved, nothing on
screen. Usage: python tools/video_stress.py [seed] [steps]"""
import faulthandler
import logging
import os
import random
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
from twistedpair import config  # noqa: E402

config.update = lambda **c: None
config.save = lambda cfg: None
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402
from twistedpair.video import audio_capture, main as vmain, video_player  # noqa: E402
from twistedpair.gui import client as cmod  # noqa: E402

cmod.daemon_call = lambda *a, **k: (_ for _ in ()).throw(cmod.DaemonDown("offline"))
cmod.start_daemon = lambda: None
video_player._fetch_playlist = lambda pid=None: []
video_player._resolve_stream = lambda vid: None
audio_capture.AudioCapture.start = lambda self: setattr(self, "is_running", True)
audio_capture.AudioCapture.stop = lambda self: setattr(self, "is_running", False)
QFileDialog.getExistingDirectory = lambda *a, **k: ""
errors = []


class Catch(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.ERROR or record.exc_info:
            errors.append(self.format(record))


logging.basicConfig(level=logging.WARNING)
logging.getLogger().addHandler(Catch())
faulthandler.dump_traceback_later(60, exit=True)       # a hang of a minute prints where it is and exits
app = QApplication([])
cfg = config.load()
cfg["video"] = {"video_groups": [{"name": "everything", "short": "[all]", "link": "", "auto": False},
                                 {"name": "clips", "short": "[clp]", "link": "pack:clips", "auto": True}],
                "video_group": "[clp]", "video_beat": True}
win = vmain.VideoWindow(cfg)
win.show()


def pump(s):
    end = time.time() + s
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


pump(1.5)
vp = win.panel
random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 3)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 600
t0 = time.time()
for i in range(N):
    r = random.random()
    try:
        if r < 0.25:
            btn = random.choice(vp.overlay_buttons())
            button = Qt.MouseButton.RightButton if random.random() < 0.3 else Qt.MouseButton.LeftButton
            QTest.mouseClick(btn, button, Qt.KeyboardModifier.NoModifier, QPoint(3, 3))
        elif r < 0.35:
            vp._cycle_filter()
        elif r < 0.45:
            win.video.beat_relay.emit({"strength": random.random(), "t": time.time(), "kick": random.random() < 0.5,
                                 "snare": random.random() < 0.3, "drop": random.random() < 0.05,
                                 "downbeat": random.random() < 0.25, "roll": random.random() < 0.1,
                                 "tick": random.random() < 0.1, "bpm": 120, "intensity": random.random()})
        elif r < 0.55:
            win.video.on_state({"now": {"uri": "spotify:track:x", "name": random.choice(["Song", "Bad Apple!!", ""]),
                                  "paused": random.random() < 0.5, "position": random.randint(0, 100000)}}
                         if random.random() < 0.9 else None)
        elif r < 0.65:
            win.resize(random.randint(200, 1200), random.randint(120, 800))
        elif r < 0.72:
            vp.go_next() if random.random() < 0.5 else vp.go_prev()
        elif r < 0.78:
            if win.video.filter_dialog is None:
                win.video.show_filters(win)
            else:
                win.video.filter_dialog.close()
        elif r < 0.84:
            if win.video.group_dialog is None:
                win.video.show_groups(win)
            else:
                win.video.group_dialog.close()
        elif r < 0.9:
            vp.preview_filter(random.choice(video_player.FILTER_LABELS))
            if random.random() < 0.5:
                vp.end_preview()
        elif r < 0.95:
            vp.set_group(random.choice(vp.group_labels()))
        else:
            vp.toggle_favourite()
        app.processEvents()
    except Exception as e:                  # noqa: BLE001
        errors.append(f"step {i}: {e!r}")
    if i % 100 == 0:
        pump(0.05)
pump(0.5)
for d in (win.video.filter_dialog, win.video.group_dialog):
    if d is not None:
        d.close()
print(f"{N} steps in {time.time() - t0:.1f} s, filter {vp.current_filter()}, group {vp.current_group()}, "
      f"status {vp._player.mediaStatus().name}")
print(f"{len(errors)} errors")
for e in errors[:5]:
    print("----\n" + e[-1200:])
win.close()
pump(0.3)
sys.exit(1 if errors else 0)
