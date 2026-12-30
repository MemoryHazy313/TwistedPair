"""Changes that can be taken back. A change shows at once (apply), is asked
of the background player after (do: requests, one after the other), and is
taken back here when Spotify refuses it (revert). While it stands, "undo"
in the status band or the app menu shows the way it was and asks for the
opposite (undo); "redo" does it again.

One change is asked for at a time, in order, so an undo pressed before its
change was even sent still lands after it.

What can go wrong, and what then holds:
  - refused, nothing done: the screen goes back, and so do the waiting changes
    that build on it (`about` the same playlist, or the queue), newest first.
  - refused half way: what was done stays and can be undone; the rest is kept
    and "try again" sends only that.
  - an undo refused: the change is undoable again, from where it stopped.
  - no answer at all: nobody knows whether it was made. Every request has a
    name of its own ("change"); it is asked again under that name until the
    background player says what became of it, and never made twice.
"""

import logging
import time
import uuid
from collections import deque

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Signal

from ..client import DaemonDown, DaemonError

log = logging.getLogger(__name__)

TOGETHER_S = 120        # changes refused within this time are tried again together
KEEP = 100              # changes that can be taken back, the oldest forgotten first
ANSWER_S = 180          # a change of many songs may take the background player this long (Spotify makes it wait)
ASK_AGAIN = (1, 2, 4, 8, 15, 30, 30, 30)        # seconds before a request without an answer is asked again


class Change:
    """apply / revert: functions that change what is on screen, or None.
    do / undo: the requests, a list of (path, body) or a function of the
    results the change's own requests gave (a new playlist's id is known
    only then) that returns one. Beside them:
      says       the words when it is made, when they are more than the label ("... 2 were there already")
      about      what it changes (a playlist, the queue): changes about the same thing build on each other
      redo       the requests of a redo, when they are not those of `do` (the results are then kept)
      unshown    what shows after an undo, when that is not `revert`
      undone     the words for an undo, when "Undone: ..." is not the truth
      heard      heard(way, answer): told every answer; it may give the change another label
      rest       rest(body, error): the request for what is left of one that stopped half way
      partly     partly(way, error): the sentence for that; it may change the label too
      again      makes the change afresh, from the lists as they are then (after a refusal)
      after      after(way): "do", "undo", or "failed" / "part" when it was refused, whole or half way"""

    def __init__(self, label: str, do, undo=None, apply=None, revert=None, after=None, *, says=None, about=None,
                 redo=None, unshown=None, undone=None, heard=None, rest=None, partly=None, again=None):
        self.label, self.do, self.undo = label, do, undo
        self.apply, self.revert, self.after = apply, revert, after
        self.says, self.about, self.redo, self.unshown, self.undone = says, about, redo, unshown or revert, undone
        self.heard, self.rest, self.partly, self.again = heard, rest, partly, again
        self.results = []
        self.left = None                # the requests still to be made of a change that stopped half way
        self.undo_left = None           # ... and of its undo
        self.guess = None               # what an answer that never came whole said was done so far
        self.taken_back = False         # its undo was pressed (whatever became of the lists of changes since)
        self.off_screen = False         # refused whole: the screen went back to what was before it


class Changes(QObject):
    said = Signal(str, bool)            # words for the status band, and whether undo is offered with them
    failed = Signal(str, object)        # what could not be done, the error
    moved = Signal()                    # what can be undone, redone or tried again changed
    idle = Signal()                     # every change asked for is answered

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self.done, self.undone = [], []
        self.waiting = deque()          # (change, "do" | "redo" | "rest" | "undo")
        self.busy = False
        self.now = None                 # the one being asked for: (change, way)
        self.trying = []                # what "try again" does, in order: [(change, function, when it was refused)]
        self.again_here = False         # while something is said: whether "try again" belongs to that sentence
        self.era = 0                    # goes up when everything is forgotten: later answers mean nothing
        self.looking = 0                # changes that are looking something up before they are made
        self.finishing = False          # the window is gone: only the requests still matter
        self.missed = []                # what was refused then, when nobody could read it any more

    # ---------- making, taking back, making again ----------

    def make(self, change: Change) -> None:
        self.run(change.apply)
        if change.undo is not None:
            self.done.append(change)
            del self.done[:-KEEP]
            self.undone.clear()
        self.outdated(change.about)
        self.said.emit(change.says or change.label, change.undo is not None)
        self.moved.emit()
        self.ask(change, "do")

    def take_back(self) -> bool:
        if not self.done:
            return False
        change = self.done.pop()
        self.undone.append(change)
        change.taken_back = True
        change.left = None                      # what was still to be done of it is not wanted any more
        if change.undo_left is None:            # half undone, the lists are right as they are
            self.run(change.unshown)
        self.outdated(change.about, change)
        self.said.emit(change.undone or f"Undone: {self.lower(change.label)}", False)
        self.moved.emit()
        self.ask(change, "undo")
        return True

    def make_again(self) -> bool:
        if not self.undone:
            return False
        change = self.undone.pop()
        self.done.append(change)
        change.taken_back = False
        self.run(change.apply)
        self.outdated(change.about, change)
        self.said.emit(f"Done again: {self.lower(change.label)}", True)
        self.moved.emit()
        self.ask(change, "redo")
        return True

    @property
    def can_try_again(self) -> bool:
        """Whether something that did not work can be tried once more."""
        return bool(self.trying)

    def offer(self, change, fn) -> None:
        """This change was refused: "try again" does it, after those refused
        just before it (a short break of the connection refuses several).
        Not what was refused long ago: that is not what the words are about."""
        now = time.monotonic()
        self.trying = [x for x in self.trying if x[0] is not change and now - x[2] < TOGETHER_S] + [(change, fn, now)]

    def offers(self, change) -> bool:
        return any(c is change for c, _fn, _t in self.trying)

    def try_again(self) -> bool:
        """Once more what was refused last: whole changes, the rest of one
        that stopped half way, an undo. Several refused together go out
        again in the order they were made."""
        if not self.trying:
            return False
        todo, self.trying = self.trying, []
        self.moved.emit()
        for _change, fn, _t in todo:
            self.run(fn)
        return True

    def outdated(self, about, change=None) -> None:
        """"Try again" is not offered any more once its list was changed otherwise."""
        self.trying = [x for x in self.trying if x[0] is not change and not (about and x[0].about == about)]

    def withdraw(self, change: Change, words: str) -> None:
        """It turned out that there was nothing to change: no undo for it."""
        self.forget_one(change)
        self.said.emit(words, False)
        self.moved.emit()

    def tell(self, change: Change, words: str) -> None:
        """More about a change that was said before, now that its answer is
        here. Undo is offered with it only while undo means this change, not
        one made since; a change undone meanwhile has nothing more to say."""
        if not change.taken_back:
            self.again_here = self.offers(change)
            self.said.emit(words, bool(self.done) and self.done[-1] is change)
            self.again_here = False

    def half_done(self, change: Change, requests: list, words: str) -> None:
        """A change that went through but for these requests: said, and kept for "try again"."""
        if change.taken_back:                           # undone before the answer came: the rest is not wanted
            return
        change.left = requests
        self.offer(change, lambda: self.go_on(change))
        self.tell(change, words)
        self.moved.emit()

    def go_on(self, change: Change) -> None:
        """The rest of a change that stopped half way."""
        if change.left is not None:
            self.tell(change, f"Going on: {self.lower(change.label)}")
            self.ask(change, "rest")

    def forget(self) -> None:
        """Another login, or none: nothing of the last one can be undone, and
        nothing more is sent for it."""
        self.era += 1
        self.done, self.undone, self.now, self.trying = [], [], None, []
        self.waiting.clear()
        was, self.busy, self.looking = self.busy, False, 0
        self.moved.emit()
        if was:
            self.idle.emit()

    def forget_one(self, change: Change) -> None:
        for lst in (self.done, self.undone):
            if change in lst:
                lst.remove(change)

    @staticmethod
    def lower(label: str) -> str:
        """The label inside a sentence: its first word small, names as they are."""
        return label[:1].lower() + label[1:]

    @staticmethod
    def run(fn, *args):
        if fn is None:
            return None
        try:
            return fn(*args)
        except RuntimeError as e:           # a page it touched is closed: what is on screen is right already
            log.info("change: %s", e)
        except Exception:                   # a fault of ours on the screen must not keep the changes after it waiting
            log.exception("change")
        return None

    # ---------- asking ----------

    def ask(self, change: Change, way: str) -> None:
        self.waiting.append((change, way))
        if not self.busy:
            self.next()

    def busy_with(self, about) -> bool:
        """Whether more changes about this are still to be asked for: a read
        in between would show the list half changed."""
        return any(c.about == about for c, _way in self.waiting)

    def next(self) -> None:
        if not self.waiting:
            self.busy, self.now = False, None
            self.idle.emit()
            return
        self.busy = True
        change, way = self.now = self.waiting.popleft()
        wanted = {"do": change.do, "redo": change.redo or change.do, "rest": change.left or [],
                  "undo": change.undo if change.undo_left is None else change.undo_left}[way]
        if way == "do" or (way == "redo" and change.redo is None):
            change.results = []
        if way == "rest":
            change.left = None
        self.step(change, way, wanted, 0)

    def step(self, change: Change, way: str, wanted, at: int) -> None:
        try:
            requests = (wanted(change.results) if callable(wanted) else wanted) or []
        except Exception as e:
            log.exception("%s (%s)", change.label, way)
            self.give_up(change, way, DaemonError(kind="internal"), [], at)
            return
        if at >= len(requests):
            self.finish_one(change, way)
            return
        path, body = requests[at]
        body = {**body, "change": uuid.uuid4().hex}

        def answered(result) -> None:
            if way != "undo":
                change.results.append(result)
            self.run(change.heard, "undo" if way == "undo" else "do", result if isinstance(result, dict) else {})
            self.step(change, way, wanted, at + 1)

        def refused(error) -> None:
            self.give_up(change, way, error, requests, at)
        self.request(change, way, path, body, answered, refused)

    def request(self, change: Change, way: str, path: str, body: dict, answered, refused, tries: int = 0,
                unsure: bool = False) -> None:
        """One request until it is known what became of it."""
        era = self.era

        def got(result, error):
            if era != self.era:
                return
            if error is None:
                answered(result)
                return
            # the player is not there: this asking changed nothing (an earlier one may have)
            down = isinstance(error, DaemonDown)
            lost = (down and not getattr(error, "refused", False)) or bool(getattr(error, "unsure", False))
            if not (lost or (down and unsure)):
                refused(error)
                return
            log.warning("%s (%s): no answer yet: %s", change.label, way, getattr(error, "detail", error))
            if tries >= len(ASK_AGAIN):
                error.unsure = True
                error.ask_again = lambda: self.request(change, way, path, body, answered, refused, 0, True)
                refused(error)
                return
            if tries == 1:
                self.said.emit(f"No answer yet, still trying: {self.lower(change.label)}", False)
            QTimer.singleShot(round(ASK_AGAIN[tries] * 1000), lambda: era == self.era and self.request(
                change, way, path, body, answered, refused, tries + 1, True))
        self.client.post(path, body, got, timeout=ANSWER_S)

    def finish_one(self, change: Change, way: str) -> None:
        if way == "undo":
            change.undo_left = None
        if not self.finishing:
            self.run(change.after, "undo" if way == "undo" else "do")
        self.next()

    # ---------- refused ----------

    def give_up(self, change: Change, way: str, error, requests: list, at: int) -> None:
        """Refused: the screen goes back to what is true. What was done of it
        stays and can be undone, what is left can be tried again."""
        log.warning("%s (%s): %s", change.label, way, error)
        part = getattr(error, "part", None)
        some = at > 0 or bool(part) or way == "rest"
        ask_again = getattr(error, "ask_again", None)
        dropped, later = self.drop_after(change)
        rest = requests[at:]
        if part and change.rest is not None:
            rest = [(rest[0][0], change.rest(rest[0][1], error))] + rest[1:]
        change.off_screen = False
        if way == "undo":
            if change in self.undone:
                self.undone.remove(change)
            self.done.append(change)            # it still stands, all of it or in part
            change.taken_back = False
            self.offer(change, lambda: self.undo_this(change))
            if some:
                change.undo_left = rest
                words = self.run(change.partly, "undo", error) if part else None
                self.say_half(change, words or "Only some of it is undone. Undo again does the rest.", error, dropped)
            elif change.undo_left is None:
                self.run(change.apply)
                change.off_screen = True
            label = f"Undo: {self.lower(change.label)}"
        else:
            if part:
                change.results.append(part)
                change.guess = part if ask_again is not None else None
            if some:
                change.left = rest
                words = self.run(change.partly, "do", error) if part else None
                self.offer(change, lambda: self.go_on(change))
                self.say_half(change, words or f"Only part of this was done: {self.lower(change.label)}.", error,
                              dropped)
            else:
                self.forget_one(change)
                self.run(change.revert)
                change.off_screen = True
                if way == "redo":
                    self.undone.append(change)
                    change.taken_back = True
                    self.offer(change, lambda: self.redo_this(change))
                elif change.again is not None:
                    self.offer(change, change.again)
            label = change.label
        if ask_again is not None:               # nobody knows: the same request once more, never a second one
            self.offer(change, lambda: self.ask_after(change, way, ask_again))
            later = []                          # what builds on it waits until that is known
            label += " (it is not known whether it went through)"
        if self.offers(change):                 # what was dropped with it goes out again after it
            for c, fn in later:
                self.offer(c, fn)
        if not some:
            if dropped:
                label += ", nor what came after it: " + ", ".join(self.lower(x) for x in dropped)
            self.again_here = self.offers(change)
            self.failed.emit(label, error)
            self.again_here = False
        self.moved.emit()
        if self.finishing:                      # nobody reads that any more: the next start says it
            self.missed.append(label + " (only part of it)" if some else label)
            self.missed += dropped if some else []
        else:                                   # what was touched is read again
            self.run(change.after, "part" if some else "failed")
        self.next()

    def say_half(self, change: Change, words: str, error, dropped: list) -> None:
        if dropped:
            words += " Not done after it: " + ", ".join(self.lower(x) for x in dropped) + "."
        self.tell(change, f"{words} {error}")

    def undo_this(self, change: Change) -> None:
        """An undo that was refused, once more, also when others came after it."""
        if change in self.done:
            self.done.remove(change)
            self.done.append(change)
            self.take_back()

    def redo_this(self, change: Change) -> None:
        """The same for a redo."""
        if change in self.undone:
            self.undone.remove(change)
            self.undone.append(change)
            self.make_again()

    def ask_after(self, change: Change, way: str, ask_again) -> None:
        """What became of a request nobody answered: its change shows again,
        and the very same request goes out."""
        if self.busy:
            self.offer(change, lambda: self.ask_after(change, way, ask_again))
            self.said.emit("Another change is on its way. Try again in a moment.", False)
            return
        self.forget_one(change)
        (self.undone if way == "undo" else self.done).append(change)
        change.taken_back = way == "undo"
        change.left = None
        if change.guess is not None:            # the whole answer comes now, and has this in it
            change.results = [x for x in change.results if x is not change.guess]
            change.guess = None
        elif change.off_screen:                 # (what stands already is not shown a second time)
            self.run(change.unshown if way == "undo" else change.apply)
        change.off_screen = False
        self.busy, self.now = True, (change, way)
        self.said.emit(f"Looking what became of it: {self.lower(change.label)}", False)
        ask_again()

    def drop_after(self, change: Change) -> list:
        """The waiting changes that build on this one are not sent: they were
        made on a list that never came to be. Newest first, each goes back on
        the screen. Returns their labels and [(change, what makes it once
        more)], in the order they were made."""
        labels, kept, later = [], [], []
        for c, way in reversed(self.waiting):
            if c is not change and (change.about is None or c.about != change.about):
                kept.append((c, way))
                continue
            if way == "undo":
                self.run(c.apply)
                if c in self.undone:
                    self.undone.remove(c)
                self.done.append(c)
                c.taken_back = False
            elif way != "rest":
                self.run(c.revert)
                self.forget_one(c)
                if way == "redo":
                    self.undone.append(c)
                    c.taken_back = True
            if c is not change:
                labels.append(self.named(c, way))
                fn = (lambda c=c: self.undo_this(c)) if way == "undo" else (lambda c=c: self.redo_this(c)) \
                    if way == "redo" else c.again if way == "do" else None
                if fn is not None:
                    later.append((c, fn))
        self.waiting = deque(reversed(kept))
        return labels[::-1], later[::-1]

    # ---------- the end ----------

    def named(self, change: Change, way: str) -> str:
        return f"Undo: {self.lower(change.label)}" if way == "undo" else change.label

    def unsent(self) -> list:
        """The labels of the changes that are not through, or were refused while nobody could read it."""
        return self.missed + [self.named(c, way) for c, way in ([self.now] if self.now else []) + list(self.waiting)]

    def finish(self, seconds: float) -> bool:
        """Everything waiting is asked for, to its end, while the event loop
        still turns (the window is hidden by now). False: time was up, or some
        of it was refused (unsent names all that)."""
        self.finishing, self.missed = True, []
        end = time.monotonic() + seconds
        while (self.busy or self.waiting or self.looking) and time.monotonic() < end:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.004)
        self.finishing = False
        return not (self.busy or self.waiting or self.looking or self.missed)
