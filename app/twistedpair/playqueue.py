"""The user's queue, kept by the app (daemon side).

Spotify's own queue only allows adding to the end and cannot tell user-added
songs apart from what the playlist plays next, so the daemon keeps its own
list and hands songs to Spotify one at a time, shortly before each should
play. Only the handed-over song is fixed; everything else can be reordered,
removed or cleared.

Not tied to Spotify: `hand_over(uri)` is the only way out (the daemon passes a
function that POSTs to Spotify's queue), so the logic can be tested offline
(tools/queue_test.py).

The first part of this file is the arithmetic of lists that change under your
hands: which row a song is now, and the rows after some are taken out, put in
or moved. The queue, the kept playlists (library.py) and the rows on screen
(gui/edits.py) all use it, so the three always agree.
"""

import contextlib
import json
import logging
import threading
import time
from pathlib import Path

from .secretstore import write_whole

log = logging.getLogger(__name__)

HANDOVER_MS = 15_000         # hand the next song over when the current one has this much left
SETTLE_S = 5.0               # Spotify's queue view can lag a fresh hand-over by this much
SAVE_AGAIN_S = 2.0           # a queue file that another program held is written again this much later
NAMED_KEPT = 10              # changes whose answers are written down with the list (see once)


# ---------- rows of a list: each has its "uri" and its place "pos" ----------

def find(rows: list, wanted: list) -> list:
    """Where the wanted entries ({"uri", "pos"}: the song and where it was
    seen) stand in `rows` now: that very entry, else the copy of the song
    nearest to there (the last one when pos is None), no entry twice. None
    for one that is not in the list any more."""
    copies = {}
    for t in rows:
        copies.setdefault(t["uri"], []).append(t["pos"])
    out = [None] * len(wanted)
    for exact in (True, False):
        for i, w in enumerate(wanted):
            left = copies.get(w.get("uri"))
            if out[i] is not None or not left or (exact and w.get("pos") not in left):
                continue
            out[i] = w["pos"] if exact else left[-1] if w.get("pos") is None else \
                min(left, key=lambda p: abs(p - w["pos"]))
            left.remove(out[i])
    return out


def without(rows: list, size: int, places) -> tuple:
    """(rows, size) with the entries at these places taken out, the rest closed up."""
    gone, left, before = set(places), [], 0
    for t in rows:
        if t["pos"] in gone:
            before += 1
        else:
            left.append({**t, "pos": t["pos"] - before} if before else t)
    return left, size - before


def places_for(size: int, wanted: list) -> list:
    """The places songs really get when they are put, in this order, at the
    `wanted` (rising) places of a list of `size`: never past its end, each
    after the one before."""
    out = []
    for i, p in enumerate(wanted):
        out.append(max(out[-1] + 1 if out else 0, min(p, size + i)))
    return out


def with_rows(rows: list, size: int, new: list) -> tuple:
    """(rows, size) with songs put in, new: [(the place each then has, song)],
    rising; what stood there and after moves along."""
    new = sorted(new, key=lambda x: x[0])
    at = places_for(size, [p for p, _t in new])
    out, k = [], 0
    for t in rows:
        while k < len(new) and at[k] <= t["pos"] + k:
            out.append({**new[k][1], "pos": at[k]})
            k += 1
        out.append({**t, "pos": t["pos"] + k} if k else t)
    out += [{**new[i][1], "pos": at[i]} for i in range(k, len(new))]
    return out, size + len(new)


def reordered(rows: list, size: int, pairs: list) -> list:
    """The rows with some of them elsewhere, pairs: [(place now, place then)];
    all the others keep their order."""
    here = {t["pos"]: t for t in rows}
    pairs = [(a, b) for a, b in pairs if a in here]
    left, n = without(rows, size, [a for a, _b in pairs])
    return with_rows(left, n, [(b, here[a]) for a, b in pairs])[0]


def together(found: list, before: int) -> list:
    """The pairs that bring the entries at these places together, in their
    order, before the entry now at `before`."""
    found = sorted(found)
    base = before - sum(p < before for p in found)
    return [(p, base + i) for i, p in enumerate(found)]


def range_moves(size: int, pairs: list) -> list:
    """The same as range moves [(start, length, before)] in the order they
    must be asked for: Spotify moves one block of neighbours per request."""
    moving = {a for a, _b in pairs}
    then = [i for i in range(size) if i not in moving]
    pairs = sorted(pairs, key=lambda x: x[1])
    pairs = list(zip([a for a, _b in pairs], places_for(len(then), [b for _a, b in pairs])))
    for a, b in pairs:
        then.insert(b, a)
    blocks = []
    for a, b in pairs:
        if blocks and blocks[-1][0] + blocks[-1][2] == a and blocks[-1][1] + blocks[-1][2] == b:
            blocks[-1][2] += 1
        else:
            blocks.append([a, b, 1])
    now, out = list(range(size)), []
    for a, b, n in blocks:                  # from the top: what stands before a block's new place is right already
        start, before = now.index(a), now.index(then[b - 1]) + 1 if b else 0
        if start != before:
            out.append((start, n, before))
            block = now[start:start + n]
            del now[start:start + n]
            at = before if before <= start else before - n
            now[at:at] = block
    return out


class NotWaiting(Exception):
    """None of the songs asked about is in the queue any more."""


def is_song(t) -> bool:
    """A queue entry every front end can show and Spotify can take. Anything
    else once in the list would be in every state sent from then on."""
    return isinstance(t, dict) and isinstance(t.get("uri"), str) and bool(t["uri"])


class PlayQueue:
    def __init__(self, path: Path, hand_over):
        self.path = Path(path)
        self.hand_over = hand_over
        self.lock = threading.RLock()           # the list: held for moments, never while Spotify is asked
        self.handing = threading.Lock()         # one hand-over at a time (it waits for Spotify's answer)
        self.items = []             # tracks waiting, in play order
        self.handed = None          # the track given to Spotify, not playing yet
        self.handed_at = 0.0        # when it was given (0 after a restart: treat as settled)
        self.unsure = False         # ... and whether nobody knows if Spotify took it (no answer came)
        self.last_uri = None        # current track at the previous observation
        self.changes = 0            # how often the current track has changed
        self.passed = 0             # how many have left the list at its top so far: every place moved up by that
        self.save_timer = None      # the file could not be written: it is tried again
        self.named = {}             # a window's name for a change -> what it did (see once)
        self.holding, self.unsaved = 0, False       # inside one change: written when it is whole
        self._load()

    # ---------- persistence ----------

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            self.items = [t for t in d.get("items") or [] if is_song(t)]
            self.handed = d["handed"] if is_song(d.get("handed")) else None
            self.passed = int(d.get("passed") or 0)
            named = d.get("named")
            self.named = {k: v for k, v in named.items() if isinstance(v, dict)} if isinstance(named, dict) else {}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        """The list on disk. A file another program holds is written a moment
        later: the change itself is made, and saying otherwise had the user
        queue the song a second time."""
        with self.lock:
            if self.holding:
                self.unsaved = True
                return
            if self.save_timer is not None:
                self.save_timer.cancel()
                self.save_timer = None
            data = json.dumps({"items": self.items, "handed": self.handed, "passed": self.passed,
                               "named": self.named}).encode()
            try:
                write_whole(self.path, data, tries=5, sync=False)
            except OSError as e:
                log.warning("the queue could not be saved, tried again in %s s: %s", SAVE_AGAIN_S, e)
                self.save_timer = threading.Timer(SAVE_AGAIN_S, self._save)
                self.save_timer.daemon = True
                self.save_timer.start()

    def flush(self) -> None:
        """The player is stopping: a write that waits for its next try is done now."""
        with self.lock:
            if self.save_timer is not None:
                self._save()

    @contextlib.contextmanager
    def _whole(self):
        """What is done inside is one write."""
        with self.lock:
            self.holding += 1
            try:
                yield
            finally:
                self.holding -= 1
                if self.unsaved and not self.holding:
                    self.unsaved = False
                    self._save()

    def once(self, name: str, make) -> dict:
        """make(), or what it did when this very change (named by the window)
        was made already. The answer is written down together with the list: a
        player that ended before the window heard of it adds no song twice."""
        with self._whole():
            if name not in self.named:
                self.named[name] = make() or {}
                while len(self.named) > NAMED_KEPT:
                    del self.named[next(iter(self.named))]
                self._save()
            return self.named[name]

    def snapshot(self) -> dict:
        with self.lock:
            return {"handed_over": self.handed, "items": list(self.items), "passed": self.passed}

    def count(self) -> int:
        with self.lock:
            return len(self.items) + (1 if self.handed else 0)

    # ---------- editing ----------

    def add(self, track: dict) -> None:
        if not is_song(track):
            raise ValueError("not a song")
        with self.lock:
            self.items.append(track)
            self._save()

    def play_next(self, track: dict) -> None:
        if not is_song(track):
            raise ValueError("not a song")
        with self.lock:
            self.items.insert(0, track)
            self._save()

    def insert(self, index: int, tracks: list) -> None:
        """Songs together at one place; past the end means at the end."""
        tracks = [t for t in tracks if is_song(t)]
        with self.lock:
            at = max(0, min(len(self.items), index))
            self.items[at:at] = tracks
            self._save()

    def take_out(self, uris: list, from_end: bool = False, near: int = None) -> int:
        """One entry per uri given (the undo of adding them): of several
        copies the one nearest to where they were put (near), or the last.
        Entries handed over or played meanwhile are simply not there."""
        gone = 0
        with self.lock:
            for uri in (reversed(uris) if from_end else uris):
                found = [i for i, t in enumerate(self.items) if t.get("uri") == uri]
                if found:
                    at = found[-1] if from_end else min(found, key=lambda i: abs(i - (near or 0)))
                    self.items.pop(at)
                    gone += 1
            if gone:
                self._save()
        return gone

    # A window sees the queue a moment late: the head may have gone to Spotify
    # since. So it names songs by uri and the place it saw them at, and with
    # "passed" as it was then a place is still right after songs have left.

    def _rows(self) -> list:
        return [{"uri": t["uri"], "pos": i} for i, t in enumerate(self.items)]

    def _there(self, rows: list, passed: int = None) -> list:
        """The places of these rows ({"uri", "pos"}) now, None for the ones gone."""
        gone = max(0, self.passed - passed) if isinstance(passed, int) else 0
        return find(self._rows(), [{"uri": r["uri"], "pos": None if r.get("pos") is None else r["pos"] - gone}
                                   for r in rows])

    def _at(self, index: int, uri: str = None) -> int:
        """The place of the song that was seen at `index` (uri None: whatever is there)."""
        if uri is None:
            if not 0 <= index < len(self.items):
                raise IndexError("position out of range")
            return index
        at = self._there([{"uri": uri, "pos": index}])[0]
        if at is None:
            raise NotWaiting(uri)
        return at

    def take(self, rows: list, passed: int = None, if_there: bool = False) -> dict:
        """These songs out. The answer has what is needed to put them back.
        if_there: none of them waiting any more is fine (an undo)."""
        with self.lock:
            at = sorted(i for i in self._there(rows, passed) if i is not None)
            if rows and not at and not if_there:
                raise NotWaiting(str(rows[0]["uri"]))
            taken = [{"uri": self.items[i]["uri"], "pos": i, "track": self.items[i]} for i in at]
            for i in reversed(at):
                self.items.pop(i)
            self._save()
            return {"taken": taken, "missing": len(rows) - len(at), "passed": self.passed}

    def put(self, rows: list, passed: int = None) -> dict:
        """Songs ({"pos", "track"}) at their places, or as near as the list still has them."""
        with self.lock:
            gone = max(0, self.passed - passed) if isinstance(passed, int) else 0
            rows = sorted((r for r in rows if is_song(r.get("track"))), key=lambda r: r["pos"])
            at = places_for(len(self.items), [max(0, r["pos"] - gone) for r in rows])
            for i, r in zip(at, rows):
                self.items.insert(i, r["track"])
            self._save()
            return {"added": [{"uri": r["track"]["uri"], "pos": i} for i, r in zip(at, rows)], "passed": self.passed}

    def put_in(self, tracks: list, before: dict = None, first: bool = False) -> dict:
        """New songs together: at the end, first, or before the song seen as
        {"uri", "pos"} (when that is gone, where it stood)."""
        with self.lock:
            at = 0 if first else len(self.items)
            if before is not None:
                there = self._there([before], before.get("passed"))[0] if before.get("uri") else None
                at = there if there is not None else len(self.items) if not before.get("uri") else \
                    max(0, before["pos"] - max(0, self.passed - (
                        before["passed"] if isinstance(before.get("passed"), int) else self.passed)))
            return self.put([{"pos": at + i, "track": t} for i, t in enumerate(tracks)])

    def shift(self, rows: list, before: dict = None, passed: int = None, if_there: bool = False) -> dict:
        """Songs of the list to other places in it: together before the song
        seen as `before` ({"uri", "pos"}; without a uri: at the end), or,
        with "to" in the rows, each to a place of its own (undo)."""
        with self.lock:
            gone = max(0, self.passed - passed) if isinstance(passed, int) else 0
            found = [(i, r) for i, r in zip(self._there(rows, passed), rows) if i is not None]
            if not found and not if_there:
                raise NotWaiting(str(rows[0]["uri"]) if rows else "")
            if before is not None:
                at = self._there([before], passed)[0] if before.get("uri") else len(self.items)
                pairs = together([i for i, _r in found], max(0, before["pos"] - gone) if at is None else at)
            else:
                pairs = sorted(((i, max(0, r["to"] - gone)) for i, r in found), key=lambda x: x[1])
            size, songs = len(self.items), {i: self.items[i] for i, _to in pairs}
            pairs = list(zip([i for i, _to in pairs], places_for(size - len(pairs), [to for _i, to in pairs])))
            left = [t for i, t in enumerate(self.items) if i not in songs]
            for i, to in pairs:
                left.insert(to, songs[i])
            self.items = left
            self._save()
            return {"moved": [{"uri": songs[i]["uri"], "from": i, "to": to} for i, to in pairs],
                    "missing": len(rows) - len(found), "passed": self.passed}

    def remove(self, index: int, uri: str = None) -> dict:
        with self.lock:
            t = self.items.pop(self._at(index, uri))
            self._save()
            return t

    def move(self, src: int, dst: int, uri: str = None) -> None:
        with self.lock:
            src = self._at(src, uri)
            if not 0 <= dst < len(self.items):
                if uri is None:
                    raise IndexError("position out of range")
                dst = max(0, min(dst, len(self.items) - 1))
            self.items.insert(dst, self.items.pop(src))
            self._save()

    def clear(self) -> dict:
        """Everything out; the answer says what that was."""
        with self.lock:
            taken = [{"uri": t["uri"], "pos": i, "track": t} for i, t in enumerate(self.items)]
            self.items = []
            self._save()
            return {"taken": taken, "missing": 0, "passed": self.passed}

    def skip(self, count: int) -> None:
        """Forget the first `count` songs in play order (the handed-over one
        first): a burst of skips went past them."""
        with self.lock:
            if count > 0 and self.handed:
                self.handed = None
                count -= 1
            count = min(max(0, count), len(self.items))
            self.items = self.items[count:]
            self.passed += count
            self._save()

    def to_front(self, index: int, uri: str = None) -> None:
        with self.lock:
            self.items.insert(0, self.items.pop(self._at(index, uri)))
            self.passed -= 1        # it leaves again in a moment: the others stay where they were (below 0 is fine)
            self._save()

    # ---------- following playback ----------

    def _hand_over_head(self, wait: bool) -> bool:
        """Give the first waiting song to Spotify. The list stays free
        meanwhile: every front end's state reads it, and a slow Spotify held
        them all up for as long as the answer took. wait: also wait for a
        hand-over already under way (a skip needs it done)."""
        if not self.handing.acquire(blocking=wait):
            return False
        try:
            with self.lock:
                if self.handed or not self.items:
                    return False
                t, before = self.items[0], self.changes
            unsure = False
            try:
                self.hand_over(t["uri"])        # raises if Spotify refuses; the song stays in the list
            except Exception as e:
                if not getattr(e, "unsure", False):
                    raise
                # no answer: Spotify may have it, and given once more it would play twice. It counts
                # as given; is it not there after all, reconcile puts it back
                log.warning("handed over without an answer: %s: %s", t.get("name"), e)
                unsure = True
            with self.lock:
                # moved, removed or cleared meanwhile: Spotify has it all the same
                at = next((i for i, x in enumerate(self.items) if x is t), None)
                if at is not None:
                    self.items.pop(at)
                    self.passed += at == 0
                started = self.changes != before and self.last_uri == t["uri"]
                self.handed = None if started else t        # started: it began playing before the answer came
                self.handed_at, self.unsure = time.time(), unsure and not started
                self._save()
            log.info("handed over to Spotify's queue: %s", t.get("name"))
            return True
        finally:
            self.handing.release()

    def observe(self, uri, position, duration) -> None:
        """Called on every playback update with the current track."""
        with self.lock:
            changed = uri != self.last_uri
            self.last_uri = uri
            self.changes += changed
            if self.handed and changed and uri == self.handed["uri"]:
                self.handed = None          # it is playing now
                self._save()
            due = bool(uri and duration and duration - (position or 0) < HANDOVER_MS and self.items and not self.handed)
        if due:
            self._hand_over_head(wait=False)

    def to_check(self) -> bool:
        """The hand-over nobody answered is old enough to be looked for in
        Spotify's queue, while there is still time to give the song again."""
        with self.lock:
            return bool(self.handed) and self.unsure and time.time() - self.handed_at >= SETTLE_S

    def reconcile(self, spotify_upcoming: list, current_uri) -> bool:
        """Spotify drops its queue when other music is started (e.g. a song
        picked from a list), taking the handed-over song with it. If that song
        is neither playing nor in Spotify's upcoming list any more, put it back
        at the front of the list so it is handed over again. Returns True if so."""
        with self.lock:
            h = self.handed
            if not h or time.time() - self.handed_at < SETTLE_S:
                return False
            self.unsure = False
            if h["uri"] == current_uri or h["uri"] in spotify_upcoming:
                return False
            self.items.insert(0, h)
            self.passed -= 1
            self.handed = None
            self._save()
            log.info("handed-over song was dropped by Spotify; back in the queue: %s", h.get("name"))
            return True

    def before_next(self) -> bool:
        """Before a skip: make sure the skip lands on the user's next song."""
        return self._hand_over_head(wait=True)

    def near_end(self, position, duration, within_ms: int = 30_000) -> bool:
        """True when the queue has work coming up (used to poll other devices faster)."""
        with self.lock:
            return bool(self.items) and not self.handed and bool(duration) \
                and duration - (position or 0) < within_ms
