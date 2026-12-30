"""TwistedPair (package twistedpair): a personal Spotify desktop client.

Two processes: the daemon (audio shell, login, control API) and the terminal
UI that attaches to it.
"""

__version__ = "0.0.1"

import sys

if sys.platform != "win32":             # linux/ has a counterpart for each Windows module, found first there
    from pathlib import Path
    __path__.insert(0, str(Path(__file__).parent / "linux"))
