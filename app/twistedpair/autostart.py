"""Start with Windows (a setting, off until the user turns it on).

A shortcut in the user's Startup folder runs the daemon windowless at login
(`pythonw -m twistedpair daemon` from app\\), the same way the Start menu
entry runs `open` (tools/install_shortcut.ps1). Windows lists it in Task
Manager's Startup apps, where it can be switched off as well.

The shortcut is the truth: only a choice the user makes (setup's question,
the tray menu, the Settings page) creates or removes it. When the daemon
starts it reads whether the shortcut is there and takes that as the setting;
a shortcut the user deleted is never put back.
"""

import logging
import os
import subprocess
from pathlib import Path

from .launch import ROOT

log = logging.getLogger(__name__)

NAME = "TwistedPair.lnk"


def startup_folder() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def enabled(folder: Path = None) -> bool:
    return ((folder or startup_folder()) / NAME).exists()


def set_enabled(on: bool, folder: Path = None) -> None:
    lnk = (folder or startup_folder()) / NAME
    if not on:
        lnk.unlink(missing_ok=True)
        log.info("start with Windows: off")
        return
    lnk.parent.mkdir(parents=True, exist_ok=True)

    def ps(s) -> str:                       # a PowerShell single-quoted string
        return "'" + str(s).replace("'", "''") + "'"

    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({ps(lnk)}); "
              f"$s.TargetPath = {ps(ROOT / '.venv' / 'Scripts' / 'pythonw.exe')}; "
              f"$s.Arguments = '-m twistedpair daemon'; "
              f"$s.WorkingDirectory = {ps(ROOT / 'app')}; "
              f"$s.IconLocation = {ps(str(ROOT / 'app' / 'twistedpair' / 'assets' / 'icon.ico') + ',0')}; "
              f"$s.Description = 'TwistedPair background player'; $s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    if r.returncode or not lnk.exists():
        raise OSError(f"could not create the startup shortcut: {r.stderr.strip()[:200]}")
    log.info("start with Windows: on (%s)", lnk)


def sync(folder: Path = None) -> bool:
    """Whether the daemon starts at login, read from the Startup folder (the
    daemon calls this at start and takes the answer as the setting). Never
    creates a shortcut."""
    return enabled(folder)
