"""Podcasts and audiobooks: the page of one, with its episodes or chapters as
rows. It is a list of songs as far as playing, sorting and filtering go; what
only songs have (the heart, playlists, the artist's page) is left out.
"""

import time

from .head import length_words
from .nowplaying import fmt_ms
from .pages import TrackListPage, artist_names, plain

SPOKEN_PAGE = 50                # as many as the player asks Spotify for at once (library.py)
WORDS = {"show": ("podcast", "episode"), "audiobook": ("audiobook", "chapter")}


def show_parts(s: dict) -> tuple:
    """A row in the list of podcasts or audiobooks."""
    n = s.get("total_tracks") or 0
    unit = WORDS.get(s.get("type"), WORDS["show"])[1]
    return s.get("name") or "", artist_names(s), f"{n} {unit}{'' if n == 1 else 's'}" if n else ""


def heard(t: dict) -> str:
    """How far an episode was listened to."""
    if t.get("done"):
        return "heard"
    left = (t.get("duration") or 0) - (t.get("played") or 0)
    return f"{length_words(left)} left" if t.get("played") else fmt_ms(t.get("duration") or 0)


class ShowPage(TrackListPage):
    HEAD = True

    def __init__(self, show: dict, parent=None):
        self.kind = show.get("type") if show.get("type") in WORDS else "show"
        super().__init__(show.get("name") or WORDS[self.kind][0].capitalize(), f"/api/show/{show['id']}?type={self.kind}",
                         context_uri=show.get("uri"), parent=parent)
        self.show_, self.total, self.more, self.asking = show, show.get("total_tracks") or 0, False, False
        self.table.hide_same = True
        self.asked_to, self.read_at = SPOKEN_PAGE, time.time()
        self.show_facts()

    def page_item(self):
        return self.kind, self.show_

    def load(self, client) -> None:
        super().load(client)
        self.show_cover(self.show_.get("image"), [])

    def show_facts(self) -> None:
        what, unit = WORDS[self.kind]
        by, about = artist_names(self.show_), plain(self.show_.get("description"))
        n = self.total
        self.set_header(", ".join(x for x in (what + (f" by {by}" if by else ""), f"{n} {unit}{'' if n == 1 else 's'}" if n else "") if x)
                        + (f". {about}" if about else ""))

    def populate(self, result, error) -> None:
        if error is not None:
            if not self.loaded:
                self.failed(f"This {WORDS[self.kind][0]} did not load.", error)
            return
        self.show_ = {**self.show_, **(result.get("show") or {})}
        self.retitle(self.show_.get("name"))
        self.context_uri = self.show_.get("uri")
        tracks = result.get("tracks") or []
        kept = self.model.tracks
        # a page read again brings its first ones; what was fetched beyond them stays
        fresh = [t for t in tracks if t["uri"] not in {k["uri"] for k in kept}]
        if self.loaded and len(kept) > len(tracks) and kept and any(t["uri"] == kept[0]["uri"] for t in tracks):
            kept = fresh + kept                 # new episodes come on top, what was fetched below them stays
            self.asked_to += len(fresh)
            by = {t["uri"]: t for t in tracks}
            tracks = [by.get(t["uri"], t) for t in kept]
            result = {**result, "more": self.more}      # whether there are more was learnt with the last page
        else:
            self.asked_to = SPOKEN_PAGE         # from the start again (a new episode came, or the first time)
        self.read_at = time.time()
        self.show_parts_(tracks, result)

    def show_parts_(self, tracks: list, result: dict) -> None:
        self.total, self.more = result.get("total") or len(tracks), bool(result.get("more"))
        self.set_tracks(tracks, [heard(t) for t in tracks], note_label="left")
        self.set_actions(([("play", "play")] if tracks else [])
                         + ([("older", f"more {WORDS[self.kind][1]}s")] if self.more else []))
        self.show_facts()
        self.show_cover(self.show_.get("image"), tracks)
        if not tracks and self.total:           # Spotify names them and lets none of them play
            what, unit = WORDS[self.kind]
            self.set_message(f"Spotify does not let your account play the {unit}s of this {what}. Many audiobooks have to "
                             "be bought first, or are not sold in your country.")

    def load_more(self) -> None:
        """The next page of episodes, under the ones that are there."""
        if self.asking or not self.more:
            return
        self.asking = True
        # asked for by how many Spotify was asked for, not by the rows: what cannot be played is left out of them
        at = self.asked_to

        def here(result, error) -> None:
            self.asking = False
            if error is not None:
                self.set_message(f"No more could be read. {error}", [("try again", self.load_more)])
                return
            self.asked_to = at + SPOKEN_PAGE
            have = {t["uri"] for t in self.model.tracks}
            self.show_parts_(self.model.tracks + [t for t in result.get("tracks") or [] if t["uri"] not in have], result)
        self.fetch(f"{self.path}&offset={at}", here)

    def filter_words(self) -> str:
        return super().filter_words().replace(" songs", f" {WORDS[self.kind][1]}s")

    def more_words(self) -> list:
        return super().more_words() + ([(f"more {WORDS[self.kind][1]}s", self.load_more)] if self.more else [])
