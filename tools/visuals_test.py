"""The visuals off screen: what the spectrum feed makes of known sounds, that
it keeps to the player's own sound and gives up politely, and that every
picture draws, stays fast, never flashes and answers keys and mouse. No
window appears, nothing is played, no process but this one is listened to,
no settings are written, no daemon and no Spotify calls.

Usage: .venv\\Scripts\\python tools\\visuals_test.py
"""

import math
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from twistedpair import config  # noqa: E402

saves = []
config.update = lambda **changes: saves.append(changes)      # recorded, never written
config.save = lambda cfg: saves.append(cfg)
config.APP_DIR = Path(tempfile.mkdtemp(prefix="twistedpair-own-"))     # pictures of the user's own: none, and none written

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QPixmap, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from twistedpair.gui import keys, spectrum, theme, visuals  # noqa: E402

LAZY = "numpy" not in sys.modules               # before anything here asks for it
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:66} {detail}")


def wait(until, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        time.sleep(0.01)
    return bool(until())


app = QApplication([])
RATE = 48000


# ---------- the feed ----------

class Player:
    """A capture stream that gives a sound in real time, as the loopback does."""
    opened = []

    def __init__(self, pid, sound):
        self.pid, self.sound, self.at, self.t0, self.closed = pid, sound, 0, time.monotonic(), False
        Player.opened.append(self)

    def get_read_available(self):
        return 0 if self.sound is None else int((time.monotonic() - self.t0) * RATE) - self.at

    def read(self, frames, exception_on_overflow=False):
        t = (np.arange(frames) + self.at) / RATE
        self.at += frames
        mono = self.sound(t).astype(np.float32)
        return np.repeat(mono, 2).tobytes()

    def stop_stream(self):
        pass

    def close(self):
        self.closed = True


check("numpy waits until something is listened to", LAZY)
feed = spectrum.SpectrumFeed()
feed.start(None)
check("no player: idle, silent, one sentence why", feed.source == "idle" and not feed.active()
      and max(feed.levels()) == 0 and feed.why() == spectrum.NO_PLAYER and len(feed.levels()) == spectrum.BANDS)
real_numpy = sys.modules.get("numpy")
sys.modules["numpy"] = None                     # as on a PC without the video extras
feed.start(os.getpid())
check("no numpy: idle, one sentence why", wait(lambda: feed.why() == spectrum.NO_NUMPY, 2)
      and feed.source == "idle", feed.why())
if real_numpy is None:
    del sys.modules["numpy"]
else:
    sys.modules["numpy"] = real_numpy
feed.stop()

try:
    import numpy as np
except ImportError:
    np = None
    print("NOTE  numpy is not installed: the feed's own tests are left out")

if np is not None:
    def hear(sound, seconds=1.5, ear=None):
        ear = ear or spectrum.Ear(np, RATE)
        n = RATE // 60
        for k in range(int(seconds * 60)):
            ear.hear(sound((np.arange(n) + k * n) / RATE).astype(np.float32))
            ear.look(1 / 60)
        return ear

    def tone(f, size=0.3):
        return lambda t: size * np.sin(2 * np.pi * f * t)

    ear = spectrum.Ear(np, RATE)
    off = []
    for f in (50, 110, 440, 1000, 5000, 12000):
        levels = hear(tone(f)).levels
        want = min(range(len(ear.centres)), key=lambda i: abs(math.log(ear.centres[i] / f)))
        off.append(abs(max(range(len(levels)), key=levels.__getitem__) - want))
    check("a tone stands in its own band (50 Hz to 12 kHz)", max(off) <= 1, f"bands off: {off}")
    noise = np.random.default_rng(1).normal(size=RATE * 4)

    def music(size):
        def sound(t):
            i = (t * RATE).astype(int) % len(noise)
            return size * (np.sin(2 * np.pi * 60 * t) * np.exp(-(t % 0.5) * 9) + 0.3 * np.sin(2 * np.pi * 440 * t)
                           + 0.05 * noise[i])
        return sound
    loud, quiet = hear(music(0.5), 3), hear(music(0.004), 3)
    check("quiet music fills the picture as loud music does", abs(sum(loud.levels) - sum(quiet.levels)) < 3
          and max(quiet.levels) > 0.6, f"{sum(loud.levels):.1f} and {sum(quiet.levels):.1f}")
    ear = hear(music(0.5), 2)
    top = max(ear.levels)
    hear(lambda t: 0 * t, 1 / 60, ear)
    soon = max(ear.levels)
    hear(lambda t: 0 * t, 2, ear)
    check("silence: a smooth fall, then nothing at all", soon > top * 0.9 and max(ear.levels) == 0 and ear.wave == [],
          f"{top:.2f}, a frame later {soon:.2f}, then {max(ear.levels):.2f}")
    ear, rise = spectrum.Ear(np, RATE), 0
    while max(ear.levels) < 0.6 and rise < 30:
        hear(tone(1000), 1 / 60, ear)
        rise += 1
    check("a sound is on the screen within 3 frames", rise <= 3, f"{rise} frames")
    ear, beats = spectrum.Ear(np, RATE), 0
    n = RATE // 60
    for k in range(60 * 8):
        ear.hear(music(0.5)((np.arange(n) + k * n) / RATE).astype(np.float32))
        ear.look(1 / 60)
        beats += ear.beat
    check("beats: about one for each of 16 kicks", 13 <= beats <= 18, f"{beats}")
    t = time.perf_counter()
    for _ in range(300):
        ear.look(1 / 90)
    each = (time.perf_counter() - t) / 300 * 1000
    check("a look at the sound is cheap", each < 1.5, f"{each:.2f} ms, {each * 9:.1f} % of one core at 90 a second")
    ear = hear(tone(220), 1)
    shown = []
    for k in range(20):                         # a held note must stand still, wherever the looks fall
        ear.hear(tone(220)((np.arange(700) + RATE + k * 700) / RATE).astype(np.float32))
        ear.look(700 / RATE)
        shown.append(ear.wave)
    swing = max(abs(a - b) for x, y in zip(shown, shown[1:]) for a, b in zip(x, y))
    check("the wave of a held note stands still", swing < 0.12 and max(shown[-1]) > 0.9, f"moves by {swing:.2f}")
    caps = spectrum.Caps(1)
    path = [caps.step([v], 1 / 60)[0] for v in [0.8] + [0.1] * 120]
    check("a cap waits, then falls onto the bar", path[15] == 0.8 and path[40] < 0.75 and path[-1] == 0.1)

    # the thread, on streams that never leave this file
    from twistedpair.video import process_loopback
    real_open = process_loopback.open_process_loopback
    sounds = {11: music(0.4), 22: tone(3000), 33: None}
    process_loopback.open_process_loopback = lambda pid: (
        (None, Player(pid, sounds[pid]), RATE, 2, "made up") if pid in sounds else None)
    feed.start(11)
    check("the player's sound arrives", wait(feed.active, 3) and wait(lambda: max(feed.levels()) > 0.5, 2)
          and feed.source == "process" and feed.why() == "" and len(feed.wave()) > 100)
    first = feed.now.thread
    feed.start(11)
    check("the same player again changes nothing", feed.now.thread is first and len(Player.opened) == 1)
    feed.start(22)
    check("another player (it was restarted): the capture moves over",
          wait(lambda: feed.active() and feed.levels().index(max(feed.levels())) > 35, 3)
          and wait(lambda: not first.is_alive() and Player.opened[0].closed, 1))
    Player.opened[-1].sound = None              # the process died: no data, no error
    check("the player dies: silence, no error", wait(lambda: not feed.active(), 2)
          and wait(lambda: max(feed.levels()) == 0, 2) and feed.now.thread.is_alive())

    def broken():
        raise OSError("device gone")
    Player.opened[-1].get_read_available = broken
    check("a capture that breaks ends in idle, not in a crash", wait(lambda: not feed.now.thread.is_alive(), 1)
          and feed.source == "idle" and feed.why() == spectrum.NO_CAPTURE)
    feed.start(11)
    check("and start() listens again", wait(feed.active, 3))
    feed.stop()
    check("stop: no thread, no levels", wait(lambda: not any(t.name == "spectrum" for t in threading.enumerate()), 1)
          and max(feed.levels()) == 0 and not feed.active())
    feed.start(33)                              # a player that is there and says nothing: muted, dead, or elsewhere
    wait(lambda: feed.source == "process", 2)
    early = feed.why()
    feed.now.since -= spectrum.SILENT_S + 1
    check("a silent player: after a while one sentence says so", early == "" and feed.why() == spectrum.NO_SOUND)
    looks = []
    real_look = spectrum.Ear.look
    spectrum.Ear.look = lambda self, dt: looks.append(1) or real_look(self, dt)
    time.sleep(1)
    spectrum.Ear.look = real_look
    check("silence costs next to nothing", len(looks) < 30, f"{len(looks)} looks a second")
    opens = len(Player.opened)
    Player.opened[-1].sound = tone(500)
    wait(feed.active, 1)
    Player.opened[-1].sound = None
    spectrum.STALL_S, patience = 0.2, spectrum.STALL_S
    wait(lambda: len(Player.opened) >= opens + 1, 3)
    broken_one = Player.opened[-1]
    broken_one.get_read_available = broken
    check("a capture opened again and then broken is closed too", wait(lambda: not feed.now.thread.is_alive(), 2)
          and all(p.closed for p in Player.opened), f"{len(Player.opened)} opened")
    spectrum.STALL_S = patience
    for k in range(50):
        feed.start(11 if k % 2 else 22)
        if k % 3 == 0:
            feed.stop()
            assert max(feed.levels()) == 0
    feed.stop()
    check("50 starts and stops: no thread and no capture is left", wait(lambda: not any(
        t.name == "spectrum" for t in threading.enumerate()) and all(p.closed for p in Player.opened), 3),
        f"{len(Player.opened)} opened")
    thrown = visuals.Stage(keys.DEFAULT_KEYMAP)
    thrown.show()
    thrown.start(11)
    wait(thrown.feed.active, 2)
    thrown.deleteLater()                        # while it is seen, draws and listens
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    check("a stage thrown away while it runs takes its thread with it", wait(lambda: not any(
        t.name == "spectrum" for t in threading.enumerate()), 1))
    feed.start(44)
    check("no capture to be had: idle, one sentence why", wait(lambda: feed.why() == spectrum.NO_CAPTURE, 2))
    feed.stop()
    process_loopback.open_process_loopback = real_open
    if sys.platform == "win32":
        opened = real_open(os.getpid())         # this process makes no sound: only that Windows opens it
        check("Windows opens the capture of one process (this one)", opened is not None)
        if opened:
            opened[1].stop_stream()
            opened[1].close()
source = Path(spectrum.__file__).read_text(encoding="utf-8")
check("nothing here can hear the whole PC", "pyaudio" not in source.lower() and "AudioCapture" not in source)


# ---------- the pictures ----------

class Song:
    """A feed that needs no sound: a busy, moving spectrum with a beat."""
    source = "process"

    def __init__(self):
        self.t, self.on, self.pid, self.starts, self.stops = 0.0, True, None, 0, 0

    def start(self, pid):
        self.pid, self.starts = pid, self.starts + 1

    def stop(self):
        self.stops += 1

    def levels(self):
        if not self.on:
            return [0.0] * 64
        beat = math.exp(-(self.t % 0.5) * 5)
        return [max(0.0, min(1.0, (0.75 * beat if i < 12 else 0.35) + 0.3 * math.sin(i * 0.5 + self.t * 3)
                             * math.sin(i * 0.17 - self.t))) for i in range(64)]

    def wave(self):
        return [math.sin(i * 0.05 + self.t) * math.sin(i * 0.013) for i in range(512)]

    def bass(self):
        return sum(self.levels()[:10]) / 10

    def pulse(self):
        return math.exp(-(self.t % 0.5) * 6)

    def active(self):
        return self.on

    def why(self):
        return "" if self.on else spectrum.NO_PLAYER


def cover(*colours):
    pix = QPixmap(300, 300)
    p = QPainter(pix)
    for i, c in enumerate(colours):
        p.fillRect(0, i * 300 // len(colours), 300, 300 // len(colours) + 1, QColor(c))
    p.end()
    return pix


def make(w=1100, h=680, name="twistedpair"):
    st = visuals.Stage(keys.DEFAULT_KEYMAP)
    st.feed = Song()
    st.resize(w, h)
    st.set_colours(theme.colours(name))
    st.set_song({"name": "Midnight City Lights", "artists": [{"name": "The Paper Kites"}, "Aurora"]})
    st.set_cover(cover("#1b1240", "#c2356b", "#f2a23c"))
    st.set_state(False, 83_000, 243_000)
    st.set_lyric("And the city never sleeps tonight", "We are only passing through")
    st.show()
    st.start(4321)
    app.processEvents()
    return st


def play(st, seconds, each=None):
    for _ in range(int(seconds * 60)):
        st.feed.t += 1 / 60
        st.advance(1 / 60)
        if each:
            each()


def picture(st) -> QImage:
    image = QImage(st.scene.w, st.scene.h, QImage.Format.Format_RGB32)
    p = QPainter(image)
    st.draw(p)
    p.end()
    return image


def ms(f, n=60):
    took = []
    for _ in range(n):
        t = time.perf_counter()
        f()
        took.append((time.perf_counter() - t) * 1000)
    return sorted(took)[n // 2]


app.setStyleSheet(theme.stylesheet(theme.colours("twistedpair")))
t = time.perf_counter()
stage = make()
check("the stage opens quickly", time.perf_counter() - t < 0.4, f"{(time.perf_counter() - t) * 1000:.0f} ms")
stage.timer.stop()                              # the tests move the clock themselves
loud = visuals.Scene()
loud.fit(1100, 680, 1.0, app.font())
loud.calm, loud.wave = True, []                         # reduced motion: only the levels are there
bad = 0
for form in (visuals.CLASSES[k] for k, _, _ in visuals.FORMS):
    f = form()
    f.resize(loud)
    for level in (0.0, 0.45, 0.7, 1.0):
        loud.levels = [level] * visuals.BANDS
        loud.bass = loud.pulse = loud.energy = level
        for n in range(120):
            loud.t = n * 0.37
            try:
                f.step(loud, 0.033)
            except (IndexError, ValueError, ZeroDivisionError):
                bad += 1
check("no picture breaks with loud music and reduced motion", not bad, f"{bad} frames")
names = [k for k, _, _ in visuals.FORMS]
check("at least five forms, each with a class and a sentence", len(names) >= 5 and set(names) == set(visuals.CLASSES)
      and all(about for _, _, about in visuals.FORMS), ", ".join(names))
seen = {}
for key in names:
    stage.set_form(key)
    stage.old = None
    play(stage, 1.2)
    a = picture(stage)
    play(stage, 0.4)
    seen[key] = a
    moving = a != picture(stage)
    small = a.scaled(55, 34, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    bg = QColor(stage.scene.colours[0])
    lit = sum(abs(small.pixelColor(x, y).lightness() - bg.lightness()) > 4 for x in range(55) for y in range(7, 28))
    check(f"{key}: draws and moves", moving and lit > 80, f"{100 * lit // (55 * 21)} % of the picture lit")
check("no two forms draw the same", len({bytes(i.constBits()) for i in seen.values()}) == len(names))

for w, h, limit in ((1100, 680, 5.0), (2560, 1440, 12.0), (3840, 2160, 16.0)):
    st = make(w, h)
    st.timer.stop()
    slow, turn, line = 0.0, 0.0, []
    for key in names:
        t = time.perf_counter()
        st.set_form(key)
        turn = max(turn, (time.perf_counter() - t) * 1000)
        st.old = None
        play(st, 1)
        steps = ms(lambda: play(st, 1 / 60))
        paint = ms(st.repaint)
        slow = max(slow, paint)
        line.append(f"{key} {steps:.1f}+{paint:.1f}")
    check(f"{w} x {h}: a paint with the words over it under {limit:.0f} ms", slow < limit,
          f"step+paint ms: {', '.join(line)}; another form {turn:.0f}")
    st.hide()
    st.deleteLater()

for w, h, size in ((360, 260, 10), (520, 420, 10), (780, 500, 10), (1920, 300, 10), (300, 900, 10), (1100, 680, 9),
                   (1100, 680, 18), (780, 500, 18), (520, 420, 18)):
    st = make(w, h)
    app.setStyleSheet(theme.stylesheet(theme.colours("twistedpair"), size=size))     # changed while it is open
    app.processEvents()
    st.timer.stop()
    for key in names:
        st.set_form(key)
        play(st, 0.1)
        st.repaint()
    st.wake()
    app.processEvents()
    shown = [x for x in (*st.panel.words.values(), st.panel.bar, st.panel.title) if x.isVisible()]
    rects = [x.geometry() for x in shown]
    inside = all(st.panel.rect().contains(r) for r in rects)
    apart = not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
    whole = all(x.width() >= x.sizeHint().width() for x in st.panel.words.values() if x.isVisible())
    check(f"{w} x {h}, text size {size}: the words fit and none lies over another",
          inside and apart and whole and st.panel.words["back"].isVisible(),
          f"{len(shown)} shown")
    st.hide()
    st.deleteLater()
app.setStyleSheet(theme.stylesheet(theme.colours("twistedpair")))
app.processEvents()


# ---------- light: no flashing, enough contrast ----------

def lights(image) -> list:
    small = image.scaled(22, 14, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return [theme.themes.luminance(small.pixelColor(x, y).name()) for x in range(22) for y in range(14)]


import numpy  # noqa: E402

BLOWS = 5


class Hammer(Song):
    """The worst music there is: everything at once, five times a second, through the real ballistics."""

    def __init__(self):
        super().__init__()
        self.ear, self.at, self.noise = spectrum.Ear(numpy, 48000), 0, numpy.random.default_rng(5)

    def levels(self):
        n = max(0, int(self.t * 48000) - self.at)
        if n:
            t = (numpy.arange(n) + self.at) / 48000
            self.at += n
            since = (t * BLOWS) % 1 / BLOWS                 # seconds since the last blow
            self.ear.hear(((0.7 * numpy.sin(2 * numpy.pi * 55 * since) * numpy.exp(-since * 14)
                            + 0.4 * self.noise.standard_normal(n) * numpy.exp(-since * 25))).astype(numpy.float32))
            self.ear.look(n / 48000)
        return self.ear.levels


strong = max(map(theme.colours, theme.all_themes()), key=lambda c: theme.contrast(c.accent_fill, c.background)).name
stage.set_colours(theme.colours(strong))
stage.feed = Hammer()
worst = {}
for key in names:
    stage.set_form(key)
    stage.old = None
    play(stage, 1)
    frames = []
    play(stage, 2, lambda: frames.append(lights(picture(stage))))
    # WCAG 2.3.1: a flash is a place going 10 % up and down again; more than a quarter of the picture, over 3 a second
    turns = []
    for i in range(len(frames[0])):
        low = high = frames[0][i]
        way, count = 0, 0
        for f in frames:
            v = f[i]
            low, high = min(low, v), max(high, v)
            if way <= 0 and v - low >= 0.10 and min(v, low) < 0.80:
                way, count, high = 1, count + 1, v
            elif way >= 0 and high - v >= 0.10 and min(v, high) < 0.80:
                way, count, low = -1, count + 1, v
        turns.append(count / 2 / 2)                         # two turns are a flash, two seconds were watched
    worst[key] = sum(x > 3 for x in turns) / len(turns)
check(f"nothing flashes, even in {strong} with five blows a second", max(worst.values()) <= 0.25,
      "part of the picture over 3 a second: " + ", ".join(f"{k} {100 * v:.0f} %" for k, v in worst.items()))

weak = []
for name in theme.all_themes():
    c = theme.colours(name)
    stage.set_colours(c)
    for what, colour in (("accent", stage.accent), ("title", stage.base["foreground"]), ("muted", stage.base["muted"])):
        if theme.contrast(colour, c.background) < 4.45:
            weak.append((name, what))
    if theme.contrast(stage.scene.colours[12], c.background) < 2.5:
        weak.append((name, "picture"))
check(f"words and picture are readable in all {len(theme.all_themes())} themes", not weak, f"{weak[:4]}")
stage.set_colours(theme.colours("twistedpair"))
stage.feed = Song()

BG = theme.colours("twistedpair").background
found = visuals.cover_colours(cover("#1b1240", "#c2356b", "#f2a23c"), BG)
check("colours from a cover: two or three, visible", 2 <= len(found) <= 3
      and all(theme.contrast(c, BG) >= 2.95 for c in found), f"{found}")
grey = visuals.cover_colours(cover("#222222", "#999999"), BG)
check("a black and white cover gives its own greys, no cover gives none", grey and all(QColor(c).saturationF() < 0.26 for c in grey)
      and visuals.cover_colours(None, BG) == [])
theme_colours = list(stage.scene.colours)
stage.set_from_cover(True)
from_cover = list(stage.scene.colours)
stage.set_cover(cover("#222222", "#999999"))
check("set_from_cover: the cover's, a grey one's too",
      from_cover != theme_colours and stage.scene.colours not in (theme_colours, from_cover))
stage.set_form("cover")
stage.set_cover(cover("#101010", "#1fa0a0", "#e0e0e0"))
stage.set_from_cover(True)
stage.old = None
play(stage, 0.5)
image, teal = picture(stage), 0
for x in range(0, image.width(), 3):
    for y in range(image.height() // 4, image.height() * 3 // 4, 3):
        c = image.pixelColor(x, y)
        teal += c.blue() - c.red() > 35 and c.green() - c.red() > 35
check("the cover form shows the cover's own colours", teal > 100, f"{teal} teal places")
stage.set_from_cover(False)
stage.set_form("bars")


# ---------- words, keys and mouse ----------

got = []
stage.action.connect(lambda a: got.append(a))
stage.closed.connect(lambda: got.append("CLOSED"))
stage.form_changed.connect(lambda k: got.append("form " + k))
stage.fullscreen_clicked.connect(lambda: got.append("FULL"))
stage.seek_to.connect(lambda f: got.append(round(f, 2)))
stage.words_changed.connect(lambda on: got.append(f"words {on}"))
stage.cover_colours_changed.connect(lambda on: got.append(f"cover {on}"))


def press(key, text="") -> list:
    got.clear()
    QApplication.sendEvent(stage, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))
    return list(got)


def mouse(w, kind, x, y, buttons=Qt.MouseButton.NoButton):
    at = QPointF(x, y)
    button = Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
    QApplication.sendEvent(w, QMouseEvent(kind, at, QPointF(w.mapToGlobal(at.toPoint())), button, buttons,
                                          Qt.KeyboardModifier.NoModifier))


stage.set_form("bars")
check("down and up change the picture", press(Qt.Key.Key_Down) == ["form mirror"]
      and press(Qt.Key.Key_Up) == ["form bars"])
check("up from the first is the last", press(Qt.Key.Key_Up) == ["form " + names[-1]])
check("the keys at the other hand do the same", press(Qt.Key.Key_S, "s") == ["form bars"])
check("Esc goes back", press(Qt.Key.Key_Escape) == ["CLOSED"])
check("everything else is passed on", press(Qt.Key.Key_Space, " ") == ["toggle_play"]
      and press(Qt.Key.Key_E, "e") == ["next_track"] and press(Qt.Key.Key_Tab) == ["mini_player"]
      and press(Qt.Key.Key_C, "c") == ["lyrics_view"])
press(Qt.Key.Key_R, "r")
texts = [a.text() for a in stage.menu.actions()] if stage.menu else []
check("the item menu's key opens the visuals' own menu", len(texts) == len(names) + 7
      and texts[-1] == "back to the app")
if stage.menu:
    stage.menu.close()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
check("a closed menu is forgotten", stage.menu is None)
passed_on = press(Qt.Key.Key_Return)
check("Enter opens it too, and nothing in the hidden page", passed_on == [] and stage.menu is not None)
if stage.menu:
    stage.menu.close()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()


# ---------- what a key changed is shown ----------
SONG = {"id": "x", "uri": "spotify:track:x", "name": "Go", "artists": [{"name": "Somebody"}], "liked": True}
heart, panel = stage.panel.heart, stage.panel
had = heart.isVisibleTo(panel)
stage.set_song(SONG)
app.processEvents()
check("the heart stands right after the name, lit when liked", not had and heart.isVisibleTo(panel) and heart.text() == "♥"
      and heart.property("on") == "true" and heart.x() == panel.title.geometry().right() + 1
      and heart.height() >= 24 and heart.width() >= 24, f"{heart.geometry()} {panel.title.geometry()}")
lit = panel.grab().toImage()
stage.set_song({**SONG, "liked": False})
check("the like taken back: the open heart, at once", heart.text() == "♡" and heart.property("on") == "false"
      and panel.grab().toImage() != lit)
got.clear()
mouse(heart, QEvent.Type.MouseButtonPress, 5, 5, Qt.MouseButton.LeftButton)
check("a click on it is a like", got == ["like_playing"], f"{got}")
mouse(heart, QEvent.Type.MouseButtonDblClick, 5, 5, Qt.MouseButton.LeftButton)
check("a quick second click is another one, not the full screen", got == ["like_playing"] * 2, f"{got}")
stage.set_song({**SONG, "name": "A name that goes on and on " * 8})
check("a long name gives way to it", panel.title.text().endswith("…") and heart.isVisibleTo(panel)
      and heart.geometry().right() < panel.words["prev_track"].x(), f"{heart.geometry()}")
stage.set_song({**SONG, "id": None, "uri": "spotify:local:a:b:c:200"})
check("no heart on a file of one's own", not heart.isVisibleTo(panel))
stage.hide_words()
stage.say("volume 55")
check("a passing word stands alone at the foot of the picture, the controls stay away", not panel.isVisible()
      and stage.toast.isVisible() and stage.toast.text() == "volume 55" and stage.toast.geometry().bottom() < stage.height())
stage.wake()
check("with the controls there it is their quiet line", panel.note.isVisible() and panel.note.text() == "volume 55"
      and not stage.toast.isVisible() and panel.note.geometry().bottom() < panel.bar.geometry().center().y())
stage.say("volume 60")
stage.advance(0.02)
check("the next one takes its place, a frame does not", panel.note.text() == "volume 60")
wait(lambda: app.processEvents() or not stage.said, 4)
check("it goes after two seconds", not panel.note.isVisible() and not stage.toast.isVisible() and stage.said == "" and visuals.SAID_MS == 2000)
stage.why = "a reason"
stage.show_note()
stage.say("liked")
stage.said_enough()
check("and what was there comes back", panel.note_text == "a reason")
stage.why = ""
stage.show_note()
stage.set_song(None)


def choose(n) -> list:
    """What entry n of the stage's menu does."""
    stage.open_menu()
    stage.open_menu()                           # a second call opens no second menu
    one = len(stage.findChildren(keys.Menu)) == 1
    got.clear()
    stage.menu.actions()[n].trigger()
    stage.menu.close()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    return list(got) if one else ["two menus"]


stage.set_form(names[-1])
did = [choose(n) for n in range(len(names))]
last = [choose(n)[0] for n in range(len(names) + 3, len(names) + 7)]
check("every entry of the menu does what it says", did == [["form " + k] for k in names]
      and last == ["words False", "cover True", "FULL", "CLOSED"], f"{last}")
stage.set_words(True)
stage.set_from_cover(False)
stage.set_form("bars")


def hold(key, text="") -> list:
    """A key held down: one press and nine repeats."""
    got.clear()
    for n in range(10):
        QApplication.sendEvent(stage, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text, n > 0))
    return list(got)


check("a held key does its thing once (play does not flicker)", hold(Qt.Key.Key_Space, " ") == ["toggle_play"]
      and hold(Qt.Key.Key_E, "e") == ["next_track"] and hold(Qt.Key.Key_Down) == ["form mirror"])
check("but the volume goes on", hold(Qt.Key.Key_W, "W") == ["volume_up"] * 10)


WHEEL_AT = [300, 200]


def wheel(step, times) -> list:
    got.clear()
    for _ in range(times):
        QApplication.sendEvent(stage, QWheelEvent(QPointF(*WHEEL_AT), QPointF(*WHEEL_AT), QPoint(), QPoint(0, step),
                                                  Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                                  Qt.ScrollPhase.NoScrollPhase, False))
    return list(got)


check("the wheel over the picture is nothing", wheel(120, 1) == [])
WHEEL_AT[:] = [300, stage.height() - 30]
stage.wake()
check("over the controls it is the volume, a touchpad's small steps too", wheel(120, 1) == ["volume_up"]
      and wheel(-240, 1) == ["volume_down"] * 2 and wheel(8, 15) == ["volume_up"] and wheel(-8, 15) == ["volume_down"])
stage.set_form("bars")
clicks = {}
for name, word in stage.panel.words.items():
    if name != "form":
        got.clear()
        word.click()
        clicks[name] = list(got)
check("the words do what they say", clicks == {
    "prev_track": ["prev_track"], "toggle_play": ["toggle_play"], "next_track": ["next_track"],
    "form_back": ["form " + names[-1]], "form_on": ["form bars"], "lyrics": ["words False"], "colours": ["cover True"],
    "full": ["FULL"], "back": ["CLOSED"]}, "" if len(clicks) == 9 else f"{clicks}")
stage.set_from_cover(False)
stage.set_words(True)
bar = stage.panel.bar
got.clear()
mouse(bar, QEvent.Type.MouseButtonPress, bar.width() / 2, bar.height() / 2, Qt.MouseButton.LeftButton)
mouse(bar, QEvent.Type.MouseButtonRelease, bar.width() / 2, bar.height() / 2)
check("a click on the bar seeks", got == [0.5], f"{got}")
stage.set_state(False, 83_000, 243_000)
check("a position that runs", stage.panel.pos.text() == "1:23" and stage.panel.dur.text() == "4:03",
      f"{stage.panel.pos.text()} {stage.panel.dur.text()}")
stage.set_state(True, 60_000, 243_000)
check("paused: the word is play, the time stands", stage.panel.words["toggle_play"].text() == "play"
      and stage.panel.pos.text() == "1:00")
stage.set_state(False, 60_000, 243_000)
check("words for a screen reader", all(w.accessibleName() for w in stage.panel.words.values())
      and stage.accessibleName() == "Visuals: bars" and stage.accessibleDescription())

def gone(seconds=1.0):
    """How long until the controls are gone."""
    began = time.monotonic()
    while stage.panel.isVisible() and time.monotonic() - began < seconds:
        app.processEvents()
        time.sleep(0.005)
    return time.monotonic() - began


stage.hide_words()
stage.hide_timer.stop()
mouse(stage, QEvent.Type.MouseMove, 300, 200)
check("a move over the picture shows the pointer, not the controls", not stage.panel.isVisible()
      and stage.cursor().shape() == Qt.CursorShape.ArrowCursor)
stage.hide_timer.stop()
stage.rest()
check("... which goes when it rests", stage.cursor().shape() == Qt.CursorShape.BlankCursor)
low = stage.height() - 30
mouse(stage, QEvent.Type.MouseMove, 300, low)
check("down at the bottom edge they are there at once", stage.panel.isVisible())
stage.pace()
mouse(stage, QEvent.Type.MouseMove, 300, 200)
took = gone()
check("back up: gone in a blink", not stage.panel.isVisible() and took < 0.45, f"{took:.2f} s")
mouse(stage, QEvent.Type.MouseMove, 320, low)
check("resting there they stay for about a second", 900 <= stage.hide_timer.remainingTime() <= 1200,
      f"{stage.hide_timer.remainingTime()} ms")
stage.hide_words()
mouse(stage, QEvent.Type.MouseMove, 320, low)
check("a resting mouse does not bring them back", not stage.panel.isVisible())
press(Qt.Key.Key_Space, " ")
check("a key does not either", not stage.panel.isVisible())
press(Qt.Key.Key_Down)
check("another picture says its name", stage.toast.isVisible() and stage.toast.text() == stage.form_name())
press(Qt.Key.Key_Up)
stage.said_enough()


# ---------- the clock ----------

stage.old = stage.fading = None
play(stage, 1)
stage.pace()
quick = stage.timer.interval()
stage.cost = 20.0
stage.pace()
slow = stage.timer.interval()
stage.cost = 0.0
stage.feed.on = False
play(stage, 3)
stage.old = None
stage.pace()
alone = stage.timer.interval()
note = stage.panel.note_text
stage.set_state(True, 60_000, 243_000)
play(stage, 0.1)
stage.pace()
check("60 a second with sound, 30 by itself or on a slow PC, 10 paused",
      (quick, slow, alone, stage.timer.interval()) == (16, 33, 33, 100),
      f"{quick}, {slow}, {alone}, {stage.timer.interval()} ms")
check("no sound: one sentence says why, not while paused", note == spectrum.NO_PLAYER and stage.panel.note_text == "")
quiet = {}
for key in names:
    stage.set_form(key)
    stage.old = None
    play(stage, 1)
    a = picture(stage)
    play(stage, 1.5)
    quiet[key] = a != picture(stage)
check("by itself every picture still moves, calmly", all(quiet.values()), f"{[k for k, v in quiet.items() if not v]}")
starts, stops = stage.feed.starts, stage.feed.stops
stage.hide()
hidden = not stage.timer.isActive() and stage.feed.stops > stops
stage.show()
check("hidden: no drawing, no listening; shown: again", hidden and stage.timer.isActive()
      and stage.feed.starts > starts and stage.feed.pid == 4321)
stage.stop()
check("stop() stops both", not stage.timer.isActive())
stage.start(4321)
stage.window().isMinimized = lambda: True       # asked for by the stage: no window here can be minimised
stops, starts = stage.feed.stops, stage.feed.starts
stage.tick()
stage.set_state(False, 60_000, 243_000)
stage.start(77)                                 # the player is restarted meanwhile
asleep = (stage.timer.interval(), stage.feed.stops - stops, stage.feed.starts - starts)
del stage.window().isMinimized
stage.tick()
check("minimised: a glance now and then, no listening; back: the newest player", asleep == (400, 1, 0)
      and stage.feed.pid == 77 and stage.timer.interval() <= 33, f"{asleep}, {stage.feed.pid}")

before = len(QApplication.allWidgets())
for k in range(50):
    stage.hide()
    stage.stop()
    stage.show()
    stage.start(77)
    stage.next_form(1)
    app.processEvents()
check("closed and opened 50 times: nothing piles up", len(QApplication.allWidgets()) == before)
stage.hide()
t = time.process_time()
end = time.monotonic() + 1
while time.monotonic() < end:
    app.processEvents()
    time.sleep(0.02)
took = (time.process_time() - t) * 1000
check("hidden it takes no time at all", took < 50, f"{took:.0f} ms in 1 s")
stage.show()
stage.set_form("bars")
stage.start(0)
stage.timer.stop()

stage.feed.on = True
real_calm = visuals.reduced_motion
check("Windows is asked about its animations", isinstance(real_calm(), bool), f"reduced motion: {real_calm()}")


def jump(calm) -> float:
    """The biggest change of the levels from one frame to the next, over three seconds of beats."""
    visuals.reduced_motion = lambda: calm
    most, before = 0.0, None
    for _ in range(180):
        play(stage, 1 / 60)
        if before:
            most = max(most, max(abs(a - b) for a, b in zip(before, stage.scene.levels)))
        before = stage.scene.levels
    return most


play(stage, 2)
lively, calm = jump(False), jump(True)
check("reduced motion: no sudden changes", calm < 0.05 and lively > 4 * calm and stage.scene.pulse == 0,
      f"{lively:.2f} and {calm:.3f} of the height in one frame")
visuals.reduced_motion = real_calm
stage.refit()

check("letters: no spaces, no pictures, accents stay on", visuals.letters("Café \U0001F600 (x)") == list("Café(x)")
      and visuals.letters("e\u0301a") == ["e\u0301", "a"])
stage.set_form("rain")
for title in ("", "\u6771\u4eac \u591c", "\u041f\u0440\u0438\u0432\u0435\u0442", "\u0645\u0631\u062d\u0628\u0627",
              "x" * 400):
    stage.set_song({"name": title, "artists": []})
    stage.set_lyric(title * 3)
    play(stage, 0.5)
    stage.repaint()
stage.set_song(None)
stage.set_lyric("")
stage.set_cover(None)
for key in names:
    stage.set_form(key)
    play(stage, 0.1)
    stage.repaint()
stage.set_song({"name": "one\ntwo", "artists": [{"name": None}, {}, {"name": "A"}, "B"]})
check("names with gaps in them, or over two lines", stage.panel.song == {"title": "one two", "sub": "A, B"})
stage.set_song({"name": None, "artists": None})
stage.set_form("rain")
for k in range(300):                            # a night of songs in Chinese: 2700 different letters
    stage.set_lyric("".join(chr(0x4E00 + 9 * k + i) for i in range(9)))
    play(stage, 1 / 60)
size = stage.picture.glyphs.pix.width() * stage.picture.glyphs.pix.height() * 4 / 1e6
check("the rain does not keep every letter it ever drew", size < 20, f"{size:.0f} MB")
LINES = [(1000 * i, f"line {i} of the song") for i in range(40)]
stage.set_words(True)
stage.lyrics.set_lines(("a", "ok", 0), LINES)
stage.lyrics.set_current(9)
high = []
for w_, h_ in ((640, 400), (1100, 680), (1920, 1080)):
    stage.resize(w_, h_)
    app.processEvents()
    stage.lyrics.grab()
    high.append(stage.lyrics.big_fm.height())
check("the lyrics over the picture: the panel's own look, larger on a larger window", stage.lyrics.isVisible()
      and high[0] < high[1] < high[2], high)
stage.toggle_words()
check("... and off", not stage.lyrics.isVisible())
stage.toggle_words()
stage.set_small(True)
check("... never on the small one: they stand beside it", not stage.lyrics.isVisible())
stage.set_small(False)
stage.resize(1100, 700)
spans = {}
stage.set_words(False)
for key in names:
    stage.set_form(key)
    play(stage, 0.6)
    stage.old = None
    img = picture(stage).scaled(60, 30, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    ground = QColor(stage.scene.colours[0]).lightness()
    seen = [(x, y) for x in range(60) for y in range(30) if abs(img.pixelColor(x, y).lightness() - ground) > 1]
    spans[key] = ((max(x for x, _ in seen) - min(x for x, _ in seen) + 1) / 60, max(y for _, y in seen) / 30) if seen else (0, 0)
check("every picture goes from edge to edge", all((w > 0.9 or k == "cover") and low > 0.8 for k, (w, low) in spans.items()),
      {k: (round(a, 2), round(b, 2)) for k, (a, b) in spans.items()})
stage.set_words(True)
stage.set_form("wave")
bad = 0
for loud in (1.0, 4.0, 40.0):                   # a wave at the limit, at its limit
    stage.picture.line = [0.0] * stage.picture.n
    for k in range(40):
        stage.scene.wave = [loud * (1 if (i // 7 + k) % 2 else -1) for i in range(256)]
        stage.scene.energy = 1.0
        try:
            stage.picture.step(stage.scene, 1 / 60)
        except IndexError:
            bad += 1
check("the loudest music does not break the wave", not bad, bad)
stage.resize(1100, 700)
stage.hide_words()
stage.say("a word")
stage.resize(800, 500)
check("a passing word stays in the picture when that changes", stage.rect().contains(stage.toast.geometry()))
stage.said_enough()
stage.lyrics.set_lines(("", "nothing"), [])
stage.set_form(names[0])
for w, h in ((0, 0), (1, 1), (3, 700), (900, 2)):
    stage.resize(w, h)
    for key in names:
        stage.set_form(key)
        stage.set_lyric("la " + key)
        stage.set_cover(cover("#c2356b"))
        play(stage, 1 / 30)
        picture(stage)
stage.resize(1100, 680)
stage.set_cover(QPixmap(1, 1))
stage.set_cover(QPixmap())
stage.set_state(True, None, None)
check("no size at all, and back", stage.scene.w == 1100 and stage.panel.pos.text() == "0:00")
check("any language, a very long name, nothing playing, no cover", stage.panel.song["title"] == "Nothing playing")
stage.set_form("no such form")
check("an unknown form is the first", stage.form == names[0])
check("no settings written", not saves, f"{saves}")
stage.hide()

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(1 if failed else 0)
