#!/bin/sh
# Setup of TwistedPair on Linux. Safe to run again. It needs no root and installs
# nothing on your system: a virtual environment in this folder, and an entry in your
# applications menu. What it finds missing on the system it names, with the command.
#   ./setup.sh             everything
#   ./setup.sh --no-video  without the video panel's extras (about 150 MB)
set -eu
cd "$(dirname "$0")"
unset NO_COLOR || true
video=1
[ "${1:-}" = "--no-video" ] && video=0

say() { printf '%s\n' "$*"; }
has() { command -v "$1" >/dev/null 2>&1; }

if [ "$(uname -m)" != "x86_64" ]; then
    say "TwistedPair needs an x86_64 PC on Linux: Spotify's player needs Widevine, which Brave and Chrome have only there."
    exit 1
fi
python=""
for p in python3.12 python3.13 python3.14 python3.11 python3; do
    if has "$p" && "$p" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))'; then python=$p; break; fi
done
if [ -z "$python" ]; then say "Python 3.11 to 3.14 is needed. Install it with your package manager, then run this again."; exit 1; fi
say "Python: $($python --version)"
if [ ! -x .venv/bin/python ]; then
    say "making the virtual environment"
    if ! "$python" -m venv .venv; then
        rm -rf .venv
        say "That did not work. On Debian and Ubuntu the package python3-venv is missing: sudo apt install python3-venv"
        exit 1
    fi
fi
say "installing the dependencies (exact versions, hash-checked)"
pip() { .venv/bin/python -m pip install --disable-pip-version-check --quiet --require-hashes --only-binary=:all: --no-deps "$@"; }
pip -r app/requirements-linux.lock
[ "$video" = 1 ] && pip -r app/requirements-video-linux.lock

menu="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$menu"
PYTHONPATH=app .venv/bin/python -c "from twistedpair import autostart; print(autostart.entry('open'), end='')" > "$menu/twistedpair.desktop"
say "TwistedPair is in your applications menu. From a terminal: ./twistedpair.sh"

# what the system itself has to bring
missing=""
need() { has "$1" || missing="$missing $2"; }
if has apt-get; then
    install="sudo apt install"; need Xvfb xvfb; need pactl pulseaudio-utils; need notify-send libnotify-bin
    ldconfig -p 2>/dev/null | grep -q libxcb-cursor.so || missing="$missing libxcb-cursor0"
elif has dnf; then
    install="sudo dnf install"; need Xvfb xorg-x11-server-Xvfb; need pactl pulseaudio-utils; need notify-send libnotify
elif has pacman; then
    install="sudo pacman -S"; need Xvfb xorg-server-xvfb; need pactl libpulse; need notify-send libnotify
elif has zypper; then
    install="sudo zypper install"; need Xvfb xorg-x11-server-Xvfb; need pactl pulseaudio-utils; need notify-send libnotify-tools
else
    install="install with your package manager:"; need Xvfb Xvfb; need pactl pactl; need notify-send notify-send
fi
if [ -n "$missing" ]; then
    say ""
    say "Still missing on your system (Xvfb keeps the player's window out of sight, pactl lets the visuals hear the music):"
    say "    $install$missing"
fi
if ! has deno && ! has node && [ "$video" = 1 ]; then
    say "For videos from YouTube one of deno or node is needed as well; your own videos play without."
fi
if ! PYTHONPATH=app .venv/bin/python -c "from twistedpair.shell import find_browser; find_browser()" 2>/dev/null; then
    say ""
    say "Brave or Google Chrome is needed: it plays the music in the background."
    say "    https://brave.com/linux/    https://www.google.com/chrome/"
    say "(Chromium does not work: it lacks Widevine. Flatpak and Snap packages are not found by themselves.)"
fi
