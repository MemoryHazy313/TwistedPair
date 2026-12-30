"""What the window changes in the library and the queue: each change shows at
once, is asked for after, goes back when it is refused, and can be undone
(undo.Changes). Part of MainWindow, apart from it to keep both readable.

Songs in a list are named by their uri and their place, never by a number
alone: the list may have changed on the phone, or the queue have moved on,
between the look and the press. The background player finds them (one
operation per change, library.py and playqueue.py), and its answer says what
it really did. The undo is made from that answer, not from what was expected.
"""

import copy
import html
import logging

from ..playqueue import find, reordered, together, with_rows, without
from .drag import songs
from .drag import find_rows
from .pages import AlbumPage, PlaylistPage, artist_names, is_spoken, liked_as, plain
from .undo import Change

log = logging.getLogger(__name__)

NOT_IN_LISTS = "Episodes and chapters do not go into playlists here"
ABOUT_MAX = 300                 # letters Spotify takes as a playlist's description
LIB, QUEUE = "/api/library/action", "/api/queue/action"


def names(tracks: list) -> str:
    """The song's name, or how many."""
    return (tracks[0].get("name") or "1 song") if len(tracks) == 1 else songs(len(tracks))


def bare(t: dict) -> dict:
    """A song without what only belongs to the row it came from."""
    return {k: v for k, v in t.items() if k not in ("role", "index", "at", "pos", "played_at", "count", "liked_id",
                                                    "next", "prev", "position", "paused", "volume", "shuffle",
                                                    "repeat_mode", "device_name", "device_id", "local", "fetched_at",
                                                    "context_uri", "liked", "playlist")}


def real(tracks: list) -> list:
    """Songs that can be liked, added and queued (not a local file)."""
    return [t for t in tracks if t and t.get("uri") and not t.get("is_local")]


def were(n: int) -> str:
    return "was" if n == 1 else "were"


def told(rows: list) -> list:
    """Rows as the background player is told them: the song and where it stands."""
    return [{"uri": t["uri"], "pos": t["pos"]} for t in rows]


def rest_of(body: dict, error) -> dict:
    """The request for what is left of one that stopped half way (error.left)."""
    op, left = body["op"], error.left
    body = {k: v for k, v in body.items() if k != "change"}
    if op == "take_rows":
        return {**{k: v for k, v in body.items() if k != "uris"}, "rows": left}
    if op == "put_rows":
        return {**body, "rows": left}
    if op == "move_rows":
        return {**body, "rows": left, "before": None}
    if op == "add_rows":
        before, added = body.get("before"), (error.part or {}).get("added") or []
        if before and before.get("uri") is not None and added:      # on after the last one that went in
            before = {**before, "pos": added[-1]["pos"] + 1, "after": added[-1]["uri"]}
        return {**body, "tracks": [r["track"] for r in left], "before": before}
    if op in ("save", "unsave") and "uris" in body:
        items = dict(zip(body["uris"], body["items"]))
        return {**body, "uris": left, "items": [items[u] for u in left]}
    return body


def answers(results: list, key: str) -> list:
    """What the answers to a change say under this key, the last answer first:
    taken back in that order, each finds the list as it left it."""
    return [r[key] for r in reversed(results) if isinstance(r, dict) and r.get(key)]


class Edits:
    # ---------- likes, saved albums, followed artists ----------

    def show_page(self, x: dict):
        return self.roots["audiobooks" if x.get("type") == "audiobook" else "podcasts"]

    def show_saved(self, x: dict) -> bool:
        return any(s.get("id") == x.get("id") for s in self.show_page(x).given)

    def save_show(self, x: dict, on: bool) -> None:
        """A podcast or an audiobook into the saved ones, or out of them."""
        page = self.show_page(x)
        if not page.loaded:                     # which are saved is not known yet: read first, then this
            page.client = self.client

            def read(result, error) -> None:
                if not page.loaded:             # (another save may have read it meanwhile: its row must stay)
                    page.populate(result, error)
                if page.loaded:
                    self.save_show(x, on)
                else:
                    self.flash(f"{x.get('name') or 'It'} was not saved. {error}", "error")
            page.fetch(page.path, read)
            return
        item = {k: v for k, v in x.items() if k != "at"}

        def put(there: bool) -> None:
            page.set_items(([item] if there else []) + [s for s in page.given if s.get("id") != x["id"]])

        def ask(op: str) -> list:
            return [(LIB, {"op": op, "uri": x["uri"]})]
        self.changes.make(Change(f"{'Saved' if on else 'Removed'} {x.get('name') or 'it'}", ask("save" if on else "unsave"),
                                 ask("unsave" if on else "save"), apply=lambda: put(on), revert=lambda: put(not on),
                                 about=f"show:{x['id']}", again=lambda: self.save_show(x, on)))

    def toggle_saved(self, kind: str, x: dict) -> None:
        if kind == "track":
            self.like([x])
            return
        bucket = {"album": "albums", "artist": "artists"}[kind]
        if not x.get("id") or not x.get("uri"):
            return
        saved = x["id"] in self.saved[bucket]
        name = x.get("name") or kind
        label = {"album": (f"Removed {name} from your albums", f"Saved {name}"),
                 "artist": (f"Unfollowed {name}", f"Following {name}")}[kind][0 if saved else 1]
        item = {k: v for k, v in x.items() if k != "at"}
        save, unsave = {"op": "save", "uri": x["uri"], "item": item}, {"op": "unsave", "uri": x["uri"], "item": item}

        at = next((i for i, a in enumerate(self.library.data[bucket]) if a.get("id") == x["id"]), 0)

        def put(on: bool, row: int = 0) -> None:
            (self.saved[bucket].add if on else self.saved[bucket].discard)(x["id"])
            items = [a for a in self.library.data[bucket] if a.get("id") != x["id"]]
            self.library.put(bucket, items[:row] + [item] + items[row:] if on else items)

        def after(way: str) -> None:
            if way == "failed":
                self.library.load((bucket,))
        self.changes.make(Change(label, [(LIB, unsave if saved else save)], [(LIB, save if saved else unsave)],
                                 apply=lambda: put(not saved), revert=lambda: put(saved, at), unshown=lambda: put(saved),
                                 about=x["uri"], after=after,
                                 again=lambda: self.toggle_saved(kind, x)))

    def like(self, tracks: list, on: bool = None) -> None:
        """Like these songs, or take the like back when the first of them has
        it (as every heart does); on says which when the choice is mixed. A song liked again goes to the top of Liked
        Songs, whatever its place was: Spotify stamps it with the time of
        now. So an unlike undone shows it there at once, and says so."""
        spoken = any(map(is_spoken, tracks))
        tracks = [t for t in real(tracks) if t.get("id") and not is_spoken(t)]
        if not tracks:
            self.flash("Only songs can be liked. A podcast is saved from its own menu" if spoken else
                       "A file from this PC cannot be liked")
            return
        ids = self.saved["tracks"]
        off = liked_as(tracks[0], ids) is not None if on is None else not on
        if off:                                 # under the id it is liked by: Spotify may play another copy of it
            wanted = []
            for t in tracks:
                as_id = liked_as(t, ids)
                if as_id is not None:
                    wanted.append(t if as_id == t["id"] else {**t, "id": as_id, "uri": f"spotify:track:{as_id}"})
        else:
            wanted = [t for t in tracks if liked_as(t, ids) is None]
        if not wanted:
            self.flash("They are liked already" if not off else "None of them is liked")
            return
        clean = list({t["id"]: bare(t) for t in wanted}.values())
        now = self.current_song()
        is_now = any(t.get("id") and t["id"] in (now.get("id"), now.get("liked_id")) for t in tracks + wanted)
        rows = self.library.data["liked"]
        where = {t["id"]: i for i, t in enumerate(rows)}

        def put(on: bool, in_place: bool = False) -> None:
            gone = {t["id"] for t in clean}
            have = self.saved["tracks"]
            self.saved["tracks"] = have | gone if on else have - gone     # a new set: the lists share it and compare it
            left = [t for t in self.library.data["liked"] if t.get("id") not in gone]
            if on and in_place:                 # an unlike Spotify refused: they never left their places
                old = {t["id"]: t for t in rows}
                for i in sorted(where[g] for g in gone if g in where):
                    left.insert(min(i, len(left)), old[rows[i]["id"]])
            elif on:
                left = clean + left
            self.library.put("liked", left)
            if is_now and self.current_song().get("uri") == now.get("uri"):
                here = self.current_song()
                here["liked"], here["liked_id"] = on, (clean[0]["id"] if on else None)
                self.nowplaying.show_state(self.state, fresh=False)
            self.refresh_marks()

        def ask(op: str, some: list) -> list:
            if len(some) == 1:
                return [(LIB, {"op": op, "uri": some[0]["uri"], "item": some[0]})]
            return [(LIB, {"op": op, "uris": [t["uri"] for t in some], "items": some})] if some else []

        def changed(results: list) -> list:
            """The songs that really were changed (all, unless it stopped half way)."""
            done = {u for r in answers(results, "done") if isinstance(r, list) for u in r}
            return [t for t in clean if t["uri"] in done] if done else clean

        def partly(way: str, error) -> str:
            n = len(error.part.get("done") or [])
            word = "unliked" if off == (way == "do") else "liked"
            return f"{n} of {songs(n + len(error.left))} {were(n)} {word}."

        def after(way: str) -> None:
            if way in ("part", "failed"):
                self.library.load(("liked",))
        first = "it is" if len(clean) == 1 else "they are"
        self.changes.make(Change(
            f"{'Unliked' if off else 'Liked'} {names(clean)}", ask("unsave" if off else "save", clean),
            lambda results: ask("save" if off else "unsave", changed(results)),
            apply=lambda: put(not off), revert=lambda: put(off, in_place=True), unshown=lambda: put(off),
            undone=f"Liked again: {names(clean)}, {first} now first in Liked Songs" if off else None,
            rest=rest_of, partly=partly, after=after, again=lambda: self.like(tracks, not off)))

    # ---------- playlists ----------

    def playlist_page(self, pid: str):
        """The kept page of a playlist, if it is open or was a moment ago."""
        page = self.page_cache.get(("playlist", pid))
        return page if isinstance(page, PlaylistPage) and page.loaded and page.readable else None

    @staticmethod
    def hold_reads(page, on: bool) -> None:
        """While a change to what a page shows is not answered, a read of it
        shows the list from before the change: the song just taken out came
        back for half a second. Such an answer is dropped, also of a read asked
        for earlier; the change is followed by a read of its own."""
        turns, heard = getattr(page, "turns", None), getattr(page, "heard", None)
        if turns is not None and heard is not None:
            heard[page.path] = float("inf") if on else turns.get(page.path, 0) + 1

    def rows_edit(self, pid: str, edit) -> None:
        """Change the rows of a playlist's page as Spotify will change the
        list: edit(rows, size) gives the new ones, each row with its place in
        Spotify's own list ("pos": it counts the entries this app leaves out),
        so a second change right after the first counts from the right places."""
        page = self.playlist_page(pid)
        if page is None:
            return
        self.hold_reads(page, True)
        rows, size = self.placed(page)
        after, page.size = edit(rows, size)
        page.set_tracks(after)
        page.playlist = {**page.playlist, "total": max(0, (page.playlist.get("total") or 0) + len(after) - len(rows))}
        page.show_facts()

    @staticmethod
    def placed(page: PlaylistPage) -> tuple:
        """(rows, size): the page's songs with their places, and how long Spotify's list is."""
        rows = page.model.tracks
        return [t if "pos" in t else {**t, "pos": i} for i, t in enumerate(rows)], page.places([len(rows)])[0]

    def count_edit(self, pid: str, delta: int) -> None:
        """The playlist's number of songs in the lists that show it."""
        if delta:
            items = [{**p, "total": max(0, (p.get("total") or 0) + delta)} if p.get("id") == pid else p
                     for p in self.library.data["playlists"]]
            self.library.put("playlists", items)

    def after_playlist(self, pid: str):
        """When a change to a playlist is through: its page reads it again
        (from the background player's kept copy when that followed the change)."""
        def after(way: str) -> None:
            if way == "failed" and self.add_card is not None:
                self.add_card.failed(pid)
            if self.add_card is not None:
                self.check_card(pid)
            if way in ("failed", "part") or pid in self.recount:
                self.recount.discard(pid)
                self.library.load(("playlists",))       # the number of songs, as it really is
            page = self.page_cache.get(("playlist", pid))
            if page is None or self.changes.busy_with(self.list_name(pid)):
                return
            self.hold_reads(page, False)
            if page is self.current_page():
                page.load(self.client)
            else:
                page.stale = True
        return after

    @property
    def recount(self) -> set:
        """Playlists whose shown number of songs is not what the change turned out to do."""
        return self.__dict__.setdefault("recounts", set())

    @staticmethod
    def list_name(pid: str) -> str:
        """What the changes to one playlist are `about`."""
        return f"playlist:{pid}"

    def seen(self, pid: str, answer: dict = None):
        """The snapshot of the playlist as the window knows it: that of the
        last answer to a change here, or of its open page."""
        known = self.__dict__.setdefault("seen_lists", {})
        lost = (answer or {}).get("lost")
        if lost:
            self.flash(f"{names(lost)} stood in the playlist more than once. Spotify took every copy out and does not "
                       f"take {'it' if len(lost) == 1 else 'them'} back.", "error")
        if answer and answer.get("snapshot_id"):
            known[pid] = answer["snapshot_id"]
        return known.get(pid)

    def changed_lists(self) -> set:
        """The playlists changed here since the library's songs of them were read (songs_read)."""
        return self.__dict__.setdefault("lists_changed", set())

    def songs_read(self) -> None:
        if not (self.changes.busy or self.changes.waiting):
            self.changed_lists().clear()

    def look_at(self, pid: str) -> None:
        """Before a change to an open list: what it is counted on is the page as it is now."""
        self.changed_lists().add(pid)
        page = self.playlist_page(pid)
        if page is not None and page.playlist.get("snapshot_id") and not (
                self.changes.busy_with(self.list_name(pid)) or
                (self.changes.now and self.changes.now[0].about == self.list_name(pid))):
            self.seen(pid, page.playlist)

    def list_request(self, op: str, pid: str, **body) -> tuple:
        return LIB, {"op": op, "id": pid, "snapshot": self.seen(pid), **body}

    def take_back_all(self, op: str, pid: str, results: list, key: str, shape=lambda r: r) -> list:
        """The requests that take the answers of a change back, the last first."""
        fine = {} if op == "put_rows" else {"if_there": True}       # gone meanwhile: nothing left to take back
        return [self.list_request(op, pid, rows=[shape(r) for r in rows], **fine) for rows in answers(results, key)]

    @staticmethod
    def put_back_words(change: Change, answer: dict) -> str:
        """What there is to say of songs put back, when it is not all as it was."""
        out = [x.get("name") or "1 file" for x in answer.get("left_out") or []]
        words = f", without {out[0] if len(out) == 1 else songs(len(out))}: Spotify does not take " \
                f"{'it' if len(out) == 1 else 'them'} back" if out else ""
        if answer.get("elsewhere"):
            words += ". The playlist was changed elsewhere too, so look where they stand now"
        return words

    def kept_of(self, p: dict, then) -> None:
        """then(rows) with a playlist's songs: of its open page, or as the
        background player last read them (no Spotify call); None: not known."""
        page = self.playlist_page(p["id"])
        rows = page.model.tracks if page is not None else [
            t for t in self.library.data.get("in_playlists") or [] if t.get("playlist") == p["id"]]
        if page is not None or rows:
            # changed here since these were read: nothing is left out by them, the background
            # player's own look decides (a song taken out and put straight back was "already in")
            then(rows if page is not None or p["id"] not in self.changed_lists() else [])
            return
        changes = self.changes
        changes.looking += 1
        era = changes.era

        def got(result, error):
            if era != changes.era:
                return                          # another login meanwhile
            changes.looking = max(0, changes.looking - 1)
            r = result if error is None and isinstance(result, dict) else {}
            then(r.get("tracks") or [] if r.get("playlist") and r.get("readable", True) else None)
        self.client.fetch(f"/api/playlist/{p['id']}/kept", got, timeout=5)

    def add_to_playlist(self, p: dict, tracks: list, before: int = None, quiet: bool = False, spot: dict = None) -> None:
        """Songs into a playlist, at its end or before a row. Songs it has
        already are left out (and that is said) unless they were put between
        two rows by hand."""
        spoken = any(map(is_spoken, tracks))
        tracks = [bare(t) for t in real(tracks) if not is_spoken(t)]
        if not tracks:
            self.flash(NOT_IN_LISTS if spoken else "A file from this PC cannot go into a Spotify playlist")
            return
        if before is not None:
            self.put_into(p, tracks, before, 0, spot)
            return
        name = p.get("name") or "the playlist"

        def known(rows) -> None:
            has = {t.get("uri") for t in rows or []}
            once = {t["uri"]: t for t in tracks}    # chosen twice (History has a song as often as it played)
            new = [t for t in once.values() if t["uri"] not in has]
            if new:
                self.put_into(p, new, None, len(once) - len(new))
            else:
                self.flash(f"Already in {name}" if len(once) == 1 else f"They are all in {name} already")
        self.kept_of(p, known)

    def put_into(self, p: dict, tracks: list, before, there: int, spot: dict = None) -> None:
        """The change behind add_to_playlist. there: how many were left out.
        spot: the place of a try before this one ({"pos", "uri", "after"})."""
        name, pid = p.get("name") or "the playlist", p["id"]
        self.look_at(pid)
        page, place, was = self.playlist_page(pid), None, spot
        spot = None
        if page is not None:
            rows, size = self.placed(page)
            if was is not None and was.get("uri"):      # the song it was put before may stand elsewhere by now
                before = next(iter(find_rows(rows, [(was["uri"], before)])), before)
            elif was is not None:                       # it was put after the last one: that is where the end is now
                before = len(rows)
            row = len(rows) if before is None else max(0, min(before, len(rows)))
            place = page.places([row])[0]
            if before is not None:              # the songs around it say where, should the list be another by now
                spot = {"pos": place, "uri": rows[row]["uri"] if row < len(rows) else None,
                        "after": rows[row - 1]["uri"] if row else None}
        elif before is not None:
            spot = was or {"pos": before, "uri": None}

        def words(new: int, had: int) -> str:
            what = names(tracks) if new == len(tracks) and not had else songs(new)
            return f"Added {what} to {name}"

        def there_words(had: int) -> str:
            return f", {had} {were(had)} there already" if had else ""

        def heard(way: str, answer: dict) -> None:
            self.seen(pid, answer)
            if way != "do" or "added" not in answer:
                return
            n = sum(len(r) for r in answers(change.results, "added"))
            had, out = there + (answer.get("there") or 0), answer.get("left_out") or []
            if not n:                           # found out only now: it was put there from somewhere else
                self.recount.add(pid)
                self.changes.withdraw(change, f"Already in {name}" if had else f"Spotify does not take {names(tracks)}")
                return
            whole = words(n, had) if n != len(tracks) else words(len(tracks), there)
            if change.left is None and (n != len(tracks) or change.label != whole):     # (the rest of it came later)
                self.recount.add(pid)
                change.label = whole
                self.changes.tell(change, change.label + there_words(had) + (
                    f", {len(out)} Spotify does not take" if out else ""))

        def partly(way: str, error) -> str:
            if way == "undo":
                return f"Some of the songs are still in {name}. Undo again takes them out."
            n = sum(len(r) for r in answers(change.results, "added"))
            change.label = f"Added {n} of {songs(len(tracks))} to {name}"
            return f"{n} of {songs(len(tracks))} {were(n)} added to {name}."

        def put(on: bool) -> None:
            if place is not None:
                if on:
                    self.rows_edit(pid, lambda rows, size: with_rows(rows, size, [
                        (place + i, dict(t)) for i, t in enumerate(tracks)]))
                else:
                    added = [r for some in answers(change.results, "added") for r in some] or \
                        [{"uri": t["uri"], "pos": place + i} for i, t in enumerate(tracks)]
                    self.rows_edit(pid, lambda rows, size: without(rows, size, [
                        x for x in find(rows, added) if x is not None]))
            self.count_edit(pid, len(tracks) if on else -(sum(len(r) for r in answers(change.results, "added"))
                                                          or len(tracks)))
        change = Change(
            words(len(tracks), there),
            lambda _r: [self.list_request("add_rows", pid, tracks=tracks, before=spot, new_only=before is None)],
            lambda results: self.take_back_all("take_rows", pid, results, "added"),
            apply=lambda: put(True), revert=lambda: put(False), after=self.after_playlist(pid),
            about=self.list_name(pid), says=words(len(tracks), there) + there_words(there), heard=heard, rest=rest_of,
            partly=partly, again=lambda: self.add_to_playlist(p, tracks, before, spot=spot))
        self.changes.make(change)

    def remove_from_playlist(self, page: PlaylistPage, tracks: list) -> None:
        """Songs out of an open playlist: exactly these rows. (Spotify takes
        out every copy of a song; the background player puts the others back
        in the same operation.)"""
        pid, name = page.playlist["id"], page.page_title
        rows, _size = self.placed(page)
        here = {t["pos"]: t for t in rows}
        gone = [here[x] for x in sorted(x for x in find(rows, [
            {"uri": t.get("uri"), "pos": t.get("pos")} for t in tracks]) if x is not None)]
        if not gone:                            # the page was read again under an open menu
            self.flash("That song is not there any more" if len(tracks) == 1 else "Those songs are not there any more")
            return
        files = [t for t in gone if t.get("is_local")]
        if files and not self.confirm(f"Remove {names(gone)}?", (
                "It is a file from this PC. No app can put one back, so this cannot be undone." if len(gone) == 1 else
                f"{len(files)} of them {'is a file' if len(files) == 1 else 'are files'} from this PC. No app can put "
                "those back: undo brings back the others only."), "remove", "keep"):
            return
        self.take_out(pid, name, told(gone), gone, page)

    def take_out(self, pid: str, name: str, rows, tracks: list, page=None) -> None:
        """The change behind every removal. rows: exactly those; None: every copy of these songs."""
        self.look_at(pid)
        uris = list(dict.fromkeys(t["uri"] for t in tracks))
        stopped = [None]                        # the label it had while only part of it was done

        def heard(way: str, answer: dict) -> None:
            self.seen(pid, answer)
            if way == "undo":
                words = self.put_back_words(change, answer)
                if words:
                    self.changes.said.emit(f"Undone: {self.changes.lower(change.label)}{words}", False)
                return
            taken = [r["track"] for some in answers(change.results, "taken") for r in some]
            if not taken:
                self.recount.add(pid)
                self.changes.withdraw(change, f"Not in {name} any more")
                return
            whole = f"Removed {names(taken)} from {name}"
            if change.left is None and (len(taken) != len(tracks) or change.label == stopped[0]):
                self.recount.add(pid)
                change.label = whole
                self.changes.tell(change, change.label)
            if answer.get("late"):
                n = answer["late"]
                which, comes = ("Its other copy", "comes") if n == 1 else (f"{n} other copies", "come")
                self.changes.tell(change, f"{change.label}. {which} went out with it and {comes} back as soon as "
                                          "Spotify answers")

        def partly(way: str, error) -> str:
            if way == "undo":
                n = len(error.left)
                return f"{songs(n)} {'is' if n == 1 else 'are'} not back in {name} yet. Undo again brings the rest."
            n = sum(len(r) for r in answers(change.results, "taken"))
            change.label = stopped[0] = f"Removed {n} of {songs(len(tracks))} from {name}"
            return f"{n} of {songs(len(tracks))} {were(n)} removed from {name}."

        def put(removed: bool) -> None:
            if removed:
                self.rows_edit(pid, lambda now, size: without(now, size, find(now, rows) if rows else [
                    t["pos"] for t in now if t["uri"] in uris]))
            elif rows:
                files = 0
                back = []
                for t in sorted(tracks, key=lambda t: t["pos"]):
                    if t.get("is_local") and change.results:        # an undo cannot bring this one back
                        files += 1
                    else:
                        back.append((t["pos"] - files, t))
                self.rows_edit(pid, lambda now, size: with_rows(now, size, back))
            self.count_edit(pid, -len(tracks) if removed else
                            sum(len(r) for r in answers(change.results, "taken")) or len(tracks))
        which = {"rows": rows} if rows else {"uris": uris, "if_there": True}
        change = Change(
            f"Removed {names(tracks)} from {name}",
            lambda _r: [self.list_request("take_rows", pid, **which)],
            lambda results: self.take_back_all("put_rows", pid, results, "taken",
                                               lambda r: {"pos": r["pos"], "track": r["track"]}),
            apply=lambda: put(True), revert=lambda: put(False), after=self.after_playlist(pid),
            about=self.list_name(pid), heard=heard, rest=rest_of, partly=partly,
            again=lambda: self.remove_from_playlist(page, tracks) if page is not None else
            self.drop_from_playlist({"id": pid, "name": name}, tracks))
        self.changes.make(change)

    def drop_from_playlist(self, p: dict, tracks: list) -> None:
        """Songs out of a playlist, every copy of them (the add card's tick
        taken away). Where they stood comes with the answer, so undo puts them
        back there although the playlist is not open."""
        page = self.playlist_page(p["id"])
        wanted = {t["uri"] for t in tracks}
        if page is not None:
            self.remove_from_playlist(page, [t for t in page.model.tracks if t.get("uri") in wanted])
        elif real(tracks):
            self.take_out(p["id"], p.get("name") or "the playlist", None, [bare(t) for t in real(tracks)])

    def move_in_playlist(self, page: PlaylistPage, rows: list, before: int) -> None:
        """Rows of an open playlist to another place in it."""
        if not page.can_place():
            self.flash("Sorted or filtered lists keep their order: click # for the playlist's own")
            return
        pid = page.playlist["id"]
        own, _size = self.placed(page)
        rows = sorted({r for r in rows if 0 <= r < len(own)})
        before = max(0, min(before, len(own)))
        spot = {"pos": page.places([before])[0], "uri": own[before]["uri"] if before < len(own) else None,
                "after": own[before - 1]["uri"] if before else None}
        pairs = together([own[r]["pos"] for r in rows], spot["pos"])
        if all(a == b for a, b in pairs):
            return
        marks = [(own[r]["uri"], r) for r in rows]
        below = (own[before]["uri"], before) if before < len(own) else None
        back = [(b, a) for a, b in pairs]
        self.look_at(pid)

        def heard(way: str, answer: dict) -> None:
            self.seen(pid, answer)
            if way == "undo" and answer.get("moved") == [] and any(answers(change.results, "moved")):
                self.changes.said.emit(f"Nothing to move back: {names([own[r] for r in rows])} "
                                       f"{'is' if len(rows) == 1 else 'are'} not in the playlist any more", False)
            elif way == "undo" and answer.get("elsewhere"):
                words = self.put_back_words(change, answer)
                self.changes.said.emit(f"Undone: {self.changes.lower(change.label)}{words}", False)
        change = Change(
            f"Moved {names([own[r] for r in rows])}",
            lambda _r: [self.list_request("move_rows", pid, rows=told([own[r] for r in rows]), before=spot)],
            lambda results: self.take_back_all("move_rows", pid, results, "moved",
                                               lambda m: {"uri": m["uri"], "pos": m["to"], "to": m["from"]}),
            apply=lambda: self.rows_edit(pid, lambda now, size: (reordered(now, size, pairs), size)),
            revert=lambda: self.rows_edit(pid, lambda now, size: (reordered(now, size, back), size)),
            after=self.after_playlist(pid), about=self.list_name(pid), heard=heard, rest=rest_of,
            partly=lambda way, e: "Only some of the songs were moved.",
            again=lambda: self.move_again(page.model.tracks, marks, below, before,
                                          lambda r, b: self.move_in_playlist(page, r, b)))
        self.changes.make(change)

    def move_again(self, now: list, marks: list, below, before: int, move) -> None:
        """A refused move once more. The list may be another one by now: the
        same songs [(uri, row)] go to before the same one (below: (uri, row),
        None: the end), or it is said that they are gone."""
        rows = find_rows(now, marks)
        if not rows:
            self.flash("That song is not there any more" if len(marks) == 1 else "Those songs are not there any more")
            return
        there = find_rows(now, [below]) if below is not None else []
        move(rows, len(now) if below is None else there[0] if there else min(before, len(now)))

    def newest(self, p: dict) -> dict:
        """The playlist as it was last heard of. What its page hears of
        Spotify goes into the library too (library.playlist); a menu or a
        page that stayed open may hold older words."""
        return next((x for x in self.library.data["playlists"] if x.get("id") == p["id"]), p)

    def rename_playlist(self, p: dict) -> None:
        p = self.newest(p)
        old = p.get("name") or ""
        name = self.ask_text("Rename the playlist", "New name", old)
        if name and name != old:
            self.name_playlist(p, old, name)

    def playlist_facts(self, pid: str, facts: dict) -> None:
        """Another name or description of a playlist, wherever it shows."""
        self.library.put("playlists", [{**x, **facts} if x.get("id") == pid else x
                                       for x in self.library.data["playlists"]])
        page = self.page_cache.get(("playlist", pid))
        if page is not None:
            page.playlist = {**page.playlist, **facts}
            page.page_title = page.playlist.get("name") or page.page_title
            page.show_facts()
            page.show_head()
            self.render_nav()

    def describe_playlist(self, p: dict) -> None:
        p = self.newest(p)
        old = plain(p.get("description"))
        text = self.ask_text(f"Describe {p.get('name') or 'the playlist'}", "A few words about it", old, may_be_empty=True,
                             check=lambda t: f"At most {ABOUT_MAX} letters, these are {len(t)}." if len(t) > ABOUT_MAX else "")
        if text is not None and text != old:
            self.put_description(p, old, text)

    def put_description(self, p: dict, old: str, text: str) -> None:
        def ask(words: str) -> list:
            return [(LIB, {"op": "describe_playlist", "id": p["id"], "description": words})]

        def put(words: str) -> None:
            self.playlist_facts(p["id"], {"description": html.escape(words)})
        self.changes.make(Change(f"Described {p.get('name') or 'the playlist'}", ask(text), ask(old),
                                 apply=lambda: put(text), revert=lambda: put(old), about=f"about:{p['id']}",
                                 again=lambda: self.put_description(p, old, text)))

    def name_playlist(self, p: dict, old: str, name: str) -> None:
        def put(text: str) -> None:
            self.playlist_facts(p["id"], {"name": text})
        def ask(text: str) -> list:
            return [(LIB, {"op": "rename_playlist", "id": p["id"], "name": text})]
        self.changes.make(Change(f"Renamed {old} to {name}", ask(name), ask(old),
                                 apply=lambda: put(name), revert=lambda: put(old), about=f"name:{p['id']}",
                                 again=lambda: self.name_playlist(p, old, name)))

    def new_playlist(self, tracks: list = (), name: str = None, made=None, failed=None) -> None:
        """A playlist, with songs in it when some are given. made(playlist) is
        called when it is there. One operation: closed at once, the window
        leaves no empty playlist behind. When Spotify makes it but does not
        take the songs, that is said, and "try again" fills that same one."""
        tracks = [bare(t) for t in real(list(tracks)) if not is_spoken(t)]
        if name is None:
            name = self.ask_text("New playlist" if not tracks else f"New playlist with {names(tracks)}", "Name", ok="make")
        if not name:
            return

        def playlist() -> dict:
            return change.results[0]["playlist"]

        def put(on: bool) -> None:
            if change.results:                  # taken back, or made again: the first time nobody knows its id yet
                p = playlist()
                here = next((x for x in self.library.data["playlists"] if x["id"] == p["id"]), None)
                if here is not None and not on:         # as it is by now, with a new name or more songs
                    change.results[0]["playlist"] = here
                left = [x for x in self.library.data["playlists"] if x["id"] != p["id"]]
                self.library.put("playlists", [p] + left if on else left)
                if not on and any(k == "playlist" and (x or {}).get("id") == p["id"] for k, x in self.trail()):
                    self.goto("playlists")

        def heard(way: str, answer: dict) -> None:
            if way != "do" or "playlist" not in answer:
                return
            n = len(answer.get("added") or [])
            answer["playlist"] = {**answer["playlist"], "total": n}
            if change.taken_back:                   # undone before it was there: it goes in a moment
                return
            put(True)
            if made is not None:
                made(answer["playlist"])
            left, why = answer.get("left") or [], (answer.get("why") or {}).get("error") or ""
            if left:
                pid = answer["playlist"]["id"]
                change.label = f"Made {name}"
                change.after = self.after_playlist(pid)
                which = f"{names(tracks)} is" if len(tracks) == 1 else f"{len(left)} of its {songs(len(tracks))} are"
                self.changes.half_done(
                    change, [self.list_request("add_rows", pid, tracks=left, before=None, new_only=True)],
                    f"{name} was made, but {which} not in it yet. {why}")

        def after(way: str) -> None:
            if way == "failed":
                if failed is not None and not change.results:
                    failed(name)
                self.library.load(("playlists",))
        change = Change(
            f"Made {name}" + (f" with {names(tracks)}" if tracks else ""),
            [(LIB, {"op": "make_playlist", "name": name, "tracks": tracks})],
            lambda results: [(LIB, {"op": "remove_playlist", "playlist": results[0]["playlist"]})],
            # Spotify keeps a playlist that was taken out of the library: made again, it is the same one, and
            # what is redone after it (songs put in) finds it
            redo=lambda results: [(LIB, {"op": "restore_playlist", "playlist": {**results[0]["playlist"], "at": 0}})],
            apply=lambda: put(True), revert=lambda: put(False), after=after, heard=heard, rest=rest_of,
            again=lambda: self.new_playlist(tracks, name, made, failed))
        self.changes.make(change)

    def remove_playlist(self, p: dict) -> None:
        """Out of the library. Spotify keeps the playlist itself, so undo
        brings it back whole."""
        name = p.get("name") or "this playlist"
        if self.confirm(f"Remove {name}?", "It leaves your library. Undo brings it back.", f"remove {name}", "keep it"):
            self.put_away_playlist(p, name)

    def put_away_playlist(self, p: dict, name: str) -> None:
        items = self.library.data["playlists"]
        at = next((i for i, x in enumerate(items) if x.get("id") == p["id"]), 0)
        whole = {**next((x for x in items if x.get("id") == p["id"]), p), "at": at}

        def put(on: bool) -> None:
            left = [x for x in self.library.data["playlists"] if x.get("id") != p["id"]]
            if on:
                left.insert(at, {k: v for k, v in whole.items() if k != "at"})
            self.library.put("playlists", left)
            if not on and any(k == "playlist" and x.get("id") == p["id"] for k, x in self.trail()):
                self.goto("playlists")          # it was the page on screen
        self.changes.make(Change(f"Removed {name}", [(LIB, {"op": "remove_playlist", "playlist": whole})],
                                 [(LIB, {"op": "restore_playlist", "playlist": whole})],
                                 apply=lambda: put(False), revert=lambda: put(True),
                                 again=lambda: self.put_away_playlist(p, name)))

    # ---------- folders and pins (kept by this app) ----------

    def folders_change(self, label: str, folders: dict) -> None:
        old = copy.deepcopy(self.cfg.get("folders") or {})

        def put(value: dict) -> None:
            self.cfg["folders"] = value
            self.save(folders=value)
            self.roots["playlists"].folders = value
            self.roots["playlists"].rebuild()
            self.show_side_playlists()
        self.changes.make(Change(label, [], [], apply=lambda: put(folders), revert=lambda: put(old)))

    def file_playlist(self, p: dict, folder) -> None:
        """Put a playlist in a folder (None: ask for a new one; "": out of its folder)."""
        folders = {k: list(v) for k, v in (self.cfg.get("folders") or {}).items()}
        if folder is None:
            folder = self.ask_text("New folder", "Name", ok="make")
            if not folder:
                return
        for ids in folders.values():
            if p["id"] in ids:
                ids.remove(p["id"])
        if folder:
            folders.setdefault(folder, []).append(p["id"])
        folders = {k: v for k, v in folders.items() if v or k == folder}
        self.folders_change(f"Put {p.get('name')} in {folder}" if folder else f"Took {p.get('name')} out of its folder",
                            folders)

    def remove_folder(self, name: str) -> None:
        folders = {k: v for k, v in (self.cfg.get("folders") or {}).items() if k != name}
        n = len((self.cfg.get("folders") or {}).get(name) or [])
        self.folders_change(f"Removed the folder {name}" + (f", its {n} playlists stay" if n else ""), folders)

    def pin_playlist(self, p: dict) -> None:
        pins = list(self.cfg.get("pinned") or [])
        on = p["id"] not in pins
        after = pins + [p["id"]] if on else [i for i in pins if i != p["id"]]

        def put(value: list) -> None:
            self.cfg["pinned"] = value
            self.save(pinned=value)
            self.show_side_playlists()
        self.changes.make(Change(f"Pinned {p.get('name')}" if on else f"Unpinned {p.get('name')}", [], [],
                                 apply=lambda: put(after), revert=lambda: put(pins)))

    # ---------- the queue ----------

    def queue_views(self) -> list:
        """The queue's views that have rows, those on screen first: only they follow the queue."""
        return sorted((q for q in (self.side_queue, self.roots["queue"]) if q.loaded), key=lambda q: not q.isVisible())

    def queue_put(self, mine: list) -> None:
        """The app's own songs in the queue as they are now, on every view."""
        for q in self.queue_views():
            self.hold_reads(q, True)
            other = [x for x in q.items if x.get("role") not in ("mine", "heading")]
            q.populate({"now": next((x for x in other if x["role"] == "now"), None),
                        "handed_over": next((x for x in other if x["role"] == "handed"), None),
                        "items": [bare(t) for t in mine], "then": [bare(x) for x in other if x["role"] == "spotify"]},
                       None)

    def queue_mine(self) -> list:
        """The app's own songs as the view in use shows them."""
        q = next(iter(self.queue_views()), None)
        return [x for x in q.items if x.get("role") == "mine"] if q is not None else []

    def queue_edit(self, edit) -> None:
        """Change the app's own songs on every view that has rows: edit(rows, size) -> (rows, size)."""
        if self.queue_views():
            rows = [{**bare(t), "pos": i} for i, t in enumerate(self.queue_mine())]
            self.queue_put(edit(rows, len(rows))[0])

    def queue_now(self, then) -> None:
        """then(songs) with what the queue holds now: of the view on screen,
        else asked of the background player (no Spotify call); None: no answer."""
        view = next((q for q in self.queue_views() if q.isVisible()), None)
        if view is not None:
            then(self.queue_mine())
            return
        changes = self.changes
        changes.looking += 1
        era = changes.era

        def got(result, error):
            if era == changes.era:
                changes.looking = max(0, changes.looking - 1)
                then(result.get("items") or [] if error is None and isinstance(result, dict) else None)
        self.client.fetch("/api/queue/mine", got, timeout=5)

    def queue_change(self, label: str, do: dict, undo, apply, revert, key: str, again, words=None) -> None:
        """key: what the answer says was done ("added", "taken", "moved").
        undo(answer): the request that takes it back. words(rows): the label
        for what was really done, when that is not what was expected."""
        def heard(way: str, answer: dict) -> None:
            if isinstance(answer.get("queue"), dict) and not self.changes.busy_with("queue"):
                self.queue_put(answer["queue"].get("items") or [])      # the queue itself, not our idea of it
            rows = answer.get(key) if way == "do" else None
            if rows is not None and words is not None and words(rows) != change.label:
                change.label = words(rows)
                self.changes.tell(change, change.label)
            back = answer.get("taken" if key == "added" else "added" if key == "taken" else "moved")
            if way == "undo" and back is not None and not back and any(answers(change.results, key)):
                they = "it has" if len(change.results[0][key]) == 1 else "they have"
                self.changes.said.emit(f"Too late to undo that: {they} played already", False)

        def after(way: str) -> None:
            if not self.changes.busy_with("queue"):         # else it is read when the last of them is through
                for q in (self.side_queue, self.roots["queue"]):
                    self.hold_reads(q, False)
                self.load_queue()
        change = Change(label, [(QUEUE, do)], lambda results: [
            (QUEUE, {**undo(r), "passed": r.get("passed")}) for r in reversed(results) if r.get(key)],
            apply=lambda: self.queue_edit(apply), revert=lambda: self.queue_edit(revert), about="queue", heard=heard,
            after=after, again=again)
        self.changes.make(change)

    def queue_songs(self, tracks: list, next_: bool = False, before: int = None) -> None:
        """Songs into the queue: at its end, to play next, or before one of its songs."""
        tracks = [bare(t) for t in real(tracks)]
        if not tracks:
            self.flash("A file from this PC cannot be queued")
            return
        mine = self.queue_mine()
        at = max(0, before) if before is not None else 0 if next_ else len(mine)
        spot = None if before is None else {"pos": at, "uri": mine[at]["uri"] if at < len(mine) else None}
        if len(tracks) == 1 and before is None:
            do = {"op": "play_next" if next_ else "add", "track": tracks[0]}
        else:
            do = {"op": "put_in", "tracks": tracks, "before": spot, "first": next_}
        what = names(tracks)
        label = f"{what} play{'s' if len(tracks) == 1 else ''} next" if next_ else f"Added {what} to the queue"
        new = [{"uri": t["uri"], "pos": at + i} for i, t in enumerate(tracks)]
        self.queue_change(
            label, do, lambda r: {"op": "take", "rows": r["added"], "if_there": True},
            lambda rows, size: with_rows(rows, size, [(at + i, t) for i, t in enumerate(tracks)]),
            lambda rows, size: without(rows, size, [x for x in find(rows, new) if x is not None]),
            "added", lambda: self.queue_songs(tracks, next_, before if spot is None or spot["uri"] is None else next(
                iter(find_rows(self.queue_mine(), [(spot["uri"], at)])), None if before is None else at)))

    def queue_remove(self, entries: list) -> None:
        """Some of the app's own songs out of the queue. entries: rows of the
        queue's page as they were when they were picked; the queue may have
        moved on since."""
        gone = [x for x in entries if x.get("role") == "mine" and x.get("uri")]
        if gone:
            rows = [{"uri": x["uri"], "pos": x["index"]} for x in gone]
            clean = {x["index"]: bare(x) for x in gone}
            self.queue_change(
                f"Took {names(gone)} out of the queue", {"op": "take", "rows": rows},
                lambda r: {"op": "put", "rows": [{"pos": x["pos"], "track": x["track"]} for x in r["taken"]]},
                lambda now, size: without(now, size, [x for x in find(now, rows) if x is not None]),
                lambda now, size: with_rows(now, size, list(clean.items())),
                "taken", lambda: self.queue_remove(entries),
                lambda taken: f"Took {names([x['track'] for x in taken])} out of the queue")

    def queue_clear(self) -> None:
        """Everything the user added, as the queue is now: a view that is not
        on screen may be hours old."""
        def known(rows) -> None:
            if rows is not None and not rows:
                self.flash("You have added nothing to the queue")
                return
            rows = [bare(t) for t in rows or []]
            self.queue_change(
                f"Cleared the queue, {songs(len(rows))}" if rows else "Cleared the queue", {"op": "clear"},
                lambda r: {"op": "put", "rows": [{"pos": x["pos"], "track": x["track"]} for x in r["taken"]]},
                lambda now, size: ([], 0), lambda now, size: with_rows(now, size, list(enumerate(rows))),
                "taken", self.queue_clear, lambda taken: f"Cleared the queue, {songs(len(taken))}")
        self.queue_now(known)

    def queue_move(self, rows: list, before: int) -> None:
        """The app's own songs `rows` to before its song `before`, as the view in use shows them."""
        mine = [bare(t) for t in self.queue_mine()]
        rows = sorted({r for r in rows if 0 <= r < len(mine)})
        before = max(0, min(before, len(mine)))
        pairs = together(rows, before)
        if not rows or all(a == b for a, b in pairs):
            return
        marks = [(mine[i]["uri"], i) for i in rows]
        below = (mine[before]["uri"], before) if before < len(mine) else None
        self.queue_change(
            f"Moved {names([mine[i] for i in rows])}",
            {"op": "shift", "rows": [{"uri": mine[i]["uri"], "pos": i} for i in rows],
             "before": {"pos": before, "uri": mine[before]["uri"] if before < len(mine) else None}},
            lambda r: {"op": "shift", "if_there": True,
                       "rows": [{"uri": m["uri"], "pos": m["to"], "to": m["from"]} for m in r["moved"]]},
            lambda now, size: (reordered(now, size, pairs), size) if size == len(mine) else (now, size),
            lambda now, size: (reordered(now, size, [(b, a) for a, b in pairs]), size) if size == len(mine)
            else (now, size), "moved", lambda: self.move_again(self.queue_mine(), marks, below, before, self.queue_move))

    # ---------- songs let go over something ----------

    def dropped_on_playlist(self, tracks: list, p: dict) -> None:
        self.add_to_playlist(p, tracks)

    def dropped_in_list(self, page, tracks: list, source: dict, row: int) -> None:
        """Between the rows of an open playlist: its own songs move there,
        others are put in."""
        if not isinstance(page, PlaylistPage):
            return
        if source.get("kind") == "playlist" and source.get("id") == page.playlist.get("id"):
            marks = list(zip([t.get("uri") for t in tracks], source.get("rows") or []))
            self.move_in_playlist(page, find_rows(page.model.tracks, marks), row)    # the list may be another by now
        else:
            self.add_to_playlist(page.playlist, tracks, before=row)

    def dropped_in_queue(self, tracks: list, source: dict, before: int) -> None:
        if source.get("kind") == "queue":
            marks = list(zip([t.get("uri") for t in tracks], source.get("rows") or []))
            self.queue_move(find_rows(self.queue_mine(), marks), before)
        else:
            self.queue_songs(tracks, before=before)

    # ---------- another login ----------

    def forget_account(self) -> None:
        """The login changed: what the last account did cannot be undone (it
        would go into the new one's library), and nothing of it is still sent."""
        self.changes.forget()
        for page in (self.side_queue, self.roots["queue"], *self.page_cache.values()):
            self.hold_reads(page, False)            # no answer comes any more that would do it
        self.kept_rows = {}
        self.__dict__.pop("seen_lists", None)
        self.__dict__.pop("listed", None)
        self.recount.clear()

    # ---------- the lists follow the library ----------

    def library_moved(self, kind: str) -> None:
        """Something of the library is different now (read again, or changed
        here): the pages and the sidebar show it, keeping their place."""
        items = self.library.data[kind]
        if kind == "playlists":
            page = self.roots["playlists"]
            page.populate({"items": items, "updated": 1}, None)
            self.show_side_playlists()
            self.follow_lists(items)
        else:
            page = self.roots[{"liked": "liked"}.get(kind, kind)]
            if page.loaded:
                page.populate({"items": items, "updated": 1}, None)
        self.finder_index = None
        for kept in self.page_cache.values():
            if isinstance(kept, AlbumPage):
                continue
            if kind == "liked" and hasattr(kept, "find_liked") and kept.loaded:
                kept.liked = kept.find_liked(kept.artist)
                kept.show_songs(kept.shows if kept.liked or kept.shows != "liked" else "few")

    def follow_lists(self, items: list) -> None:
        """A playlist that is open here and became another one elsewhere (the
        phone, a second window, a copy the background player put back late)
        is read again: its snapshot in the library says so."""
        before, now = self.__dict__.get("listed") or {}, {p.get("id"): p.get("snapshot_id") for p in items}
        self.listed, skipped = now, False
        for pid, snapshot in now.items():
            page = self.playlist_page(pid)
            if page is not None and before.get(pid) not in (None, snapshot) and (self.changes.busy or not page.answered):
                now[pid], skipped = before[pid], True       # not looked at now: the difference stays to be seen
                continue
            if page is None or not snapshot or before.get(pid) in (None, snapshot) or not page.answered \
                    or page.playlist.get("snapshot_id") in (None, snapshot) or self.changes.busy:
                continue
            if page is self.current_page():
                page.load(self.client)
            else:
                page.stale = True
        self.lists_skipped = skipped

    def look_again(self) -> None:
        """No change is under way any more: the lists follow_lists passed over."""
        if self.__dict__.get("lists_skipped"):
            self.lists_skipped = False
            self.follow_lists(self.library.data["playlists"])

    @staticmethod
    def song_words(t: dict) -> str:
        return f"{t.get('name') or ''} by {artist_names(t)}"
