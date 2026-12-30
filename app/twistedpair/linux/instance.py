"""One window at a time on Linux: the first start listens on a local socket that
only this user can reach, a second one asks it to come forward and ends."""

import fcntl
import logging
import os
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from . import config

log = logging.getLogger(__name__)
_lock = _server = None


def _name() -> str:
    import hashlib
    return f"twistedpair-{os.getuid()}-{hashlib.sha256(str(config.APP_DIR).encode()).hexdigest()[:10]}"


def already_running(wait: float = 0.0) -> bool:
    """True when another window process runs. Else this one does, from here on.
    The lock is the system's: it is free again when a process dies with it."""
    global _lock
    config.APP_DIR.mkdir(parents=True, exist_ok=True)
    f, until = open(config.APP_DIR / "window.lock", "a+b"), time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            _lock = f
            return False
        except OSError:
            if time.monotonic() >= until:
                f.close()
                return True
            time.sleep(0.05)


def bring_forward() -> bool:
    """Ask the open window to come to the front. False: nobody answers."""
    app = QCoreApplication.instance() or QCoreApplication([])      # noqa: F841  (the socket needs one)
    for _ in range(30):                         # it may still be opening
        s = QLocalSocket()
        s.connectToServer(_name())
        if s.waitForConnected(200):
            s.write(b"show")
            s.waitForBytesWritten(500)
            s.disconnectFromServer()
            return True
        time.sleep(0.1)
    return False


def listen(show) -> None:
    """From the running window: show() is called when another start asks for it."""
    global _server
    QLocalServer.removeServer(_name())          # one left by a crash; we hold the lock, so nobody is on it
    _server = QLocalServer()
    _server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def asked() -> None:
        while (s := _server.nextPendingConnection()) is not None:
            s.disconnected.connect(s.deleteLater)
            show()
    _server.newConnection.connect(asked)
    if not _server.listen(_name()):
        log.warning("a second start will not find this window: %s", _server.errorString())


def let_go() -> None:
    """The window is gone: a new start opens a new one."""
    global _lock, _server
    if _server is not None:
        _server.close()
        _server = None
    if _lock is not None:
        _lock.close()
        _lock = None
