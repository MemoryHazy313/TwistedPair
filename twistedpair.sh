#!/bin/sh
# TwistedPair on Linux: the window, or any command (status, play, pause, next, stop ...)
here="$(dirname "$(readlink -f "$0")")"
cd "$here/app" || exit 1       # Python looks for its modules in the current folder first
PYTHONPATH="$here/app${PYTHONPATH:+:$PYTHONPATH}" exec "$here/.venv/bin/python" -m twistedpair "$@"
