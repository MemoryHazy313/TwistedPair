"""Thin Spotify Web API client on urllib: auth header, one retry on 401, waits on 429.

A request that fails raises WebAPIError with a kind (see errors.py). No
network, a timeout and a cut connection are errors like any other (status 0,
kind "network") and clear `online`; any answer sets it again."""

import http.client
import json
import logging
import math
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import errors
from .auth import AuthError, TokenStore

log = logging.getLogger(__name__)

BASE = "https://api.spotify.com/v1"
LONG_WAIT = 30      # seconds: a 429 asking longer is raised at once (seen: 70529 s on artist albums)


class WebAPIError(Exception):
    """status: Spotify's (0: it could not be reached). text, str(e): for the
    log; what the listener reads comes from errors.of(e)."""

    def __init__(self, status: int, text: str, retry_after: int = None, kind: str = None, player: bool = False,
                 words: str = None):
        super().__init__(f"Spotify API {status}: {text}")
        self.status = status
        self.text = text
        self.retry_after = retry_after      # seconds Spotify asked to wait (429)
        self.kind = kind or errors.kind_of(status, text, player)
        self.words = words                  # a key of errors.WORDS, when the kind alone says too little
        # the request may have been carried out all the same: the connection was cut before
        # the answer, or Spotify failed while it worked on it (a change is looked for, not repeated)
        self.unsure = status >= 500
        self.part, self.left = None, []     # of a change that stopped half way (errors.py)


class IncompleteList(WebAPIError):
    """Spotify sent a page with no items while its own total says there are
    more: the list must not be taken as complete (or as empty)."""


def endpoint(path: str) -> str:
    """The endpoint a path belongs to, ids left out: /artists/{id}/albums."""
    return re.sub(r"/[A-Za-z0-9]{22}(?=/|$)", "/{id}", path)


def seconds_asked(value) -> int:
    """Spotify's Retry-After in whole seconds, 1 at least (also for a date,
    which the header may hold as well, and for no header at all)."""
    try:
        return max(1, math.ceil(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 1


class WebAPI:
    def __init__(self, tokens: TokenStore):
        self.tokens = tokens
        # endpoint -> when Spotify's long 429 ends. Until then requests to it
        # fail here without asking again: background jobs kept asking every
        # few minutes through a 15-hour block (2026-11-11).
        self.blocked = {}
        self.blocked_lock = threading.Lock()
        self.online = True                  # Spotify answered last time (any answer, a refusal too)
        self.on_online = None               # called with True / False when that changes
        self.answered_at = 0.0              # when the last answer came (time.monotonic)

    def _answered(self) -> None:
        self.answered_at = time.monotonic()
        if not self.online:
            self.online = True
            log.info("Spotify answers again")
            if self.on_online is not None:
                self.on_online(True)

    def _unreachable(self, since: float, why: str) -> None:
        """A request begun at `since` got no answer. One slow request among
        others that were answered meanwhile does not mean offline."""
        if self.online and self.answered_at <= since:
            self.online = False
            log.warning("no connection to Spotify: %s", why)
            if self.on_online is not None:
                self.on_online(False)

    def blocked_for(self, path: str) -> float:
        """Seconds Spotify still refuses this path's endpoint (0: not blocked)."""
        with self.blocked_lock:
            return max(0.0, self.blocked.get(endpoint(path), 0.0) - time.time())

    def request(self, method: str, path: str, params: dict = None, body=None, background: bool = False):
        """background: a job that can wait. A 429 is raised at once with
        Spotify's Retry-After instead of retried, so the job backs off and
        the user's own requests keep the quota."""
        left = self.blocked_for(path)
        if left:
            left = max(1, round(left))
            raise WebAPIError(429, f"rate limited for {left} s (remembered)", retry_after=left)
        url = BASE + path + ("?" + urlencode(params) if params else "")
        if body is not None:
            data = json.dumps(body).encode()
        elif method in ("PUT", "POST"):
            data = b""          # so Content-Length: 0 is sent
        else:
            data = None
        player = path.startswith("/me/player")
        refused_token = None
        asked = 1
        for attempt in range(3):
            since = time.monotonic()
            try:
                token = self.tokens.force_refresh(refused_token) if refused_token else self.tokens.access_token()
            except AuthError as e:
                if e.kind != "network":
                    raise                   # not logged in, or the login has ended: not about this request
                self._unreachable(since, str(e))
                raise WebAPIError(0, str(e)) from e
            refused_token = None
            req = Request(url, data=data, method=method)
            req.add_header("Authorization", f"Bearer {token}")
            if body is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urlopen(req, timeout=15) as r:
                    raw = r.read()
            except HTTPError as e:
                self._answered()
                if e.code == 401 and attempt == 0:
                    refused_token = token
                    continue
                try:
                    text = e.read()[:300].decode(errors="replace").strip()
                except (OSError, http.client.HTTPException):
                    text = ""               # the reason got lost on the way; the status is what counts
                if e.code == 429:
                    asked = seconds_asked(e.headers.get("Retry-After"))
                    if asked > LONG_WAIT:
                        with self.blocked_lock:
                            self.blocked[endpoint(path)] = time.time() + asked
                        # the body says why: a rate limit, or (development mode since 2026-02) QUOTA_EXCEEDED
                        log.warning("Spotify blocks %s for %s s; not asking again until then%s", endpoint(path), asked,
                                    f" ({text})" if text else "")
                    if background or asked > LONG_WAIT:
                        # a long wait is not worth sitting through: say so at once
                        raise WebAPIError(429, f"rate limited for {asked} s", retry_after=asked) from e
                    wait = min(asked, 5)
                    log.warning("rate limited on %s, waiting %ss (asked %ss)", path, wait, asked)
                    time.sleep(wait)
                    continue
                failed = WebAPIError(e.code, text, player=player)
                failed.unsure = failed.unsure and method != "GET"       # a look that failed has changed nothing
                raise failed from e
            except http.client.InvalidURL:
                raise                       # a mistake of ours, not the network's
            except (OSError, http.client.HTTPException) as e:       # URLError, timeouts, resets, an answer cut short
                self._unreachable(since, f"{type(e).__name__}: {e}")
                failed = WebAPIError(0, f"{method} {endpoint(path)}: {type(e).__name__}: {e}")
                failed.unsure = method != "GET" and not isinstance(e, URLError)     # URLError: it never left this PC
                raise failed from e
            self._answered()
            # Player commands sometimes answer 200 with a non-JSON body.
            try:
                return json.loads(raw) if raw else None
            except ValueError:
                return None
        raise WebAPIError(429, "rate limited, gave up", retry_after=asked)

    def get(self, path, params=None, background: bool = False):
        return self.request("GET", path, params=params, background=background)

    def pages(self, path, params=None, limit=50, key=None, max_items=None, background: bool = False,
              strict: bool = False):
        """All items of an offset-paged list. `key` names the object holding the
        page when the list is nested (search: "tracks"). Limits differ by
        endpoint for this app: 50 for library lists, 10 for search and artist
        albums (anything above is refused with "Invalid limit")."""
        items, offset = [], 0
        while True:
            d = self.get(path, {**(params or {}), "limit": limit, "offset": offset}, background=background)
            page = d[key] if key else d
            batch = page.get("items") or []
            if strict and not batch and isinstance(page.get("total"), int) and page["total"] > offset:
                # the library's own lists: an empty page that claims items is Spotify's slip, not
                # an empty list (a search's total runs past what it lets you page through: not strict)
                raise IncompleteList(200, f"{path}: an empty page at {offset} of {page['total']}")
            items.extend(batch)
            offset += len(batch)
            if not batch or not page.get("next") or (max_items and len(items) >= max_items):
                return items[:max_items] if max_items else items

    def put(self, path, params=None, body=None):
        return self.request("PUT", path, params=params, body=body)

    def post(self, path, params=None, body=None):
        return self.request("POST", path, params=params, body=body)

    def delete(self, path, params=None, body=None):
        return self.request("DELETE", path, params=params, body=body)
