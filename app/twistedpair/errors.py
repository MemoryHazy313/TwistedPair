"""What went wrong, in words for the listener.

Spotify's own error texts ('{"error": {"status": 404, "message": "Device not
found"...') used to reach the screen. Now every error has a kind, and say()
is the one place that turns a kind into a sentence: what happened and, where
there is something to do, what. The raw text goes to the log only.

Every error reply of the daemon has the same shape (reply, of):
    {"error": words, "status": Spotify's status, "retry_after": seconds or None, "kind": one of KINDS}
status is 0 when Spotify could not be reached; a refusal of the daemon's own
(Spotify was never asked) carries the reply's own HTTP status instead.
A change to a playlist that stopped half way adds what a window needs to go
on or to take it back: "part" (the answer so far, in the shape of a whole
one), "left" (what was not done) and "unsure" (true: nobody knows yet whether
the last request arrived; the same request asked again finds out).
"""

import math
import sys
import time

KINDS = ("network", "login", "premium", "no_player", "wait", "refused", "gone", "spotify", "bad_request", "changed",
         "internal")

BROWSER_FILES = "brave.exe or chrome.exe" if sys.platform == "win32" else "Brave or Chrome"
WORDS = {
    # ---------- a request that failed: one per kind ----------
    "network": "No connection to Spotify. Check the internet connection.",
    "login": "Spotify wants you to log in again.",
    "premium": "Playing needs Spotify Premium, and this account does not have it.",
    "no_player": "Spotify could not find the player on this PC. Press play again.",
    "wait": "Spotify asks this app to wait a moment. Try again in a minute.",
    "refused": "Spotify does not allow that right now.",
    "gone": "Spotify could not find that. It may have been removed.",
    "spotify": "Spotify has a problem right now. Try again in a minute.",
    "bad_request": "The background player did not understand that. It may be older than the app: start it again.",
    "changed": "This playlist was changed elsewhere. It was read again: look once more.",
    "internal": "Something went wrong in the background player. Its log says what.",
    # ---------- the same kinds, said more exactly ----------
    "not_logged_in": "You are not logged in to Spotify.",
    "device_gone": "Spotify could not find that device. It may be switched off.",
    "unplayable": "Spotify cannot play anything in this list.",
    "nothing_playing": "Nothing is playing.",
    "not_waiting": "That song is not waiting in the queue any more. It has played, or was taken out.",
    "local_copies": "This file from your PC is in the playlist more than once. Spotify can only take out every copy of "
                    "it and lets no app put one back, so nothing was changed.",
    "too_big": "That is more than the background player takes at once.",
    "forbidden": "The background player does not know this window. Close it and open it again.",
    "unknown_route": "The background player cannot do that. It may be older than the app: start it again.",
    "no_cover": "This cover could not be fetched.",
    "no_credits": "MusicBrainz, where the credits come from, does not answer now. Try again in a minute.",
    "not_a_link": "That is not a Spotify link.",
    "dead_link": "This link does not lead to a song, album, artist or playlist.",
    "bad_minutes": "Choose between 1 minute and 24 hours.",
    "no_browser_there": f"There is no {BROWSER_FILES} at that path.",
    # ---------- the login ----------
    "login_cancelled": "You pressed Cancel on Spotify's page. Press log in to try again.",
    "login_failed": "Spotify did not finish the login. Press log in to try again.",
    "login_old_page": "That login page was out of date. Press log in to try again.",
    "login_ended": "You logged out before this login was finished. Press log in to log in again.",
    "login_offline": "No connection to Spotify, so the login did not finish. Press log in to try again.",
    "client_id": "Spotify does not know this Client ID. Compare it with the one in Spotify's dashboard.",
    "no_client_id": "There is no Client ID yet. The setup says where to find it.",
    # ---------- trouble with the player on this PC (state["trouble"]) ----------
    "account": "Spotify plays here only with Premium, and this account does not have it.",
    "playback": "Spotify could not play this song.",
    "autoplay": "The browser that plays the music kept the sound off. Press play again.",
    "auth": "Spotify did not accept the login of the player on this PC. Log in again.",
    "no_browser": "TwistedPair plays through Brave or Chrome, and neither was found. Install one of them, or choose "
                  + ("its .exe in Settings." if sys.platform == "win32" else "it in Settings."),
    "browser_failed": "The browser that plays the music did not start. Trying again by itself.",
    "not_ready": "The player on this PC lost its connection to Spotify. It comes back by itself.",
    "player_restarted": "The player had stopped answering and was started again. Press play to go on.",
    "setting_up": "The player on this PC is being set up for the first time. This can take a few minutes.",
    "not_started": "The player on this PC was not ready in time, so the music did not start. Press play again.",
}

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def when(seconds: float, now: float = None) -> str:
    """The clock time that many seconds from now, rounded up to the minute
    (never a moment too early): "14:30", "tomorrow 05:10", "Friday 14:30"."""
    now = time.time() if now is None else now
    then = time.localtime(math.ceil((now + seconds) / 60) * 60)
    today = time.localtime(now)
    clock = f"{then.tm_hour:02d}:{then.tm_min:02d}"
    noon = [time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1)) for t in (today, then)]
    days = round((noon[1] - noon[0]) / 86400)
    if days <= 0:
        return clock
    if days == 1:
        return f"tomorrow {clock}"
    if days < 7:
        return f"{DAYS[then.tm_wday]} {clock}"
    return f"{then.tm_mday} {MONTHS[then.tm_mon - 1]}, {clock}"


def say(kind: str, retry_after: float = None, now: float = None) -> str:
    """The words for a kind (or for one of its more exact forms in WORDS).
    A wait is said as a clock time, never as seconds."""
    if kind == "wait" and retry_after:
        return f"Spotify asks this app to wait until {when(retry_after, now)}."
    return WORDS.get(kind) or WORDS["internal"]


def kind_of(status, text: str = "", player: bool = False) -> str:
    """The kind behind Spotify's status and error text. player: the request
    was about playback, where a 404 usually means no active device."""
    text = (text or "").lower()
    if not status:
        return "network"
    if status == 401:
        return "login"
    if status == 403:
        return "premium" if "premium" in text else "refused"
    if status == 404:
        if "device" in text or (player and not any(w in text for w in ("context", "track", "uri", "resource"))):
            return "no_player"
        return "gone"
    if status == 429:
        return "wait"
    if status >= 500 or status < 400:       # below 400: an answer that contradicts itself (webapi.IncompleteList)
        return "spotify"
    return "refused"


def reply(kind: str, status: int, words: str = None, retry_after: float = None) -> dict:
    """An error reply. words: a key of WORDS that says it more exactly than the kind."""
    return {"error": say(words or kind, retry_after), "status": status, "retry_after": retry_after, "kind": kind}


def of(e: Exception) -> dict:
    """The error reply for an exception: webapi.WebAPIError and auth.AuthError
    carry kind, status, retry_after and words; anything else is a fault of ours."""
    kind = getattr(e, "kind", None)
    if kind not in KINDS:
        return reply("internal", 500)
    status = getattr(e, "status", None)
    out = reply(kind, 500 if status is None else status, getattr(e, "words", None), getattr(e, "retry_after", None))
    out.update({k: getattr(e, k) for k in ("part", "left", "unsure") if getattr(e, k, None)})
    return out
