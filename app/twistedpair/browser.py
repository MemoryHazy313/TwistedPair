"""What the hidden browser gets on every system: its flags and its settings (shell.py starts it)."""

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

DISABLED_FEATURES = ",".join([
    "BraveRewards", "BraveAds", "BraveSync", "BraveNews", "BraveWallet", "BraveVPN",
    "BraveTalk", "BraveAIChat", "SpeedReader",
    "MediaRouter",                # no Cast: no local device discovery (mDNS) from the shell
    # HardwareMediaKeyHandling stays on: it is also what shows the player in
    # Windows' media overlay (player.html sets the song through the Media
    # Session API). The keys themselves never reach the shell while the
    # daemon holds them as hot keys (mediakeys.py); handed back, they come here
    # and go through the daemon all the same.
])

# Settings written into the profile's Local State before each start (the
# browser is not running then, so they are read, not overwritten): Brave's
# daily usage ping, its product analytics (P3A) and Chromium's usage metrics.
PROFILE_PREFS = {("brave", "widevine_opted_in"): True,     # Widevine without asking (a fresh profile asked)
                 ("brave", "stats", "reporting_enabled"): False,
               ("brave", "p3a", "enabled"): False,
               ("user_experience_metrics", "reporting_enabled"): False}


def widevine_ready(profile_dir: Path) -> bool:
    """Widevine has been downloaded into the profile (WidevineCdm/<version>/)."""
    folder = profile_dir / "WidevineCdm"
    return folder.is_dir() and any(p.is_dir() and p.name[:1].isdigit() for p in folder.iterdir())


def prepare_profile(profile_dir: Path) -> None:
    path = profile_dir / "Local State"
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        log.warning("shell profile: Local State unreadable; telemetry settings not written")
        return
    changed = False
    for keys, value in PROFILE_PREFS.items():
        node = state
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        if node.get(keys[-1]) != value:
            node[keys[-1]] = value
            changed = True
    if changed:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
        log.info("shell profile: Widevine allowed; Brave usage ping and analytics switched off")


FLAGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-brave-extension",
    "--disable-brave-rewards-extension",
    # not --disable-brave-update: it switches off Brave's macOS updater (Sparkle) and does
    # nothing on Windows; the browser keeps updating through Brave's own updater either way
    # not --disable-background-networking: it blocks the Widevine component
    # download on a fresh profile, and the player never initializes
    "--disable-sync",
    "--disable-breakpad",
    "--disable-quic",                   # plain HTTPS over TCP: no UDP socket open
    "--disable-domain-reliability",     # no network-error reports to Google
    "--disable-gpu",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--window-size=760,640",
    f"--disable-features={DISABLED_FEATURES}",
    # Tried for memory (2026-11-12) and dropped: --renderer-process-limit=1
    # with --disable-site-isolation-trials (one renderer instead of three,
    # Widevine still fine, but the main process grew by as much and site
    # isolation is worth keeping), --in-process-gpu and an in-process
    # network service (no saving at all). The shell's ~530 MB is Brave's own
    # floor; closing the app window is the real lever.
]
