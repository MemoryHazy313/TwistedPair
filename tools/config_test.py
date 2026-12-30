"""The settings file under contention: several processes change different
keys at the same time (as the daemon and the UI do) and none of the changes
may be lost; a broken config.json falls back to the backup. Runs in a
folder of its own (TWISTEDPAIR_HOME): the user's settings are not touched.
No Spotify calls, no daemon."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
WORKER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from twistedpair import config
me, n = sys.argv[2], int(sys.argv[3])
for i in range(n):
    config.update(**{f"{me}_{i}": i, "shared": me})
'''

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


with tempfile.TemporaryDirectory() as home:
    env = {**os.environ, "TWISTEDPAIR_HOME": home}
    os.environ["TWISTEDPAIR_HOME"] = home
    from twistedpair import config
    assert config.APP_DIR == Path(home), config.APP_DIR
    config.save({"client_id": "", "volume": 40})
    N = 60
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, str(ROOT / "app"), name, str(N)], env=env)
             for name in ("daemon", "ui", "tray")]
    codes = [p.wait(timeout=120) for p in procs]
    check("three writers finished without an error", codes == [0, 0, 0], f"{codes}")
    data = json.loads(Path(home, "config.json").read_text(encoding="utf-8"))
    lost = [f"{name}_{i}" for name in ("daemon", "ui", "tray") for i in range(N) if f"{name}_{i}" not in data]
    check("no change was lost between the writers", not lost, f"lost {len(lost)}: {lost[:5]}")
    check("the first keys survived", data.get("volume") == 40 and "client_id" in data)
    leftovers = [p.name for p in Path(home).iterdir() if p.suffix == ".tmp"]
    check("no temp files left behind", not leftovers, f"{leftovers}")
    check("the backup copy exists", Path(home, "config.json.bak").exists())
    Path(home, "config.json").write_text("{ broken", encoding="utf-8")
    cfg = config.load()
    check("a broken config.json falls back to the backup", cfg.get("volume") == 40 and "shared" in cfg,
          f"volume {cfg.get('volume')}")
    Path(home, "config.json").unlink()
    cfg = config.load()
    check("a missing config.json falls back to the backup too", cfg.get("volume") == 40)
    config.update(theme="midnight")
    cfg = config.load()
    check("an update after the fallback keeps the old keys", cfg.get("theme") == "midnight" and cfg.get("volume") == 40)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
