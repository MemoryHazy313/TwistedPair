"""Command line entry point.

  python -m twistedpair [ui]              the terminal UI (starts the daemon if needed)
  python -m twistedpair open              focus the UI window, or open it where it was last time
  python -m twistedpair daemon            run the daemon in this terminal
  python -m twistedpair login [--client-id ID]
  python -m twistedpair status | play | pause | toggle | next | prev
  python -m twistedpair seek SECONDS | volume 0-100 | shuffle on|off | repeat off|context|track
  python -m twistedpair devices | transfer [DEVICE_ID] | log | stop
"""

import argparse
import sys
import time

from . import client, config, errors


def wait_for_music(port: int, asked: float) -> None:
    """The player was not ready: what became of the play, in words. (That it
    is not ready, which is why the play waits, is no failure of the play.)"""
    trouble = {}
    print("waiting for the player on this PC...")
    for _ in range(40):                     # a little longer than the player itself waits (PLAY_WAIT)
        time.sleep(0.5)
        st = call("GET", "/api/state", port)
        trouble = st.get("trouble") or {}
        if trouble.get("text") and (trouble.get("since") or 0) >= asked and (
                trouble.get("kind") != "not_ready" or trouble["text"] == errors.WORDS["not_started"]):
            sys.exit(f"error: {trouble['text']}")
        if (st.get("now") or {}).get("uri") and not st["now"].get("paused"):
            return
    if trouble.get("text"):
        sys.exit(f"error: {trouble['text']}")


def call(method: str, path: str, port: int, body=None):
    try:
        return client.call(port, method, path, body, timeout=20)
    except client.DaemonError as e:
        sys.exit(f"error: {e}")
    except client.DaemonDown:
        sys.exit("daemon is not running; start it with: python -m twistedpair daemon")


def fmt_ms(ms) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def show_status(st: dict) -> None:
    print(f"logged in: {st['logged_in']}   shell alive: {st['shell_alive']}   "
          f"player ready: {st['ready']}   page age: {st['page_age']}s")
    s = st.get("state")
    if not s:
        print("not the active device (nothing playing here)")
        return
    print(f"{'paused' if s['paused'] else 'playing'}: {s['name']} - {', '.join(s['artists'])}  [{s['album']['name']}]")
    print(f"{fmt_ms(s['position'])} / {fmt_ms(s['duration'])}   shuffle: {s['shuffle']}   "
          f"repeat: {['off', 'context', 'track'][s['repeat_mode']]}   volume: {st['volume']}")
    for n in s.get("next", []):
        print(f"  next: {n['name']} - {', '.join(n['artists'])}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="twistedpair", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("ui").add_argument("--framed", action="store_true",
                                      help="the window opened in focus mode: draw our own title row")
    sub.add_parser("open")
    sub.add_parser("gui")                       # the desktop app (PySide6)
    sub.add_parser("video")                     # the video panel, its own process
    sub.add_parser("daemon")
    if sys.platform != "win32":
        sub.add_parser("tray")                  # the icon beside the clock, its own process (the daemon starts it)
    lg = sub.add_parser("login")
    lg.add_argument("--client-id")
    for name in ("status", "play", "pause", "toggle", "next", "prev", "devices", "log"):
        sub.add_parser(name)
    sub.add_parser("stop").add_argument("--restart", action="store_true",
                                        help="a restart: the open UI windows stay and reconnect")
    sub.add_parser("seek").add_argument("seconds", type=float)
    sub.add_parser("volume").add_argument("level", type=int)
    sub.add_parser("shuffle").add_argument("state", choices=["on", "off"])
    sub.add_parser("repeat").add_argument("state", choices=["off", "context", "track"])
    sub.add_parser("transfer").add_argument("device_id", nargs="?")
    a = p.parse_args(argv)
    config.keep_private()

    cfg = config.load()
    port = int(cfg["port"])

    if sys.platform != "win32" and a.cmd in (None, "ui"):       # the terminal UI is made for Windows Terminal
        a.cmd = "open"
    if a.cmd in (None, "ui"):
        from .ui import main as ui_main
        ui_main(framed=bool(getattr(a, "framed", False)))
    elif a.cmd == "gui":
        from .gui.main import main as gui_main
        sys.exit(gui_main([sys.argv[0]]))
    elif a.cmd == "video":
        from .video.main import main as video_main
        sys.exit(video_main([sys.argv[0]]))
    elif a.cmd == "open":
        typed = sys.stdout is not None and sys.stdout.isatty()     # from a console, not the Start menu or the pin
        if typed:
            # the window detached (open_ui): typed in a console it would otherwise hold
            # that console, and closing the console would end the window unsaved
            from .launch import open_ui
            result = open_ui()
            if sys.stdout is not None:      # pythonw (Start menu entry) has no stdout
                print(result)
        else:
            # the desktop app in this very process (the Start menu entry and the taskbar
            # pin run `open`; starting a second Python for the window cost a whole start);
            # an open window is brought forward instead (gui.main's single-instance check)
            from .gui.main import main as gui_main
            sys.exit(gui_main([sys.argv[0]]))
    elif a.cmd == "tray":
        from .trayicon import main as tray_main
        sys.exit(tray_main())
    elif a.cmd == "daemon":
        from .daemon import main as daemon_main
        daemon_main()
    elif a.cmd == "login":
        if a.client_id:
            cfg["client_id"] = a.client_id
            config.save(cfg)
        data = call("GET", "/api/login", port)
        print("A browser window opened for the Spotify login. If it did not, open:")
        print(data["url"])
    elif a.cmd == "status":
        show_status(call("GET", "/api/state", port))
    elif a.cmd in ("play", "pause", "toggle", "next", "prev"):
        asked = time.time()
        said = call("POST", "/api/cmd", port, {"name": a.cmd})
        if (said or {}).get("waiting"):
            wait_for_music(port, asked)
    elif a.cmd == "seek":
        call("POST", "/api/cmd", port, {"name": "seek", "arg": int(a.seconds * 1000)})
    elif a.cmd == "volume":
        call("POST", "/api/cmd", port, {"name": "volume", "arg": a.level})
    elif a.cmd == "shuffle":
        call("POST", "/api/cmd", port, {"name": "shuffle", "arg": a.state == "on"})
    elif a.cmd == "repeat":
        call("POST", "/api/cmd", port, {"name": "repeat", "arg": a.state})
    elif a.cmd == "transfer":
        call("POST", "/api/cmd", port, {"name": "transfer", "arg": a.device_id})
    elif a.cmd == "devices":
        for d in call("GET", "/api/devices", port).get("devices", []):
            print(f"{'*' if d['is_active'] else ' '} {d['name']:30} {d['type']:12} {d['id']}")
    elif a.cmd == "log":
        for line in call("GET", "/api/log", port):
            print(line)
    elif a.cmd == "stop":
        call("POST", "/api/shutdown", port, {"restart": True} if a.restart else None)
        print("daemon stopping")


if __name__ == "__main__":
    main()
