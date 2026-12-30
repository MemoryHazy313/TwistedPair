"""
beat_tracker.py — beat tracking for the [B] video pulse.

Works on the raw captured audio, NOT the visualizer bands: those are scaled to
the loudest frequency and capped at 1.0, so on loud, clipped masters the bass
sits pinned at the top and a kick can never rise above its own average.

Per 512-sample hop (~94 per second):
  1. Spectral flux: how much the log spectrum rose against ~21 ms earlier, in
     48 log-spaced bands. Log makes it independent of volume, and a kick still
     changes the SHAPE of the spectrum when a limiter keeps the level flat.
  2. Onsets: flux peaks that stand out from the flux's own recent median.
  3. Tempo: autocorrelation of the last 8 s of flux every 0.5 s, with a prior
     around 120 BPM against double/half-tempo mistakes.
  4. Hits first, grid second. A clear, punchy hit always fires, wherever it
     falls (syncopated tracks put their biggest hits between the beats). The
     beat grid, phase-locked to the onsets, adds beats only while it has proven
     itself: most recent grid beats had a strong peak on them. Then every grid
     beat fires, on the flux peak near it or on time, which carries slowed,
     reverb-heavy and clipped tracks whose smeared hits fail any loudness gate.
     In a syncopated stretch the grid stops guessing and only real hits fire.
  5. Bar position (downbeats) from where kicks and snares fall, and drops
     (the bass coming back after a breakdown).

feed() returns beat events as dicts:
  strength  0..1   for the pulse: steady (~0.6), 1.0 on drops
  downbeat  bool   first beat of a bar
  drop      bool   bass returned after a breakdown (always also a downbeat)
  kick, snare, hat bool  which drums the onset contained
  filled    bool   no flux peak near the beat: fired on time from the grid
  accent    bool   a clear hit off the grid (syncopation)
  roll      bool   part of a roll (hi-hats or snares running faster than usual)
  tick      bool   a roll hit that is not a beat: too fast for a pulse, but
                   [loop] can switch filter on it (strength is small)
  free      bool   no lock or no steady drums: a clear, strong hit on its own
  bpm, intensity (0..1 loudness of this section against the last 30 s)
  t         audio-clock time (s since reset) of the hop that produced it
"""

import math
import logging
from collections import deque

import numpy as np

log = logging.getLogger(__name__)

FFT_N    = 2048
HOP      = 512
N_BANDS  = 48
F_MIN, F_MAX = 30.0, 16000.0
KICK_HZ  = (30.0, 150.0)
SNARE_HZ = (1500.0, 6000.0)
HAT_HZ   = (7000.0, 16000.0)
FLOOR_DB = 60.0        # log spectrum floor below the running peak
SILENCE_RMS = 1e-4     # -80 dBFS: nothing playing

FLUX_LAG    = 2        # frames: compare with the spectrum ~21 ms earlier
ONSET_WIN_S = 1.5      # window of the median the onset threshold follows
ONSET_Z     = 2.5      # onset = flux this many robust SDs above that median
DRUM_Z      = 2.0      # a band's own flux this high marks that drum in the onset
ONSET_GAP_S = 0.07
# Gates for a hit that fires on its own (no lock / no steady drums), and for
# a section start. Grid beats don't use them.
ONSET_REL   = 0.45     # at least this share of the song's typical hit
ONSET_REF_S = 20.0     #     (80th percentile of the onsets in the last 20 s)
ONSET_MED   = 4.0      # ... and this many times the background flux (hits: 8-12x, noise: 2-4x)
ENTRY_GAP_S = 2.0      # first flux peak after this long without any = a section starts (downbeat)
FREE_Z      = 4.0      # without a tempo lock only onsets this strong fire
FREE_GAP_S  = 0.25

TEMPO_HIST_S  = 8.0
TEMPO_SHORT_S = 3.0    # a short window that overrules the long one on a tempo change
TEMPO_EVERY_S = 0.5
BPM_MIN, BPM_MAX = 60.0, 200.0
BPM_PRIOR, BPM_PRIOR_OCT = 120.0, 0.8
LOCK_CONF     = 0.15   # autocorrelation at the beat period needed to lock
TEMPO_TOL     = 0.04   # estimates within 4% are the same tempo
TEMPO_SWITCH  = 3      # disagreeing estimates in a row before the tempo changes
TEMPO_SWITCH_RELATED = 6   # ... for a 3:2 or 4:3-related tempo (triplet / dotted feels), and
                           #     only while the long and short windows agree on it
TEMPO_MIN_ONSETS = 6   # fewer flux peaks than this in the last 4 s: hold the tempo
FAST_CONF     = 0.45   # old tempo no longer fits + the last 3 s clearly show a new one
                       # this strongly: switch at once (a song change), no voting
TEMPO_HOLD_S  = 30.0   # no flux peaks for this long: drop the lock (new song, long pause)
PHASE_GAIN    = 0.3    # grid correction from the comb phase estimate
PLL_GAIN      = 0.25   # grid correction from each matched onset

MATCH_TOL_S   = 0.07   # flux peak this close to a grid beat is that beat ...
MATCH_EARLY_P = 0.15   # ... and up to this share of a beat EARLY: a slowed kick's click comes
                       # ~100 ms before its body, and the grid must settle on the click
FILL_WAIT_S   = 0.025  # with no peak, the beat fires this long after its grid time
ACCENT_GAP_S  = 0.2    # an off-grid hit fires at most this often
ACCENT_PCT    = 70.0   # off the grid, a clear hit fires; so does any peak in the top
ACCENT_WIN_S  = 5.0    # (100 - ACCENT_PCT)% of the last ACCENT_WIN_S seconds' peaks ...
ACCENT_MIN_Z  = 3.5    # ... if it is at least this strong. While the grid is confirmed (a
ACCENT_VS_GRID = 0.8   # steady song) a bass-less off-grid hit must also be this strong relative
ACCENT_BASS_Z = 2.0    # to the song's on-grid beats, so hi-hats between the beats don't double
                       # the pulse; a hit with this much bass punch fires anyway
GRID_PEAK_Z   = 4.0    # a flux peak this strong on a grid beat confirms the grid ...
GRID_CONFIRM  = 4      # ... and this many of the last 8 grid beats must have one before
                       #     the grid may add beats (weak on-grid peaks, fill-ins)
PRESENCE_ON   = 0.35   # the last 3 s repeat at the beat period this strongly: drums playing
PRESENCE_OFF  = 0.25   # ... and no longer count as playing below this

DROP_DB        = 10.0  # bass this far above its slow level ...
DROP_BREAK_DB  = 8.0   # ... after it sat this far below its 30 s max ...
DROP_BREAK_S   = 2.0   # ... for this long = a drop
DROP_REFRACT_S = 12.0

BAR_EVIDENCE  = 16     # grid beats of drum evidence before it may override a section start

# Rolls have their own detector per band (hi-hat, snare): a hat roll barely moves
# the all-band flux the beat detector uses. Each band is compared with its own
# recent hits, so a roll is "this song's hats running faster than they usually
# do" (a test track: hats every ~250 ms, rolls at 128 and 64 ms).
ROLL_BAND_S   = 4.0    # band flux is compared with its own last 4 s
ROLL_Z        = 3.0    # a band hit stands out this much in its band
ROLL_MIN_GAP  = 0.035  # band hits at least this far apart
ROLL_STRONG   = 0.15   # only clear hits count: band energy rise >= this share of the
                       # band's strongest recent hits (90th percentile, 8 s), not the
                       # z-score (near-silent gaps between hats blow z up to 1000s and
                       # hid a roll's quieter tail); vocal/texture bits are < 5%
ROLL_HITS     = 4      # a roll: the last ROLL_HITS clear hits evenly spaced (gaps within
ROLL_EVEN     = 1.5    # this ratio: rolls are regular, noise isn't) ...
ROLL_FASTER   = 1.35    # ... this many times faster than the band's usual spacing (the
                       #     gap it spends most TIME at, last 8 s: a roll packs many hits
                       #     into little time, so a per-hit median slid toward the roll) ...
ROLL_MAX_GAP  = 0.16   # ... and no slower than this
ROLL_MAX_SHARE = 0.35  # a roll is an exception: if fast runs filled more than this share
                       # of the last 8 s, they're the groove (constant fast hats), not a roll

# Very fast rolls (hits ~30 ms apart, 0.1-0.3 s bursts) blur into one sound at
# this resolution, and picking out their hits at a finer one failed: loud mixes
# are full of hit-like texture peaks there (50-250 false flickers/min). But a
# burst keeps the hi-hat range loud continuously, while a single hat falls
# back within ~60 ms and even a 128 ms roll dips between hits. So: the hat
# band staying within BURST_DROP_DB of its peak for BURST_DECIDE_S, after an
# abrupt start from quiet (textures and sung "s" fade in), is a fast roll; it
# strobes until the band falls back, at most BURST_MAX_S (long washes aren't
# rolls). Suicidewave: all its 288 ms rolls; other songs 0.5-18 a minute.
BURST_DROP_DB  = 6.0
BURST_DECIDE_S = 0.09
BURST_MAX_S    = 0.45
BURST_JUMP_DB  = 20.0   # the start rises this much within 3 hops ...
BURST_QUIET_DB = 15.0   # ... from at least this far below the hat peak
BURST_TICK_S   = 0.03   # strobe ticks this often during a burst

STATS_EVERY_S = 120.0
_SMOOTH = np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2)
_SMOOTH /= _SMOOTH.sum()


class _RollBand:
    """Roll detection in one band (hi-hat or snare), judged against that band's
    own recent hits (the snare band also catches vocals; hats are judged
    against the song's hats)."""

    def __init__(self, fps, ref=None):
        self._ref = ref                                     # another band whose usual spacing also applies
        self.usual = None                                   # this band's usual spacing (s)
        self._win = deque(maxlen=int(ROLL_BAND_S * fps))   # band flux, last 4 s
        self._prev2 = self._prev = None                     # (time, z, flux) of the last two hops
        self._last = -1e9
        self._hits = deque()        # (time, flux) of band hits, last 8 s
        self._clear = deque()       # times of clear hits, last 8 s
        self._fast = deque()        # (start, end) of fast spans, last 8 s
        self._roll_gap = None       # spacing of the roll in progress (None: no roll)

    def feed(self, t, v):
        """One hop's band flux in; the time of a ROLL hit out (or None)."""
        w = self._win
        z = 0.0
        if len(w) >= 20:
            a = np.fromiter(w, float, len(w))
            med = float(np.median(a))
            z = (v - med) / max(1.4826 * float(np.median(np.abs(a - med))), 0.1 * med, 1e-3)
        w.append(v)
        hit = None
        p2, p1 = self._prev2, self._prev
        if p1 is not None and p2 is not None:           # peak-pick one hop late
            tp, zp, vp = p1
            if zp > p2[1] and zp >= z and zp >= ROLL_Z and tp - self._last >= ROLL_MIN_GAP:
                self._last = tp
                hit = self._is_roll(tp, vp)
        self._prev2, self._prev = p1, (t, z, v)
        return hit

    def _is_roll(self, tp, vp):
        hits, clear, fast = self._hits, self._clear, self._fast
        hits.append((tp, vp))
        while hits and hits[0][0] < tp - 8.0:
            hits.popleft()
        while clear and clear[0] < tp - 8.0:
            clear.popleft()
        while fast and fast[0][1] < tp - 8.0:
            fast.popleft()
        if len(hits) >= 8 and vp < ROLL_STRONG * float(np.percentile([h[1] for h in hits], 90)):
            return None                                 # a stray bit, not a clear hit
        clear.append(tp)
        if len(clear) < ROLL_HITS + 4:
            return None
        times = list(clear)
        gaps = np.diff(times)
        played = gaps[gaps <= 0.6]                       # pauses between hat sections don't count
        g_sorted = np.sort(played if played.size >= 3 else gaps)
        cum = np.cumsum(g_sorted)
        usual = self.usual = float(g_sorted[np.searchsorted(cum, cum[-1] / 2.0)])   # time-weighted median
        if self._ref is not None and self._ref.usual is not None:
            usual = min(usual, self._ref.usual)
        now_gap = float(gaps[-1])
        if (self._roll_gap is not None and now_gap <= min(ROLL_MAX_GAP, self._roll_gap * 1.15)
                and now_gap * ROLL_FASTER <= usual):
            self._roll_gap = min(self._roll_gap, now_gap)  # a roll may speed up and go on
        else:
            last = gaps[-(ROLL_HITS - 1):]
            gap = float(last.max())
            if gap > ROLL_MAX_GAP or gap * ROLL_FASTER > usual or gap > ROLL_EVEN * float(last.min()):
                self._roll_gap = None
                return None
            self._roll_gap = gap
        fast.append((times[-2], tp))
        busy = sum(min(e, tp) - max(b, tp - 8.0) for b, e in fast if e > tp - 8.0)
        return tp if busy <= ROLL_MAX_SHARE * 8.0 else None


class _HatBurst:
    """Very fast hi-hat rolls as sustained hat-band loudness (see BURST_*)."""

    def __init__(self, fps):
        self.fps = fps
        self._peak = -200.0
        self._recent = deque(maxlen=3)       # hat level of the last 3 hops
        self._run = 0                        # hops in the current loud stretch
        self._abrupt = False
        self._last_tick = -1e9

    def feed(self, t, level):
        """One hop's hat-band level (dB) in; True when a strobe tick is due."""
        self._peak = max(level, self._peak - 24.0 / self.fps)       # decays 24 dB/s
        loud = level >= self._peak - BURST_DROP_DB
        if loud:
            if self._run == 0:
                before = min(self._recent) if self._recent else level
                self._abrupt = (level - before >= BURST_JUMP_DB
                                and before <= self._peak - BURST_QUIET_DB)
            self._run += 1
        else:
            self._run = 0
        self._recent.append(level)
        dur = self._run / self.fps
        if (loud and self._abrupt and BURST_DECIDE_S <= dur <= BURST_MAX_S
                and t - self._last_tick >= BURST_TICK_S):
            self._last_tick = t
            return True
        return False


class BeatTracker:
    def __init__(self, rate=48000):
        self.rate = int(rate)
        self.reset()

    def reset(self, rate=None):
        if rate:
            self.rate = int(rate)
        r = self.rate
        self.fps = r / HOP
        self._win = np.hanning(FFT_N).astype(np.float32)

        # band matrix: band power = mean power of its bins (narrow bands at the
        # bottom get their nearest bin)
        freqs = np.fft.rfftfreq(FFT_N, 1.0 / r)
        edges = F_MIN * (F_MAX / F_MIN) ** (np.arange(N_BANDS + 1) / N_BANDS)
        centres = np.sqrt(edges[:-1] * edges[1:])
        m = np.zeros((N_BANDS, freqs.size), np.float32)
        for i in range(N_BANDS):
            idx = np.nonzero((freqs >= edges[i]) & (freqs < edges[i + 1]))[0]
            if idx.size == 0:
                idx = [int(np.argmin(np.abs(freqs - centres[i])))]
            m[i, idx] = 1.0 / len(idx)
        self._bands = m
        self._kick = (centres >= KICK_HZ[0]) & (centres < KICK_HZ[1])
        self._snare = (centres >= SNARE_HZ[0]) & (centres < SNARE_HZ[1])
        self._hat = (centres >= HAT_HZ[0]) & (centres < HAT_HZ[1])

        self._buf = np.zeros(0, np.float32)
        self._n = 0
        self._now = 0.0
        self._silent = False
        self._ref = 1e-12
        self._ref_decay = 0.5 ** (1.0 / (10.0 * self.fps))     # 10 s half-life
        self._past = deque(maxlen=FLUX_LAG)

        win = int(ONSET_WIN_S * self.fps)
        self._o_win = {k: deque(maxlen=win) for k in ("all", "kick", "snare", "hat")}
        self._o_prev2 = self._o_prev = None      # (time, {band: flux}) of the last two frames
        self._last_onset = -1e9
        self._med = {}                            # background flux per band (median)
        self._cands = deque()                     # (time, flux) of flux peaks, last 20 s
        self._cand_times = deque(maxlen=128)      # times of flux peaks
        self._entry_t = None
        self._hist = deque(maxlen=int(TEMPO_HIST_S * self.fps))
        self._hist_k = deque(maxlen=int(TEMPO_HIST_S * self.fps))   # kick-band flux
        self._jump = None                         # a pending grid jump (needs a second vote)
        self._fast = None                         # a pending instant tempo switch (same)
        self._hist_t = 0.0                        # time of the newest history frame
        self._next_tempo = 4.0

        self._period = None
        self._conf = 0.0
        self._stable = 0
        self._disagree = 0
        self._next = None                         # time of the next grid beat
        self._beat_idx = 0
        self._presence = 0.0                      # periodicity of the last 3 s at the beat period
        self._present = False                     # drums playing (presence, with hysteresis)
        self._grid_hits = deque(maxlen=2)         # flux peak near each of the last grid beats
        self._grid_conf = deque(maxlen=8)         # strong peak near each of the last 8 grid beats
        self._recent = deque(maxlen=64)           # (time, strength) of recent flux peaks
        self._grid_scores = deque(maxlen=16)      # strength of recent on-grid hits
        hat = _RollBand(self.fps)
        # the snare band also catches vocals and only SOME of the hats (its gaps
        # alternate 1x/2x, faking rolls on steady hats), so its runs must also
        # beat the hat band's usual spacing
        self._roll_bands = {"hat": hat, "snare": _RollBand(self.fps, ref=hat)}
        self._burst = _HatBurst(self.fps)
        self._zs = deque(maxlen=16)               # peak strengths of recent beats (for steady strength)
        self._last_fire = -1e9
        self._kick_acc = np.zeros(4)
        self._snare_acc = np.zeros(4)
        self._bar = 0
        self._bar_sure = False                    # set by a section start or a drop
        self._bar_beats = 0                       # grid beats since then
        self._last_cand = -1e9                    # time of the last flux peak (hit or not)

        self._slow = None
        self._slow_hist = deque(maxlen=300)       # slow bass level every 0.1 s
        self._slow_t = 0.0
        self._break_s = 0.0
        self._last_drop = -1e9
        self._drop_at = None
        self._intensity = 0.0

        self._stats = dict(beats=0, filled=0, free=0, onsets=0, drops=0, locked=0, present=0, frames=0, ticks=0)
        self._stats_t = 0.0

    @property
    def locked(self):
        return self._period is not None and self._conf >= LOCK_CONF and self._stable >= 2

    @property
    def bpm(self):
        return 60.0 / self._period if self._period else 0.0

    # ── input ────────────────────────────────────────────────────────────────
    def feed(self, mono, rate):
        """Feed mono float samples at `rate`. Returns the beat events found."""
        if int(rate) != self.rate:
            self.reset(rate)
        self._buf = np.concatenate((self._buf, np.asarray(mono, np.float32)))
        events = []
        while self._buf.size >= FFT_N:
            ev = self._frame(self._buf[:FFT_N])
            if ev:
                events.append(ev)
            self._buf = self._buf[HOP:]
            self._n += 1
        return events

    # ── one hop ──────────────────────────────────────────────────────────────
    def _frame(self, x):
        t = (self._n * HOP + FFT_N / 2) / self.rate
        self._now = t
        dt = 1.0 / self.fps
        self._log_stats(t)

        self._silent = float(np.sqrt(np.mean(x * x))) < SILENCE_RMS
        if self._silent:
            # remember silence as a floor-level spectrum (not nothing), so the
            # first hit when sound returns is a big rise, not a missing frame
            self._past.append(np.full(N_BANDS, math.log10(self._ref * 10 ** (-FLOOR_DB / 10))))
            self._o_prev2 = self._o_prev = None
            self._hist.append(0.0)
            self._hist_k.append(0.0)
            self._hist_t = t
            return self._grid(t, None)

        e = self._bands @ (np.abs(np.fft.rfft(x * self._win)) ** 2)
        peak = float(e.max())
        self._ref = max(peak, self._ref * self._ref_decay)
        lb = np.log10(e + self._ref * 10 ** (-FLOOR_DB / 10))
        flux = None
        if len(self._past) == FLUX_LAG:
            flux = np.maximum(lb - self._past[0], 0.0)
        self._past.append(lb)

        self._track_level(t, dt, e)
        burst = self._burst.feed(t, 10.0 * math.log10(float(e[self._hat].mean()) + 1e-12))
        if flux is None:
            return None

        o = {"all": float(flux.mean()), "kick": float(flux[self._kick].mean()),
             "snare": float(flux[self._snare].mean()), "hat": float(flux[self._hat].mean())}
        z = {k: self._z(k, v) for k, v in o.items()}
        med = self._med.get("all", 0.0)
        for k, v in o.items():
            self._o_win[k].append(v)
        self._hist.append(o["all"])
        self._hist_k.append(o["kick"])
        self._hist_t = t
        if t >= self._next_tempo:
            self._next_tempo = t + TEMPO_EVERY_S
            self._update_tempo(t)

        # peak-pick one frame late: the previous frame is a flux peak if it beat
        # both neighbours and stood out from the median
        onset = None
        p2, p1 = self._o_prev2, self._o_prev
        if p1 is not None and p2 is not None:
            tp, op, zp, mp = p1
            if (op["all"] > p2[1]["all"] and op["all"] >= o["all"]
                    and zp["all"] >= ONSET_Z and tp - self._last_cand >= ONSET_GAP_S):
                entry = tp - self._last_cand > ENTRY_GAP_S
                self._last_cand = tp
                self._cand_times.append(tp)
                self._recent.append((tp, max(zp["all"], zp["kick"])))
                onset = (tp, zp, op, self._accept(tp, op, mp), entry)
        self._o_prev2, self._o_prev = p1, (t, o, z, med)
        roll_hit = None
        if burst:
            roll_hit = t
        for k, band in self._roll_bands.items():
            h = band.feed(t, o[k])
            if h is not None:
                roll_hit = h
        ev = self._grid(t, onset)
        if ev is not None:
            ev["roll"] = roll_hit is not None
            return ev
        if roll_hit is not None:                 # even right next to a beat: it flickers on top
            self._stats["ticks"] += 1
            return self._tick(onset[1] if onset is not None else None)
        return None

    def _accept(self, t, o, med):
        """Is this flux peak a clear hit (allowed to fire with no lock / no steady
        drums)? It must be a fair share of this song's typical hit and well
        above the background: statistics alone make noise stand out in a
        near-silent breakdown, and risers fire like kicks."""
        v = o["all"]
        self._cands.append((t, v))
        while self._cands and self._cands[0][0] < t - ONSET_REF_S:
            self._cands.popleft()
        if len(self._cands) >= 8:
            ref = float(np.percentile([c[1] for c in self._cands], 80))
            if v < ONSET_REL * ref:
                return False
        if v < ONSET_MED * med:
            return False
        self._last_onset = t
        self._stats["onsets"] += 1
        return True

    def _z(self, k, v):
        w = self._o_win[k]
        if len(w) < 10:
            return 0.0
        a = np.fromiter(w, float, len(w))
        med = float(np.median(a))
        mad = float(np.median(np.abs(a - med)))
        self._med[k] = med
        return (v - med) / max(1.4826 * mad, 0.1 * med, 1e-3)

    # ── tempo ────────────────────────────────────────────────────────────────
    def _update_tempo(self, t):
        n = len(self._hist)
        if n < 4 * self.fps:
            return
        x = np.fromiter(self._hist, float, n)
        k = int(0.3 * self.fps) | 1
        x = np.maximum(x - np.convolve(x, np.ones(k) / k, mode="same"), 0.0)
        self._update_presence(x)
        if x.std() < 1e-6:
            self._conf *= 0.5
            return
        if sum(1 for c in self._cand_times if c > t - 4.0) < TEMPO_MIN_ONSETS:
            return                                        # (near) silence: hold the tempo
        period, conf = self._estimate(x)
        if period is None:
            return
        # the last 3 s alone: after a song change the long window still holds
        # the old song for seconds, the short one notices first
        short, sconf = self._estimate(x[-int(TEMPO_SHORT_S * self.fps):])

        def same(p):
            return p is not None and abs(p / self._period - 1.0) < TEMPO_TOL

        def octave(p):
            r = p / self._period if p else 0.0
            return abs(r - 2.0) < 2 * TEMPO_TOL or abs(r - 0.5) < TEMPO_TOL

        def triplet(p):
            r = p / self._period
            return any(abs(r - k) < TEMPO_TOL * k for k in (1.5, 2 / 3, 3.0, 1 / 3, 4 / 3, 3 / 4))

        if self._present:
            self._fast = None

        def disagree(cand):
            need = TEMPO_SWITCH
            if self._stable >= 2 and triplet(cand):
                # trap alternates a straight and a triplet feel 3:2 apart, phonk's
                # dotted 3+3+2 rhythm has a second pulse 4:3 away; both are
                # "right", so switch only on clear, lasting evidence
                if short is None or abs(short / period - 1.0) >= TEMPO_TOL:
                    self._disagree = 0
                    return
                need = TEMPO_SWITCH_RELATED
            self._disagree += 1
            if self._disagree >= need:
                self._period, self._stable, self._disagree = cand, 1, 0
                self._next = None

        if self._period is None:
            self._period, self._stable, self._disagree = period, 1, 0
            self._next = None
        elif (short is not None and not self._present and sconf >= FAST_CONF
                and not same(short) and not octave(short) and not triplet(short)
                and self._periodicity(x, short) >= max(PRESENCE_ON, 2.0 * self._presence)
                and self._fast_vote(short)):
            # the current tempo stopped explaining the music and the last 3 s
            # clearly show another one (twice in a row): a song change. Switch
            # now; the long window still holds the old song and would outvote it.
            self._period, self._stable, self._disagree = short, 2, 0
            self._conf = max(self._conf, sconf)
            self._next = None
            self._update_presence(x)
            self._align_phase(x, self._kick_hist(n, k), t)
            return
        elif short is not None and sconf >= LOCK_CONF and not same(short) and not octave(short):
            disagree(short)
        elif short is not None and sconf >= LOCK_CONF and same(short) and not same(period):
            self._disagree = 0                            # recent audio agrees: the long window lags
        elif same(period):
            self._period += 0.2 * (period - self._period)
            self._stable += 1
            self._disagree = 0
        elif self._stable >= 2 and octave(period):
            self._disagree = 0                            # same tempo, other octave: keep ours
        elif conf >= LOCK_CONF:
            disagree(period)                              # (a breakdown's noise doesn't count)
        self._conf = 0.7 * self._conf + 0.3 * conf
        self._align_phase(x, self._kick_hist(n, k), t)

    def _kick_hist(self, n, k):
        xk = np.fromiter(self._hist_k, float, n)
        return np.maximum(xk - np.convolve(xk, np.ones(k) / k, mode="same"), 0.0)

    def _fast_vote(self, period):
        """True on the second update in a row proposing (about) this period."""
        prev, self._fast = self._fast, period
        return prev is not None and abs(period / prev - 1.0) < TEMPO_TOL

    def _update_presence(self, x):
        """How strongly the last 3 s repeat at the beat period (or twice it, for
        half-time hits): the 'drums are playing' signal for the grid."""
        if self._period is None:
            self._presence, self._present = 0.0, False
            return
        self._presence = self._periodicity(x, self._period)
        self._present = self._presence >= (PRESENCE_OFF if self._present else PRESENCE_ON)

    def _periodicity(self, x, period):
        """Autocorrelation of the last 3 s of flux at `period` (or twice it)."""
        m = int(TEMPO_SHORT_S * self.fps)
        xs = np.convolve(x[-m:], _SMOOTH, mode="same")
        xs -= xs.mean()
        f = np.fft.rfft(xs, 2 * m)
        ac = np.fft.irfft(f * np.conj(f))[:m]
        if ac[0] <= 1e-12:
            return 0.0
        ac = ac / ac[0] * m / (m - np.arange(m))
        P = period * self.fps
        vals = [float(ac[max(1, int(round(k * P)) - 1):int(round(k * P)) + 2].max())
                for k in (1, 2) if k * P < m - 2]
        return max(vals) if vals else 0.0

    def _estimate(self, x):
        """Beat period (s) and confidence from rectified flux x."""
        n = len(x)
        # widen the 1-2 frame flux peaks: a beat period is rarely a whole
        # number of frames, and sharp peaks one period apart would then miss
        # each other at every integer lag (biasing towards half tempo)
        xc = np.convolve(x, _SMOOTH, mode="same")
        xc -= xc.mean()
        f = np.fft.rfft(xc, 2 * n)
        ac = np.fft.irfft(f * np.conj(f))[:n]
        if ac[0] <= 0:
            return None, 0.0
        ac = ac / ac[0] * n / (n - np.arange(n))          # unbiased, normalised
        lag_min = int(60.0 * self.fps / BPM_MAX)
        lag_max = min(int(60.0 * self.fps / BPM_MIN) + 1, n - 2)
        lags = np.arange(lag_min, lag_max + 1)
        double = np.minimum(2 * lags, n - 1)
        score = ac[lags] + 0.5 * np.where(2 * lags < n, ac[double], 0.0)
        bpm = 60.0 * self.fps / lags
        score = score * np.exp(-0.5 * (np.log2(bpm / BPM_PRIOR) / BPM_PRIOR_OCT) ** 2)
        lag = int(lags[int(np.argmax(score))])
        y0, y1, y2 = ac[lag - 1], ac[lag], ac[lag + 1]
        den = y0 - 2 * y1 + y2
        d = max(-0.5, min(0.5, 0.5 * (y0 - y2) / den)) if den < 0 else 0.0
        return (lag + d) / self.fps, max(0.0, float(y1))

    def _align_phase(self, x, xk, t):
        """Comb over the last 4 s of flux: where do beats one period apart line
        up best? Steers the grid towards that phase. The kick band picks WHICH
        position is the beat (phonk's off-beat hats and cowbells can out-flux
        the kick); the full flux then times it to the first click of the hit."""
        P = self._period * self.fps
        m = min(len(x), int(4 * self.fps))
        K = int((m - 1) / P) + 1
        phases = np.arange(int(P))
        idx = np.rint((m - 1) - phases[:, None] - np.arange(K)[None, :] * P).astype(int)
        valid = idx >= 0

        def comb(v):
            v = np.convolve(v[-m:], [0.25, 0.5, 0.25], mode="same")
            return np.where(valid, v[np.clip(idx, 0, m - 1)], 0.0).sum(axis=1)

        c_all = comb(x / (x[-m:].std() + 1e-9))
        c_kick = comb(xk / (xk[-m:].std() + 1e-9))
        coarse = int(np.argmax(c_all + c_kick))
        near = (phases - coarse + P / 2) % P - P / 2               # circular distance, frames
        # the click comes up to ~0.15 period before the kick's body
        fine = np.where((near > -0.15 * P) & (near < 0.05 * P), c_all, -np.inf)
        last_beat = self._hist_t - int(np.argmax(fine)) / self.fps
        p = self._period
        if self._next is None:
            self._next = last_beat + p * math.ceil((t - last_beat) / p + 1e-6)
            if self._entry_t is not None and self._next - self._entry_t < 30.0:
                # count bars from where the section started
                n = round((self._next - self._entry_t) / p)
                self._bar, self._bar_sure, self._bar_beats = (self._beat_idx - n) % 4, True, 0
            return
        e = (last_beat - self._next + p / 2) % p - p / 2
        if abs(e) > 0.25 * p:
            # a jump to another position in the beat: only on a second vote
            if self._jump is not None and abs((e - self._jump + p / 2) % p - p / 2) < 0.1 * p:
                self._next += e
                self._jump = None
            else:
                self._jump = e
        else:
            self._jump = None
            self._next += PHASE_GAIN * e

    # ── beats ────────────────────────────────────────────────────────────────
    def _grid(self, t, onset):
        """onset: (time, z, flux, clear_hit, section_start) of a flux peak, or None."""
        self._stats["frames"] += 1
        if self._drop_at is not None:
            # the bass slamming back in IS the hit: fire at once (on a flux peak
            # in the same hop if there is one) and restart the bar there
            to, z = (onset[0], onset[1]) if onset is not None else (self._drop_at, None)
            self._drop_at = None
            self._stats["drops"] += 1
            if self._period:
                self._next = to + self._period
            self._record_bar(z)
            self._bar, self._bar_sure, self._bar_beats = self._beat_idx % 4, True, 0
            return self._fire(to, z, matched=True, drop=True)

        if onset is not None and onset[4]:
            self._entry_t = onset[0]
        if self.locked and t - self._last_cand > TEMPO_HOLD_S:
            self._stable = 0                              # long pause: start over
        p = self._period

        if not self.locked or not self._present:
            if self.locked:                               # keep counting beats and bars
                while self._next < t:
                    self._next += p
                    self._beat_idx += 1
            # no lock or no steady drums: only clear, strong hits fire
            if onset is not None and onset[3]:
                to, z = onset[0], onset[1]
                if z["all"] >= FREE_Z and to - self._last_fire >= FREE_GAP_S:
                    self._stats["free"] += 1
                    return self._fire(to, z, matched=False, free=True)
            return None

        self._stats["locked"] += 1
        self._stats["present"] += 1
        tol = min(MATCH_TOL_S, 0.2 * p)
        while self._next < t - p:                        # behind (e.g. after silence)
            self._next += p
            self._beat_idx += 1
        if onset is not None and onset[4] and onset[3] and onset[0] - self._last_fire > 0.5 * p:
            # drums come back after a pause: sections start on a bar, so this
            # hit is a downbeat and the grid restarts on it
            to, z = onset[0], onset[1]
            self._next = to + p
            self._record_bar(z)
            self._bar, self._bar_sure, self._bar_beats = self._beat_idx % 4, True, 0
            return self._fire(to, z, matched=True)
        early = max(tol, MATCH_EARLY_P * p)
        confirmed = sum(self._grid_conf) >= GRID_CONFIRM
        if (onset is not None and -early <= onset[0] - self._next <= tol
                and onset[0] - self._last_fire > 0.5 * p and (confirmed or onset[3])):
            # on the grid: any peak counts once the grid has proven itself
            to, z = onset[0], onset[1]
            self._next += PLL_GAIN * (to - self._next) + p
            self._grid_hits.append(True)
            self._grid_conf.append(max(z["all"], z["kick"]) >= GRID_PEAK_Z)
            self._grid_scores.append(max(z["all"], z["kick"]))
            self._record_bar(z)
            return self._fire(to, z, matched=True)
        if (onset is not None and onset[0] - self._last_fire >= ACCENT_GAP_S
                and (onset[3] or self._top_peak(onset))
                and (not confirmed or len(self._grid_scores) < 4 or onset[1]["kick"] >= ACCENT_BASS_Z
                     or max(onset[1]["all"], onset[1]["kick"])
                     >= ACCENT_VS_GRID * float(np.median(self._grid_scores)))):
            # a clear hit off the grid (syncopation): fire it, leave the grid alone
            return self._fire(onset[0], onset[1], matched=False, accent=True)
        if t > self._next + FILL_WAIT_S:
            beat_t = self._next
            self._next += p
            self._grid_hits.append(abs(self._last_cand - beat_t) <= tol)
            self._grid_conf.append(any(abs(ct - beat_t) <= max(tol, MATCH_EARLY_P * p) and cs >= GRID_PEAK_Z
                                       for ct, cs in self._recent))
            self._record_bar(None)
            # the grid has proven itself and the drums are still hitting
            # around it (stops at once in a real silence)
            if (confirmed and any(self._grid_hits) and not self._disagree and not self._silent
                    and t - self._last_fire > 0.5 * p):
                self._stats["filled"] += 1
                return self._fire(beat_t, None, matched=False, filled=True)
            self._beat_idx += 1
        return None

    def _top_peak(self, onset):
        """Among the strongest recent flux peaks (what an ear picks out as 'the hits')?"""
        sc = max(onset[1]["all"], onset[1]["kick"])
        if sc < ACCENT_MIN_Z or ACCENT_PCT > 100:
            return False
        recent = [s for t, s in self._recent if t > onset[0] - ACCENT_WIN_S]
        return len(recent) >= 8 and sc >= np.percentile(recent, ACCENT_PCT)

    def _record_bar(self, z):
        """Accumulate where kicks and snares fall in the bar (4 beats)."""
        pos = self._beat_idx % 4
        self._bar_beats += 1
        self._kick_acc *= 0.96
        self._snare_acc *= 0.96
        if z is not None:
            self._kick_acc[pos] += min(8.0, max(0.0, z["kick"]))
            self._snare_acc[pos] += min(8.0, max(0.0, z["snare"]))
        # the bar starts on a strong kick without a snare; snares on the
        # neighbouring beats only break ties (half-time trap puts its snare on 3)
        k, s = self._kick_acc, self._snare_acc
        score = [k[d] - 0.5 * s[d] + 0.25 * (s[(d + 1) % 4] + s[(d + 3) % 4]) for d in range(4)]
        best = int(np.argmax(score))
        # hysteresis; a bar set by a section start or drop yields only to
        # overwhelming drum evidence (e.g. listening started mid-song)
        gap = score[best] - score[self._bar]
        if self._bar_sure:
            if self._bar_beats >= BAR_EVIDENCE and gap > max(3.0, abs(score[self._bar])):
                self._bar = best
        elif gap > max(0.5, 0.2 * abs(score[self._bar])):
            self._bar = best

    def _fire(self, t, z, matched, filled=False, free=False, drop=False, accent=False):
        downbeat = drop or (self.locked and self._beat_idx % 4 == self._bar)
        # steady strength around 0.62, nudged by how this hit compares with the
        # recent ones: an even pulse reads as "on the beat", a jumpy one as sloppy
        if z is not None:
            zv = max(0.0, z["all"])
            if matched:
                self._zs.append(zv)
            zm = float(np.median(self._zs)) if len(self._zs) >= 4 else zv
            s = 0.62 + 0.13 * min(1.0, max(-1.0, zv / max(zm, 1e-6) - 1.0))
        else:
            s = 0.6
        if drop:
            s = 1.0
        if not free and not accent:
            self._beat_idx += 1
        self._last_fire = t
        self._stats["beats"] += 1
        return {
            "strength": s, "downbeat": downbeat, "drop": drop,
            "kick": z is not None and z["kick"] >= DRUM_Z,
            "snare": z is not None and z["snare"] >= DRUM_Z,
            "hat": z is not None and z["hat"] >= DRUM_Z,
            "filled": filled, "free": free, "accent": accent, "roll": False, "tick": False,
            "bpm": round(self.bpm, 1), "intensity": round(self._intensity, 2),
            "t": self._now,
        }

    def _tick(self, z):
        return {
            "strength": 0.35, "downbeat": False, "drop": False,
            "kick": z is not None and z["kick"] >= DRUM_Z,
            "snare": z is not None and z["snare"] >= DRUM_Z, "hat": True,
            "filled": False, "free": False, "accent": False, "roll": True, "tick": True,
            "bpm": round(self.bpm, 1), "intensity": round(self._intensity, 2), "t": self._now,
        }

    # ── level: drops and section intensity ───────────────────────────────────
    def _track_level(self, t, dt, e):
        level = 10.0 * math.log10(float(e[self._kick].mean()) + 1e-12)
        if self._slow is None:
            self._slow = level
        self._slow += (1.0 - math.exp(-dt / 1.5)) * (level - self._slow)
        if t - self._slow_t >= 0.1:
            self._slow_t = t
            self._slow_hist.append(self._slow)
        top = max(self._slow_hist) if self._slow_hist else self._slow
        self._intensity = min(1.0, max(0.0, (self._slow - (top - 15.0)) / 15.0))
        if self._slow < top - DROP_BREAK_DB:
            self._break_s += dt
        else:
            self._break_s = 0.0
        if (self._break_s >= DROP_BREAK_S and level - self._slow > DROP_DB
                and level > top - 6.0 and t - self._last_drop > DROP_REFRACT_S):
            self._last_drop = t
            self._drop_at = t
            self._break_s = 0.0

    def _log_stats(self, t):
        if t - self._stats_t < STATS_EVERY_S:
            return
        st, span = self._stats, t - self._stats_t
        self._stats_t = t
        if st["onsets"] or st["beats"]:
            log.info("Beat: %.0f BPM conf %.2f, drums steady %d%% of the time | %d beats "
                     "(%d on time from the grid, %d free), %d roll ticks, %d clear hits, %d drops in %.0fs",
                     self.bpm, self._conf, 100 * st["present"] // max(1, st["frames"]),
                     st["beats"], st["filled"], st["free"], st["ticks"], st["onsets"], st["drops"], span)
        self._stats = dict(beats=0, filled=0, free=0, onsets=0, drops=0, locked=0, present=0, frames=0, ticks=0)
