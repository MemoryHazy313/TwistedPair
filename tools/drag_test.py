"""Checks launch.drag_window: opens a throwaway Windows Terminal window (focus
mode, like the UI's), presses the mouse on its top row, starts drag_window the
way the title row does, moves the cursor 300 x 150 px in 300 ms, lets go, and
logs where the window is every 10 ms. Passes when the window ends exactly
where the cursor took it and never trailed the cursor by more than a few
frames. Moves the real cursor for about a second and briefly focuses the
throwaway window; the cursor is put back afterwards. Never touches the user's
own TwistedPair window.

Usage: .venv\\Scripts\\python tools\\drag_test.py
"""

import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
user32 = ctypes.windll.user32
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))       # physical pixels, like the drag thread

from twistedpair import launch  # noqa: E402
from twistedpair.shell import find_windows  # noqa: E402

TITLE = "TwistedPair drag test"
MOVE = (300, 150)
STEPS, STEP_S = 30, 0.01
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
INPUT_MOUSE = 0
WM_CLOSE = 0x0010


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 8)]


def button(flag) -> None:
    inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=flag))
    if not user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)):
        raise SystemExit("SendInput failed")


def rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top


def cursor():
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def main() -> int:
    if find_windows(TITLE):
        print("a drag test window is already open; close it first")
        return 1
    home = cursor()
    subprocess.Popen(["wt", "-w", "new", "--focus", "--pos", "200,200", "--size", "60,15", "--title", TITLE,
                      "cmd", "/c", "timeout", "/t", "40"], env=launch.child_env())
    hwnd = None
    for _ in range(100):
        time.sleep(0.1)
        hwnd = next(iter(find_windows(TITLE)), None)
        if hwnd:
            break
    if not hwnd:
        print("the test window did not open")
        return 1
    time.sleep(1.5)                                 # let it settle at its place
    start = rect(hwnd)
    press = (start[0] + 150, start[1] + 8)
    user32.SetCursorPos(*press)
    time.sleep(0.1)
    button(MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.03)                                # about the UI's own delay before its thread starts
    threading.Thread(target=launch.drag_window, args=(hwnd,), daemon=True).start()
    log = []                                        # (t, cursor, window)
    t0 = time.perf_counter()
    for i in range(1, STEPS + 1):
        user32.SetCursorPos(press[0] + MOVE[0] * i // STEPS, press[1] + MOVE[1] * i // STEPS)
        time.sleep(STEP_S)
        log.append((time.perf_counter() - t0, cursor(), rect(hwnd)))
    end_move = time.perf_counter() - t0
    for _ in range(40):
        time.sleep(STEP_S)
        log.append((time.perf_counter() - t0, cursor(), rect(hwnd)))
    button(MOUSEEVENTF_LEFTUP)
    time.sleep(0.2)
    final = rect(hwnd)
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    user32.SetCursorPos(*home)

    want = (start[0] + MOVE[0], start[1] + MOVE[1])
    behind = [(round(t * 1000), (c[0] - press[0]) - (w[0] - start[0])) for t, c, w in log]
    worst = max(behind, key=lambda x: abs(x[1]))
    settled = next((t for t, c, w in log if t > end_move and w == want), None)
    print(f"window {start} -> {final}, wanted {want}")
    print(f"farthest the window trailed the cursor: {worst[1]} px at {worst[0]} ms; "
          f"at rest {round(settled * 1000) if settled else '-'} ms after the cursor stopped (moved {round(end_move * 1000)} ms)")
    print("trace (ms: cursor dx, window dx): " + "  ".join(f"{round(t * 1000)}: {c[0] - press[0]}, {w[0] - start[0]}"
                                                            for t, c, w in log[::3]))
    ok = final == want and abs(worst[1]) <= 60
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
