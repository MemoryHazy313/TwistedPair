"""The JavaScript runtimes yt-dlp may use for YouTube's player challenges.

yt-dlp 2026.10+ needs one; without it YouTube returns no playable format at
all. The code it runs comes from YouTube's player, so the runtime must not be
able to touch this PC. yt-dlp prefers deno (run with no permissions) and node
(run with --permission: no files, no programs) when they are installed. The
fallback is quickjs-ng's qjs.exe beside this file, which has file access of
its own, so it is offered only when

  - it is exactly the official v0.18.0 build (QJS_SHA256 is the sha256 GitHub
    publishes for QJS_URL; tools/installers.ps1 downloads it at setup, and the
    repo does not carry the binary), and
  - it runs from a copy in the app's data folder (config.APP_DIR / "bin",
    always the user's own, so the label can be set wherever the app itself
    sits) carrying Windows' Low integrity label: a program started from it
    cannot write to the user's files or settings (tested: a write outside
    LocalLow is refused). The copy is checked against the hash too.

Checked once, on the first yt-dlp call (a worker thread), not at import.
"""

import ctypes
import hashlib
import logging
import os
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

QJS_URL = "https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-windows-x86_64.exe"
QJS_SHA256 = "ff03398d74ea6e6bd3a8e58058f7003225abcac229d7d57775b7aaae812a49c7"
LOW_LABEL = ";;;LW)"            # the Low mandatory label in a descriptor's SDDL: "S:(ML;;NW;;;LW)"
SE_FILE_OBJECT, LABEL_SECURITY_INFORMATION, SDDL_REVISION_1 = 1, 0x10, 1
RECHECK_AFTER = 300             # seconds before a quickjs that could not be used is checked again

if sys.platform == "win32":
    advapi32 = ctypes.WinDLL("advapi32")
    kernel32 = ctypes.WinDLL("kernel32")
    advapi32.GetNamedSecurityInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32] + [ctypes.c_void_p] * 5
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
else:                           # quickjs is the Windows fallback only
    advapi32 = kernel32 = None

_lock = threading.Lock()
_runtimes = None                # the answer, kept once quickjs is in it
_checked_at = 0.0               # when an answer without quickjs was worked out


def qjs_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "qjs.exe")
    return path if os.path.isfile(path) else None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def label_sddl(path) -> str:
    """The file's integrity label as SDDL ("" when it has none or cannot be
    read). SDDL reads the same in every Windows language; icacls's words do not."""
    sd = ctypes.c_void_p()
    if advapi32.GetNamedSecurityInfoW(str(path), SE_FILE_OBJECT, LABEL_SECURITY_INFORMATION,
                                      None, None, None, None, ctypes.byref(sd)) != 0:
        return ""
    try:
        text = ctypes.c_wchar_p()
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, SDDL_REVISION_1, LABEL_SECURITY_INFORMATION, ctypes.byref(text), None):
            return ""
        try:
            return text.value or ""
        finally:
            kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel32.LocalFree(sd)


def low_integrity(path) -> bool:
    """True when the file carries the Low integrity label, set here if missing."""
    if LOW_LABEL in label_sddl(path):
        return True
    subprocess.run(["icacls", str(path), "/setintegritylevel", "low"], capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return LOW_LABEL in label_sddl(path)


def qjs_runtime_copy(src):
    """The qjs.exe yt-dlp may run: a copy of the official `src` in the app's
    data folder, at Low integrity; None when src is not the official build
    or the copy cannot be made safe. The bytes are read once: the ones
    hashed are the ones written."""
    if not src or sys.platform != "win32":
        return None
    from .. import config
    dst = config.APP_DIR / "bin" / "qjs.exe"
    try:
        with open(src, "rb") as f:
            data = f.read()
        if sha256(data) != QJS_SHA256:
            log.warning("Video: %s is not the official quickjs-ng v0.18.0 build (sha256 differs); not used", src)
            return None
        if not dst.is_file() or sha256(dst.read_bytes()) != QJS_SHA256:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dst)
    except OSError as e:
        log.warning("Video: could not copy qjs.exe to %s: %s; not used", dst, e)
        return None
    if not low_integrity(dst):
        log.warning("Video: %s could not be given the Low integrity label; not used", dst)
        return None
    return str(dst)


def js_runtimes() -> dict:
    """yt-dlp's js_runtimes option: deno and node when installed (yt-dlp
    sandboxes both), quickjs only as qjs_runtime_copy. An answer with
    quickjs is kept; one without is worked out again after RECHECK_AFTER
    seconds (qjs.exe may have arrived, or a copy failed for a moment)."""
    global _runtimes, _checked_at
    with _lock:
        if _runtimes is None or ("quickjs" not in _runtimes and time.monotonic() - _checked_at > RECHECK_AFTER):
            rts = {"deno": {}, "node": {}}
            path = qjs_runtime_copy(qjs_path())
            if path:
                rts["quickjs"] = {"path": path}
            _runtimes, _checked_at = rts, time.monotonic()
            log.info("Video: JavaScript runtimes allowed: %s", ", ".join(rts))
        return _runtimes
