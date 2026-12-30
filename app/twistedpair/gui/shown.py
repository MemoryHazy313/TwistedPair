"""What was pressed shows at once and stays shown until Spotify agrees.

The background player pushes the state many times a minute, and a report
made before a press arrives after it: shown as it comes, it would put the old
song, the old volume or "pause" back for a moment. So the window keeps what
it has asked for here and lays it over every report until the report says
the same (it worked), the time for it is up, or the command was refused (then
what was true before comes back).

No Qt in here: the window calls it with dicts and the time, the tests too.
"""

import time

HOLD_S = 3.0            # a pressed switch, volume or place is held this long against reports that say otherwise
SONG_S = 30.0           # a chosen song that has not started by then is not going to
WAIT_S, STILL_S = 3.0, 12.0     # when the bar says it is waiting, and that it still is
SEEK_SLACK_MS = 1500    # a reported place this near to the one asked for is that place

# what a command changes in the playing song's state
FIELD_OF = {"toggle": "paused", "play": "paused", "pause": "paused", "seek": "position", "volume": "volume",
            "shuffle": "shuffle", "repeat": "repeat_mode"}
SONG_COMMANDS = ("play_context", "next", "prev", "skip_to")


def same_song(a: dict, b: dict) -> bool:
    """The song asked for: by its address, or the copy of it Spotify plays
    instead (another release: the same name and first artist)."""
    if not a or not b:
        return False
    if a.get("uri") and a.get("uri") == b.get("uri"):
        return True

    def key(t):
        first = (t.get("artists") or [None])[0]
        return (t.get("name") or "").casefold(), ((first.get("name") if isinstance(first, dict) else first) or "").casefold()
    return bool(a.get("name")) and key(a) == key(b) and abs((a.get("duration") or 0) - (b.get("duration") or 0)) < 3000


class Shown:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.held = {}          # field: (value, what it was before, held until)
        self.song = None        # the song asked for, as it is shown (a "now" dict)
        self.song_at = 0.0
        self.passed = set()     # the songs left behind on the way to it: a report naming one is late
        self.before = None      # what was shown when it was asked for: back when it is refused
        self.asked = None       # (command, argument) that is to bring it: a refusal of another one is not about it
        self.with_song = {}     # a switch set together with a song: {field: what it was}
        self.seek_in = None     # the song a held place belongs to

    # ---------- asking ----------

    def hold(self, field: str, value, before, uri: str = None, with_song: bool = False,
             for_s: float = HOLD_S) -> None:
        """A switch, the volume or the place in the song (uri) was set.
        with_song: by the command that chose a song, so it goes back with it."""
        old = self.held.get(field)
        if with_song:
            self.with_song[field] = old[1] if old else before
        if field == "position":
            self.seek_in = uri
        self.held[field] = (value, old[1] if old else before, self.clock() + for_s)

    def expect(self, song: dict, was: dict) -> None:
        """A song was chosen, or skipped to; was: the one shown until now."""
        if self.song is None:
            self.before = dict(was) if was else None
            self.passed = set()
        for t in (was, self.song):
            if t and t.get("uri") and t["uri"] != song.get("uri"):
                self.passed.add(t["uri"])
        self.passed.discard(song.get("uri"))
        self.song, self.song_at = song, self.clock()
        self.held.pop("position", None)
        self.held.pop("paused", None)

    # ---------- the reports ----------

    def lay_over(self, state: dict) -> dict:
        """The state to show for this report (the same dict, corrected)."""
        now = state.get("now")
        t = self.clock()
        if self.song is not None:
            if now and same_song(now, self.song):
                self.song = self.before = None          # it plays
                self.passed, self.with_song = set(), {}
            elif t - self.song_at > SONG_S:
                self.song, self.with_song = None, {}    # the window says so (overdue)
            elif not now or not now.get("uri") or now["uri"] in self.passed:
                state["now"] = now = {**self.song, **{k: now[k] for k in ("device_name", "device_id", "local", "volume",
                                                                                     "shuffle", "repeat_mode")
                                                      if now and now.get(k) is not None}}
                self.stand_at(state, 0, t)
            else:                                       # another song altogether: that is what plays
                self.song = self.before = None
                self.passed, self.with_song = set(), {}
        if not now:
            return state
        for field in list(self.held):
            value, _before, until = self.held[field]
            if field == "position" and self.seek_in and now.get("uri") != self.seek_in:
                del self.held[field]                    # that song is over
            elif field == "position":
                there = self.place_of(state, now, t)
                target = value[0] + (0 if now.get("paused") else (t - value[1]) * 1000)
                if t > until or abs(there - target) <= SEEK_SLACK_MS:
                    del self.held[field]
                else:
                    self.stand_at(state, target, t)
            elif t > until or now.get(field) == value or \
                    field == "paused" and now.get("resting") and ((state.get("trouble") or {}).get("since") or 0) > until - SONG_S:
                del self.held[field]
                self.with_song.pop(field, None)         # settled: a later refusal is not about it
            else:
                if field == "paused":
                    self.stand_at(state, self.place_of(state, now, t), t)
                now[field] = value
        return state

    @staticmethod
    def place_of(state: dict, now: dict, t: float) -> float:
        """Where in the song a report means at this moment."""
        at = now.get("position") or 0
        if now.get("paused") or now.get("resting"):      # (resting: asked for, not sounding yet)
            return at
        age = (state.get("state_age") or 0) if now.get("local") else t - (now.get("fetched_at") or t)
        return at + max(0.0, age) * 1000

    @staticmethod
    def stand_at(state: dict, ms: float, t: float) -> None:
        state["now"]["position"] = max(0, ms)
        state["now"]["fetched_at"] = t
        state["state_age"] = 0

    # ---------- what became of it ----------

    def about_another(self, command: str, arg) -> bool:
        """The refusal of a song that was chosen before the one expected now."""
        return self.song is not None and command in SONG_COMMANDS and self.asked not in (None, (command, arg))

    def refused(self, command: str, state: dict) -> bool:
        """The command did not work: what it changed goes back. True when the
        song shown changed with it."""
        now = (state or {}).get("now")
        if command in SONG_COMMANDS:
            tied, self.with_song = self.with_song, {}
            for field, was in tied.items():
                self.held.pop(field, None)
                for t in (now, self.before):
                    if t and field in t:
                        t[field] = was
            if self.song is None:
                return False
            before, self.song, self.before, self.passed = self.before, None, None, set()
            if state is not None:
                state["now"] = before
                if before:
                    state["state_age"] = 0
                    state["now"]["fetched_at"] = self.clock()
            return True
        field = FIELD_OF.get(command)
        held = self.held.pop(field, None)
        if held is not None and now:
            before = held[1]
            if field == "position":
                self.stand_at(state, before, self.clock())
            else:
                now[field] = before
        return False

    def waiting(self) -> str:
        """What the bar says in the artists' place while a chosen song is on
        its way ("": nothing yet to say)."""
        if self.song is None:
            return ""
        t = self.clock() - self.song_at
        return "" if t < WAIT_S else "waiting for Spotify..." if t < STILL_S else "still waiting for Spotify..."

    def overdue(self) -> bool:
        """The chosen song never started."""
        return self.song is not None and self.clock() - self.song_at > SONG_S

    def expecting(self) -> bool:
        return self.song is not None

    def forget(self) -> None:
        self.held, self.song, self.before, self.passed = {}, None, None, set()
        self.asked, self.with_song, self.seek_in = None, {}, None
