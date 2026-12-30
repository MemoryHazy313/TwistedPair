"""Start with the desktop: a .desktop file in the user's autostart folder, made
only when the user says so."""

import logging
import os
from pathlib import Path

from .launch import ROOT, child_env, command

log = logging.getLogger(__name__)

NAME = "twistedpair.desktop"


def startup_folder() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"


def quoted(text: str) -> str:
    """One argument of a .desktop file's Exec line."""
    for c in ("\\", '"', "`", "$"):
        text = text.replace(c, "\\" + c)
    return '"' + text.replace("\\", "\\\\").replace("%", "%%") + '"'


def entry(*args, hidden: bool = False) -> str:
    run = " ".join(quoted(x) for x in ["/usr/bin/env", f"PYTHONPATH={child_env()['PYTHONPATH']}", *command(*args)])
    icon = ROOT / "app" / "twistedpair" / "assets" / "icon.jpg"
    return ("[Desktop Entry]\nType=Application\nName=TwistedPair\nComment=Music player in the look of a terminal\n"
            f"Exec={run}\nPath={ROOT / 'app'}\nIcon={icon}\nTerminal=false\nCategories=AudioVideo;Audio;Player;\n"
            "StartupWMClass=twistedpair\n" + ("NoDisplay=true\n" if hidden else ""))


def enabled(folder: Path = None) -> bool:
    return ((folder or startup_folder()) / NAME).exists()


def set_enabled(on: bool, folder: Path = None) -> None:
    file = (folder or startup_folder()) / NAME
    if not on:
        file.unlink(missing_ok=True)
        log.info("start with the desktop: off")
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(entry("daemon", hidden=True), encoding="utf-8")
    log.info("start with the desktop: on (%s)", file)


def sync(folder: Path = None) -> bool:
    """Whether the player starts at login, read from the folder. Never makes the file."""
    return enabled(folder)
