#!/bin/sh
# TwistedPair on Linux: the window, or any command (status, play, pause, next, stop ...)
here="$(dirname "$(readlink -f "$0")")"
PYTHONPATH="$here/app${PYTHONPATH:+:$PYTHONPATH}" exec "$here/.venv/bin/python" -m twistedpair "$@"
