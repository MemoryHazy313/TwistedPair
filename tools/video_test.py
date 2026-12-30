"""The video panel off screen: the window builds with the daemon and the
sound capture stubbed, settings go round, beat events reach the panel on
Qt's thread, the beat tracker locks onto a synthetic 120 BPM clip, a pack
video plays from the app's data folder (when a pack is there). No
network (yt-dlp is stubbed), no settings written, nothing on screen."""

import os
import sys
import time

import numpy as np

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from twistedpair import config  # noqa: E402

saved = []
config.update = lambda **c: saved.append(c)
config.save = lambda cfg: None
from PySide6.QtWidgets import QApplication  # noqa: E402
from twistedpair.video import audio_capture, main as vmain, video_pack, video_player  # noqa: E402
from twistedpair.video.beat_tracker import BeatTracker  # noqa: E402
from twistedpair.gui import client as cmod  # noqa: E402

cmod.daemon_call = lambda *a, **k: (_ for _ in ()).throw(cmod.DaemonDown("offline"))
cmod.start_daemon = lambda: None
video_player._fetch_playlist = lambda pid=None: []
video_player._resolve_stream = lambda vid: None
audio_capture.AudioCapture.start = lambda self: setattr(self, "is_running", True)
audio_capture.AudioCapture.stop = lambda self: setattr(self, "is_running", False)
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


app = QApplication([])


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


# ---------- the tracker ----------
rate = 48000
rng = np.random.default_rng(1)
secs = 16
sig = 0.02 * rng.standard_normal(rate * secs).astype(np.float32)
for k in range(secs * 2):
    s = int(k * 0.5 * rate)
    n = int(0.12 * rate)
    env = np.exp(-np.arange(n) / (0.03 * rate))
    sig[s:s + n] += (0.8 * env * np.sin(2 * np.pi * 60 * np.arange(n) / rate)).astype(np.float32)
tr = BeatTracker(rate)
events = []
for i in range(0, len(sig) - 1024, 1024):
    events += tr.feed(sig[i:i + 1024], rate)
check("the beat tracker locks onto a 120 BPM clip", tr.locked and abs(tr.bpm - 120) < 2, f"bpm {tr.bpm:.1f}")

# ---------- the window ----------
cfg = config.load()
cfg["video"] = {"filter_order": ["[vhs]", "[bw]"], "filter_off": ["[bw]"], "filter_loop": True,
                "video_filter": "[vhs]", "video_beat": True, "video_groups": [
                    {"name": "everything", "short": "[all]", "link": "", "auto": False},
                    {"name": "clips", "short": "[clp]", "link": "pack:clips", "auto": True}],
                "video_favs": [], "video_group": "[clp]", "window": {"x": 100, "y": 100, "w": 560, "h": 340}}
win = vmain.VideoWindow(cfg)
win.show()
pump(1.0)
vp = win.panel
check("the window builds with the saved filters", vp.filter_list_state()[0][:2] == ["[vhs]", "[bw]"]
      and vp.filter_list_state()[1] == ["[bw]"] and vp.current_filter() == "[vhs]",
      f"{vp.filter_list_state()} {vp.current_filter()}")
check("[B] is on from the settings", vp._beat_on)
check("the saved group is on", vp.current_group() in ("[clp]", "[all]"), vp.current_group())
has_pack = bool(video_pack.pack_ids("clips"))
if has_pack:
    check("the pack group plays from the app's data folder", vp.current_group() == "[clp]" and vp._playlist
          and vp.current_video_id().startswith("pack:clips/"), f"{vp.current_video_id()}")
    pump(2.5)
    status = vp._player.mediaStatus().name
    check("the media player took the packed video", status not in ("InvalidMedia", "NoMedia"), status)
    first = vp.current_video_id()
    dur = vp._player.duration()
    if dur > 3000:
        vp._player.setPosition(dur // 2)
        pump(0.5)
        vp.set_playing(False)               # the music pauses
        pump(0.5)
        held = vp._player.position()
        vp.set_playing(True)                # ... and plays again
        pump(0.5)
        check("a pause and resume carry on where the clip was (not from the start)",
              vp.current_video_id() == first and held > 1000 and vp._player.position() >= held - 100,
              f"paused at {held} ms, now {vp._player.position()} ms")
    if dur > 1000:
        vp._player.setPosition(dur - 400)
        pump(4.0)
        check("after a clip ends the next one plays by itself", vp.current_video_id() != first
              and vp._player.mediaStatus().name not in ("EndOfMedia", "NoMedia", "InvalidMedia"),
              f"{vp.current_video_id() == first} {vp._player.mediaStatus().name}")
    else:
        print("SKIP  the clip's length is not known yet")
else:
    print("SKIP  no pack of clips in the data folder")
check("the sound capture is off while nothing plays", not win.video.audio.is_running)
win.video.on_state({"now": {"uri": "spotify:track:x", "name": "Song", "paused": False, "position": 1000}})
check("music playing starts the capture", win.video.audio.is_running)
win.video.on_state({"now": {"uri": "spotify:track:x", "name": "Song", "paused": True, "position": 1000}})
check("a pause stops it", not win.video.audio.is_running)
got = []
vp._beat_fx.on_beat = lambda ev, now=None: got.append(ev)
win.video.beat_relay.emit({"strength": 1.0, "t": 1.0, "kick": True})
pump(0.2)
check("a beat event reaches the panel's effects", got and got[-1].get("kick"), f"{got[-1:]}")
win.video.on_state({"now": {"uri": "spotify:track:y", "name": "Bad Apple!!", "paused": False, "position": 0}})
check("the Bad Apple egg starts on that song", win.video.bad_apple_on)
win.video.on_state({"now": {"uri": "spotify:track:z", "name": "Other", "paused": False, "position": 0}})
check("and stops on the next", not win.video.bad_apple_on)
if not vp.current_video_id():                   # no video at hand on this PC
    vp._playlist, vp._index = ["aaaaaaaaaaa"], 0
win.panel.toggle_favourite()
pump(0.7)
check("a change saves the video settings (debounced)", saved and "video" in saved[-1]
      and saved[-1]["video"].get("video_favs"), f"{len(saved)} saves")
st = {**win.video.collect_settings(), **win.window_settings()}
check("the settings carry the window and every list", set(st) >= {"video_filter", "filter_order", "video_groups",
                                                                  "video_favs", "window", "on_top"})
# ---------- the folder for people's own videos ----------
import tempfile as _tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402
kept, video_player.OWN_VIDEOS = video_player.OWN_VIDEOS, _Path(_tempfile.mkdtemp()) / "videos"
video_player.OWN_VIDEOS.mkdir()
(video_player.OWN_VIDEOS / "README.md").write_text("words", encoding="utf-8")
check("the videos folder stands beside the app, empty at first", kept.is_dir() and kept.parent == _Path(__file__).resolve().parents[1]
      and video_player.scan_folder(video_player.folder_from("videos")) == [])
(video_player.OWN_VIDEOS / "a clip.MP4").write_bytes(b"0")
check("what is put there is found, other files are not", [_Path(x).name for x in video_player.scan_folder(video_player.folder_from("videos"))] == ["a clip.MP4"])
video_player.OWN_VIDEOS = kept

# ---------- which clip comes next ----------
vp = win.panel
vp._player.stop()
started, looked_up = [], []
vp._start_playback = lambda vid, url: started.append(vid)
vp._resolve = lambda vid: looked_up.append(vid)
vp._group = "[none]"


def playlist(ids, at=0, ready=()):
    vp._playlist, vp._index, vp._bad, vp._fail_streak = list(ids), at, {}, 0
    vp._prefetched, vp._resolving = {v: "u" for v in ready}, set()
    vp._retry_timer.stop()
    started.clear()


gone = [os.path.join(ROOT, "no", f"gone{i}.mp4") for i in range(3)]
for ids in (gone[:1], gone):
    playlist(ids)
    vp._play_index(0)
    pump(0.5)
    check(f"{len(ids)} file(s) that are gone: tried, then a wait, never without end", not started and vp._retry_timer.isActive()
          and vp._fail_streak <= 6, vp._fail_streak)
vp._t_due, vp._t_frame, vp._wanted = time.monotonic() - 100, 0.0, True
vp._play_index(0)
at = vp._retry_timer.remainingTime()
vp._stall_last = time.monotonic()
vp._stall_tick()
check("the watchdog does not cut a wait after failures short", vp._t_due is None and vp._retry_timer.isActive()
      and vp._retry_timer.remainingTime() <= at, (vp._t_due, at, vp._retry_timer.remainingTime()))
ten = [f"clip{i:07d}" for i in range(10)]
playlist(ten, at=5, ready=(ten[6],))
vp.go_prev()
check("previous is the one before, ready or not", vp._index == 4, vp._index)
playlist(ten, at=5, ready=(ten[6], ten[4]))
vp.go_next()
vp.go_next()
check("next twice quickly: two on, the order kept", vp._index == 7 and vp._playlist == ten, vp._index)
playlist(ten, at=5, ready=(ten[8],))
vp._retry()
check("by itself it goes to one that can start", vp._index == 8 and started == [ten[8]], (vp._index, started))
playlist(ten, at=9, ready=(ten[2], ten[3]))
vp._retry()
check("the round over: begins with one that is ready, its address kept", started and started[0] in (ten[2], ten[3]), started)
playlist(ten, at=3)
for _ in range(3):
    vp._on_stream_failed(vp.current_video_id())
    vp._retry_timer.stop()
    vp._index += 1
vp._retry_timer.start(200)
vp._play_index(0)
pump(0.4)
check("a clip chosen during a wait stays: the old wait is over", vp._index == 0, vp._index)

win.close()
pump(0.3)
check("closing saves once more", saved and saved[-1].get("video", {}).get("window"))
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
