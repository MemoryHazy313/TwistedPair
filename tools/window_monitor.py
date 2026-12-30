"""Records every visible top-level window that appears during a time span
(used to catch windows that flash on screen).

Usage: python tools/window_monitor.py <seconds> <out.json>
"""

import ctypes
import ctypes.wintypes as wt
import json
import sys
import time

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def image(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return "?"
    try:
        buf = ctypes.create_unicode_buffer(512)
        n = wt.DWORD(512)
        return buf.value.rsplit("\\", 1)[-1] if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else "?"
    finally:
        kernel32.CloseHandle(h)


def visible():
    out = {}

    def cb(h, _):
        if user32.IsWindowVisible(h):
            t = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, t, 256)
            c = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(h, c, 128)
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            out[h] = (t.value, c.value, pid.value)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


start = time.time()
baseline = set(visible())
seen = {}
while time.time() - start < float(sys.argv[1]):
    for h, (title, cls, pid) in visible().items():
        if h in baseline:
            continue
        t = round(time.time() - start, 2)
        if h not in seen:
            seen[h] = {"title": title, "class": cls, "exe": image(pid), "first": t, "last": t}
        else:
            seen[h]["last"] = t
            seen[h]["title"] = title or seen[h]["title"]
    time.sleep(0.02)
with open(sys.argv[2], "w") as f:
    json.dump(list(seen.values()), f, indent=1)
