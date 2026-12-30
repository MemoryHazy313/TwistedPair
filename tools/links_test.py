"""Offline test of links, start with Windows, the shell profile and
the restart guard.

Nothing here touches the running daemon, the user's Startup folder or the
real shell profile: the startup shortcut is made in a temporary folder, the
profile is a temporary copy. The clipboard check replaces the clipboard's
text, so it runs only with --clipboard (and puts the old text back).
Usage: .venv\\Scripts\\python tools\\links_test.py [--clipboard]
"""

import json
import subprocess
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="links_test_"))
config.SHELL_PROFILE_DIR = TMP / "profile"
config.RECENT_FILE = TMP / "recent.json"
config.LAST_SONG_FILE = TMP / "last-song.json"
config.PLAYS_DB = TMP / "plays.sqlite"
from twistedpair import autostart, daemon as dmod, links, shell  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:62} {detail}")


ID = "6MH3CAXp8AN8ELrbex18dM"
# ---------- reading links ----------
for text, want in [
    (f"https://open.spotify.com/album/{ID}", ("album", ID)),
    (f"https://open.spotify.com/track/{ID}?si=abc123def", ("track", ID)),
    (f"https://open.spotify.com/intl-de/artist/{ID}", ("artist", ID)),
    (f"open.spotify.com/playlist/{ID}", ("playlist", ID)),
    (f"  <https://open.spotify.com/track/{ID}>  ", ("track", ID)),
    (f"spotify:track:{ID}", ("track", ID)),
    (f"https://open.spotify.com/show/{ID}", ("show", ID)),    # podcasts: since 2026-12-30
    (f"https://evil.example/open.spotify.com/track/{ID}", None),
    (f"https://open.spotify.com.evil.example/track/{ID}", None),
    ("spotify:track:short", None),
    ("hello world", None),
]:
    check(f"read {text.strip()[:54]!r}", links.parse(text) == want, str(links.parse(text)))
check("short links are recognised", links.is_short("https://spotify.link/AbC123xyZ")
      and not links.is_short("https://spotify.link.evil.example/AbC123") and not links.is_short("spotify.link/"))
check("share link from a URI", links.share_link(f"spotify:album:{ID}") == f"https://open.spotify.com/album/{ID}")
check("no share link for Liked Songs or a local file", links.share_link("spotify:user:me:collection") is None
      and links.share_link("spotify:local:a:b:c:1") is None)
check("a short link's landing page is read for the real link",
      links.find_open_link(f'<a href="https://open.spotify.com/track/{ID}?si=x">') == f"https://open.spotify.com/track/{ID}")

# ---------- clipboard (opt-in) ----------
if "--clipboard" in sys.argv:
    before = links.read_text()
    ok = links.copy_text(f"https://open.spotify.com/album/{ID}") and links.read_text() == f"https://open.spotify.com/album/{ID}"
    if before is not None:
        links.copy_text(before)
    check("the link reaches the clipboard (old text put back)", ok)
else:
    print("SKIP  clipboard (run with --clipboard; it borrows the clipboard for a moment)")

# ---------- start with Windows, in a temporary folder ----------
folder = TMP / "Startup"
autostart.set_enabled(True, folder)
lnk = folder / autostart.NAME
read = subprocess.run(["powershell", "-NoProfile", "-Command",
                       f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); "
                       f"$s.TargetPath; $s.Arguments; $s.WorkingDirectory"], capture_output=True, text=True).stdout.split("\n")
check("the startup shortcut runs the daemon windowless", lnk.exists() and read[0].strip().endswith("pythonw.exe")
      and read[1].strip() == "-m twistedpair daemon" and read[2].strip().endswith("app"), f"{read[:3]}")
check("sync reports the shortcut as on and leaves it alone", autostart.sync(folder) is True and lnk.exists())
lnk.unlink()                                    # the user deletes it in the Startup folder
check("a shortcut the user deleted stays deleted (sync reports off)", autostart.sync(folder) is False
      and not lnk.exists())
autostart.set_enabled(True, folder)
autostart.set_enabled(False, folder)
check("switched off: the shortcut is gone", not lnk.exists() and autostart.sync(folder) is False)

# ---------- the shell profile ----------
profile = config.SHELL_PROFILE_DIR
profile.mkdir(parents=True)
(profile / "Local State").write_text(json.dumps({"brave": {"stats": {"week_of_installation": "x"}}}), encoding="utf-8")
shell.prepare_profile(profile)
st = json.loads((profile / "Local State").read_text(encoding="utf-8"))
check("profile: Widevine allowed without asking", st["brave"]["widevine_opted_in"] is True)
check("profile: Brave's ping and analytics off, other settings kept",
      st["brave"]["stats"]["reporting_enabled"] is False and st["brave"]["p3a"]["enabled"] is False
      and st["brave"]["stats"]["week_of_installation"] == "x")
check("Widevine not there yet on a fresh profile", not shell.widevine_ready(profile))

# ---------- the restart guard ----------
d = dmod.Daemon({**config.DEFAULTS, "port": 5995, "tray": False})
d.page_ts = time.time() - 100                    # the page has been quiet for 100 s
d.started = d.last_restart = time.time() - 120
check("no restart while a fresh profile downloads Widevine", not d.restart_due())
(profile / "WidevineCdm" / "4.10.3112.0").mkdir(parents=True)
check("restart once Widevine is there", d.restart_due())
(profile / "WidevineCdm" / "4.10.3112.0").rmdir()
d.started = d.last_restart = time.time() - dmod.WIDEVINE_WAIT - 60
check("...or after the waiting time, Widevine or not", d.restart_due())

# ---------- routes ----------
headers = {"Host": "127.0.0.1:5995", KEY_HEADER: d.api_key}
st_code, _, _ = d.handle("GET", "/api/resolve", {"url": "https://evil.example/x"}, b"", headers)
check("resolve asks only spotify.link", st_code == 400)
st_code, _, _ = d.handle("GET", "/api/track/not-an-id", {}, b"", headers)
check("a malformed track id is not looked up", st_code == 404)
st_code, _, _ = d.handle("GET", f"/api/track/{ID}", {}, b"", {"Host": "127.0.0.1:5995"})
check("the routes need the key", st_code == 403)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
