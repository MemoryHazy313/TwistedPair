"""
video_filters.py — stylised video filters for the AMV panel.

Every filter takes the panel-size ARGB32 QImage (about 276x155; any size
works) plus the shared FxState and returns a new QImage of the same size.
They run on every video frame, so each is vectorised numpy at base size and
costs a few milliseconds. Animation is driven by wall-clock time (FxState.now),
never by frame counts, so the look is the same at 24, 30 or 60 fps.

FILTERS maps the button label to the function; VideoPanel adds them to its
filter cycle (and [loop] picks them up automatically).
"""

import math
import time

import numpy as np
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter


# ── shared state and helpers ──────────────────────────────────────────────────
class FxState:
    """Per-panel filter state: clock, RNG, caches and per-filter memory."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.rng = np.random.default_rng()
        self.cache = {}     # (name, h, w, ...) -> precomputed arrays
        self.mem = {}       # filter name -> dict of running state

    def now(self):
        return time.monotonic() - self.t0

    def state(self, name):
        return self.mem.setdefault(name, {})


def to_rgb(img):
    """ARGB32 QImage -> float32 (h, w, 3) RGB in 0..1."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    bits = img.constBits()
    a = np.frombuffer(bits, np.uint8).reshape(h, img.bytesPerLine() // 4, 4)[:, :w]
    return a[:, :, 2::-1].astype(np.float32) * (1.0 / 255.0)


def from_rgb(rgb):
    """float32 (h, w, 3) RGB in 0..1 -> new ARGB32 QImage (owns its memory)."""
    h, w = rgb.shape[:2]
    out = np.empty((h, w, 4), np.uint8)
    out[:, :, 2::-1] = (np.clip(rgb, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    out[:, :, 3] = 255
    return QImage(out.data, w, h, w * 4, QImage.Format.Format_ARGB32).copy()


def luma(rgb):
    return rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114


def blur(a, rx, ry):
    """Separable box blur (edge-clamped) via running sums; a is 2-D or 3-D."""
    if rx > 0:
        p = np.pad(a, ((0, 0), (rx + 1, rx)) + ((0, 0),) * (a.ndim - 2), mode="edge")
        c = np.cumsum(p, axis=1, dtype=np.float32)
        a = (c[:, 2 * rx + 1:] - c[:, :-2 * rx - 1]) / (2 * rx + 1)
    if ry > 0:
        p = np.pad(a, ((ry + 1, ry),) + ((0, 0),) * (a.ndim - 1), mode="edge")
        c = np.cumsum(p, axis=0, dtype=np.float32)
        a = (c[2 * ry + 1:] - c[:-2 * ry - 1]) / (2 * ry + 1)
    return a


def sobel(y):
    p = np.pad(y, 1, mode="edge")
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    return gx, gy


def stretch(st, name, y, lo_p=2, hi_p=98, ease=0.15):
    """Auto-levels with time-smoothed limits (no frame-to-frame flicker)."""
    lo, hi = np.percentile(y[::2, ::2], (lo_p, hi_p))
    s = st.state(name)
    s["lo"] = lo if "lo" not in s else s["lo"] + (lo - s["lo"]) * ease
    s["hi"] = hi if "hi" not in s else s["hi"] + (hi - s["hi"]) * ease
    return np.clip((y - s["lo"]) / max(s["hi"] - s["lo"], 0.08), 0.0, 1.0)


def gradient_lut(stops):
    """[(pos 0..1, (r, g, b) 0..255), ...] -> (256, 3) float32 lookup table."""
    xs = [p for p, _ in stops]
    lut = np.empty((256, 3), np.float32)
    for c in range(3):
        lut[:, c] = np.interp(np.linspace(0, 1, 256), xs, [col[c] for _, col in stops]) / 255.0
    return lut


def shift_rows(rgb, shifts):
    """Shift each row horizontally by its (float) amount, edges clamped."""
    h, w = rgb.shape[:2]
    cols = np.clip(np.arange(w)[None, :] - np.rint(shifts)[:, None].astype(np.int32), 0, w - 1)
    return rgb[np.arange(h)[:, None], cols]


# ── [crt] ─────────────────────────────────────────────────────────────────────
CRT_MASK      = 0.80   # aperture grille: the two other channels of each column (1 = off)
CRT_SCAN      = 0.62   # odd rows' brightness for dark pixels; bright pixels bloom across
CRT_GLOW      = 0.18   # soft halo of the bright parts
CRT_VIGNETTE  = 0.15   # corners lose this much (the old [crt] lost 85%)
CRT_ROLL_S    = 7.0    # a faint refresh band rolls down once per this many seconds
CRT_TINT      = np.array([0.98, 1.04, 0.98], np.float32)   # a hint of phosphor green


def fx_crt(img, st):
    """A tube screen: RGB phosphor stripes, scanlines that bright parts glow
    through, a soft halo, a 1 px colour fringe, a faint rolling refresh band
    and a gentle edge falloff. Brightness is compensated for the mask, so the
    picture keeps its level."""
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    key = ("crt", h, w)
    if key not in st.cache:
        mask = np.full((1, w, 3), CRT_MASK, np.float32)
        mask[0, np.arange(w), np.arange(w) % 3] = 1.0
        odd = (np.arange(h) % 2 == 1)[:, None, None]
        xs = (np.arange(w, dtype=np.float32) - w / 2.0) / (w / 2.0)
        ys = (np.arange(h, dtype=np.float32) - h / 2.0) / (h / 2.0)
        d2 = (xs[None, :] ** 2 + ys[:, None] ** 2) / 2.0
        vig = (1.0 - CRT_VIGNETTE * d2 ** 1.5)[:, :, None]
        gain = 1.0 / ((1.0 + 2.0 * CRT_MASK) / 3.0 * (1.0 + CRT_SCAN) / 2.0) * 0.92
        st.cache[key] = (mask, odd, vig.astype(np.float32), np.float32(gain))
    mask, odd, vig, gain = st.cache[key]

    out = rgb.copy()
    out[:, 1:, 0] = rgb[:, :-1, 0]                                  # red a pixel right
    out[:, :-1, 2] = rgb[:, 1:, 2]                                  # blue a pixel left
    y = luma(rgb)[:, :, None]
    scan = np.where(odd, CRT_SCAN + (1.0 - CRT_SCAN) * y ** 1.5, 1.0)
    out = out * scan * mask * gain
    out += blur(np.clip((rgb - 0.6) * 2.5, 0.0, 1.0), 3, 2) * CRT_GLOW
    out = out / (1.0 + 0.35 * np.maximum(out - 0.6, 0.0))          # roll off highlights (no blow-out)
    phase = (st.now() / CRT_ROLL_S) % 1.0
    centre = (phase * 1.4 - 0.2) * h
    band = 1.0 + 0.035 * np.exp(-0.5 * ((np.arange(h) - centre) / (h * 0.07)) ** 2)
    return from_rgb(out * band[:, None, None] * vig * CRT_TINT)


# ── [vhs] ─────────────────────────────────────────────────────────────────────
def fx_vhs(img, st):
    """VHS tape: low-bandwidth smeared chroma, sharpening halos, lifted blacks,
    line wobble, a rolling tracking-noise band and the head-switching tear."""
    t, rng = st.now(), st.rng
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    k = w / 276.0                                   # base-size scale

    # YIQ: VHS records luma and chroma very differently
    Y = luma(rgb)
    I = rgb[:, :, 0] * 0.596 - rgb[:, :, 1] * 0.274 - rgb[:, :, 2] * 0.322
    Q = rgb[:, :, 0] * 0.211 - rgb[:, :, 1] * 0.523 + rgb[:, :, 2] * 0.312

    # Luma: softened, then the VCR "sharpness" circuit rings at edges
    Yb = blur(Y, max(2, round(2 * k)), 0)
    Y = Yb + 0.6 * (Yb - blur(Yb, max(2, round(3 * k)), 0))

    # Chroma: ~1/20 of luma bandwidth, delayed to the right, desaturated
    cr = max(3, round(6 * k))
    d = max(1, round(2 * k))
    I = blur(I, cr, 1)
    Q = blur(Q, cr, 1)
    I = np.concatenate([np.repeat(I[:, :1], d, axis=1), I[:, :-d]], axis=1) * 0.82
    Q = np.concatenate([np.repeat(Q[:, :1], d, axis=1), Q[:, :-d]], axis=1) * 0.82
    I += rng.normal(0.0, 0.014, (h, 1)).astype(np.float32)        # per-line chroma noise
    Q += rng.normal(0.0, 0.014, (h, 1)).astype(np.float32)

    # Tone: lifted blacks, rolled-off highlights, grain and line streaks
    Y = 0.055 + 0.9 * Y
    Y -= 0.3 * np.maximum(Y - 0.82, 0.0)
    Y += rng.normal(0.0, 0.03, (h, w)).astype(np.float32)
    Y += (rng.normal(0.0, 0.035, (h, 1)) * (rng.random((h, 1)) < 0.12)).astype(np.float32)

    out = np.stack([Y + 0.956 * I + 0.621 * Q,
                    Y - 0.272 * I - 0.647 * Q,
                    Y - 1.106 * I + 1.703 * Q], axis=-1)

    # Horizontal timebase errors: gentle wobble ...
    rows = np.arange(h, dtype=np.float32)
    shifts = 0.7 * k * np.sin(2 * np.pi * (rows / h * 1.3 + t * 0.6))
    # ... a tracking-noise band that rolls down every ~7 s ...
    period = 7.0
    band_y = ((t % period) / period) * (h * 1.6) - h * 0.3
    band_h = max(4, round(h * 0.07))
    in_band = (rows >= band_y) & (rows < band_y + band_h)
    if in_band.any():
        n = int(in_band.sum())
        shifts[in_band] += rng.uniform(-5, 5, n) * k
        streaks = (rng.random((n, w)) < 0.05)
        streaks = blur(streaks.astype(np.float32), max(2, round(4 * k)), 0) > 0.12
        out[in_band] = np.where(streaks[:, :, None], 0.75 + 0.25 * rng.random((n, w, 1)), out[in_band])
    # ... and the head-switching tear in the last lines
    hs = max(3, round(h * 0.035))
    shifts[-hs:] += np.linspace(3, 11, hs) * k
    out[-hs:] = out[-hs:] * 0.85 + rng.random((hs, w, 1)).astype(np.float32) * 0.2
    out = shift_rows(out, shifts)

    return from_rgb(out)


# ── [glt] ─────────────────────────────────────────────────────────────────────
def fx_glitch(img, st):
    """Digital glitch: bursts of torn slices, channel swaps and smeared blocks,
    separated by calm stretches with only a faint RGB split."""
    t, rng = st.now(), st.rng
    s = st.state("glt")
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]

    if t >= s.get("next", 0.0) or s.get("size") != (h, w):
        burst = rng.random() < 0.4
        n = int(rng.integers(2, 6)) if burst else int(rng.integers(0, 2))
        slices = []
        for _ in range(n):
            y0 = int(rng.integers(0, h - 2))
            sh = int(rng.integers(2, max(3, h // 7)))
            dx = int(rng.choice([-1, 1]) * rng.integers(max(2, w // 50), max(3, w // 8)))
            slices.append((y0, min(h, y0 + sh), dx, rng.choice(["shift", "split", "swap", "shift"])))
        blocks = []
        if burst:
            for _ in range(int(rng.integers(0, 3))):
                bw, bh = int(rng.integers(w // 20, w // 5)), int(rng.integers(h // 25 + 1, h // 6))
                blocks.append((int(rng.integers(0, w - bw)), int(rng.integers(0, h - bh)),
                               int(rng.integers(0, w - bw)), int(rng.integers(0, h - bh)), bw, bh))
        s.update(size=(h, w), slices=slices, blocks=blocks, split=int(rng.integers(2, 6)) if burst else 1,
                 noise_rows=rng.integers(0, h, int(rng.integers(0, 5)) if burst else 0),
                 next=t + (rng.uniform(0.05, 0.14) if burst else rng.uniform(0.5, 1.6)))

    out = rgb.copy()
    d = s["split"]
    out[:, d:, 0] = rgb[:, :-d, 0]                  # constant RGB split
    out[:, :-d, 2] = rgb[:, d:, 2]
    src = out.copy()
    for y0, y1, dx, mode in s["slices"]:
        band = np.roll(src[y0:y1], dx, axis=1)
        if mode == "split":
            band[:, :, 0] = np.roll(src[y0:y1, :, 0], dx * 2, axis=1)
            band[:, :, 2] = np.roll(src[y0:y1, :, 2], -dx, axis=1)
        elif mode == "swap":
            band = band[:, :, ::-1] if dx > 0 else band[:, :, [1, 2, 0]]
        out[y0:y1] = band
    for sx, sy, dx, dy, bw, bh in s["blocks"]:
        out[dy:dy + bh, dx:dx + bw] = src[sy:sy + bh, sx:sx + bw]
    for r in s["noise_rows"]:
        out[r] = out[r] * 0.4 + rng.random((w, 1)) * np.array([0.6, 0.3, 0.6], np.float32)
    return from_rgb(out)


# ── [thm] ─────────────────────────────────────────────────────────────────────
_THERMAL = [(0.00, (10, 6, 28)), (0.22, (48, 20, 110)), (0.45, (140, 40, 130)), (0.65, (214, 84, 72)),
            (0.82, (240, 160, 70)), (1.00, (250, 226, 160))]


def fx_thermal(img, st):
    """Thermal look: a soft heat palette blended 60/40 with the real frame, so
    the scene stays readable (no blown-out whites, no HUD)."""
    lut = st.cache.get("thermal_lut")
    if lut is None:
        lut = st.cache["thermal_lut"] = gradient_lut(_THERMAL)
    rgb = to_rgb(img)
    y = stretch(st, "thm", blur(luma(rgb), 1, 1), 1, 99)
    heat = lut[(y * 255).astype(np.uint8)]
    return from_rgb(heat * 0.6 + rgb * 0.4)


# ── [nv] ──────────────────────────────────────────────────────────────────────
def fx_nightvision(img, st):
    """Night vision: amplified green phosphor, grain, bloom (full frame)."""
    rng = st.rng
    y = stretch(st, "nv", luma(to_rgb(img)), 1, 99)
    h, w = y.shape
    y = y ** 0.7
    y = y + 0.35 * np.maximum(blur(y, 3, 3) - 0.45, 0.0)          # bloom on highlights
    y = y * (1.0 + rng.normal(0.0, 0.025)) + rng.normal(0.0, 0.07, (h, w)).astype(np.float32)
    y[::2] *= 0.9                                                  # faint scanlines
    y = np.clip(y, 0.0, 1.0)
    return from_rgb(np.stack([y ** 1.6 * 0.55, y, y ** 1.8 * 0.45], axis=-1))


# ── [gb] ──────────────────────────────────────────────────────────────────────
_GB = np.array([[15, 56, 15], [48, 98, 48], [139, 172, 15], [155, 188, 15]], np.float32) / 255.0
_BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], np.float32) / 16.0 - 0.47


def fx_gameboy(img, st):
    """Game Boy: chunky pixels, 4 greens, ordered dithering, faint LCD grid."""
    y = luma(to_rgb(img))
    h, w = y.shape
    h2, w2 = h // 2, w // 2
    small = y[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean(axis=(1, 3))
    small = stretch(st, "gb", small, 3, 97)
    bayer = np.tile(_BAYER4, (h2 // 4 + 1, w2 // 4 + 1))[:h2, :w2]
    level = np.clip(np.floor(small * 3.0 + bayer * 0.85 + 0.5), 0, 3).astype(np.int32)
    px = _GB[level]                                                # (h2, w2, 3)
    big = np.repeat(np.repeat(px, 2, axis=0), 2, axis=1)
    big[1::2] *= 0.9                                               # LCD grid
    big[:, 1::2] *= 0.94
    out = np.empty((h, w, 3), np.float32)
    out[:] = _GB[0]
    out[:h2 * 2, :w2 * 2] = big
    return from_rgb(out)


# ── [dot] ─────────────────────────────────────────────────────────────────────
def fx_halftone(img, st):
    """Newspaper halftone: one 45-degree dot screen (dots grow and merge in
    the shadows) on paper softly tinted with the frame's own colours."""
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    cell = max(4.0, w / 60.0)
    y = stretch(st, "dot", blur(luma(rgb), 1, 1), 2, 99)
    dark = (1.0 - y) ** 1.5                     # lighter midtones keep detail readable

    key = ("dot", h, w, cell)
    geo = st.cache.get(key)
    if geo is None:
        a = math.radians(45.0)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        u = xx * math.cos(a) + yy * math.sin(a)
        v = -xx * math.sin(a) + yy * math.cos(a)
        cu, cv = (np.floor(u / cell) + 0.5) * cell, (np.floor(v / cell) + 0.5) * cell
        dist = np.hypot(u - cu, v - cv)
        sx = np.clip(np.rint(cu * math.cos(a) - cv * math.sin(a)), 0, w - 1).astype(np.int32)
        sy = np.clip(np.rint(cu * math.sin(a) + cv * math.cos(a)), 0, h - 1).astype(np.int32)
        geo = st.cache[key] = (dist, sy, sx)
    dist, sy, sx = geo
    radius = cell * 0.74 * np.sqrt(np.clip(blur(dark, 2, 2)[sy, sx], 0.0, 1.0))
    ink = np.clip(radius - dist + 0.5, 0.0, 1.0)[:, :, None]       # 1 px anti-aliased dots

    tint = blur(rgb, 4, 4)
    t_l = luma(tint)[:, :, None]
    paper = np.array([0.96, 0.93, 0.85], np.float32) * (0.72 + 0.28 * (t_l + (tint - t_l) * 1.4))
    return from_rgb(paper * (1.0 - ink) + np.array([0.08, 0.06, 0.10], np.float32) * ink)


# ── [toon] ────────────────────────────────────────────────────────────────────
def fx_toon(img, st):
    """Cel shading: flat light bands, punchier colour, inked outlines."""
    rgb = blur(to_rgb(img), 1, 1)
    y = luma(rgb)
    bands = 7.0
    yq = (np.floor(y * bands) + 0.55) / bands
    flat = rgb * (yq / np.maximum(y, 0.03))[:, :, None]
    flat = yq[:, :, None] + (flat - yq[:, :, None]) * 1.15       # gentle saturation boost
    gx, gy = sobel(y)
    ink = np.clip((np.hypot(gx, gy) - 0.22) * 4.0, 0.0, 1.0)[:, :, None]
    return from_rgb(flat * (1.0 - ink * 0.65))


# ── [ech] ─────────────────────────────────────────────────────────────────────
def fx_echo(img, st):
    """Echo: bright motion leaves fading trails that drift toward violet."""
    rgb = to_rgb(img)
    s = st.state("ech")
    now = st.now()
    buf = s.get("buf")
    if buf is None or buf.shape != rgb.shape or now - s.get("t", 0.0) > 0.5:
        buf = rgb
    dt = max(0.0, now - s.get("t", now))
    decay = 0.87 ** (dt * 30.0)
    trail = buf * decay * np.array([0.93, 0.72, 1.0], np.float32)
    out = np.maximum(rgb, trail)
    s["buf"], s["t"] = out, now
    return from_rgb(out)


# ── frame history (shared by the time-based filters) ─────────────────────────
def _history(st, name, rgb8, keep_s):
    """Ring buffer of recent frames (uint8) with timestamps; returns (frames, times).
    Resets after a pause or a size change so stale frames never leak in."""
    s = st.state(name)
    now = st.now()
    frames, times = s.get("frames"), s.get("times")
    if (frames is None or frames[0].shape != rgb8.shape
            or now - times[-1] > 0.5):
        frames, times = [], []
    frames.append(rgb8)
    times.append(now)
    while len(times) > 2 and now - times[1] > keep_s:
        frames.pop(0)
        times.pop(0)
    s["frames"], s["times"] = frames, times
    return frames, times


def _frame_at(times, t_wanted):
    """Index of the newest buffered frame not newer than t_wanted (vectorised)."""
    idx = np.searchsorted(np.asarray(times), t_wanted, side="right") - 1
    return np.clip(idx, 0, len(times) - 1)


def _to_rgb8(img):
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    bits = img.constBits()
    a = np.frombuffer(bits, np.uint8).reshape(h, img.bytesPerLine() // 4, 4)[:, :w]
    return np.ascontiguousarray(a[:, :, 2::-1])


def _from_rgb8(rgb8):
    h, w = rgb8.shape[:2]
    out = np.empty((h, w, 4), np.uint8)
    out[:, :, 2::-1] = rgb8
    out[:, :, 3] = 255
    return QImage(out.data, w, h, w * 4, QImage.Format.Format_ARGB32).copy()


def _bayer(n):
    """n x n ordered-dither matrix in [0, 1)."""
    m = np.zeros((1, 1), np.float32)
    while m.shape[0] < n:
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / (n * n)


def _half(rgb):
    """2x2 box downsample (drops an odd last row/column)."""
    h2, w2 = rgb.shape[0] // 2, rgb.shape[1] // 2
    return rgb[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2, -1).mean(axis=(1, 3))


def _double(small, h, w, fill):
    big = np.repeat(np.repeat(small, 2, axis=0), 2, axis=1)
    out = np.empty((h, w, big.shape[2]), np.float32)
    out[:] = fill
    out[:big.shape[0], :big.shape[1]] = big
    return out


# ── [1bit] ────────────────────────────────────────────────────────────────────
def fx_onebit(img, st):
    """Classic 1-bit computer screen: ordered dither, black on warm white."""
    y = stretch(st, "1bit", luma(to_rgb(img)), 2, 98)
    h, w = y.shape
    y = np.clip(y + 0.6 * (y - blur(y, 2, 2)), 0.0, 1.0)          # keep detail through the dither
    key = ("bayer8", h, w)
    th = st.cache.get(key)
    if th is None:
        th = st.cache[key] = np.tile(_bayer(8), (h // 8 + 1, w // 8 + 1))[:h, :w]
    on = (y > th)[:, :, None]
    return from_rgb(np.where(on, np.array([0.93, 0.92, 0.87], np.float32),
                             np.array([0.10, 0.10, 0.12], np.float32)))


# ── [p8] ──────────────────────────────────────────────────────────────────────
_PICO8 = np.array([
    (0, 0, 0), (29, 43, 83), (126, 37, 83), (0, 135, 81), (171, 82, 54), (95, 87, 79),
    (194, 195, 199), (255, 241, 232), (255, 0, 77), (255, 163, 0), (255, 236, 39),
    (0, 228, 54), (41, 173, 255), (131, 118, 156), (255, 119, 168), (255, 204, 170),
], np.float32) / 255.0


def fx_pico8(img, st):
    """Fantasy-console look: half resolution, fixed 16-colour palette, dithered."""
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    small = _half(rgb)
    y = luma(small)[:, :, None]
    small = np.clip(y + (small - y) * 1.15, 0.0, 1.0)
    h2, w2 = small.shape[:2]
    small = small + (np.tile(_bayer(4), (h2 // 4 + 1, w2 // 4 + 1))[:h2, :w2, None] - 0.5) * 0.14
    cube = st.cache.get("pico8_cube")
    if cube is None:
        g = (np.arange(32, dtype=np.float32) + 0.5) / 32.0
        grid = np.stack(np.meshgrid(g, g, g, indexing="ij"), axis=-1)       # (32, 32, 32, 3)
        wts = np.array([0.30, 0.59, 0.11], np.float32)
        d = (((grid[..., None, :] - _PICO8) ** 2) * wts).sum(axis=-1)
        cube = st.cache["pico8_cube"] = np.argmin(d, axis=-1).astype(np.uint8)
    q = np.clip((small * 32.0).astype(np.int32), 0, 31)
    px = _PICO8[cube[q[:, :, 0], q[:, :, 1], q[:, :, 2]]]
    return from_rgb(_double(px, h, w, _PICO8[0]))


# ── [ansi] ────────────────────────────────────────────────────────────────────
_RAMP = " .,:;i1tfLCG08@#"


def _glyph_atlas(st):
    """Anti-aliased bitmaps of the ramp characters at the [asc] filter's size."""
    atlas = st.cache.get("glyphs")
    if atlas is None:
        font = QFont("Consolas")
        font.setPixelSize(7)
        fm = QFontMetrics(font)
        cw, ch = max(1, fm.horizontalAdvance("M")), max(1, fm.height())
        bitmaps = []
        for c in _RAMP:
            g = QImage(cw, ch, QImage.Format.Format_ARGB32)
            g.fill(QColor(0, 0, 0))
            p = QPainter(g)
            p.setFont(font)
            p.setPen(QColor(255, 255, 255))
            p.drawText(0, fm.ascent(), c)
            p.end()
            bitmaps.append(luma(to_rgb(g)))
        atlas = st.cache["glyphs"] = np.stack(bitmaps)            # (n, ch, cw)
    return atlas


def fx_ansi(img, st):
    """Colour text art: the [asc] character ramp, each character in the
    colour of the patch of picture it replaces."""
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    atlas = _glyph_atlas(st)
    n, ch, cw = atlas.shape
    cols, rows = w // cw, h // ch
    cells = rgb[:rows * ch, :cols * cw].reshape(rows, ch, cols, cw, 3).mean(axis=(1, 3))
    y = stretch(st, "ansi", luma(cells), 2, 99)
    idx = np.clip((y ** 0.7 * n).astype(np.int32), 0, n - 1)        # denser characters in the mid-tones
    # vivid version of the cell colour; the glyph density carries brightness
    chroma = cells / np.maximum(cells.max(axis=-1, keepdims=True), 0.04)
    colour = np.clip(chroma * 0.8 + 0.2, 0.0, 1.0)                # full brightness: density is the shading
    glyph = atlas[idx][:, :, :, :, None]
    backdrop = (colour * (0.10 + 0.22 * y[:, :, None]))[:, :, None, None, :]   # faint cell colour
    tiles = glyph * colour[:, :, None, None, :] + (1.0 - glyph) * backdrop
    out = np.zeros((h, w, 3), np.float32)
    out[:rows * ch, :cols * cw] = tiles.transpose(0, 2, 1, 3, 4).reshape(rows * ch, cols * cw, 3)
    return from_rgb(out)


# ── [slit] ────────────────────────────────────────────────────────────────────
SLIT_MIN_S = 0.10      # time window on calm, nearly still footage
SLIT_MAX_S = 0.32      # on cuts and fast motion (the bend you see on edits)
SLIT_RELEASE_S = 0.8   # how quickly the window shrinks back once things calm down


def fx_slitscan(img, st):
    """Slit-scan: each row shows the frame from a little further in the past,
    so anything that moves bends and stretches through time. The time window
    follows the action: a cut or fast motion opens it instantly (the cut wipes
    down the frame), calm footage lets it close so the picture stays in sync."""
    rgb8 = _to_rgb8(img)
    h, w = rgb8.shape[:2]
    s = st.state("slit_span")
    frames, times = _history(st, "slit", rgb8, SLIT_MAX_S + 0.1)
    if len(frames) < 2:
        s["span"] = SLIT_MIN_S
        return img.copy()

    # motion: mean change against the previous frame (sparse sample, 0..1)
    prev = frames[-2]
    motion = float(np.abs(rgb8[::4, ::4].astype(np.int16) - prev[::4, ::4]).mean()) / 255.0
    target = SLIT_MIN_S + (SLIT_MAX_S - SLIT_MIN_S) * min(1.0, max(0.0, (motion - 0.012) / 0.05))
    span = s.get("span", SLIT_MIN_S)
    if target > span:
        span = target                                              # instant attack
    else:
        dt = max(0.0, times[-1] - times[-2])
        span += (target - span) * (1.0 - math.exp(-dt / SLIT_RELEASE_S))
    s["span"] = span

    stack = np.stack(frames)
    tarr = np.asarray(times)
    want = tarr[-1] - np.linspace(0.0, span, h)
    i0 = _frame_at(times, want)
    i1 = np.minimum(i0 + 1, len(times) - 1)
    gap = np.maximum(tarr[i1] - tarr[i0], 1e-6)
    f = np.clip((want - tarr[i0]) / gap, 0.0, 1.0).astype(np.float32)[:, None, None]
    rows = np.arange(h)
    out = stack[i0, rows].astype(np.float32) * (1.0 - f) + stack[i1, rows].astype(np.float32) * f
    return _from_rgb8((out + 0.5).astype(np.uint8))


# ── [eng] ─────────────────────────────────────────────────────────────────────
def fx_engrave(img, st):
    """Engraving: fine parallel lines that swell in the shadows and bend with
    the tones, plus cross-hatching in the darkest areas."""
    rgb = to_rgb(img)
    h, w = rgb.shape[:2]
    y = stretch(st, "eng", blur(luma(rgb), 1, 1), 2, 99)
    dark = (1.0 - y) ** 1.6
    key = ("eng", h, w)
    geo = st.cache.get(key)
    if geo is None:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        a, b = math.radians(-12.0), math.radians(62.0)
        geo = st.cache[key] = (yy * math.cos(a) + xx * math.sin(a), yy * math.cos(b) + xx * math.sin(b))
    u1, u2 = geo
    period = max(3.5, w / 72.0)
    bend = blur(y, 3, 3) * period * 1.2                            # lines follow the shading
    d1 = np.abs(((u1 + bend) / period) % 1.0 - 0.5) * period
    ink = np.clip(dark * period * 0.5 - d1 + 0.5, 0.0, 1.0)
    d2 = np.abs(((u2 + bend) / period) % 1.0 - 0.5) * period
    hatch = np.clip((dark - 0.7) * 3.0, 0.0, 1.0) * period * 0.42
    ink = np.maximum(ink, np.clip(hatch - d2 + 0.5, 0.0, 1.0))[:, :, None]
    paper = np.array([0.95, 0.93, 0.86], np.float32)
    return from_rgb(paper * (1.0 - ink) + np.array([0.10, 0.09, 0.11], np.float32) * ink)




FILTERS = {
    "[crt]":  fx_crt,
    "[vhs]":  fx_vhs,
    "[glt]":  fx_glitch,
    "[thm]":  fx_thermal,
    "[nv]":   fx_nightvision,
    "[gb]":   fx_gameboy,
    "[dot]":  fx_halftone,
    "[toon]": fx_toon,
    "[ech]":  fx_echo,
    "[1bit]": fx_onebit,
    "[p8]":   fx_pico8,
    "[ansi]": fx_ansi,
    "[slit]": fx_slitscan,
    "[eng]":  fx_engrave,
}
