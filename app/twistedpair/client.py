"""Client for the daemon's local API, shared by the CLI and the UI.

Every request carries the session key the daemon writes, DPAPI-encrypted, to
config.API_KEY_FILE when it starts. A 403 means the daemon restarted with a
new key; the key is re-read once and the request retried.

Errors read as words for the listener (str(e)); what is behind them is in
their fields.
"""

import http.client
import json

from . import config, errors, secretstore

KEY_HEADER = "X-TwistedPair-Key"

_key = None


class DaemonDown(Exception):
    """The daemon gave no answer. detail: the technical text, for the log."""
    refused = False             # True: nothing listens (the daemon is not running); False: it did not answer in time

    def __init__(self, words: str = "the background player does not answer", detail: str = "", refused: bool = False):
        super().__init__(words)
        self.detail = detail or words
        if refused:
            self.refused = True


class DaemonError(Exception):
    """The daemon answered with an error. status: Spotify's, 0 when Spotify
    could not be reached, else the daemon's own; retry_after: seconds, or
    None; kind: one of errors.KINDS. Of a change that stopped half way: part,
    left and unsure (see errors.py)."""

    def __init__(self, words: str = "", status: int = None, retry_after: float = None, kind: str = "internal",
                 part: dict = None, left: list = None, unsure: bool = False):
        super().__init__(words or errors.say(kind, retry_after))
        self.status, self.retry_after, self.kind = status, retry_after, kind
        self.part, self.left, self.unsure = part, left or [], unsure


def _read_key() -> str:
    try:
        return secretstore.load_json(config.API_KEY_FILE)["key"]
    except (OSError, ValueError, KeyError):
        return ""


def call(port: int, method: str, path: str, body=None, timeout=5):
    raw = _request(port, method, path, body, timeout)
    return json.loads(raw) if raw else None


def get_bytes(port: int, path: str, timeout=10) -> bytes:
    """A GET whose answer is not JSON (an album cover)."""
    return _request(port, "GET", path, None, timeout)


def _error(status: int, raw: bytes) -> DaemonError:
    """An error reply as an exception. A daemon from before the replies
    carried a kind sends only words, some of them Spotify's raw text: the
    kind is then read from the status, and raw text is not shown."""
    try:
        r = json.loads(raw)
    except ValueError:
        r = None
    r = r if isinstance(r, dict) else {}
    words, kind = r.get("error"), r.get("kind")
    if kind in errors.KINDS:
        return DaemonError(words, r.get("status"), r.get("retry_after"), kind, r.get("part"), r.get("left"),
                           bool(r.get("unsure")))
    behind = r.get("status") if isinstance(r.get("status"), int) else status
    kind = {400: "bad_request", 401: "login", 500: "internal"}.get(status, errors.kind_of(behind, str(words or "")))
    raw_text = not isinstance(words, str) or "Spotify API" in words or "Error" in words
    return DaemonError(errors.say(kind) if raw_text else words, behind, None, kind)


def _request(port: int, method: str, path: str, body, timeout) -> bytes:
    """One request to the daemon on this PC, plain HTTP. (urllib's urlopen was
    used before; its first call loads the whole Windows certificate store for
    HTTPS, about 50 ms of the app's start, for requests that never leave the PC.)"""
    global _key
    data = json.dumps(body).encode() if body is not None else None
    for attempt in (0, 1):
        if _key is None or attempt == 1:
            _key = _read_key()
        headers = {KEY_HEADER: _key}
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            status, raw = r.status, r.read()
        except (OSError, http.client.HTTPException) as e:      # refused, reset, timed out
            detail, refused = f"{type(e).__name__}: {e}", isinstance(e, ConnectionRefusedError)
            words = "the background player is not running" if refused else "the background player does not answer"
            raise DaemonDown(words, detail, refused) from e
        finally:
            conn.close()
        if status >= 400:
            if status == 403 and attempt == 0:
                continue                # the daemon restarted with a new key: read it again
            raise _error(status, raw)
        return raw
