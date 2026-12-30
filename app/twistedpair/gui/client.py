"""The daemon client for the Qt UI.

One thread long-polls GET /api/events and hands every state to the main
thread as a signal; one thread sends commands from an outbox in order (a
newer volume, seek, shuffle, repeat or play replaces an older one still
queued, so a held key never piles up); fetches run on small pools and come
back as signals too: changes on one thread of their own (in order), pictures
and lyrics on two, reads on four, so a slow search never holds up a like or
the next song's cover. The main thread never blocks on the daemon.
"""

import logging
import threading
import time
from collections import deque

import shiboken6
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .. import launch
from ..client import DaemonDown, DaemonError, call as daemon_call

log = logging.getLogger(__name__)

COALESCED = {"volume", "seek", "shuffle", "repeat", "play_context", "skip_to"}
RESTART_AFTER = 10      # seconds: a background player started by the app and still silent is started again
GIVES_UP_AFTER = 60     # seconds a started player may take (it can wait 46 s for the port of the one before it)
SWITCHES, AT_ONCE = {"/api/settings", "/api/sleep"}, {"/api/shutdown", "/api/library/refresh"}      # see post
MAX_STARTS = 2          # ...at most this many times from one window


class _Job(QRunnable):
    def __init__(self, fn, done, still=None):
        super().__init__()
        self.fn, self.done, self.still = fn, done, still

    def run(self):
        if self.still is not None and not self.still():
            return                      # nobody wants it any more (another search was typed meanwhile)
        try:
            result, error = self.fn(), None
        except Exception as e:      # the caller decides what an error means
            result, error = None, e
        try:
            self.done(result, error)
        except RuntimeError:        # the client is gone (the window closed while this was in flight)
            pass


class DaemonClient(QObject):
    state = Signal(object)          # the state dict, or None while the daemon cannot be reached
    command_failed = Signal(str, object, object)    # a command that did not work: its name, its argument, the error
    _fetched = Signal(object, object, object)       # (callback, result, error), delivered on the main thread

    def __init__(self, port: int, parent=None):
        super().__init__(parent)
        self.port = port
        self.outbox = deque()
        self.outbox_lock = threading.Lock()
        self.outbox_event = threading.Event()
        self.stopping = threading.Event()
        self.version = 0
        self.last_state = None
        self.connected_once = False
        self.daemon_started = False
        self.daemon_started_at = 0.0
        self.daemon_starts = 0
        self.trouble, self.trouble_at = "", 0.0
        self.pool = QThreadPool()           # reads: pages, searches
        self.pool.setMaxThreadCount(4)
        self.changes = QThreadPool()        # what the user changed, one after the other
        self.changes.setMaxThreadCount(1)
        self.switches = QThreadPool()       # settings and the sleep timer: in order, but behind no playlist
        self.switches.setMaxThreadCount(1)
        self.at_once = QThreadPool()        # a queued song to play now, quitting: behind nothing at all
        self.at_once.setMaxThreadCount(2)
        self.small = QThreadPool()          # covers and lyrics
        self.small.setMaxThreadCount(2)
        self._fetched.connect(self._deliver)
        self.started = False

    def start(self) -> None:
        """Start listening, after the window has connected to `state`: the
        first state comes within milliseconds, and one emitted before the
        connection was lost until the next change (up to 25 s later)."""
        if self.started:
            return
        self.started = True
        for name, target in (("probe", self.ensure_daemon), ("events", self.events_loop),
                             ("sender", self.sender_loop)):
            threading.Thread(target=target, name=name, daemon=True).start()

    def starting(self) -> str:
        """While the background player is on its way: what to say, else ""."""
        if self.last_state is not None or not self.daemon_started:
            return ""
        if time.time() - self.daemon_started_at > GIVES_UP_AFTER:
            return ""                   # it did not come: "start it" is offered again
        return "Starting the player..." if time.time() - self.daemon_started_at < 10 else "Still starting the player..."

    def ensure_daemon(self) -> None:
        """Is the background player there? A connection attempt answers in a
        fraction of a second; the first request would take about 2 s to fail
        (Windows retries a refused connection on this PC), and only then was
        the player started. Not there: start it now."""
        import socket
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.3):
                return
        except OSError:
            pass
        if not self.daemon_started and not self.connected_once:
            self.daemon_started = True
            self.daemon_started_at = time.time()
            self.daemon_starts += 1
            start_daemon()

    # ---------- state ----------

    def events_loop(self) -> None:
        """Every change of the player's state, the moment the daemon sees it.
        A daemon without the route (an old one) is polled every 2 s instead."""
        since, legacy = 0, False
        while not self.stopping.is_set():
            try:
                if legacy:
                    st = daemon_call(self.port, "GET", "/api/state", timeout=3)
                    time.sleep(2.0)
                else:
                    st = daemon_call(self.port, "GET", f"/api/events?since={since}&wait=25", timeout=40)
            except DaemonDown as e:
                self.note_trouble(f"daemon unreachable: {e}")
                self._offline()
                time.sleep(1.0)
                continue
            except DaemonError as e:
                if not legacy:
                    log.warning("events: %s; asking for the state every 2 s instead", e)
                legacy = True           # no such route
                continue
            except Exception as e:
                self.note_trouble(f"events: {type(e).__name__}: {e}")
                time.sleep(1.0)
                continue
            if not isinstance(st, dict):
                time.sleep(1.0)
                continue
            since = st.get("version") or since
            self.last_state = st
            self.connected_once = True
            self.daemon_started = False
            if self.stopping.is_set():
                return
            try:
                self.state.emit(st)
            except RuntimeError as e:       # the window is gone (torn down while this waited): nothing to tell
                log.info("events: stopped (%s)", e)
                return

    def note_trouble(self, text: str) -> None:
        """One warning per kind of trouble per minute, not one per retry."""
        now = time.time()
        if text != self.trouble or now - self.trouble_at > 60:
            self.trouble, self.trouble_at = text, now
            log.warning(text)

    def _offline(self) -> None:
        """No daemon: start one if this window never had one (and again if
        the one started does not answer within RESTART_AFTER seconds); once
        it was there, a stop was on purpose and the play key brings it back."""
        if not self.connected_once and self.daemon_starts < MAX_STARTS and (
                not self.daemon_started or time.time() - self.daemon_started_at > RESTART_AFTER):
            self.daemon_started = True
            self.daemon_started_at = time.time()
            self.daemon_starts += 1             # a player that dies at its start is not started for ever
            start_daemon()
        if self.last_state is not None:
            self.last_state = None
            self.state.emit(None)

    def start_daemon_again(self) -> None:
        self.daemon_started = True
        self.daemon_started_at = time.time()    # _offline then waits RESTART_AFTER before starting another
        start_daemon()

    # ---------- commands ----------

    def send(self, name: str, arg=None) -> None:
        with self.outbox_lock:
            if name in COALESCED:
                self.outbox = deque(c for c in self.outbox if c[0] != name)
            self.outbox.append((name, arg))
        self.outbox_event.set()

    def sender_loop(self) -> None:
        while not self.stopping.is_set():
            self.outbox_event.wait()
            with self.outbox_lock:
                if not self.outbox:
                    self.outbox_event.clear()
                    continue
                name, arg = self.outbox.popleft()
            try:
                daemon_call(self.port, "POST", "/api/cmd", {"name": name, "arg": arg}, timeout=15)
            except (DaemonDown, DaemonError) as e:
                self.command_failed.emit(name, arg, e)
            except Exception as e:
                log.warning("command %s: %s", name, e)

    # ---------- fetches ----------

    def fetch(self, path: str, callback, timeout: float = 60, still=None) -> None:
        """GET `path` off the main thread; callback(result, error) on it.
        still: asked just before the request goes out; False drops it."""
        pool = self.small if path.startswith("/api/lyrics") else self.pool
        pool.start(_Job(lambda: daemon_call(self.port, "GET", path, timeout=timeout),
                        lambda r, e: self._fetched.emit(callback, r, e), still))

    def fetch_job(self, fn, callback) -> None:
        """Any small piece of work (a cover: fetched and decoded) off the main thread."""
        self.small.start(_Job(fn, lambda r, e: self._fetched.emit(callback, r, e)))

    def post(self, path: str, body: dict, callback=None, timeout: float = 30) -> None:
        # one after the other only where the order counts; a switch, or a song to play now, does
        # not wait behind a playlist Spotify takes its time with
        pool = self.switches if path in SWITCHES else \
            self.at_once if path in AT_ONCE or body.get("op") == "play_now" else self.changes
        pool.start(_Job(
            lambda: daemon_call(self.port, "POST", path, body, timeout=timeout), lambda r, e: self._fetched.emit(callback, r, e)))

    def wait_for_changes(self, ms: int) -> None:
        """At the end: what was changed a moment ago still goes out."""
        for pool in (self.changes, self.switches, self.at_once):
            pool.waitForDone(ms)

    def _deliver(self, callback, result, error) -> None:
        if callback is None:
            return
        owner = getattr(callback, "__self__", None)
        if isinstance(owner, QObject) and not shiboken6.isValid(owner):
            return                      # the widget that asked was closed meanwhile
        try:
            callback(result, error)
        except Exception:
            log.exception("fetch callback")

    def stop(self) -> None:
        self.stopping.set()
        self.outbox_event.set()


def start_daemon() -> None:
    """The daemon, detached and windowless (as the terminal UI starts it)."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    pkg_parent = Path(__file__).resolve().parents[2]
    env = launch.child_env()
    env["PYTHONPATH"] = str(pkg_parent) + os.pathsep + env.get("PYTHONPATH", "")
    exe = Path(sys.executable).with_name("pythonw.exe")
    if not exe.exists():
        exe = Path(sys.executable)
    subprocess.Popen([str(exe), "-m", "twistedpair", "daemon"], cwd=pkg_parent, env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=sys.platform != "win32")
