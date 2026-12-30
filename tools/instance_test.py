"""One TwistedPair window at a time (gui/main.py): starts while the last one
is closing. Real processes, but no window and a name of its own.

Usage: .venv\\Scripts\\python tools\\instance_test.py
"""

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
NAME = f"Local\\TwistedPair.test.{os.getpid()}"
START = """
import sys, time
sys.path.insert(0, sys.argv[1])
from twistedpair.gui import main
main.INSTANCE = sys.argv[2]
mode, seconds = sys.argv[3], float(sys.argv[4])
if mode == "second":            # as main() does when it finds no window
    if main.already_running() and main.already_running(wait=8):
        print("gave up", flush=True)
        sys.exit()
elif main.already_running():
    print("gave up", flush=True)
    sys.exit()
print("opened", time.time(), flush=True)
time.sleep(seconds)
if mode != "dies":
    main.let_another_start()
print("closed", time.time(), flush=True)
"""
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:76} {detail if not ok else ''}")


def start(mode, seconds):
    return subprocess.Popen([sys.executable, "-c", START, str(ROOT / "app"), NAME, mode, str(seconds)],
                            stdout=subprocess.PIPE, text=True)


for how in ("closes", "dies"):
    old = start(how, 3.0)
    old.stdout.readline()                       # it runs
    seconds = [start("second", 12.0) for _ in range(3)]     # the icon clicked three times
    first = [p.stdout.readline().split() for p in seconds]
    end = old.communicate()[0].split()
    check(f"a window that {how}: of three starts exactly one opens", sorted(x[0] if x else "?" for x in first)
          == ["gave", "gave", "opened"], first)
    opened = next((float(x[1]) for x in first if x and x[0] == "opened"), 0.0)
    check("...not before the other is done, and soon after", 0 <= opened - float(end[1]) + 0.3 < 3, opened - float(end[1]))
    for p in seconds:
        p.kill()
        p.wait()
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
