"""Steps to a song further on, for shuffled music on this PC's player.

Playing the list again from the wanted song leaves the ones passed over right
ahead: a few quick presses in a row went round in the same ten songs. So the way there is made of real "next" steps. The player drops
steps that come too fast, and answers late now and then; the rules:

- One walk at a time, on a thread of its own: whoever asks is answered at once.
- A walk belongs to a line, the songs one after another as they stood when it
  began. Where it has come to is counted along that line.
- Another skip during a walk moves its goal, or, past the songs known, is
  made after it. Everything else that is asked
  for (pause, another song, back, quit, the PC's sleep) ends it: end() is
  called first of all, and no step is sent after it, also not by a walk that
  was only being prepared (`ended` counts the ends).
- Steps are sent again only once the player has reported after the last one
  and then rested on a song before the goal. Never on a guess.
- At rest on a song that is not in the line (the order was another one), the
  wanted song is played directly instead (`direct`).
"""

import logging
import threading
import time

log = logging.getLogger(__name__)

GAP = 0.32              # seconds between two steps: the player drops what comes faster (at 0.27 one in ten)
FRESH = 1.6             # a single step this short ago still counts: the player may not have said yet where it is
REST = 1.0              # on the same song this long, reported after the last step: it has come to rest
PATIENCE = 8.0          # no report for this long: the page hangs, nothing more is sent
ROUNDS = 4              # so often lost steps are sent again


class Steps:
    """send() asks the player for its next song; where() says (uri, when that
    was reported, whether a command still waits to be fetched); direct(uri)
    plays a song the other way."""

    def __init__(self, send, where, direct):
        self.send, self.where, self.direct = send, where, direct
        self.lock = threading.Condition()
        self.line, self.at, self.goal = [], 0, 0
        self.extra = 0                  # presses past the last song of the line, made once the goal is reached
        self.ended = 0                  # how often end() was called
        self.walk = None                # the walk under way (an object of its own), or None
        self.sent_at = 0.0              # monotonic: the last step
        self.sent_clock = 0.0           # time.time(): the same, to compare with reports

    # ---------- asking ----------

    def end(self) -> None:
        """No step goes out from here on; the line is forgotten."""
        with self.lock:
            self.ended += 1
            self._over()

    def _over(self) -> None:
        self.walk, self.line, self.extra = None, [], 0
        self.lock.notify_all()

    def one(self, line: list) -> None:
        """The next song. line: this song and those after it, as known now.
        During a walk its goal moves one on. Otherwise it is sent here, after
        the gap, so quick presses (media keys) are all counted."""
        with self.lock:
            if self.walk is not None:
                if self.goal + 1 < len(self.line):
                    self.goal += 1
                else:
                    self.extra += 1
                self.lock.notify_all()
                return
            if not self.counting():
                self.line, self.at = list(line), 0
            mine = self.line
            while self.sent_at + GAP > time.monotonic():
                self.lock.wait(self.sent_at + GAP - time.monotonic())
                if self.line is not mine:       # ended meanwhile
                    return
            self._send()

    def to(self, uri: str, line: list, mark: int = None) -> bool:
        """Walk to this song. False: it is not ahead in the line known here.
        mark: `ended` as it was when this was asked for; has it moved on,
        something else was asked for since, and there is nothing to do."""
        with self.lock:
            if mark is not None and mark != self.ended:
                return True
            if self.walk is None and not self.counting():
                self.line, self.at = list(line), 0
            goal = self.find(uri)
            if goal is None:
                return False
            self.goal, self.extra = goal, 0
            if self.walk is None:
                self.walk = object()
                threading.Thread(target=self.run, args=(self.walk,), name="steps", daemon=True).start()
            self.lock.notify_all()
            return True

    def grow(self, known: list) -> None:
        """More of the line: `known` has some of its songs and what comes after them."""
        with self.lock:
            at = next((i for i in range(len(self.line) - 1, -1, -1) if self.line[i] in known), None)
            if at is not None:
                more = known[known.index(self.line[at]) + 1:]
                if at + 1 + len(more) > len(self.line):
                    self.line[at + 1:] = more
                    if self.walk is None:       # reading it took a while: the count still holds
                        self.sent_at = max(self.sent_at, time.monotonic() - GAP)

    def passing(self, uri: str) -> bool:
        """This song is only on the way of a walk."""
        with self.lock:
            return self.walk is not None and uri in self.line and (self.extra > 0 or uri != self.line[self.goal])

    # ---------- walking ----------

    def counting(self) -> bool:
        return bool(self.line) and time.monotonic() - self.sent_at < FRESH

    def find(self, uri: str):
        """Its place ahead: past the goal of a walk under way first (songs can be in a line twice)."""
        starts = [self.goal, self.at] if self.walk is not None else [self.at]
        for start in starts:
            if uri in self.line[start:]:
                return self.line.index(uri, start)
        return None

    def _send(self) -> None:
        self.at += 1
        self.sent_at, self.sent_clock = time.monotonic(), time.time()
        self.send()

    def run(self, me) -> None:
        instead = None
        try:
            lost = 0
            while self.go(me):
                on = self.rest(me)
                with self.lock:
                    if self.walk is not me:
                        return
                    if self.at < self.goal:     # the goal moved on meanwhile
                        continue
                    if on is None:
                        self._over()
                        return
                    if on == self.line[self.goal]:
                        if not self.extra:
                            self._over()        # there. In the same breath as the look: no press falls in between
                            return
                        self.beyond(me)
                        if self.walk is me:     # a goal was set meanwhile: on to it
                            continue
                        return
                    place = next((i for i in range(min(self.at, len(self.line) - 1), -1, -1) if self.line[i] == on), None)
                    if place is None or place > self.goal:
                        instead, mark = self.line[self.goal], self.ended
                        self._over()
                        break
                    lost += 1
                    if lost > ROUNDS:
                        self._over()
                        return
                    log.info("skip: %d of the steps were lost, sent again", self.goal - place)
                    self.at = place
        except Exception:                       # noqa: BLE001  (a walk that breaks must not block the next)
            log.exception("skip")
            with self.lock:
                if self.walk is me:
                    self._over()
        if instead and mark == self.ended:      # (nothing else was asked for in between)
            log.info("skip: the songs came in another order; played directly")
            self.direct(instead)

    def beyond(self, me) -> None:
        """The presses past the last song that was known (the lock is held)."""
        while self.walk is me and self.extra:
            wait = self.sent_at + GAP - time.monotonic()
            if wait > 0:
                self.lock.wait(wait)
            else:
                self.extra -= 1
                self._send()
        if self.walk is me and self.at >= self.goal:
            self._over()

    def go(self, me) -> bool:
        """The steps that are still to be made. False: ended."""
        with self.lock:
            while self.walk is me and self.at < self.goal:
                wait = self.sent_at + GAP - time.monotonic()
                if wait > 0:
                    self.lock.wait(wait)
                else:
                    self._send()
            return self.walk is me

    def rest(self, me):
        """The song the player has come to rest on; None: ended, or it says nothing."""
        on, since, waited = None, time.monotonic(), time.monotonic()
        while True:
            uri, reported, pending = self.where()
            with self.lock:
                if self.walk is not me:
                    return None
                if self.at < self.goal:         # the goal moved on: `go` has to go on
                    return self.line[min(self.at, len(self.line) - 1)]
                heard = not pending and reported > self.sent_clock
                if heard and uri == self.line[self.goal]:
                    return uri
                now = time.monotonic()
                if not heard:
                    since = now
                    if now - waited > PATIENCE:
                        return None
                elif uri != on:
                    on, since = uri, now
                elif now - since > REST:
                    return on
                self.lock.wait(0.05)
