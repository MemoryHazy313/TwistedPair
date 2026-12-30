"""
beat_fx.py — what the video does on a beat ([B]).

Each beat event from beat_tracker gets a reaction chosen from what kind of hit
it is, so an edit doesn't repeat one move:
  kick / grid beat  punch: zoom + directional camera kick + RGB split +
                    contrast pop + vignette; now and then a tilt instead
  snare / clap      whip: a short directional motion smear
  off-grid accent   a time trick: the frame holds, or the last instant repeats
  roll (fast hits)  flicker: every hit cuts to black for one frame and back,
                    in sync with the hats (a full punch takes ~0.3 s to swell
                    and settle, far slower than a roll); the tracker's
                    "ticks" (roll hits between beats) too
  drop              the biggest punch, then the hit replays once
Time tricks read a ring buffer of the last second of frames, so they need
nothing but the video that is already playing.

Everything runs on the frame BEFORE the filter (grid filters stay locked) and
before the 313 inversion, with tone-symmetric effects, and on Qt compositing
(per-pixel numpy on the full frame cost ~15 ms at 3x). Zoom is always >= 1 and
every offset stays inside the zoom margin, so no background ever shows.
Envelopes run on wall-clock time, so the look is the same at 24, 30 or 60 fps.
"""

import math
import random
import time
from collections import deque

import numpy as np
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QImage, QPainter, QColor, QRadialGradient, QTransform

# ── punch (kicks, grid beats) ──────────────────────────────────────────────────
BEAT_TAU      = 0.13   # s — release time constant of the envelope
BEAT_ZOOM     = 0.07   # extra zoom at full strength (never < 1: edges stay covered)
BEAT_KICK     = 0.70   # share of the zoom margin used by the directional camera kick
BEAT_SPLIT    = 3.0    # RGB split at full strength, in base pixels
BEAT_PUNCH    = 0.30   # contrast gain at full strength (replaces the white flash)
BEAT_VIGNETTE = 0.30   # edge vignette at full strength (toward the panel background)

# ── tilt (a kick now and then) ─────────────────────────────────────────────────
TILT_DEG      = 2.2    # rotation at full strength; the zoom grows to cover the corners
TILT_TAU      = 0.16
TILT_CHANCE   = 0.25   # share of kicks that tilt instead of punching (never twice running)

# ── whip (snares, claps) ───────────────────────────────────────────────────────
WHIP_PX       = 9.0    # smear length at full strength, base pixels
WHIP_TAU      = 0.09
WHIP_COPIES   = 5

# ── flick (rolls) ──────────────────────────────────────────────────────────────
FLICKER_S     = 0.025  # each roll hit cuts the picture to black for this long, then
                       # straight back: an editor's flicker, in sync with the hats
                       # (the 313 inversion turns it white). Frames <= this after the
                       # first stay black: 1 frame at 24/30 fps, 2 at 60 (~33 ms
                       # either way); 0.035 gave 2 frames at 30 fps, 3 at 60

# ── time tricks ────────────────────────────────────────────────────────────────
BUFFER_S      = 1.0    # frames kept for time tricks
TRICK_GAP_S   = 0.5    # an accent's time trick at most this often (rolls and drops excepted)
HOLD_S        = 0.16   # an accent holds its frame this long
STUTTER_REPS  = 2      # the last instant repeats this many times
REPLAY_DELAY  = 0.18   # a drop replays its hit after this long ...
REPLAY_LEN    = 0.18   # ... for this long, then snaps back to live


def _cover_zoom(deg, w, h):
    """Zoom that keeps a frame rotated by deg covering the whole w x h view."""
    a = math.radians(abs(deg))
    return math.cos(a) + max(w / h, h / w) * math.sin(a)


class BeatFX:
    def __init__(self):
        self._rng = random.Random()
        self._vignette = None
        self.reset()

    def reset(self):
        self._look = None            # "punch" | "tilt" | "whip"
        self._t = None               # monotonic time the look started
        self._strength = 0.0
        self._dir = (0.0, 0.0)       # unit vector: camera kick / whip direction
        self._tilt_sign = 1.0
        self._last_look = None
        self._frames = deque()       # (time, QImage) — the last BUFFER_S of frames
        self._trick = None           # (kind, t0, params)
        self._flicker_t = None       # time of the last roll-hit flicker
        self._flicker_due = False    # the next rendered frame must be black
        self._was_black = False      # the last rendered frame was a flicker
        self._black_until = 0.0      # the current flicker's black lasts until
        self._last_trick = -1e9

    # ── events ───────────────────────────────────────────────────────────────
    def on_beat(self, ev, now=None):
        """Choose and start the reaction to one beat event (see module doc)."""
        now = time.monotonic() if now is None else now
        s = float(ev.get("strength", 0.6))
        s *= 0.8 + 0.2 * float(ev.get("intensity", 1.0))   # quieter sections, smaller moves

        # rolls: a black flicker ON TOP of whatever pulse is running (a pulse
        # starting right after a flicker used to replace it before it showed)
        if ev.get("tick") or ev.get("roll"):        # rolls come from the tracker's detector
            self._flicker_t, self._flicker_due = now, True
        if ev.get("tick"):
            return                       # a roll hit between beats: flicker only
        if ev.get("drop"):
            self._start("punch", now, 1.0)
            self._trick = ("replay", now, None)
            self._last_trick = now
        elif ev.get("accent") and now - self._last_trick >= TRICK_GAP_S:
            kind = "hold" if self._rng.random() < 0.5 else "stutter"
            self._trick = (kind, now, 0.07)
            self._last_trick = now
            self._start("whip" if ev.get("snare") and not ev.get("kick") else "punch", now, 0.7 * s)
        elif ev.get("snare") and not ev.get("kick"):
            self._start("whip", now, s)
        elif self._last_look != "tilt" and self._rng.random() < TILT_CHANCE:
            self._tilt_sign = -self._tilt_sign
            self._start("tilt", now, s)
        else:
            self._start("punch", now, s)

    def _start(self, look, now, strength):
        self._look, self._t, self._strength = look, now, strength
        self._last_look = look
        a = self._rng.uniform(0.0, 2.0 * math.pi)
        if look == "whip":               # mostly sideways, like a camera whip
            a = self._rng.choice((0.0, math.pi)) + self._rng.uniform(-0.35, 0.35)
        self._dir = (math.cos(a), math.sin(a))

    # ── frames: time tricks ──────────────────────────────────────────────────
    def frame(self, img, now=None):
        """Store the incoming frame; return the frame to show (live, or an
        earlier one while a time trick runs)."""
        now = time.monotonic() if now is None else now
        if self._frames and self._frames[-1][1].size() != img.size():
            self._frames.clear()         # filter/scale changed: old frames don't fit
        self._frames.append((now, img))
        while self._frames and now - self._frames[0][0] > BUFFER_S:
            self._frames.popleft()
        if self._trick is None:
            return img
        kind, t0, prm = self._trick
        e = now - t0
        if kind == "hold":
            if e < HOLD_S:
                return self._at(t0)
        elif kind == "stutter":
            if e < prm * STUTTER_REPS:
                return self._at(t0 - prm + (e % prm))
        elif kind == "replay":
            if e < REPLAY_DELAY:
                return img
            if e < REPLAY_DELAY + REPLAY_LEN:
                if prm is None:          # the replay starts: hit it again
                    self._trick = (kind, t0, True)
                    self._start("punch", now, 0.65)
                return self._at(t0 + (e - REPLAY_DELAY))
        self._trick = None
        return img

    def _at(self, t):
        """The newest stored frame at or before t (the oldest if none is)."""
        best = self._frames[0][1]
        for ft, fimg in self._frames:
            if ft > t:
                break
            best = fimg
        return best

    # ── frames: the look ─────────────────────────────────────────────────────
    def envelope(self, now=None):
        if self._t is None:
            return 0.0
        now = time.monotonic() if now is None else now
        tau = {"tilt": TILT_TAU, "whip": WHIP_TAU}.get(self._look, BEAT_TAU)
        env = self._strength * math.exp(-(now - self._t) / tau)
        if env < 0.02:
            self._t = None
            return 0.0
        return env

    def flicker(self, now=None):
        """True when this frame is a roll flicker: black for FLICKER_S per roll
        hit (at least one frame, whatever the video's frame rate). Call once
        per video frame. The caller draws the black AFTER the filter: drawn
        under it, [ech] smeared it over later frames and [asc]/[gb]/[dot]...
        redrew it as a dim picture, so in [loop] (a new filter per roll hit)
        most flickers were lost."""
        now = time.monotonic() if now is None else now
        black = False
        if self._flicker_due and not self._was_black:
            # a new roll hit: black for FLICKER_S (1 frame at 30 fps, 2 at 60)
            self._flicker_due = False
            self._black_until = now + FLICKER_S
            black = True
        elif self._was_black and not self._flicker_due and now < self._black_until:
            black = True                             # the same hit, next frame at 60 fps
        # a hit landing right after a black frame waits one picture frame:
        # hits faster than the frame rate strobe black/picture, not one blink
        self._was_black = black
        return black

    def render(self, img, k, now=None):
        """Apply the current look to img (ARGB32 at k x base size)."""
        env = self.envelope(now)
        if env <= 0.0:
            return img
        if self._look == "tilt":
            return self._tilt(img, env)
        if self._look == "whip":
            return self._whip(img, env, k)
        return self._punch(img, env, k)

    def _punch(self, img, env, k):
        """Zoom punch + camera kick + RGB split + contrast pop + edge darkening.
        Everything except the RGB split is Qt compositing; the split edits the
        frame buffer in place, so it stays cheap at 2-4x for a large window."""
        w, h = img.width(), img.height()
        # 1. zoom punch with a directional kick, sub-pixel; the source rect
        #    always stays inside the frame, so no edge shows
        zoom = 1.0 + BEAT_ZOOM * env
        sw, sh = w / zoom, h / zoom
        mx, my = (w - sw) / 2.0, (h - sh) / 2.0
        dx, dy = self._dir
        src = QRectF(mx + dx * mx * BEAT_KICK, my + dy * my * BEAT_KICK, sw, sh)
        out = QImage(w, h, QImage.Format.Format_ARGB32)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawImage(QRectF(0, 0, w, h), img, src)
        p.end()
        # 2. RGB split: red slides right, blue slides left (edges clamped)
        d = int(round(BEAT_SPLIT * env * k))
        if 1 <= d < w:
            bits = out.bits()
            px = np.frombuffer(bits, dtype=np.uint8).reshape(h, out.bytesPerLine() // 4, 4)
            red, blue = px[:, :w, 2].copy(), px[:, :w, 0].copy()
            px[:, d:w, 2] = red[:, :w - d]
            px[:, :w - d, 0] = blue[:, d:]
        # 3. contrast pop + 4. vignette (see _finish)
        return self._finish(out, env, 1.0)

    def _tilt(self, img, env):
        """A small camera roll, zoomed just enough to keep the corners covered."""
        w, h = img.width(), img.height()
        deg = self._tilt_sign * TILT_DEG * env
        zoom = _cover_zoom(deg, w, h) + 0.02 * env
        out = QImage(w, h, QImage.Format.Format_ARGB32)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setTransform(QTransform().translate(w / 2.0, h / 2.0).rotate(deg)
                       .scale(zoom, zoom).translate(-w / 2.0, -h / 2.0))
        p.drawImage(0, 0, img)
        p.end()
        return self._finish(out, env, 0.6)

    def _whip(self, img, env, k):
        """A short directional motion smear: the frame drawn several times along
        one direction, fading, from inside a zoom margin wide enough for it."""
        w, h = img.width(), img.height()
        length = WHIP_PX * env * k
        dx, dy = self._dir
        zoom = 1.0 / max(0.5, 1.0 - 2.0 * length / min(w, h)) + 0.02 * env
        sw, sh = w / zoom, h / zoom
        mx, my = (w - sw) / 2.0, (h - sh) / 2.0
        out = QImage(w, h, QImage.Format.Format_ARGB32)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawImage(QRectF(0, 0, w, h), img, QRectF(mx, my, sw, sh))
        for i in range(1, WHIP_COPIES):
            f = i / (WHIP_COPIES - 1)
            p.setOpacity(0.45 * (1.0 - f) + 0.1)
            off = length * f / zoom
            p.drawImage(QRectF(0, 0, w, h), img, QRectF(mx - dx * off, my - dy * off, sw, sh))
        p.end()
        return self._finish(out, env, 0.5)

    def _finish(self, out, env, amount):
        """Contrast pop (overlay of the frame on itself: an S-curve symmetric
        under inversion) and an edge vignette toward the panel background
        (dark here; the 313 inversion runs later and turns it light)."""
        w, h = out.width(), out.height()
        if self._vignette is None or self._vignette.size() != out.size():
            vig = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
            vig.fill(Qt.GlobalColor.transparent)
            vp = QPainter(vig)
            grad = QRadialGradient(QPointF(w / 2.0, h / 2.0), math.hypot(w, h) / 2.0)
            grad.setColorAt(0.0, QColor(0, 0, 0, 0))
            grad.setColorAt(0.55, QColor(0, 0, 0, 0))
            grad.setColorAt(1.0, QColor(0, 0, 0, 255))
            vp.fillRect(vig.rect(), grad)
            vp.end()
            self._vignette = vig
        base = out.copy()
        p = QPainter(out)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Overlay)
        p.setOpacity(min(1.0, BEAT_PUNCH * env * 2.0 * amount))
        p.drawImage(0, 0, base)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.setOpacity(BEAT_VIGNETTE * env * amount)
        p.drawImage(0, 0, self._vignette)
        p.end()
        return out
