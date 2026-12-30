"""Spotify login (Authorization Code with PKCE) and token storage.

No client secret is involved: PKCE proves the token request comes from the
same app that started the login. Tokens live in config.TOKEN_FILE.
Standard library only.
"""

import base64
import hashlib
import http.client
import json
import logging
import secrets
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import config, secretstore

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"

# Everything the client will ever need, so the user approves once.
SCOPES = " ".join([
    "streaming",
    "user-read-email",
    "user-read-private",
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-read-recently-played",
    "user-top-read",
    "user-library-read",
    "user-library-modify",
    "user-follow-read",
    "user-follow-modify",
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
])


# what Spotify's token endpoint says when the login itself is over, not just this request:
# taken back by the user or expired (invalid_grant), or the Client ID is not one it knows
LOGIN_OVER = {"invalid_grant": "login", "invalid_client": "client_id", "unauthorized_client": "client_id"}


WRITE_AGAIN_S = 5        # a login file that could not be written is written again this much later


class AuthError(Exception):
    """kind, status, retry_after and words as errors.of reads them: status is
    0 when Spotify could not be reached, code its own name for the error."""

    def __init__(self, text: str = "", status: int = None, kind: str = "spotify", code: str = "", words: str = None,
                 retry_after: int = None):
        super().__init__(text)
        self.status, self.kind, self.code, self.words, self.retry_after = status, kind, code, words, retry_after


class NotLoggedIn(AuthError):
    """Nobody is logged in, or (words "login") the login has ended."""

    def __init__(self, text: str = "not logged in", words: str = "not_logged_in"):
        super().__init__(text, status=401, kind="login", words=words)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def begin(client_id: str, redirect_uri: str):
    """Returns (authorize_url, code_verifier, state) for a new login."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = _b64url(secrets.token_bytes(12))
    params = {
        "response_type": "code",
        "client_id": client_id,
        "scope": SCOPES,
        "redirect_uri": redirect_uri,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
    }
    return AUTH_URL + "?" + urlencode(params), verifier, state


def _token_request(data: dict) -> dict:
    req = Request(TOKEN_URL, data=urlencode(data).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urlopen(req, timeout=15) as r:
            raw = r.read()
    except HTTPError as e:
        try:
            text = e.read()[:300].decode(errors="replace")
        except (OSError, http.client.HTTPException):
            text = ""
        try:
            code = str(json.loads(text).get("error") or "")
        except (ValueError, AttributeError):
            code = ""
        retry = e.headers.get("Retry-After") if e.headers else None
        raise AuthError(f"token request failed: {e.code} {text}", status=e.code, code=code,
                        kind="wait" if e.code == 429 else "spotify",
                        retry_after=int(retry) if retry and retry.isdigit() else None) from e
    except (OSError, http.client.HTTPException) as e:       # no network, a timeout, a connection cut off
        raise AuthError(f"token request: {type(e).__name__}: {e}", status=0, kind="network") from e
    try:
        tokens = json.loads(raw)
    except ValueError:
        tokens = None
    if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str) \
            or (data["grant_type"] == "authorization_code" and not tokens.get("refresh_token")):
        raise AuthError("token request: an answer without tokens", status=200)      # (not logged: it may hold some)
    return tokens


def exchange(client_id: str, code: str, verifier: str, redirect_uri: str) -> dict:
    return _token_request({
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    })


def refresh(client_id: str, refresh_token: str) -> dict:
    return _token_request({
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })


class TokenStore:
    """Holds the current tokens and refreshes the access token when needed.

    needs_login: Spotify no longer accepts the stored login (the user took it
    back on Spotify's site, or it expired). logged_in is then false although
    a refresh token is still stored, so every front end offers the login
    instead of saying "ready"; a new login (set) ends it."""

    def __init__(self, client_id: str):
        self.client_id = client_id
        self._tokens = None
        self.needs_login = None             # None, or why: "login" / "client_id" (errors.WORDS)
        # One refresh at a time. Spotify replaces the refresh token with each
        # one: two at once and the second is refused with the first's old
        # token, which reads exactly like a login that was taken back.
        self.refreshing = threading.Lock()
        self.to_delete = False              # logged out, but the file could not be deleted yet
        self.reading = False                # the login's file is there and could not be opened yet
        self.on_read = None                 # called when it could, some seconds after the start
        self.unreachable = (0.0, None)      # when a refresh last found no connection, and its error
        self.lock = threading.RLock()       # the tokens change here only, never while Spotify is asked
        self.write_timer = None             # the file could not be written (or deleted, or read): tried again
        self._read(10)

    def _read(self, tries: int) -> None:
        """The stored login. A file another program has open right now (a
        virus scanner, while Windows starts) is not a login that has ended:
        it is read again until it opens."""
        try:
            for again in range(tries):
                try:
                    if config.TOKEN_FILE.exists():
                        self._tokens = secretstore.load_json(config.TOKEN_FILE)
                    self.reading = False
                    return
                except PermissionError as e:
                    if not self._held(e):
                        raise
                    if again < tries - 1:
                        time.sleep(0.1)
            log.warning("the stored login is held by another program; read again in %s s", WRITE_AGAIN_S)
            self.reading = True
            self._later(self._read_again)
        except (OSError, ValueError) as e:  # another Windows user's file, or a broken one: log in again, not a crash
            log.error("the stored login cannot be read: %s", e)
            self.needs_login, self.reading = "login", False

    @staticmethod
    def _held(e: PermissionError) -> bool:
        """The file could not be opened, as against not decrypted (DPAPI's errors are OSErrors as well)."""
        return e.filename is not None

    def _read_again(self) -> None:
        with self.lock:
            if self._tokens is None and not self.needs_login and self.reading:      # nobody logged in or out meanwhile
                self._read(1)
        if not self.reading and self.on_read is not None:
            self.on_read()

    def _later(self, fn) -> None:
        if self.write_timer is not None:
            self.write_timer.cancel()
        self.write_timer = threading.Timer(WRITE_AGAIN_S, fn)
        self.write_timer.daemon = True
        self.write_timer.start()

    def _write(self) -> None:
        """The tokens on disk. A file that cannot be written right now (held
        by another program, the disk full) is tried again: Spotify takes each
        refresh token once, so the old file would be a login that has ended.
        The request that needed the token goes on."""
        with self.lock:
            if self.write_timer is not None:
                self.write_timer.cancel()
                self.write_timer = None
            try:
                secretstore.save_json(config.TOKEN_FILE, self._tokens)
            except OSError as e:
                log.error("the login could not be saved: %s", e)
                if self._tokens:
                    self._later(self._write_again)

    def _write_again(self) -> None:
        with self.lock:
            if self._tokens:                # not logged out meanwhile
                self._write()

    @property
    def logged_in(self) -> bool:
        tokens = self._tokens
        return bool(tokens and tokens.get("refresh_token")) and not self.needs_login

    def set(self, tokens: dict) -> None:
        """A finished login, or a refreshed access token."""
        with self.lock:
            merged = dict(self._tokens or {})
            merged.update(tokens)
            merged["expires_at"] = time.time() + int(tokens.get("expires_in", 3600))
            self._tokens = merged
            self.needs_login, self.reading = None, False
            self.to_delete = False          # (the file of a logout before this login is written over)
            self._write()

    def clear(self) -> None:
        with self.lock:
            self._tokens = None
            self.needs_login, self.reading = None, False
            if self.write_timer is not None:
                self.write_timer.cancel()
                self.write_timer = None
            self._delete()

    def _delete(self) -> None:
        """No login stays on disk after a logout: a file held by another
        program is deleted as soon as it lets go, or when the player stops."""
        with self.lock:
            if self._tokens is not None:    # logged in again meanwhile
                return
            try:
                config.TOKEN_FILE.unlink(missing_ok=True)
                config.TOKEN_FILE.with_suffix(".tmp").unlink(missing_ok=True)       # of a write that was cut off
                self.to_delete = False
            except OSError as e:
                log.error("the login file could not be deleted, it is emptied and tried again: %s", e)
                self.to_delete = True
                try:
                    secretstore.save_json(config.TOKEN_FILE, None)
                except OSError as e2:
                    log.error("... nor emptied: %s", e2)
                self._later(self._delete)

    def finish(self) -> None:
        """The player stops: what the file should be, now."""
        with self.lock:
            if self.to_delete:
                self._delete()
            elif self.write_timer is not None and self._tokens:
                self._write()

    def _tokens_now(self) -> dict:
        tokens = self._tokens
        if self.needs_login:
            raise NotLoggedIn("the login has ended", words=self.needs_login)
        if not tokens or not tokens.get("refresh_token"):
            raise NotLoggedIn()
        return tokens

    def force_refresh(self, used: str = None) -> str:
        """A new access token. used: the one Spotify just refused; when
        another request has replaced it meanwhile, that newer one is the answer."""
        since = time.monotonic()
        with self.refreshing:
            tokens = self._tokens_now()
            if self.unreachable[0] > since:
                # the one before us in line has just found no connection: waiting for the same
                # time-out again, one request after the other, held the last of 8 up for 2 minutes
                raise AuthError(str(self.unreachable[1]), status=0, kind="network")
            if used and tokens.get("access_token") != used:
                return tokens["access_token"]
            log.info("refreshing access token")
            try:
                fresh = refresh(self.client_id, tokens["refresh_token"])
            except AuthError as e:
                if e.code in LOGIN_OVER and self._tokens is tokens:
                    log.error("the login has ended: %s", e)
                    self.needs_login = LOGIN_OVER[e.code]
                    raise NotLoggedIn(str(e), words=self.needs_login) from e
                if e.kind == "network":
                    self.unreachable = (time.monotonic(), e)
                raise
            with self.lock:
                if self._tokens is tokens:  # not when a login or a logout came in between: that one stands
                    self.set(fresh)
            return self._tokens_now()["access_token"]

    def access_token(self) -> str:
        """A valid access token, refreshed if it expires within a minute."""
        tokens = self._tokens_now()
        if tokens.get("expires_at", 0) - time.time() < 60:
            return self.force_refresh(tokens.get("access_token"))
        return tokens["access_token"]
