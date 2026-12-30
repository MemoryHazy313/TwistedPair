"""`twistedpair tray` on Linux: the icon beside the clock with its menu. It ends
with the background player."""

import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import client, config, launch

LOOK_MS = 2000
LOST = 5                # looks without an answer until the player counts as gone


def main() -> int:
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("TwistedPair")
    port, state, lost = int(config.load()["port"]), {}, [0]

    def call(method, path, body=None):
        return client.call(port, method, path, body, timeout=5)

    def tell(name) -> None:
        try:
            call("POST", "/api/cmd", {"name": name})
        except (client.DaemonError, client.DaemonDown):
            pass
        look()

    def quit_player() -> None:
        try:
            call("POST", "/api/shutdown")
        except (client.DaemonError, client.DaemonDown):
            pass
        app.quit()

    menu = QMenu()
    menu.addAction("Open TwistedPair", launch.open_ui)
    menu.addSeparator()
    toggle = menu.addAction("Play", lambda: tell("toggle"))
    menu.addAction("Next track", lambda: tell("next"))
    menu.addAction("Previous track", lambda: tell("prev"))
    menu.addSeparator()
    menu.addAction("Quit (stop music)", quit_player)
    icon = QSystemTrayIcon(QIcon(str(launch.ICON_FILE)))
    icon.setToolTip("TwistedPair")
    icon.setContextMenu(menu)
    icon.activated.connect(lambda why: launch.open_ui() if why == QSystemTrayIcon.ActivationReason.Trigger else None)

    def look() -> None:
        try:
            state.clear()
            state.update(call("GET", "/api/state"))
            lost[0] = 0
        except (client.DaemonError, client.DaemonDown):
            lost[0] += 1
            if lost[0] >= LOST:
                app.quit()
            return
        if state.get("quitting"):
            app.quit()
        now = state.get("now") or {}
        toggle.setText("Pause" if now.get("uri") and not now.get("paused") else "Play")
        names = [a.get("name") if isinstance(a, dict) else str(a) for a in now.get("artists") or []]
        icon.setToolTip(f"{now['name']} - {', '.join(names)}{' (paused)' if now.get('paused') else ''}"
                        if now.get("name") else "TwistedPair")
        if QSystemTrayIcon.isSystemTrayAvailable() and not icon.isVisible():       # it may come later than we do
            icon.show()

    timer = QTimer()
    timer.timeout.connect(look)
    timer.start(LOOK_MS)
    look()
    return app.exec()
