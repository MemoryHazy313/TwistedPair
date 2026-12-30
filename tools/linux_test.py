"""The Linux side against the real thing: a real Brave or Chrome on the unseen
screen, a real sound server, a real window. Nobody is logged in to Spotify, and
nothing of the user's is touched (its own home folder).

Usage: .venv/bin/python tools/linux_test.py
Needs Xvfb, pactl, parec, pacat, and Brave or Chrome; a part whose tools are
missing is skipped, unless --all says that everything has to run.
"""

import json
import math
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if sys.platform == "win32":
    sys.exit("this test is for Linux")
HOME = Path(tempfile.mkdtemp(prefix="twistedpair-linux-"))
os.environ["TWISTEDPAIR_HOME"] = str(HOME / "data")
os.environ["XDG_CONFIG_HOME"] = str(HOME / "config")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
os.environ["PYTHONPATH"] = str(ROOT / "app")
from twistedpair import autostart, client, config, launch, mediakeys, secretstore, shell, tray  # noqa: E402
from twistedpair.video import process_loopback  # noqa: E402

ALL = "--all" in sys.argv
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:86} {detail if not ok else ''}", flush=True)


def skip(label):
    global failed
    failed += ALL
    print(f"{'FAIL' if ALL else 'SKIP'}  {label}", flush=True)


def wait_for(fn, seconds=20.0):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if r := fn():
                return r
        except Exception:               # noqa: BLE001  (not there yet)
            pass
        time.sleep(0.1)
    return None


# ---------- which module answers ----------
ours = str(ROOT / "app" / "twistedpair" / "linux")
check("the Linux modules take their places", all(m.__file__.startswith(ours) for m in
      (autostart, launch, mediakeys, shell, tray, process_loopback)))

# ---------- the login's file ----------
f = config.APP_DIR / "tokens.bin"
os.umask(0o002)
secretstore.save_json(f, {"refresh_token": "x"})
check("the login's file is for this user alone", stat.S_IMODE(f.stat().st_mode) == 0o600, oct(f.stat().st_mode))
check("... its folder too", stat.S_IMODE(config.APP_DIR.stat().st_mode) == 0o700, oct(config.APP_DIR.stat().st_mode))
f.chmod(0o644)
secretstore.save_json(f, {"refresh_token": "y"})
check("... and again after every save", stat.S_IMODE(f.stat().st_mode) == 0o600 and secretstore.load_json(f) == {"refresh_token": "y"})
f.write_bytes(b"\x01\x00\x00\x00something else")
try:
    secretstore.load_json(f)
    check("another program's file is not taken for a login", False)
except ValueError:
    check("another program's file is not taken for a login", True)
f.unlink()

# ---------- start at login, the menu entry ----------
autostart.set_enabled(True)
file = HOME / "config" / "autostart" / "twistedpair.desktop"
check("start at login makes the entry", file.is_file() and autostart.sync())
if shutil.which("desktop-file-validate"):
    r = subprocess.run(["desktop-file-validate", str(file)], capture_output=True, text=True)
    check("the desktop accepts it", r.returncode == 0 and "error" not in r.stdout, r.stdout + r.stderr)
else:
    skip("desktop-file-validate is not here")
autostart.set_enabled(False)
check("... and off takes it away", not file.exists() and not autostart.sync())
check("odd folder names are quoted", autostart.quoted('/a b/$x "y"/100%') == '"/a b/\\\\$x \\\\"y\\\\"/100%%"', autostart.quoted('/a b/$x "y"/100%'))

# ---------- keys ----------
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from twistedpair.gui import keys  # noqa: E402
press = QKeyEvent(QEvent.Type.KeyPress, Qt.Key(ord("Z")), Qt.KeyboardModifier.NoModifier, 0x11 + 8, 0, 0, "z")
check("keys go by their place (the French z sits on the American w)", keys.key_name(press) == "w", keys.key_name(press))

# ---------- the browser ----------
try:
    exe = shell.find_browser()
except FileNotFoundError:
    exe = None
check("no other program is started as the browser", shell.find_browser("/bin/sh") != "/bin/sh" if exe else True)
if exe is None or not shutil.which("Xvfb"):
    skip("no Brave or Chrome, or no Xvfb: the player was not tried")
else:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config.save({**config.DEFAULTS, "port": port, "tray": False})
    config.APP_DIR.chmod(0o755)         # as an older or careless start may have left it
    daemon = subprocess.Popen(launch.command("daemon"), env=launch.child_env(), start_new_session=True)
    try:
        call = lambda path: client.call(port, "GET", path, None, timeout=5)     # noqa: E731
        up = wait_for(lambda: call("/api/state"), 30)
        check("the player answers", bool(up))
        st = wait_for(lambda: (x := call("/api/state")) and x["shell_alive"] and x["shell_pid"] and x, 30)
        check(f"the browser runs ({Path(exe).name})", bool(st), up)
        st = wait_for(lambda: (x := call("/api/state")) and x["page_age"] is not None and x["page_age"] < 3 and x, 60)
        check("its page is loaded and reports", bool(st), call("/api/state") if up else None)
        said = "\n".join(str(x) for x in (call("/api/log") or {}).get("log", [])) if up else ""
        check("Spotify's player code is there", bool(wait_for(lambda: "SDK loaded" in json.dumps(call("/api/log")), 40)), said[-300:])
        again = [call("/api/state")["shell_pid"] for _ in range(1)] if st else []
        said = [p.name for p in Path("/proc").iterdir() if p.name.isdigit() and "key=" in " ".join(shell.command_line(int(p.name)))]
        check("its key is on no command line (every user of the computer can read those)", st and not said, said)
        open_ = [p.name for p in config.APP_DIR.iterdir() if p.name not in ("config.json", "config.lock", "config.json.bak")
                 and p.stat().st_mode & 0o077]
        check("nothing it writes can be read by others", stat.S_IMODE(config.APP_DIR.stat().st_mode) == 0o700 and not open_, open_)
        time.sleep(4)
        check("it stays up", st and call("/api/state")["shell_pid"] == again[0])
        where = Path(f"/proc/{st['shell_pid']}/environ").read_bytes().split(b"\0") if st else []
        display = next((x.split(b"=", 1)[1].decode() for x in where if x.startswith(b"DISPLAY=")), "")
        check("on a screen of its own", display and display != os.environ.get("DISPLAY"), display)
        if shutil.which("xdpyinfo") and display:
            bare = {k: v for k, v in os.environ.items() if k != "XAUTHORITY"}
            out = subprocess.run(["xdpyinfo", "-display", display], env={**bare, "HOME": "/nonexistent"}, capture_output=True)
            key = subprocess.run(["xdpyinfo", "-display", display], env={**bare, "XAUTHORITY": str(config.APP_DIR / "xvfb.auth")},
                                 capture_output=True)
            check("which nobody else can look at", out.returncode != 0 and key.returncode == 0, (out.returncode, key.returncode))
        else:
            skip("no xdpyinfo: who can reach the screen was not tried")
        pid = st["shell_pid"] if st else 0
        family = process_loopback.tree(pid) if pid else set()
        subprocess.run(launch.command("stop"), env=launch.child_env(), capture_output=True, timeout=30)
        check("stop ends it", wait_for(lambda: daemon.poll() is not None, 40) is not None)
        left = [p for p in family if shell.alive(p)]
        wait_for(lambda: not [p for p in family if shell.alive(p)], 10)
        left = [p for p in family if shell.alive(p)]
        xvfb = [p.name for p in Path("/proc").iterdir() if p.name.isdigit()
                and str(config.APP_DIR / "xvfb.auth") in " ".join(shell.command_line(int(p.name)))]
        check("... with the browser and the screen", not left and not xvfb, (left, xvfb))
    finally:
        if daemon.poll() is None:
            os.killpg(daemon.pid, signal.SIGKILL)

    # a player that was killed leaves its browser behind: the next one clears it away
    s = shell.Shell("about:blank", config.APP_DIR / "other-profile", "x")
    s.start()
    old = wait_for(lambda: shell.profile_owner_pid(s.profile_dir), 20)
    t = shell.Shell("about:blank", config.APP_DIR / "other-profile", "x")
    t.start()
    new = wait_for(lambda: (p := shell.profile_owner_pid(t.profile_dir)) != old and p, 20)
    check("a browser left behind is closed before the next starts", old and new and not shell.alive(old), (old, new))
    t.stop()
    s.screen.stop()

# ---------- the sound ----------
if not all(shutil.which(x) for x in ("pactl", "parec", "pacat")) or subprocess.run(["pactl", "info"], capture_output=True).returncode:
    skip("no sound server: the visuals' ears were not tried")
else:
    import array

    def tone(hz, seconds=20):
        rate = 48000
        return b"".join(struct.pack("<ff", v, v) for v in (0.5 * math.sin(2 * math.pi * hz * i / rate) for i in range(rate * seconds)))

    def play(hz):
        """pacat as a child of a shell, as the browser's sound comes from a child of the browser."""
        p = subprocess.Popen(["sh", "-c", "pacat --format=float32le --rate=48000 --channels=2 --raw; true"], stdin=subprocess.PIPE,
                             start_new_session=True)
        threading.Thread(target=lambda d=tone(hz): p.stdin.write(d), daemon=True).start()
        return p

    def strength(data, hz):
        x = array.array("f", data)[::2]
        n = len(x)
        re, im = (sum(v * g(2 * math.pi * hz * i / 48000) for i, v in enumerate(x)) for g in (math.cos, math.sin))
        return 2 * math.hypot(re, im) / max(1, n)

    one, two = play(440), play(1000)
    opened = process_loopback.open_process_loopback(one.pid)
    check("the capture opens", opened is not None and opened[2:4] == (48000, 2))
    stream = opened[1]
    got = wait_for(lambda: stream.get_read_available() > 9600, 15)
    data = stream.read(9600)
    data = stream.read(9600)
    a, b = strength(data, 440), strength(data, 1000)
    check("it hears the player and nothing else", got and a > 0.3 and b < 0.02, f"player {a:.3f}, other {b:.3f}")
    check("the visuals' ear can use it", len(data) == 9600 * 8)
    os.killpg(one.pid, signal.SIGKILL)
    wait_for(lambda: stream.get_read_available() == 0 or stream.read(4800) == b"\0" * 38400, 5)
    check("the player ends: silence, no fault", stream.read(480) == b"\0" * 3840)
    stream.stop_stream()
    os.killpg(two.pid, signal.SIGKILL)
    check("closed, no reader is left", wait_for(lambda: stream.proc.poll() is not None, 5) is not None)

# ---------- the window ----------
if not os.environ.get("DISPLAY"):
    skip("no screen: the window was not tried (run under xvfb-run)")
else:
    config.save({**config.DEFAULTS, "port": 1, "show_hints": True})     # nobody answers on port 1, and none is started there
    env = launch.child_env()
    code = ("import sys; from twistedpair.gui import client, main; client.DaemonClient.ensure_daemon = lambda self: None; "
            "client.start_daemon = lambda *a: None; sys.exit(main.main(['twistedpair']))")
    first = subprocess.Popen([sys.executable, "-c", code], env=env)
    log = config.APP_DIR / "gui.log"
    shown = wait_for(lambda: "window shown" in log.read_text(), 40)
    check("the window opens", bool(shown), log.read_text()[-600:] if log.exists() else "no log")
    t0 = time.monotonic()
    second = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
    check("a second start brings it forward and ends", second.returncode == 0 and first.poll() is None and time.monotonic() - t0 < 15,
          second.stderr[-300:])
    first.terminate()
    first.wait(20)
    text = log.read_text()
    check("no fault in its log", "unhandled" not in text and "Traceback" not in text, text[-900:])

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
shutil.rmtree(HOME, ignore_errors=True)
os._exit(1 if failed else 0)
