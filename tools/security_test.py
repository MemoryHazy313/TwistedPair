"""Offline checks of the security fixes: the two daemon keys and what each
opens, the player page's Content-Security-Policy, the browser setting, the
video pack checks and the quickjs check. Runs in a folder of its own (TWISTEDPAIR_HOME): the user's
settings and tokens are not touched. No Spotify calls, no network, no
windows. (Media keys: mediakeys_test.py; start with Windows: links_test.py.)

Usage: .venv\\Scripts\\python tools\\security_test.py
"""

import base64
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="twistedpair-security-"))
os.environ["TWISTEDPAIR_HOME"] = str(TMP / "home")
sys.path.insert(0, str(ROOT / "app"))
from twistedpair import config, daemon as dmod, shell  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:64} {detail}")


# ---------- the two keys ----------
assert config.APP_DIR == TMP / "home", config.APP_DIR
d = dmod.Daemon({**config.DEFAULTS, "port": 5994, "tray": False})
HOST = {"Host": "127.0.0.1:5994"}
page, api = {**HOST, KEY_HEADER: d.page_key}, {**HOST, KEY_HEADER: d.api_key}


def status(method, path, headers, body=b""):
    return d.handle(method, path, {}, body, headers)[0]


check("the two keys differ", d.page_key != d.api_key)
check("the shell is handed the page key, never the API key",
      d.page_key in d.shell.url and d.api_key not in d.shell.url)
check("page key: /token is open (not logged in here: 401)", status("GET", "/token", page) == 401)
check("page key: /bridge/config is open", status("GET", "/bridge/config", page) == 200)
check("page key: /api/state is refused", status("GET", "/api/state", page) == 403)
check("page key: /api/shutdown is refused", status("POST", "/api/shutdown", page, b"{}") == 403)
check("page key: /api/settings is refused", status("POST", "/api/settings", page, b'{"media_keys":false}') == 403)
check("page key: /api/library/liked is refused", status("GET", "/api/library/liked", page) == 403)
check("API key: /token is refused (the UI never holds Spotify tokens)", status("GET", "/token", api) == 403)
check("API key: /bridge/state is refused", status("POST", "/bridge/state", api, b"{}") == 403)
check("API key: /api/state is open", status("GET", "/api/state", api) == 200)
check("/bridge/action refuses what the page never sends",
      all(status("POST", "/bridge/action", page, json.dumps({"name": n}).encode()) == 400
          for n in ("play_context", "skip_to", "shutdown", "volume", None)))
check("...and a body that is not a JSON object (400, not a crash)",
      all(status("POST", "/bridge/action", page, b) == 400 for b in (b"[]", b'"play"', b"{not json", b"null")))
check("other routes carry no CSP", d.extra_headers("GET", "/api/state") == {})

# ---------- the player page's policy ----------
st, body, ctype = d.handle("GET", "/", {}, b"", HOST)
csp = d.extra_headers("GET", "/").get("Content-Security-Policy", "")
scripts = re.findall(rb"<script>(.*?)</script>", body, re.S)
# the browser's hash, worked out apart from the daemon's: the HTML parser turns CRLF and CR into LF
# before the script is hashed (a Windows checkout has CRLF; hashing the raw bytes blocked the whole
# script and no player came up, 2026-11-21)
want = [f"'sha256-{base64.b64encode(hashlib.sha256(js.replace(b'\r\n', b'\n').replace(b'\r', b'\n')).digest()).decode()}'"
        for js in scripts]
check("the player page stays open and carries a CSP", st == 200 and csp.startswith("default-src 'none'"))
check("...its own script allowed by hash, Spotify's SDK by host", scripts and all(w in csp for w in want)
      and "script-src " in csp and "https://sdk.scdn.co" in csp and "'unsafe-inline' https://sdk" not in csp)
check("...connections only to the daemon and Spotify", "connect-src 'self' https://*.spotify.com" in csp)
check("...the overlay's silent loop (blob:) can play", "media-src blob:" in csp)
check("...no plugins, no base or form tricks, no framing",
      all(x in csp for x in ("object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'")))
check("the page calls no /api route (its key would be refused)", b'daemon("/api/' not in body)

# ---------- the browser setting ----------
picked = None
try:
    picked = shell.find_browser(sys.executable)     # python.exe: a real program, but not a browser
except FileNotFoundError:
    pass
check("the browser setting cannot start a non-browser program", picked != sys.executable, f"{picked}")

# ---------- video packs ----------
from twistedpair.video import video_pack as vp  # noqa: E402


def make_pack(path, videos, index_override=None):
    """A pack in video_pack's format: {name: bytes} (index_override replaces the index entries)."""
    entries, blobs, n_guess = [], [], 0
    index = {"videos": [{"name": k, "offset": 0, "size": len(v)} for k, v in videos.items()]}
    raw = json.dumps(index).encode()
    first = 12 + len(raw) + 64                        # room for the real offsets' digits
    pos = first
    for k, v in videos.items():
        entries.append({"name": k, "offset": pos, "size": len(v)})
        blobs.append((pos, v))
        pos += len(v)
    raw = json.dumps({"videos": index_override or entries}).encode().ljust(first - 12)
    with open(path, "wb") as f:
        f.write(vp.MAGIC + bytes([vp.VERSION, 0, 0, 0]) + struct.pack("<I", len(raw)))
        f.write(vp.scramble(raw, 12))
        for off, v in blobs:
            f.seek(off)
            f.write(vp.scramble(v, off))


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200
packs = TMP / "packs"
packs.mkdir()
make_pack(packs / "good.sspk", {"clip": MP4, "notmp4": b"MZ\x90\x00" + b"\x00" * 200})
p = vp.Pack(str(packs / "good.sspk"))
check("a pack's MP4 video opens", p.open_video("clip") is not None)
check("a pack entry that is not an MP4 is refused", p.open_video("notmp4") is None)
make_pack(packs / "bad.sspk", {"clip": MP4}, index_override=[{"name": "clip", "offset": 10_000_000, "size": 50}])
try:
    vp.Pack(str(packs / "bad.sspk"))
    outside = False
except ValueError:
    outside = True
check("a pack whose entry lies outside the file is refused", outside)
real = Path(os.environ.get("APPDATA", "")) / "TwistedPair" / "video" / "packs" / "clips.sspk"
if real.exists():
    rp = vp.Pack(str(real))
    opened = [rp.open_video(n) for n in rp.names()]
    check("the real pack passes, every video", opened and all(opened), f"{len(opened)} videos")
    for dev in opened:
        if dev:
            dev.close()
else:
    print("SKIP  the real pack (not installed here)")

# ---------- quickjs ----------
from twistedpair.video import jsruntimes  # noqa: E402
fake = TMP / "fake" / "qjs.exe"
fake.parent.mkdir()
fake.write_bytes(b"MZ not quickjs")
check("a qjs.exe that is not the official build is not used, nor copied",
      jsruntimes.qjs_runtime_copy(str(fake)) is None and not (config.APP_DIR / "bin" / "qjs.exe").exists())
src = jsruntimes.qjs_path()
if src:
    run = jsruntimes.qjs_runtime_copy(src)
    check("the official build runs from a copy in the data folder", run == str(config.APP_DIR / "bin" / "qjs.exe"))
    check("...which carries the Low label (the original is left as it is)",
          run and jsruntimes.LOW_LABEL in jsruntimes.label_sddl(run))
    Path(run).write_bytes(b"swapped")
    check("a swapped copy is replaced by the official file again", jsruntimes.qjs_runtime_copy(src) == run
          and jsruntimes.sha256(Path(run).read_bytes()) == jsruntimes.QJS_SHA256)
    real_path = jsruntimes.qjs_path
    try:
        jsruntimes.qjs_path = lambda: str(fake)          # setup has not put the real one there yet
        first = dict(jsruntimes.js_runtimes())
        jsruntimes.qjs_path = lambda: src                # ... now it has
        soon = dict(jsruntimes.js_runtimes())
        jsruntimes._checked_at -= jsruntimes.RECHECK_AFTER + 1
        later = dict(jsruntimes.js_runtimes())
        check("without quickjs the answer is not kept for good", "quickjs" not in first and "quickjs" not in soon
              and later.get("quickjs", {}).get("path") == run, f"{first} {soon} {later}")
    finally:
        jsruntimes.qjs_path = real_path
else:
    print("SKIP  the official qjs.exe (not downloaded here; setup does it)")
check("deno and node stay allowed (yt-dlp sandboxes both)", {"deno", "node"} <= set(jsruntimes.js_runtimes()))

shutil.rmtree(TMP, ignore_errors=True)
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
