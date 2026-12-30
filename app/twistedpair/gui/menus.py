"""The window's menus: the item menu (about the song, songs, playlist, album
or artist under the cursor, and nothing else), the page's own lines in one
submenu of it, and the app menu (pages, playback, the list, the view, the
window). Everything the app can do is in one of the two, or in the finder,
which is made from the same list of commands (commands()).

Part of MainWindow, apart from it to keep both readable.
"""

import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QListWidget, QTreeWidget

from . import drag
from .. import launch
from . import keys as keymod
from .drag import songs
from .spoken import WORDS, ShowPage
from .pages import is_spoken, play_all_of, ArtistPage, HomePage, PlaylistPage, TrackListPage, TrackTable, album_with_id, artist_names, liked_as

REPEAT_WORDS = ("off", "the list", "this song")
SLEEP = (("off", "Off"), ("end_of_track", "At the end of this song"), ("15", "15 minutes"), ("30", "30 minutes"),
         ("60", "60 minutes"))


class Menus:
    # ---------- showing one ----------

    def new_menu(self):
        menu = keymod.Menu(self)
        self.last_menu = menu               # kept while it is open (it is not modal)
        return menu

    def menu_at_cursor(self, menu, at=None, by_key: bool = False) -> None:
        """Shown without blocking: at the mouse for a click; by key under the
        row the cursor is on, its first line chosen."""
        self.last_menu = menu
        if at is not None:
            menu.popup_by_key(at) if by_key else menu.popup(at)
            return
        w = QApplication.focusWidget()
        r = None
        if isinstance(w, TrackTable) and w.currentIndex().isValid():
            r = w.visualRect(w.currentIndex().siblingAtColumn(1))
        elif isinstance(w, (QListWidget, QTreeWidget)) and w.currentItem() is not None:
            r = w.visualItemRect(w.currentItem())
        if r is not None:
            at = w.viewport().mapToGlobal(r.bottomLeft() + QPoint(24, 0))       # under the row, as a click would
        else:
            at = w.mapToGlobal(w.rect().center()) if w is not None else self.mapToGlobal(self.rect().center())
        menu.popup_by_key(at)

    def item_menu_at(self, page, view, pos) -> None:
        """A right click: that row's item menu, at the mouse. Where no row is,
        the page's own lines, or the app menu for a page without any."""
        index = view.indexAt(pos) if hasattr(view, "indexAt") else None
        at = view.viewport().mapToGlobal(pos) if hasattr(view, "viewport") else view.mapToGlobal(pos)
        if index is not None and not index.isValid():
            menu = self.new_menu()
            self.page_lines(menu, page)
            if menu.actions():
                self.menu_at_cursor(menu, at)
            else:
                self.action_app_menu(at=at)
            return
        view.setFocus()
        page.select_at(view, pos)
        self.action_item_menu(at=at, of=page)

    def bar_menu(self, pos) -> None:
        """A right click on the bar: on the song (its name, the artists, the
        cover, the lyric line) the song's item menu; anywhere else the app
        menu, so the mouse reaches it too."""
        child = self.nowplaying.childAt(pos)
        np = self.nowplaying
        if child in (np.title, np.heart, np.sub, np.cover, np.lyric_label, np.big) or self.mini:
            self.playing_menu()
        else:
            self.action_app_menu(at=QCursor.pos())

    def bare_menu(self, at) -> None:
        """The right button on the mini-player that is only its picture."""
        now, menu = self.current_song(), keymod.Menu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction("Show the controls\ta double click", self.action_mini_bare)
        menu.addAction("Back to the big window", self.leave_mini)
        menu.addSeparator()
        for what, name in (("cover", "Cover"), ("video", "Video"), ("visuals", "Visuals")):
            entry = menu.addAction(name, lambda w=what: self.show_screen(w))
            entry.setEnabled(self.picture != what)
        if self.picture == "visuals":
            menu.addAction("Another visual", lambda: self.stage.next_form(1))
        menu.addAction("Lyrics: " + ("on" if self.cfg.get("mini_lyrics", True) else "off"), self.action_toggle_mini_lyrics)
        if now.get("uri"):
            menu.addSeparator()
            menu.addAction("Play" if now.get("paused") else "Pause", self.action_toggle_play)
            menu.addAction("Next song", self.action_next_track)
            menu.addAction("Previous song", self.action_prev_track)
            menu.addAction("Unlike this song" if now.get("liked") else "Like this song", self.action_like_playing)
        menu.popup(at)

    def playing_menu(self) -> None:
        """The playing song's item menu (a click on its name, or a right
        click on it in the bar)."""
        now = self.current_song()
        if now.get("uri"):
            self.action_item_menu(at=QCursor.pos(), item=("track", now))
        elif self.mini:                         # its way back when there is no room for the word
            self.action_app_menu(at=QCursor.pos())
        else:
            self.flash("Nothing playing")

    # ---------- the item menu ----------

    def action_item_menu(self, at=None, item=None, of=None, by_key: bool = False) -> None:
        """of: the page a row was clicked on (the queue beside the list is a
        page of its own); by key, the one the keys are in."""
        page = of or self.page_in_use()
        chosen = []
        if item is not None:
            kind, x = item
        else:
            focus = QApplication.focusWidget()
            if focus is self.side and self.side.current():
                d = self.side.current()
                kind, x = ("folder", {"name": d["folder"]}) if "folder" in d else ("playlist", d)
                page = None
            elif page and page.isAncestorOf(focus or page):
                kind, x = page.selected()
                chosen = page.chosen_tracks() if kind == "track" else []
            else:
                kind, x = None, None
        menu = self.new_menu()
        menu.opened_by = "item_menu"
        fallback = kind is None and not (page is not None and (page.more_words() or page.page_item()[0]))
        if fallback:                            # no row under the cursor: the playing song, by its name
            now = self.current_song()
            kind, x = ("track", now) if now.get("uri") else (None, None)
            if kind:
                menu.addAction(f"Playing: {x.get('name')}").setEnabled(False)
        if kind == "track" and len(chosen) > 1 and any(is_spoken(t) for t in chosen):
            chosen = []                         # one after the other: what is done with several is for songs
        if kind == "track" and len(chosen) > 1:
            self.songs_menu(menu, chosen, page)
        elif kind == "track":
            self.track_menu(menu, x, page if item is None and not fallback else None)
        elif kind == "album":
            self.album_menu(menu, x)
        elif kind in ("show", "audiobook"):
            self.show_menu(menu, x)
        elif kind == "mix":
            self.mix_menu(menu, x)
        elif kind == "artist":
            self.artist_menu(menu, x)
        elif kind == "playlist":
            self.playlist_menu(menu, x)
        elif kind == "folder":
            menu.addAction("Remove the folder (its playlists stay)", lambda: self.remove_folder(x["name"]))
        elif kind == "device":
            menu.addAction("Play here", lambda: self.open_item("device", x))
        elif kind == "queue_item":
            self.queue_menu(menu, x)
        if item is None and page is not None:
            self.page_lines(menu, page, under=bool(menu.actions()))
        if self.mini:                           # a small one has no room for the word "back"
            menu.addSeparator()
            menu.addAction("Leave the mini-player", self.leave_mini)
        if not menu.actions():
            self.flash("Nothing is chosen")
            return
        self.menu_at_cursor(menu, at, by_key)

    def page_lines(self, menu, page, under: bool = False) -> None:
        """What can be done with the page itself (this playlist, this album):
        in a submenu under an item's own lines, else the lines alone."""
        if page is None:
            return
        for label, fn in page.more_words():     # what stands on the page as words, for the keys
            menu.addAction(label[:1].upper() + label[1:], fn)
        if isinstance(page, HomePage):          # the keys' way to fold Home's sections (a click on a title is the mouse's)
            if menu.actions():
                menu.addSeparator()
            for key, title in page.SECTIONS:
                folded = key in page.hidden
                menu.addAction(f"{'Show' if folded else 'Hide'} {title.lower()}", lambda k=key: page.toggle(k))
            return
        kind, x = page.page_item()
        if kind not in ("album", "artist", "playlist", "show", "audiobook", "mix"):
            return
        into = menu
        if under:
            menu.addSeparator()
            into = menu.addMenu(f"This {'podcast' if kind == 'show' else kind}")
        {"album": self.album_menu, "mix": self.mix_menu, "show": self.show_menu, "audiobook": self.show_menu, "artist": self.artist_menu, "playlist": self.playlist_menu}[kind](into, x, here=True)

    def mix_menu(self, menu, x: dict, here: bool = False) -> None:
        tracks = x.get("tracks") or []
        menu.addAction("Play the mix", lambda: self.play_whole(play_all_of(tracks, None, False), False, x["name"], self.current_page() if here else None))
        if not here:
            menu.addAction("Open the mix", lambda: self.open_item("mix", x))
        menu.addAction("Add to queue", lambda: self.queue_songs(tracks))
        menu.addAction("Keep it as a playlist...", lambda: self.new_playlist(tracks))

    def show_menu(self, menu, x: dict, here: bool = False) -> None:
        what = WORDS.get(x.get("type"), WORDS["show"])[0]
        menu.addAction(f"Play the {what}", lambda: self.play_whole({"context_uri": x["uri"]}, False, x.get("name", "")))
        if not here:
            menu.addAction(f"Open the {what}", lambda: self.open_item(x.get("type") or "show", x))
        menu.addSeparator()
        saved = self.show_saved(x)
        menu.addAction(f"Remove from your {what}s" if saved else f"Save to your {what}s", lambda: self.save_show(x, not saved))
        menu.addAction("Copy link", lambda: self.copy_link("show" if what == "podcast" else "audiobook", x.get("id")))

    def episode_menu(self, menu, t: dict, page) -> None:
        menu.addAction("Play next", lambda: self.queue_songs([t], next_=True))
        menu.addAction("Add to queue", lambda: self.queue_songs([t]))
        show = {**self.show_of(t), "artists": [a for a in t.get("artists") or [] if isinstance(a, dict)]}
        if show.get("id") and not isinstance(page, ShowPage):
            menu.addSeparator()
            menu.addAction(f"Go to {show.get('name')}", lambda: self.open_item(show["type"], show))
        menu.addAction("Copy link", lambda: self.copy_link("episode", t.get("id")))

    def album_menu(self, menu, x: dict, here: bool = False) -> None:
        name = x.get("name", "")
        if x.get("uri"):
            menu.addAction("Play the album", lambda: self.play_whole({"context_uri": x["uri"]}, False, name))
            menu.addAction("Shuffle the album", lambda: self.play_whole({"context_uri": x["uri"]}, True, name))
            menu.addAction("Play next", lambda: self.queue_list("album", x, True))
            menu.addAction("Add to queue", lambda: self.queue_list("album", x, False))
        if here:
            page = self.current_page()
            if getattr(page, "model", None) is not None and page.model.tracks:
                menu.addAction("Add its songs to a playlist...", lambda: self.action_add_to_playlist(page.model.tracks))
        else:
            menu.addAction("Open the album", lambda: self.open_item("album", x))
        menu.addSeparator()
        saved = x.get("id") in self.saved["albums"]
        menu.addAction("Remove from your albums" if saved else "Save to your albums", lambda: self.toggle_saved("album", x))
        for a in [a for a in x.get("artists") or [] if isinstance(a, dict) and a.get("id")][:3]:
            menu.addAction(f"Go to {a.get('name')}", lambda a=a: self.open_item("artist", a))
        menu.addAction("Copy link", lambda: self.copy_link("album", x.get("id")))

    def queue_list(self, kind: str, x: dict, next_: bool) -> None:
        """All songs of an album or a playlist into the queue, from wherever
        its name stands: the open page's songs, else the last read, else asked."""
        page = self.page_cache.get((kind, x.get("id")))
        if page is not None and page.loaded and page.model.tracks:
            self.queue_songs(page.model.tracks, next_=next_)
            return
        self.flash(f"Reading {x.get('name')}...")

        def fresh(result, error) -> None:
            if error is not None:
                self.flash(f"{x.get('name')} did not load. {error}", "error")
            elif not (result or {}).get("tracks"):
                self.flash(f"{x.get('name')} has no songs to queue")
            else:
                self.queue_songs(result["tracks"], next_=next_)

        def kept(result, error) -> None:
            if error is None and (result or {}).get("tracks"):
                self.queue_songs(result["tracks"], next_=next_)
            else:
                self.client.fetch(f"/api/{kind}/{x['id']}", fresh)
        self.client.fetch(f"/api/{kind}/{x['id']}/kept", kept)

    def artist_menu(self, menu, x: dict, here: bool = False) -> None:
        if not here:
            menu.addAction("Open the artist", lambda: self.open_item("artist", x))
        following = x.get("id") in self.saved["artists"]
        menu.addAction("Unfollow" if following else "Follow", lambda: self.toggle_saved("artist", x))
        liked = self.library.liked_by(x)
        if liked:
            menu.addAction(f"Play {songs(len(liked))} you like", lambda: self.play_whole(
                {"uris": [t["uri"] for t in liked[:100]], "offset": 0}, False, f"your liked songs by {x.get('name')}"))
        menu.addAction("Copy link", lambda: self.copy_link("artist", x.get("id")))

    def track_menu(self, menu, t: dict, page) -> None:
        if is_spoken(t):
            self.episode_menu(menu, t, page)
            return
        self.song_lines(menu, [t])
        menu.addSeparator()
        album = album_with_id(t.get("album"))
        if album.get("id") and not (page is not None and page.page_item()[1] is not None
                                    and page.page_item()[1].get("id") == album["id"]):
            menu.addAction("Go to the album", lambda: self.open_item("album", album))
        here = page.page_item()[1].get("id") if isinstance(page, ArtistPage) else None
        for a in self.artist_links(t)[:3]:
            if a.get("id") != here:
                menu.addAction(f"Go to {a.get('name')}", lambda a=a: self.open_item("artist", a))
        if t.get("uri") and t.get("uri") == self.current_song().get("uri") and self.source_of_now()[1]:
            menu.addAction(f"Go to {self.source_of_now()[0]}, which it plays from", self.go_to_source)
        if self.cfg.get("with_credits", True) and t.get("id") and not t.get("is_local"):
            menu.addAction("Credits...", lambda: self.show_credits(t))
        if self.cfg.get("with_mixes", True) and t.get("id") and not t.get("is_local"):
            menu.addAction("Start a radio", lambda: self.start_radio(t))
        menu.addAction("Copy link", lambda: self.copy_link("track", t.get("id")))
        table = next((x for x in page.tables() if x.hasFocus()), None) if page is not None else None
        if table is not None and table.track_model.rowCount() > 1:
            menu.addAction("Select songs...", lambda: self.start_selecting(table))
        self.remove_lines(menu, [t], page)

    def songs_menu(self, menu, tracks: list, page) -> None:
        """Several songs are chosen: what can be done with all of them."""
        head = menu.addAction(f"{songs(len(tracks))} chosen")
        head.setEnabled(False)
        some = songs(len(tracks)) if len(tracks) <= 100 else f"the first 100 of {songs(len(tracks))}"
        menu.addAction("Play them", lambda: self.play_whole({"uris": [t["uri"] for t in tracks if t.get("uri")][:100],
                                                             "offset": 0}, False, some))
        self.song_lines(menu, tracks)
        menu.addSeparator()
        menu.addAction("Copy links", lambda: self.copy_links(tracks))
        table = next((x for x in page.tables() if x.hasFocus()), None) if page is not None else None
        if table is not None:
            if len(tracks) < table.track_model.rowCount():
                menu.addAction("Select all", table.choose_all)
            menu.addAction("Select none", lambda: self.stop_selecting(table))
        self.remove_lines(menu, tracks, page)

    def song_lines(self, menu, tracks: list) -> None:
        menu.addAction("Play next", lambda: self.queue_songs(tracks, next_=True))
        menu.addAction("Add to queue", lambda: self.queue_songs(tracks))
        menu.addSeparator()
        self.like_lines(menu, tracks)
        menu.addAction("Add to playlist...", lambda: self.action_add_to_playlist(tracks))

    def like_lines(self, menu, tracks: list) -> None:
        """Like or Unlike; both, with how many, when some are liked and some are not."""
        have = sum(liked_as(t, self.saved["tracks"]) is not None for t in tracks)
        rest = len(tracks) - have
        if have and rest:
            menu.addAction(f"Like the {rest} not liked yet", lambda: self.like(tracks, True))
            menu.addAction(f"Unlike the {have} liked", lambda: self.like(tracks, False))
        else:
            menu.addAction("Unlike" if have else "Like", lambda: self.like(tracks))

    def remove_lines(self, menu, tracks: list, page) -> None:
        if isinstance(page, PlaylistPage) and page.can_edit():
            menu.addSeparator()
            if page.can_place():
                rows = [i for i, t in enumerate(page.model.tracks) if any(t is x for x in tracks)]
                n = len(page.model.tracks)
                at = (page.model.tracks[rows[0]].get("uri"), rows[0]) if rows else ()
                marks = [(page.model.tracks[r].get("uri"), r) for r in rows]

                def move(where) -> None:
                    now = drag.find_rows(page.model.tracks, marks)
                    if now:
                        self.move_in_playlist(page, now, where(now, len(page.model.tracks)))
                    else:
                        self.flash("That song is not in this playlist any more")
                if rows and rows[0] > 0:
                    self.move_line(menu, "Move up", at, rows[0] - 1, lambda: move(lambda r, n: max(0, r[0] - 1)))
                    self.move_line(menu, "Move to the top", at, 0, lambda: move(lambda r, n: 0))
                if rows and rows[-1] < n - 1:
                    self.move_line(menu, "Move down", at, rows[-1] + 2 - len(rows), lambda: move(lambda r, n: min(n, r[-1] + 2)))
                    self.move_line(menu, "Move to the bottom", at, n - len(rows), lambda: move(lambda r, n: n))
            else:
                menu.addAction("Show its own order, to move songs", page.own_order)
            menu.addAction("Remove from this playlist", lambda: self.remove_from_playlist(page, tracks))

    def move_line(self, menu, text: str, song: tuple, lands: int, do) -> None:
        """A line that moves a song a step: right after one, the menu's own
        key pressed again does the same once more (R R R moves three rows).
        song: (its uri, its row); lands: the row it goes to. Only that song,
        standing there, is moved again: never another one the cursor went to."""
        last, at = getattr(self, "last_move", (None, 0.0))
        again = last == (text, *song) and time.time() - at < 8

        def run() -> None:
            self.last_move = ((text, song[0], lands), time.time())
            do()
        line = menu.addAction(text + (f"   ({self.key_words('item_menu')} again)" if again else ""), run)
        if again:
            menu.again = line

    def playlist_menu(self, menu, p: dict, here: bool = False) -> None:
        menu.addAction("Play the playlist", lambda: self.play_whole({"context_uri": p["uri"]}, False, p.get("name", "")))
        menu.addAction("Shuffle the playlist", lambda: self.play_whole({"context_uri": p["uri"]}, True, p.get("name", "")))
        if p.get("own") or p.get("collaborative"):      # Spotify lists no songs of other people's playlists
            menu.addAction("Play next", lambda: self.queue_list("playlist", p, True))
            menu.addAction("Add to queue", lambda: self.queue_list("playlist", p, False))
        if not here:
            menu.addAction("Open the playlist", lambda: self.open_item("playlist", p))
        menu.addSeparator()
        pinned = p.get("id") in (self.cfg.get("pinned") or [])
        menu.addAction("Unpin from the sidebar's top" if pinned else "Pin to the sidebar's top",
                       lambda: self.pin_playlist(p))
        folders = menu.addMenu("Put in a folder")
        for name in sorted(self.cfg.get("folders") or {}, key=str.lower):
            folders.addAction(name, lambda n=name: self.file_playlist(p, n))
        folders.addAction("New folder...", lambda: self.file_playlist(p, None))
        if any(p["id"] in ids for ids in (self.cfg.get("folders") or {}).values()):
            folders.addAction("Out of its folder", lambda: self.file_playlist(p, ""))
        menu.addAction("Copy link", lambda: self.copy_link("playlist", p.get("id")))
        menu.addAction("New playlist...", self.new_playlist)
        menu.addSeparator()
        if p.get("own"):
            menu.addAction("Rename...", lambda: self.rename_playlist(p))
            menu.addAction("Describe...", lambda: self.describe_playlist(p))
        if any(x.get("id") == p.get("id") for x in self.library.data["playlists"]):
            menu.addAction("Remove from your playlists...", lambda: self.remove_playlist(p))

    def queue_menu(self, menu, x: dict) -> None:
        role = x.get("role")
        view = self.queue_view_in_use()
        mine = view.list.chosen() if role == "mine" else []
        more = view.list.chosen(role) if role in ("mine", "spotify") else []
        if role == "mine":
            n = len(self.queue_mine())
            some = sorted(mine, key=lambda t: t["index"]) if len(mine) > 1 else [x]
            rows = [t["index"] for t in some]
            marks = [(t.get("uri"), t["index"]) for t in some]
            at = marks[0]
            if len(some) > 1:
                menu.addAction(f"{songs(len(some))} chosen").setEnabled(False)
            else:
                menu.addAction("Play now", lambda: self.open_item("queue_item", x))

            def move(where) -> None:
                now = drag.find_rows(self.queue_mine(), marks)
                if now:
                    self.queue_move(now, where(now, len(self.queue_mine())))
                else:
                    self.flash(f"{x.get('name')} is not in the queue any more")
            if rows[0] > 0 or rows != list(range(len(rows))):
                self.move_line(menu, "Move up", at, max(0, rows[0] - 1), lambda: move(lambda r, n: max(0, r[0] - 1)))
                self.move_line(menu, "Move to the top", at, 0, lambda: move(lambda r, n: 0))
            if rows[-1] < n - 1 or rows != list(range(n - len(rows), n)):
                self.move_line(menu, "Move down", at, rows[-1] + 2 - len(rows), lambda: move(lambda r, n: min(n, r[-1] + 2)))
                self.move_line(menu, "Move to the bottom", at, n - len(rows), lambda: move(lambda r, n: n))
            menu.addAction("Take out of the queue", lambda: self.queue_remove(mine or [x]))
            menu.addSeparator()
        elif role == "spotify":
            if len(more) > 1:
                menu.addAction(f"{songs(len(more))} chosen").setEnabled(False)
            else:
                menu.addAction("Play from here", lambda: self.open_item("queue_item", x))
            menu.addAction("Play next", lambda: self.queue_songs(more or [x], next_=True))
            menu.addAction("Add to queue", lambda: self.queue_songs(more or [x]))
            menu.addSeparator()
        if is_spoken(x) and len(more) <= 1:
            menu.addAction("Go to its podcast", lambda: self.open_item("show", self.show_of(x)))
            menu.addAction("Copy link", lambda: self.copy_link("episode", x.get("id")))
            return
        if len(more) > 1:
            self.like_lines(menu, more)
            menu.addAction("Add to playlist...", lambda: self.action_add_to_playlist(more))
        else:
            menu.addAction("Unlike" if liked_as(x, self.saved["tracks"]) is not None else "Like", lambda: self.like([x]))
            menu.addAction("Add to playlist...", lambda: self.action_add_to_playlist([x]))
            album = album_with_id(x.get("album"))
            if album.get("id"):
                menu.addAction("Go to the album", lambda: self.open_item("album", album))
            for a in self.artist_links(x)[:3]:
                menu.addAction(f"Go to {a.get('name')}", lambda a=a: self.open_item("artist", a))
            menu.addAction("Copy link", lambda: self.copy_link("track", x.get("id")))
        if (self.state or {}).get("queue_count"):
            menu.addSeparator()
            menu.addAction("Clear what you added", self.queue_clear)

    # ---------- the app menu ----------

    def action_app_menu(self, at=None) -> None:
        menu = self.new_menu()
        menu.opened_by = "app_menu"
        if not (self.state or {}).get("logged_in", True):
            menu.addAction("Log in to Spotify...", self.show_setup)
            menu.addSeparator()
        offer = self.band_offer()
        if offer:
            menu.addAction(offer[0], offer[1])
        find = menu.addAction("Find or do anything...", self.action_find_anything)
        menu.again = find                       # the key that opened the menu, pressed again, is this line
        undo = menu.addAction(f"Undo: {self.changes.done[-1].label}" if self.changes.done else "Undo", self.action_undo)
        undo.setEnabled(bool(self.changes.done))
        if self.changes.can_try_again:
            menu.addAction("Try the last change again", self.action_change_again)
        if self.changes.undone:
            menu.addAction(f"Redo: {self.changes.undone[-1].label}", self.action_redo)
        menu.addSeparator()
        go = menu.addMenu("Go to")
        go.addAction("Back", self.history_back).setEnabled(self.history_at > 0)
        go.addAction("Forward", self.history_forward).setEnabled(self.history_at < len(self.history) - 1)
        go.addSeparator()
        for key, name in self.page_names():
            go.addAction(name, lambda k=key: (self.goto(k), self.focus_page()))
        now = self.current_song()
        play = menu.addMenu("Playback")
        play.addAction("Shuffle: " + ("on" if now.get("shuffle") else "off"), self.action_toggle_shuffle)
        play.addAction("Repeat: " + REPEAT_WORDS[now.get("repeat_mode") or 0], self.action_cycle_repeat)
        play.addAction(self.mute_words(), self.action_toggle_mute)
        sleep = play.addMenu("Sleep timer")
        for what, label in SLEEP:
            sleep.addAction(label, lambda w=what: self.set_sleep(w))
        sleep.addAction("Other...", lambda: self.set_sleep(self.ask_text("Sleep timer", "Minutes", ok="start")))
        if self.source_of_now()[1]:
            play.addAction(f"Go to {self.source_of_now()[0]}, which plays", self.go_to_source)
        self.list_menu(menu.addMenu("List"))
        self.view_menu(menu.addMenu("View"))
        win = menu.addMenu("Window")
        win.addAction("Leave the mini-player" if self.mini else "Mini-player", self.action_mini_player)
        win.addAction("Mini-player with its controls" if self.mini and self.nowplaying.bare else
                      "Mini-player, the picture alone", self.action_mini_bare)
        win.addAction("Leave full screen" if self.isFullScreen() else "Full screen", self.action_full_screen)
        win.addAction("Keep on top: " + ("on" if self.cfg.get("on_top") else "off"), self.action_toggle_on_top)
        win.addAction("Restore" if self.isMaximized() else "Maximize",
                      lambda: self.showNormal() if self.isMaximized() else self.showMaximized())
        win.addAction("Minimize", self.showMinimized)
        menu.addSeparator()
        menu.addAction("All keys", self.action_show_keys)
        menu.addAction("Messages", self.action_messages)
        menu.addAction("Quit (music keeps playing)", self.close)
        menu.addAction("Quit and stop the music", self.quit_and_stop)
        self.menu_at_cursor(menu, at)

    def band_offer(self):
        """What the band's word does now, when no other line of the menus does
        it: ("Try again", function)."""
        word = self.band_word.text() if not self.band_word.isHidden() else ""
        if self.trouble:
            return "Try again", self.action_try_again
        return (word[:1].upper() + word[1:], self.band_do) if word in ("try again", "start it") and self.band_do else None

    def list_menu(self, lst) -> None:
        page = self.current_page()
        table = isinstance(page, TrackListPage)
        title = getattr(page, "page_title", "")
        words = getattr(page, "action_words", {})
        lst.addAction(f"Play all of {title}", lambda: self.play_all(page, False)).setEnabled("play" in words)
        lst.addAction(f"Shuffle all of {title}", lambda: self.play_all(page, True)).setEnabled("shuffle" in words)
        lst.addSeparator()
        for label, fn in page.more_words() if page is not None else []:
            lst.addAction(label[:1].upper() + label[1:], fn)
        lst.addAction("Filter this list", self.action_filter).setEnabled(page is not None and page.can_filter())
        lst.addAction("Sort by the next column" if table else "The next order", self.action_sort_column).setEnabled(
            self.sorts(page))
        lst.addAction("Reverse the order", self.action_sort_reverse).setEnabled(self.sorts(page))
        lst.addAction("Select songs...", lambda: self.start_selecting(page.table)).setEnabled(
            table and page.model.rowCount() > 0)
        lst.addSeparator()
        lst.addAction("New playlist...", self.new_playlist)
        lst.addAction("Reload your library from Spotify", self.reload_library)

    def view_menu(self, view) -> None:
        view.addAction("Visuals (full window)", self.action_visuals)
        view.addAction("All lyrics", self.action_lyrics_view)
        view.addSeparator()
        side = self.lyrics_side.isVisible()
        view.addAction("Side panel: " + ("shown" if side else "hidden"), self.action_toggle_lyrics)
        view.addAction("Side panel shows: " + ("the queue" if self.side_shows == "queue" else "the lyrics"),
                       lambda: self.show_side("lyrics" if self.side_shows == "queue" else "queue"))
        view.addAction("Lyric line in the bar: " + ("on" if self.cfg.get("bar_lyric", True) else "off"),
                       self.action_toggle_bar_lyric)
        view.addAction("Lyrics over the mini-player's picture: " + ("on" if self.cfg.get("mini_lyrics", True) else "off"),
                       self.action_toggle_mini_lyrics)
        view.addAction("Video: " + ("on (where the cover is)" if self.video is not None and self.video.on else "off"),
                       self.action_toggle_video)
        view.addAction("Close the video window" if launch.find_video_window() else "Video in a window of its own",
                       self.action_video_window)
        view.addSeparator()
        view.addAction("Sidebar: " + ("shown" if self.sidebar.isVisible() else "hidden"), self.action_toggle_sidebar)
        view.addAction("Playlists in the sidebar: " + ("shown" if self.cfg.get("side_playlists", True) else "hidden"),
                       lambda: self.change_setting("side_playlists", not self.cfg.get("side_playlists", True)))
        view.addAction("Key hints: " + ("shown" if self.hints.isVisible() else "hidden"), self.action_toggle_hints)
        size = view.addMenu(f"Text size: {self.text_size()}")
        size.addAction("Larger", lambda: self.resize_text(1))
        size.addAction("Smaller", lambda: self.resize_text(-1))
        size.addAction("As usual", lambda: self.resize_text(0))
        view.addAction("Theme...", self.action_choose_theme)
        view.addAction(f"Layout: {dict(self.layout_names()).get(self.layout_key, '')}...", self.action_choose_layout)

    def mute_words(self) -> str:
        now = self.current_song()
        if now.get("volume") == 0 and self.volume_before_mute:
            return f"Sound back (it was {self.volume_before_mute} %)"
        return "Mute"

    # ---------- everything the app can do, for the finder ----------

    def commands(self) -> list:
        """[(what it is called, words that find it too, the keymap action or
        None, what to run)]: said as it stands now ("Shuffle: turn off")."""
        now = self.current_song()
        page = self.current_page()
        title = getattr(page, "page_title", "")
        words = getattr(page, "action_words", {})
        mode = now.get("repeat_mode") or 0
        out = [
            ("Pause" if now.get("uri") and not now.get("paused") else "Play", "resume stop music", "toggle_play",
             self.action_toggle_play),
            ("Next song", "skip forward", "next_track", self.action_next_track),
            ("Previous song", "back", "prev_track", self.action_prev_track),
            ("Turn shuffle off" if now.get("shuffle") else "Turn shuffle on", "random mix order", None,
             self.action_toggle_shuffle),
            (f"Repeat {('the list', 'this song', 'nothing')[mode]}", "loop again", None, self.action_cycle_repeat),
            (self.mute_words(), "silence sound volume", None, self.action_toggle_mute),
            *([] if is_spoken(now) else [
                ("Unlike this song" if now.get("liked") else "Like this song", "heart favourite save", "like_playing",
                 self.action_like_playing),
                ("Add this song to a playlist...", "save put", None, lambda: self.action_add_to_playlist([now]))]),
            ("Visuals", "visualizer visualiser full window bars spectrum tunnel show", None, self.action_visuals),
            ("Lyrics", "words text karaoke", "lyrics_view", self.action_lyrics_view),
            ("Mini-player", "small window on top", "mini_player", self.action_mini_player),
            ("Mini-player, the picture alone", "bare borderless frameless without controls", None, self.action_mini_bare),
            ("Video", "clip picture beats", "toggle_video", self.action_toggle_video),
            ("New playlist...", "make create", None, self.new_playlist),
            ("Theme...", "colours colors dark light mode look appearance", None, self.action_choose_theme),
            ("Layout...", "arrange panels tabs classic framed desktop", None, self.action_choose_layout),
            ("Larger text", "zoom in bigger font size", None, lambda: self.resize_text(1)),
            ("Smaller text", "zoom out font size", None, lambda: self.resize_text(-1)),
            ("Text size as usual", "zoom reset font normal", None, lambda: self.resize_text(0)),
            ("Leave full screen" if self.isFullScreen() else "Full screen", "maximize whole", None, self.action_full_screen),
            ("Do not keep on top" if self.cfg.get("on_top") else "Keep on top", "pin window above", None,
             self.action_toggle_on_top),
            ("Hide the sidebar" if self.sidebar.isVisible() else "Show the sidebar", "pages left", None,
             self.action_toggle_sidebar),
            ("Hide the side panel" if self.lyrics_side.isVisible() else "Show the side panel", "right lyrics cover", None,
             self.action_toggle_lyrics),
            ("Show the queue beside the list", "up next side panel", None, lambda: self.show_side("queue")),
            ("Show the lyrics beside the list", "side panel words", None, lambda: self.show_side("lyrics")),
            ("Clear what you added to the queue", "empty", None, self.queue_clear),
            ("Filter this list", "find search narrow", None, self.action_filter),
            ("Messages", "log errors what happened", None, self.action_messages),
            ("All keys", "shortcuts keyboard help", "show_keys", self.action_show_keys),
            ("Reload your library from Spotify", "refresh sync update", None, self.reload_library),
            ("Quit (music keeps playing)", "close exit", "quit", self.close),
            ("Quit and stop the music", "exit close end", None, self.quit_and_stop),
        ]
        for what, label in SLEEP:
            out.append((f"Sleep timer: {label[0].lower() + label[1:]}", "stop after minutes bed", None,
                        lambda w=what: self.set_sleep(w)))
        if "play" in words:
            out.insert(3, (f"Play all of {title}", "list", None, lambda: self.play_all(page, False)))
        if "shuffle" in words:
            out.insert(4, (f"Shuffle all of {title}", "random list", None, lambda: self.play_all(page, True)))
        if self.source_of_now()[1]:
            out.insert(3, (f"Go to {self.source_of_now()[0]}, which plays", "current list context", None,
                           self.go_to_source))
        if self.changes.done:
            out.insert(0, (f"Undo: {self.changes.done[-1].label}", "take back revert", None, self.action_undo))
        if self.changes.can_try_again:
            out.insert(0, ("Try the last change again", "retry", None, self.action_change_again))
        if self.changes.undone:
            out.insert(1, (f"Redo: {self.changes.undone[-1].label}", "again", None, self.action_redo))
        if self.band_offer():
            out.insert(0, (self.band_offer()[0], "again retry", None, self.band_offer()[1]))
        if not (self.state or {}).get("logged_in", True):
            out.insert(0, ("Log in to Spotify...", "sign in setup account", None, self.show_setup))
        return out

    @staticmethod
    def song_note(t: dict) -> str:
        return f"song, {artist_names(t)}"
