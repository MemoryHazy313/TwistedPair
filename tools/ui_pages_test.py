"""Headless test of the UI against the running daemon.

Playback commands and library changes are intercepted and recorded, never
sent, so this changes nothing on the account and does not touch playback.
Nothing asks Spotify's Web API either: search, albums, artists, playlists,
devices and the queue come from tools/offline_spotify.py (stand-ins built
from the daemon's cached library), so repeated runs cannot get the app
rate-limited.
Usage: .venv\\Scripts\\python tools\\ui_pages_test.py
"""

import asyncio
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import config, ui, views  # noqa: E402
from twistedpair.client import DaemonError  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from offline_spotify import LiveCall, OfflineSpotify  # noqa: E402
from textual import events  # noqa: E402
from textual.screen import ModalScreen  # noqa: E402

# The test must not change the user's settings (last page, layout toggles, window).
config.update = lambda **changes: None
config.save = lambda cfg: None

# Keys follow their place on the keyboard, read from the layout active on the
# user's PC at the moment: the checks below assume the US layout, whatever the
# user is typing in right now (a Russian layout turned "." into the search key).
from twistedpair import keylayout  # noqa: E402
_us = next((h for h in keylayout.installed_layouts() if (h or 0) & 0xFFFF == 0x0409), None)
if _us:
    keylayout.active_layout = lambda: _us
else:
    print("NOTE  no US keyboard layout installed: key checks run on the live layout")

sent, actions, posted = [], [], []
failed = 0

# Safety net: no POST from the UI reaches the real daemon (playback, sleep
# timer, queue, library, shutdown); reads pass through.
_real_call = ui.daemon_call


offline = OfflineSpotify()
live_calls = []


def _guarded_call(port, method, path, body=None, timeout=5):
    if method != "GET":
        posted.append((path, body))
        return {}
    try:
        faked = offline.answer(path, lambda p: _real_call(port, "GET", p, None, timeout))
    except LiveCall as e:
        live_calls.append(str(e))
        raise DaemonError(str(e))
    if faked is not None:
        return faked
    return _real_call(port, method, path, body, timeout)


ui.daemon_call = _guarded_call


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:52} {detail}")


copied, logins = [], []
ui.links.copy_text = lambda text: copied.append(text) or True      # never the user's clipboard


class TestApp(ui.TwistedPairApp):
    def send(self, name, arg=None):
        sent.append((name, arg))

    def start_login(self):
        logins.append(1)                # never opens the browser
        return "https://accounts.spotify.com/authorize?test"

    def library_action(self, payload, then=None, on_error=None, done_msg="", path="/api/library/action"):
        actions.append({**payload, "_path": path})
        if then:                    # pretend the daemon succeeded
            then(None)


async def wait_loaded(pilot, page, secs=30):
    for _ in range(int(secs / 0.25)):
        if page.loaded:
            return True
        await pilot.pause(0.25)
    return False


def option_index(screen, text):
    from textual.widgets import OptionList
    menu = screen.query_one(OptionList)
    return next(i for i in range(menu.option_count) if text in str(menu.get_option_at_index(i).prompt))


async def choose(pilot, app, text, key="enter"):
    """Pick the menu entry containing `text` on the open menu screen."""
    from textual.widgets import OptionList
    app.screen.query_one(OptionList).highlighted = option_index(app.screen, text)
    await pilot.press(key)
    await pilot.pause(0.4)


def rows(page):
    return page.query_one(views.RowTable).row_count


async def main():
    app = TestApp()
    async with app.run_test(size=(150, 42)) as pilot:
        await pilot.pause(1.0)

        # Liked Songs
        app.goto("liked")
        page = app.current_page()
        check("Liked Songs loads", await wait_loaded(pilot, page), f"{rows(page)} rows")
        check("Liked Songs has all songs", rows(page) == len(page.tracks) and rows(page) > 0)
        page.focus_main()
        await app.run_action("filter")
        await pilot.pause(0.2)
        for ch in "bones":
            await pilot.press(ch)
        await pilot.pause(0.3)
        n_filtered = rows(page)
        check("filter (app menu) narrows the list", 0 < n_filtered < len(page.tracks), f"{n_filtered} match 'bones'")
        check("typing in the filter sends no playback keys", not sent, f"sent={sent}")
        await pilot.press("escape")
        await pilot.pause(0.3)
        check("Esc clears the filter", rows(page) == len(page.tracks))
        await app.run_action("sort_column")
        await pilot.pause(0.3)
        first = page.tracks[page.view[0]]["name"].lower()
        check("sort (app menu) by title", page.sort == "title" and first <= page.tracks[page.view[-1]]["name"].lower(),
              f"first: {first[:30]}")
        await app.run_action("sort_reverse")
        await pilot.pause(0.3)
        check("reverse (app menu)", page.reverse is True)
        page.sort, page.reverse = None, False
        page.rebuild()
        page.focus_main()
        await pilot.press("down", "enter")
        await pilot.pause(0.3)
        check("Enter plays from that track in the Liked context",
              sent and sent[-1][0] == "play_context" and sent[-1][1].get("context_uri") == "liked",
              f"offset {sent[-1][1].get('offset_uri') if sent else None}")
        # hot keys, both hands
        table = page.query_one(views.RowTable)
        row0 = table.cursor_row
        await pilot.press("s")
        await pilot.press("down")
        await pilot.pause(0.1)
        check("s and down move down", table.cursor_row == row0 + 2, f"{row0} -> {table.cursor_row}")
        await pilot.press("w")
        await pilot.press("up")
        await pilot.pause(0.1)
        check("w and up move up", table.cursor_row == row0)
        n0 = len(sent)
        await pilot.press("d")
        await pilot.pause(0.2)
        await pilot.press("right")
        await pilot.pause(0.2)
        check("d and right play the selected song", [c[0] for c in sent[n0:]] == ["play_context", "play_context"])
        for key, want in (("e", "next"), ("full_stop", "next"), ("q", "prev"), ("comma", "prev")):
            app.pending_track = app.skip_plan = None    # earlier presses were never sent, nothing to wait for
            n0 = len(sent)
            await pilot.press(key)
            await pilot.pause(0.5)
            check(f"{key} skips ({want})", [c[0] for c in sent[n0:]][:1] in ([want], ["skip_to"]),
                  f"{sent[n0:]}")
        app.pending_track = app.skip_plan = None
        n0 = len(sent)
        await pilot.press("space")
        await pilot.pause(0.2)
        check("space plays or pauses", sent[n0:] == [("toggle", None)])
        await pilot.press("r")
        await pilot.pause(0.3)
        check("r opens the item menu for the selected song", isinstance(app.screen, views.MenuScreen)
              and "Add to queue" in str(app.screen.query_one("#menu-foot").render()) or
              isinstance(app.screen, views.MenuScreen))
        await choose(pilot, app, "Add to queue")
        check("...Add to queue adds it", actions and actions[-1]["op"] == "add"
              and actions[-1]["_path"] == "/api/queue/action", actions[-1]["track"]["name"][:30] if actions else "")
        await pilot.press("m")
        await pilot.pause(0.3)
        check("m opens the item menu too", isinstance(app.screen, views.MenuScreen))
        await choose(pilot, app, "Play next", key="right")
        check("...Play next, chosen with right", actions[-1]["op"] == "play_next")
        await pilot.press("r")
        await pilot.pause(0.3)
        await pilot.press("r")
        await pilot.pause(0.3)
        check("the menu key closes its menu", not isinstance(app.screen, views.MenuScreen))
        await pilot.press("g")
        await pilot.pause(0.3)
        check("g opens the app menu", isinstance(app.screen, views.MenuScreen)
              and option_index(app.screen, "Shuffle") >= 0)
        from textual.widgets import OptionList as _OL
        menu_list = app.screen.query_one(_OL)
        for _ in range(40):
            await pilot.press("s")
        await pilot.pause(0.3)
        cursor_row = menu_list.highlighted - menu_list.scroll_offset.y
        check("the app menu fits the window and scrolls with the cursor",
              menu_list.region.bottom <= app.size.height and menu_list.scroll_offset.y > 0
              and 0 <= cursor_row < menu_list.size.height,
              f"list {menu_list.region}, scrolled {menu_list.scroll_offset.y}, cursor row {cursor_row}")
        for _ in range(40):
            await pilot.press("w")
        await pilot.pause(0.2)
        n0 = len(sent)
        await choose(pilot, app, "Shuffle", key="d")
        check("...its Shuffle entry switches shuffle", any(c[0] == "shuffle" for c in sent[n0:]), f"{sent[n0:]}")
        app.pending_toggles.clear()
        for opener, closer in (("semicolon", "backspace"), ("g", "a"), ("semicolon", "left"), ("g", "escape")):
            await pilot.press(opener)
            await pilot.pause(0.3)
            opened = isinstance(app.screen, views.MenuScreen)
            await pilot.press(closer)
            await pilot.pause(0.3)
            check(f"{opener} opens the app menu, {closer} closes it", opened and not isinstance(app.screen, views.MenuScreen))
        page.focus_main()
        for toggle, keys in (("p", ("up", "left", "down", "right")), ("tab", ("w", "a", "s", "d"))):
            await pilot.press(toggle)
            await pilot.pause(0.2)
            on = app.player_mode and app.query_one("#top").has_class("player")
            row_before = table.cursor_row
            n0 = len(sent)
            for k in keys:
                await pilot.press(k)
                await pilot.pause(0.25)
            names = [c[0] for c in sent[n0:]]
            check(f"{toggle} turns player mode on: {'/'.join(keys)} change volume and seek",
                  on and names.count("volume") == 2 and names.count("seek") == 2 and table.cursor_row == row_before,
                  f"{names}")
            await pilot.press(toggle)
            await pilot.pause(0.2)
            check(f"...{toggle} again turns it off", not app.player_mode and not app.query_one("#top").has_class("player"))
        app.pending_volume = app.pending_seek = None
        await pilot.press("p")
        await pilot.pause(0.2)
        await pilot.press("backspace")
        await pilot.pause(0.2)
        check("back leaves player mode", not app.player_mode)
        held = [app.held_step("up", ui.PLAYER_VOLUME_STEPS)]
        import time as _tm
        for _ in range(40):                     # a held key: repeats ~30 ms apart for 1.2 s
            _tm.sleep(0.03)
            held.append(app.held_step("up", ui.PLAYER_VOLUME_STEPS))
        check("player volume: 1% per press, bigger steps while held", held[0] == 1 and max(held) >= 2, f"{held[::8]}")
        if app.playing_item():
            n_actions = len(actions)
            await pilot.press("x")
            await pilot.pause(0.2)
            await pilot.press("apostrophe")
            await pilot.pause(0.2)
            ops = [a["op"] for a in actions[n_actions:]]
            check("x and ' like / unlike the playing song", len(ops) == 2 and set(ops) == {"save", "unsave"}, f"{ops}")

        # holding a key down: repeats every ~30 ms speed the cursor up
        table = page.query_one(views.RowTable)
        table.move_cursor(row=0)
        import time as _t
        moves = []
        for _ in range(100):                 # about 3 s of a held key
            before_row = table.cursor_row
            table.action_cursor_down()
            moves.append(table.cursor_row - before_row)
            _t.sleep(0.03)
        check("holding down speeds up (1, 3, 8, 20 rows per repeat)",
              moves[0] == 1 and max(moves) >= 8 and table.cursor_row > 200,
              f"first {moves[0]}, fastest {max(moves)}, ended on row {table.cursor_row}")
        _t.sleep(0.3)
        start_row = table.cursor_row
        table.action_cursor_down()
        check("a fresh press moves one row again", table.cursor_row == start_row + 1)

        # ends: a held key stops at the end, a fresh press wraps round
        table.move_cursor(row=table.row_count - 3)
        _t.sleep(0.3)
        for _ in range(10):                 # held: 10 repeats 30 ms apart
            table.action_cursor_down()
            _t.sleep(0.03)
        check("a held key stops at the last row", table.cursor_row == table.row_count - 1)
        _t.sleep(0.3)
        table.action_cursor_down()
        check("a fresh press at the bottom goes to the top", table.cursor_row == 0)
        _t.sleep(0.3)
        table.action_cursor_up()
        check("a fresh press at the top goes to the bottom", table.cursor_row == table.row_count - 1)
        sidebar = app.query_one("#sidebar")
        sidebar.index = len(sidebar.children) - 1
        _t.sleep(0.3)
        sidebar.action_cursor_down()
        check("the sidebar wraps too", sidebar.index == 0)
        app.goto("liked")                   # the sidebar move above switched pages

        # a song change while browsing must not scroll the list
        table.move_cursor(row=300)
        table.scroll_to(y=290, animate=False)
        page.focus_main()
        await pilot.pause(0.3)
        y_before, row_before = table.scroll_y, table.cursor_row
        # a song change: the playing marker moves from one row to another.
        # Enter above showed its song ahead of the player (never sent here);
        # that runs out after SKIP_TTL and moved the marker mid-check
        app.pending_track = app.skip_plan = None
        app.sync_markers()                  # the marker on the real song, so the next poll sees no change
        app.daemon = {**(app.daemon or {}), "now": {**((app.daemon or {}).get("now") or {}),
                                                    "uri": page.tracks[page.view[10]]["uri"]}}
        cleared = []
        orig_clear = table.clear
        table.clear = lambda *a, **k: (cleared.append(1), orig_clear(*a, **k))[1]
        page.refresh_markers()
        await pilot.pause(0.3)
        table.clear = orig_clear
        check("a song change updates in place (no redraw)", not cleared
              and str(table.get_cell(str(page.view[10]), "num")) == views.PLAYING)
        check("a song change keeps the list where it was", table.scroll_y == y_before
              and table.cursor_row == row_before, f"scroll {y_before} -> {table.scroll_y}")

        # coming back to the page (sidebar scrolling) must not redraw it: it
        # gets a resize at the same width, which used to rebuild the whole list
        cleared = []
        table.clear = lambda *a, **k: (cleared.append(1), orig_clear(*a, **k))[1]
        for key in ("albums", "liked", "playlists", "liked"):
            app.goto(key)
            await pilot.pause(0.4)
        check("showing Liked Songs again does not redraw it", not cleared, f"{len(cleared)} redraws")
        await pilot.resize_terminal(120, 42)
        await pilot.pause(0.5)
        check("...but a real width change still lays the columns out again", cleared)
        table.clear = orig_clear
        await pilot.resize_terminal(150, 42)
        await pilot.pause(0.5)

        # the Queue and Devices pages (app menu)
        await app.run_action("page_queue")
        for _ in range(40):
            await pilot.pause(0.25)
            if isinstance(app.current_page(), views.QueuePage) and app.current_page().loaded:
                break
        qp = app.current_page() if isinstance(app.current_page(), views.QueuePage) else None
        check("the app menu's Queue opens the Queue page", qp is not None and qp is app.roots.get("queue")
              and app.focused is qp.query_one(views.RowTable),
              f"{sum(1 for r in qp.rows if r[0] == 'then')} upcoming from Spotify" if qp else "")
        check("the Queue page shows its keys", qp is not None and "remove" in qp.query_one(".header").render().plain)
        check("queue page has its three sections", qp is not None and
              [r[1] for r in qp.rows if r[0] == "header"][:1] == ["Now playing"] and
              any(r[0] == "header" and (r[1][0] if isinstance(r[1], tuple) else r[1]).startswith("Next from you")
                  for r in qp.rows) and
              any(r[0] == "header" and r[1] == "Then, from Spotify" for r in qp.rows))
        if qp is not None:
            def fake_queue():
                # the real queue is empty (the adds above were blocked); after each
                # pretend-successful change the page reloads it, so put songs back
                qp.populate({"now": None, "handed_over": None, "then": [],
                             "items": [page.tracks[0], page.tracks[1]]})
                qp.query_one(views.RowTable).move_cursor(
                    row=next(i for i, r in enumerate(qp.rows) if r[0] == "item"))
            fake_queue()
            qp.focus_main()
            n0 = len(actions)
            await app.run_action("move_down")
            await pilot.pause(0.2)
            check("Move down (item menu) moves a queued song", actions[-1].get("op") == "move" and len(actions) == n0 + 1)
            await pilot.pause(0.5)
            fake_queue()
            await app.run_action("remove_from_playlist")
            await pilot.pause(0.2)
            check("Remove (item menu) takes a queued song out (no dialog)", actions[-1].get("op") == "remove"
                  and not isinstance(app.screen, ModalScreen))
            await pilot.pause(0.5)
            fake_queue()
            await app.run_action("clear_queue")
            await pilot.pause(0.3)
            check("Clear the queue (item menu) asks first", isinstance(app.screen, views.ConfirmDialog))
            await pilot.press("n")
            await pilot.pause(0.2)
            check("n keeps the queue", actions[-1].get("op") != "clear")
            # the 2 s auto-refresh must not move the view
            table = qp.query_one(views.RowTable)
            table.scroll_to(y=0, animate=False)
            await pilot.pause(0.2)
            qp.rebuild()
            await pilot.pause(0.3)
            check("a refresh keeps the view where it was", table.scroll_y == 0, f"scroll_y {table.scroll_y}")
        await app.run_action("page_devices")
        for _ in range(40):
            await pilot.pause(0.25)
            if isinstance(app.current_page(), views.DevicesPage) and app.current_page().loaded:
                break
        dp = app.current_page() if isinstance(app.current_page(), views.DevicesPage) else None
        check("the Devices page lists devices", dp is not None and bool(dp.devices),
              ", ".join(d["name"] for d in dp.devices) if dp else "")
        await app.run_action("sleep_timer")
        await pilot.pause(0.3)
        check("Sleep timer (app menu) shows the choices", isinstance(app.screen, views.ListPicker))
        await pilot.press("enter")
        await pilot.pause(0.5)
        check("choosing one sets the timer (blocked in this test)",
              any(p == "/api/sleep" and b == {"set": "end_of_track"} for p, b in posted), str(posted[-1:]))

        # Playlists: open your own one and someone else's
        app.goto("playlists")
        page = app.current_page()
        check("Playlists load", await wait_loaded(pilot, page), page.query_one(".header").render().plain)
        own = next(p for p in page.playlists if p["own"])
        app.push_page(views.PlaylistPage(own))
        pl = app.current_page()
        check("own playlist opens and lists", await wait_loaded(pilot, pl) and rows(pl) > 0,
              f"{own['name'][:24]}: {rows(pl)} rows, editable={pl.editable}")
        check("breadcrumb shows the path", "Playlists" in app.query_one("#content").border_title and
              own["name"][:10] in app.query_one("#content").border_title)
        pl.focus_main()
        await app.run_action("move_down")
        await pilot.pause(0.3)
        check("Move down asks the daemon to move the track", actions and actions[-1]["op"] == "move_item",
              str(actions[-1]) if actions else "")

        # Remove asks first; n changes nothing; y removes; Undo puts it back in place
        before_rows, n_actions = rows(pl), len(actions)
        target = pl.tracks[pl.current_index()]
        await app.run_action("remove_from_playlist")
        await pilot.pause(0.3)
        check("Remove asks for confirmation", isinstance(app.screen, views.ConfirmDialog))
        await pilot.press("n")
        await pilot.pause(0.3)
        check("n cancels: nothing removed", len(actions) == n_actions and rows(pl) == before_rows)
        await app.run_action("remove_from_playlist")
        await pilot.pause(0.3)
        await pilot.press("y")
        await pilot.pause(0.3)
        removed = actions[-1] if len(actions) > n_actions else {}
        check("y removes it", removed.get("op") == "remove_items" and rows(pl) == before_rows - 1,
              f"{target['name'][:30]}")
        await pilot.press("g")
        await pilot.pause(0.3)
        await choose(pilot, app, "Undo removing")
        undo = actions[-1]
        check("Undo (app menu) puts it back at its position", undo.get("op") == "insert_item" and rows(pl) == before_rows
              and pl.tracks[undo["positions"][0]]["uri"] == target["uri"], f"positions {undo.get('positions')}")
        await app.run_action("undo")
        await pilot.pause(0.2)
        check("a second undo does nothing", actions[-1] is undo)
        await pilot.press("a")
        await pilot.pause(0.3)
        check("a goes back to Playlists", app.current_page() is page)
        other = next((p for p in page.playlists if not p["own"]), None)
        if other:
            app.push_page(views.PlaylistPage(other))
            op = app.current_page()
            await wait_loaded(pilot, op)
            check("other's playlist offers 'play the whole playlist'", op.readable is False and rows(op) == 1)
            op.focus_main()
            await pilot.press("enter")
            await pilot.pause(0.2)
            check("Enter plays it as a whole", sent[-1] == ("play_context", {"context_uri": other["uri"]}))
            app.go_back()

        # Albums and an album page
        app.goto("albums")
        page = app.current_page()
        check("Albums load", await wait_loaded(pilot, page), f"{rows(page)} rows")
        await pilot.pause(0.3)          # already loaded above: let it be laid out before focusing its list
        page.focus_main()
        await pilot.press("enter")
        await pilot.pause(0.3)
        ap = app.current_page()
        check("Enter opens the album", isinstance(ap, views.AlbumPage) and await wait_loaded(pilot, ap),
              f"{ap.page_title}: {rows(ap)} tracks")

        # Artists and an artist page
        app.goto("artists")
        page = app.current_page()
        check("Artists load", await wait_loaded(pilot, page), f"{rows(page)} rows")
        page.focus_main()
        await pilot.press("enter")
        await pilot.pause(0.3)
        arp = app.current_page()
        opened = isinstance(arp, views.ArtistPage) and await wait_loaded(pilot, arp)
        n_albums = sum(1 for k, _ in arp.rows if k == "album")
        limited = any(k == "message" and "limiting" in x for k, x in arp.rows)
        check("Enter opens the artist (releases, or a note while Spotify limits them)",
              opened and (n_albums > 0 or limited),
              f"{arp.page_title}: {'limited by Spotify' if limited else f'{n_albums} releases shown'}")

        # Search: typing must not trigger global keys
        before = len(sent)
        await pilot.press("slash")
        await pilot.pause(0.3)
        sp = app.current_page()
        check("/ opens Search with the box focused", isinstance(sp, views.SearchPage) and
              isinstance(app.focused, views.SearchInput))
        for ch in "nine inch nails":
            await pilot.press("space" if ch == " " else ch)
        await pilot.press("enter")
        check("typing 'n', 's', space in the box sends nothing", len(sent) == before, f"{sent[before:]}")
        for _ in range(60):
            await pilot.pause(0.25)
            if any(k == "track" for k, _ in sp.rows):
                break
        kinds = {k for k, _ in sp.rows}
        check("search shows all four kinds", {"track", "album", "artist", "playlist"} <= kinds,
              f"{len(sp.rows)} rows")
        more = sum(1 for k, _ in sp.rows if k == "more")
        n_tracks = sum(1 for k, _ in sp.rows if k == "track")
        sp.focus_main()
        table = sp.query_one(views.RowTable)
        table.move_cursor(row=next(i for i, (k, x) in enumerate(sp.rows) if k == "more" and x == "track"))
        await pilot.press("enter")
        for _ in range(40):
            await pilot.pause(0.25)
            if sum(1 for k, _ in sp.rows if k == "track") > n_tracks:
                break
        check("'more...' loads the next 10 tracks", sum(1 for k, _ in sp.rows if k == "track") == n_tracks + 10,
              f"{more} sections had more")

        # Like from the item menu on a search song: optimistic, then the daemon action
        table.move_cursor(row=next(i for i, (k, _) in enumerate(sp.rows) if k == "track"))
        actions.clear()
        await pilot.press("m")
        await pilot.pause(0.3)
        await choose(pilot, app, "ike")             # "Like" or "Unlike"
        check("Like (item menu) likes/unlikes through the daemon", actions and actions[-1]["op"] in ("save", "unsave"),
              actions[-1]["op"] if actions else "")

        # Georgian layout: the E key arrives as U+10D4; it must still mean "next song".
        # (The pilot sends characters, as the terminal does; the layout is passed explicitly.)
        from twistedpair import keylayout
        ka = next((h for h in keylayout.installed_layouts() if (h or 0) & 0xFFFF == 0x0437), None)
        if ka:
            orig = keylayout.active_layout
            keylayout.active_layout = lambda: ka
            sp.focus_main()
            before = len(sent)
            app.pending_track = app.skip_plan = None
            await pilot.press("ე")
            await pilot.pause(0.2)
            check("Georgian E key skips to the next song", sent[before:] == [("next", None)], f"{sent[before:]}")
            sp.focus_input()
            await pilot.pause(0.2)
            box = sp.query_one(views.SearchInput)
            box.value = ""
            await pilot.press("ე")
            await pilot.pause(0.2)
            check("...but types the Georgian letter in the search box", box.value == "ე"
                  and len(sent) == before + 1)
            keylayout.active_layout = orig
            sp.focus_main()

        # a key typing two letters (Arabic lam-alef on B; simulated, Arabic is not
        # installed here) must be that one key, not the key of its first letter
        saved_kl = (keylayout.starts_pair, keylayout.shortcut_char, keylayout.caps_lock_on)
        fake = {"ل": "q", "ا": "h", "لا": "e"}
        keylayout.starts_pair = lambda ch, active=None: ch == "ل"
        keylayout.shortcut_char = lambda ch, active=None: fake.get(ch, ch)
        app.pending_track = app.skip_plan = None
        before = len(sent)

        def both_letters():
            # as the terminal delivers them: back to back in one read (pilot.press
            # waits for idle between keys, longer than the app waits for the second)
            app.post_message(events.Key("ل", "ل"))
            app.post_message(events.Key("ا", "ا"))

        both_letters()
        await pilot.pause(0.2)
        check("Arabic two-letter key is one key (e: next), not its first letter's (q: previous)",
              [c[0] for c in sent[before:]] == ["next"], f"{sent[before:]}")
        app.pending_track = app.skip_plan = None
        before = len(sent)
        await pilot.press("ل")
        await pilot.pause(0.2)
        check("...and its first letter alone still is its own key (q: previous)",
              [c[0] for c in sent[before:]] == ["prev"], f"{sent[before:]}")
        keylayout.starts_pair, keylayout.shortcut_char, keylayout.caps_lock_on = saved_kl
        # Caps Lock on: e arrives as E and must still be next
        keylayout.caps_lock_on = lambda: True
        app.pending_track = app.skip_plan = None    # the Georgian n above was never sent
        app.current_page().focus_main()
        before = len(sent)
        await pilot.press("E")
        await pilot.pause(0.2)
        check("with Caps Lock on, E is e (next)", sent[before:] == [("next", None)], f"{sent[before:]}")
        keylayout.caps_lock_on = saved_kl[2]
        app.pending_track = app.skip_plan = None
        app.goto("search")
        sp.focus_main()

        # help, which is also a menu of every action (the way in on any layout)
        await pilot.press("backslash")
        await pilot.pause(0.3)
        from textual.widgets import OptionList
        menu = app.screen.query_one(OptionList) if isinstance(app.screen, ui.KeysScreen) else None
        text = "\n".join(str(menu.get_option_at_index(i).prompt) for i in range(menu.option_count)) if menu else ""
        check("\\ shows the key list: both hands' keys as keycaps, and the menus",
              " W " in text and " Up " in text and " Shift Left " in text and "In the item menu" in text
              and "add the song to one of your playlists" in text)
        hints = app.hint_text().plain
        check("after a right-hand key the hint line shows the right hand's keys",
              " Space  play" in hints and " ,  previous" in hints and " M  item menu" in hints
              and " Q " not in hints and len(hints) < 125, hints)
        await pilot.press("escape")
        await pilot.pause(0.3)
        hints = app.hint_text().plain
        check("after a left-hand key it shows the left hand's", " Q  previous" in hints and " R  item menu" in hints
              and " M " not in hints, hints)
        await pilot.press("f1")
        await pilot.pause(0.3)
        check("F1 opens the same list", isinstance(app.screen, ui.KeysScreen))
        menu = app.screen.query_one(OptionList)
        menu.highlighted = next(i for i in range(menu.option_count) if menu.get_option_at_index(i).id == "toggle_shuffle")
        before = len(sent)
        await pilot.press("enter")
        await pilot.pause(0.4)
        check("Enter on an action in the list runs it", not isinstance(app.screen, ui.KeysScreen)
              and any(name == "shuffle" for name, _ in sent[before:]), f"{sent[before:]}")
        app.pending_toggles.clear()

        # themes: tried on while moving, back puts the old one back, the like
        # key stars one, the search key filters, open keeps it
        before_theme = app.theme
        await app.run_action("choose_theme")
        await pilot.pause(0.3)
        picker = app.screen
        theme_rows = picker.query_one(OptionList).option_count if isinstance(picker, views.ThemePicker) else 0
        check("the theme picker lists ours, MonkeyType's and Textual's", theme_rows > 150, f"{theme_rows} rows")
        await pilot.press("s", "s")
        await pilot.pause(0.3)
        tried = app.theme
        check("moving in the picker tries the theme on", tried != before_theme, tried)
        await pilot.press("escape")
        await pilot.pause(0.3)
        check("back puts the old theme back", app.theme == before_theme and not isinstance(app.screen, views.ThemePicker))
        await app.run_action("choose_theme")
        await pilot.pause(0.3)
        await pilot.press("s")
        await pilot.pause(0.2)
        await pilot.press("x")
        await pilot.pause(0.2)
        check("x stars a theme into Favourites", app.cfg.get("favourite_themes") == [app.theme],
              f"{app.cfg.get('favourite_themes')}")
        await pilot.press("x")
        await pilot.pause(0.2)
        check("x again takes the star off", app.cfg.get("favourite_themes") == [])
        await pilot.press("slash")
        await pilot.press(*"serika")
        await pilot.press("down")
        await pilot.pause(0.3)
        await pilot.press("enter")
        await pilot.pause(0.3)
        check("/ filters, Enter keeps the theme", app.theme == "mt-serika_dark" and app.cfg.get("theme") == "mt-serika_dark"
              and not isinstance(app.screen, views.ThemePicker), app.theme)
        bar = app.query_one("#sidebar")
        bar.focus()
        await pilot.pause(0.2)
        check("a focused list is not tinted (looks the same as unfocused)", bar.styles.background_tint.a == 0)
        app.theme = before_theme
        app.cfg["theme"] = before_theme
        await pilot.pause(0.2)

        # layouts: slots shown per layout, tabs, overlays, the picker
        def shown(sel):
            w = app.query_one(sel)
            return w.region.area > 0
        app.goto("liked")
        await pilot.pause(0.5)
        expect = {"framed": ("#sidebar", "#lyrics"), "desktop": ("#sidebar", "#side"),
                  "classic": ("#sidebar",), "tabs": ("#tabs",), "compact": ("#tabs", "#top", "#content"),
                  "mini": ("#top", "#np-toggles")}
        hidden = {"framed": ("#tabs", "#side"), "desktop": ("#tabs", "#lyrics"), "classic": ("#side", "#tabs"),
                  "tabs": ("#sidebar", "#side"), "compact": ("#sidebar", "#side", "#lyrics"),
                  "mini": ("#sidebar", "#tabs", "#side", "#lyrics", "#content", "#hints", "#status")}
        for key, _, _ in ui.LAYOUTS:
            app.apply_layout(key, preview=True)
            await pilot.pause(0.4)
            ok = all(shown(x) for x in expect[key]) and not any(shown(x) for x in hidden[key])
            check(f"layout {key}: its parts show, the others do not", ok,
                  f"shown {[x for x in ('#sidebar', '#tabs', '#side', '#lyrics', '#content') if shown(x)]}")
        app.apply_layout("mini", preview=True)
        await pilot.pause(0.4)
        if app.now():
            toggles = app.query_one("#np-toggles")
            words = [h for h in toggles.hot if h[0] == 0]
            check("Mini: the controls and the volume slider answer clicks",
                  len(words) == 5 and any(h[0] == 1 for h in toggles.hot) and toggles.size.height == 2,
                  f"{len(words)} words, rows {sorted({h[0] for h in toggles.hot})}, height {toggles.size.height}")
        if app.now():
            sent.clear()
            app.pending_seek = None
            await pilot.press("right")
            await pilot.pause(0.2)
            await pilot.press("enter")
            await pilot.pause(0.2)
            check("Mini: Right seeks and Enter plays or pauses without player mode",
                  [n for n, _ in sent] == ["seek", "toggle"] and not app.player_mode, f"{sent}")
            sent.clear()
            app.pending_seek = None
        app.goto("liked")
        await pilot.pause(0.4)
        back_to = app.cfg.get("layout_before_mini") or "framed"        # the user's own setting may be there
        check("Mini: going to a page leaves it for the layout before", app.layout == back_to, app.layout)
        # a held open key repeats the play of the same song every 30 ms: one press
        sent.clear()
        for _ in range(5):              # the app's own send, not the test's recorder
            ui.TwistedPairApp.send(app, "play_context", {"context_uri": "spotify:playlist:x", "offset_uri": "spotify:track:y"})
        with app.outbox_lock:
            queued = [c for c in app.outbox if c[0] == "play_context"]
            app.outbox.clear()
        check("a repeated play of the same song within a second is sent once", len(queued) == 1, f"{len(queued)}")
        app.last_play = (None, 0.0)
        # the strip's words answer clicks (lyrics opens the lyrics view)
        app.apply_layout("classic", preview=True)
        await pilot.pause(0.5)
        app.render_now()
        await pilot.pause(0.3)
        side = app.query_one("#strip-switches")
        word = next((h for h in side.hot if h[0] == 0), None)
        if word and app.now():
            await pilot.click("#strip-switches", offset=(side.content_region.x - side.region.x + word[1] + 1,
                                                          side.content_region.y - side.region.y + word[0]))
            await pilot.pause(0.5)
            check("the strip's lyrics word opens the lyrics view", isinstance(app.screen, ui.LyricsScreen),
                  f"{app.screen}")
            if isinstance(app.screen, ui.LyricsScreen):
                await pilot.press("escape")
                await pilot.pause(0.3)
        else:
            print("SKIP  strip word click: nothing playing")
        app.apply_layout("framed", preview=True)
        await pilot.pause(0.3)
        app.apply_layout("tabs", preview=True)
        await pilot.pause(0.3)
        app.focus_nav()
        await pilot.pause(0.2)
        check("Tabs: the tab row has the focus at the start", isinstance(app.focused, views.NavTabs))
        await pilot.press("right")
        await pilot.pause(0.3)
        check("Tabs: right switches to the next page", app.root_key == "playlists", app.root_key)
        await pilot.press("a")
        await pilot.pause(0.3)
        check("Tabs: A switches back", app.root_key == "liked", app.root_key)
        await pilot.press("down")
        await pilot.pause(0.3)
        check("Tabs: down goes into the list", isinstance(app.focused, views.RowTable))
        await pilot.press("escape")
        await pilot.pause(0.2)
        check("Tabs: back at a root page returns to the tabs", isinstance(app.focused, views.NavTabs))
        app.apply_layout("compact", preview=True)
        await pilot.pause(0.5)
        top_ = app.query_one("#top")
        check("Compact: the player strip sits above the page names and the list",
              top_.region.y < app.query_one("#tabs").region.y < app.query_one("#content").region.y
              and top_.size.height <= 4, f"player {top_.region}")
        app.apply_layout("framed", preview=True)
        await pilot.pause(0.3)
        await app.run_action("choose_layout")
        await pilot.pause(0.4)
        await pilot.press("s")
        await pilot.pause(0.3)
        tried = app.layout
        await pilot.press("escape")
        await pilot.pause(0.3)
        check("the layout picker tries a layout on, back puts Framed back", tried == "desktop" and app.layout == "framed",
              tried)
        top = app.query_one("#np-title")
        check("a long title stays on one row", top.size.height <= 2, f"{top.size.height} rows")

        # the title row (shown in the framed window only): its words work in every layout
        bar = app.query_one("#titlebar")
        bar.remove_class("hidden")
        done = []
        real_action = app.window_action
        app.window_action = lambda action: done.append(action)
        for key in ("framed", "desktop"):
            app.apply_layout(key, preview=True)
            await pilot.pause(0.4)
            bar.draw(False)
            await pilot.pause(0.1)
            for start, end, action in list(bar.spans):
                await pilot.click("#titlebar", offset=(start + 2, 0))
                await pilot.pause(0.1)
        check("title row: minimize, maximize, close answer clicks in Framed and Desktop",
              done == ["minimize", "maximize", "close"] * 2, f"{done}")
        app.window_action = real_action
        exits = []
        real_exit = app.exit
        app.exit = lambda *a, **k: exits.append(1)
        app.window_action("close")
        await pilot.pause(0.2)
        app.exit = real_exit
        check("title row: close really quits", exits == [1])
        bar.add_class("hidden")
        app.apply_layout("framed", preview=True)
        await pilot.pause(0.3)

        # H slides the hint line away and back (the pilot's press waits for
        # animations, so the action is called directly and sampled by hand)
        hints = app.query_one("#hints")
        if hints.has_class("hidden"):           # the user's own setting may have them hidden
            hints.remove_class("hidden")
            await pilot.pause(0.3)
        h0 = hints.outer_size.height
        seen = []
        for _ in range(2):
            app.action_toggle_hints()
            for _ in range(30):
                await asyncio.sleep(0.015)
                seen.append(hints.outer_size.height)
            await pilot.pause(0.4)
            seen.append("hidden" if hints.has_class("hidden") else "shown")
        check("H slides the hints away, H again brings them back",
              seen.count("hidden") == 1 and seen[-1] == "shown" and hints.outer_size.height == h0
              and any(isinstance(x, int) and 0 < x < h0 for x in seen), f"{seen}")
        check("the hint line offers H", " H  hide" in app.hint_text().plain)
        # player mode: the search key switches shuffle, the item menu key cycles repeat
        app.goto("liked")
        await pilot.pause(0.3)
        await pilot.press("p")
        await pilot.pause(0.2)
        sent.clear()
        for k in ("slash", "f", "m", "r"):
            await pilot.press(k)
            await pilot.pause(0.15)
        check("player mode: / and F shuffle, M and R repeat", [n for n, _ in sent] == ["shuffle"] * 2 + ["repeat"] * 2
              and "shuffle" in app.player_title().plain, f"{sent}")
        await pilot.press("p")
        await pilot.pause(0.2)
        sent.clear()
        # Desktop's lyrics pane: every line, scrolling, following stops on a scroll by hand
        app.lyrics_for = lambda t: {"status": "found", "source": "test", "offset_ms": 0,
                                    "synced": [(i * 60000, f"line {i} with a few words in it") for i in range(60)]}
        app.lyrics_shown = None
        app.apply_layout("desktop", preview=True)
        await pilot.pause(0.8)
        app.render_now()
        await pilot.pause(0.5)
        pane = app.query_one("#lyrics-side")
        tall = app.query_one("#lyrics-side-text").size.height
        if app.now():
            check("Desktop: the lyrics pane has room and holds every line",
                  pane.size.height >= ui.SIDE_LYRICS_ROWS and tall > pane.size.height and pane.max_scroll_y > 0,
                  f"pane {pane.size.height} rows, text {tall} rows")
            before = pane.scroll_y
            target = before + 5 if before + 5 <= pane.max_scroll_y else before - 5    # the pane may sit at its end
            pane.scroll_to(y=target, animate=False, immediate=True)
            app.render_now()
            await pilot.pause(0.3)
            check("Desktop: a scroll by hand stops the pane following",
                  not app.side_following and pane.scroll_y == target,
                  f"following {app.side_following}, y {before} -> {pane.scroll_y}")
        else:
            print("SKIP  Desktop lyrics pane checks: nothing is playing")
        del app.lyrics_for
        app.lyrics_shown = None
        app.apply_layout("framed", preview=True)
        await pilot.pause(0.3)

        # the page title takes the accent colour while the focus is inside the page
        keys = [k for k, _ in ui.PAGES]
        check("Search sits between History and Top in the page names",
              keys.index("history") + 1 == keys.index("search") == keys.index("top") - 1)
        content = app.query_one("#content")
        app.goto("liked")
        await pilot.pause(0.5)
        app.focus_nav()
        await pilot.pause(0.2)
        plain = not content.has_class("inside")
        app.focus_page()
        await pilot.pause(0.2)
        inside = content.has_class("inside") and content.styles.border_title_color != app.query_one("#sidebar").styles.color
        app.focus_nav()
        await pilot.pause(0.2)
        check("the page title is plain on the page names, accent inside the list, plain again on the way out",
              plain and inside and not content.has_class("inside"))
        # Playlists: the tree's cursor line is highlighted only while the tree has the focus
        app.goto("playlists")
        pl = app.current_page()
        await wait_loaded(pilot, pl)
        pl.focus_main()
        await pilot.pause(0.3)
        tree = pl.query_one(views.PlainTree)
        focused_bg = tree.get_component_rich_style("tree--cursor").bgcolor
        app.focus_nav()
        await pilot.pause(0.3)
        blurred_bg = tree.get_component_rich_style("tree--cursor").bgcolor
        check("Playlists: the cursor line loses its highlight with the focus",
              focused_bg != blurred_bg and blurred_bg == tree.get_component_rich_style("tree--guides").bgcolor,
              f"focused {focused_bg} blurred {blurred_bg}")
        # Home sections: the title in the brightest accent, its rows greyish, the playing song a softer accent
        app.goto("home")
        home = app.current_page()
        await wait_loaded(pilot, home)
        home.open_sections = {"recent"}
        home.section_rows(home.sections)
        await pilot.pause(0.3)
        rows_c, play_c = views.section_colours(app)
        n = next((n for n in sorted(home.section_items) if home.rows[n][0] == "track"), None)
        if n is not None:
            check("Home: section title brightest, rows greyish, playing song a softer accent",
                  home.cells(0, False, False)[1].style == f"bold {views.accent(app)}"
                  and home.cells(n, False, False)[1].style == rows_c
                  and home.cells(n, True, False)[1].style == f"bold {play_c}" and play_c.lower() != views.accent(app).lower(),
                  f"{home.cells(0, False, False)[1].style!r} {home.cells(n, False, False)[1].style!r}")
        else:
            print("SKIP  Home section colours: no recently played songs")
        now_t = app.now()
        if now_t:
            uris = [x["uri"] for k, x in home.rows if k == "track"]
            check("Home: the playing song heads Recently played, marked now, once",
                  home.rows[1][0] == "track" and home.rows[1][1]["uri"] == now_t["uri"]
                  and home.rows[1][1]["note"] == "now" and uris.count(now_t["uri"]) == 1,
                  f"{home.rows[1][1].get('name')} / {home.rows[1][1].get('note')}")
            app.show_pending_track({**now_t, "uri": "spotify:track:fake1234", "id": "fake1234", "name": "Another song",
                                    "artists": ["Someone"], "album": {"name": "x"}})
            app.sync_markers()
            await pilot.pause(0.4)
            moved = home.rows[1][1]["uri"] == "spotify:track:fake1234" and home.rows[2][1]["uri"] == now_t["uri"]
            app.pending_track = app.skip_plan = None
            app.sync_markers()
            await pilot.pause(0.4)
            check("Home: a song change moves the now row, and back", moved and home.rows[1][1]["uri"] == now_t["uri"])
        home.open_sections = set()
        home.section_rows(home.sections)
        await pilot.pause(0.3)
        # the search box: Backspace deletes, and leaves the box once it is empty (like Esc)
        await app.run_action("search")
        await pilot.pause(0.4)
        box = app.focused
        await pilot.press("a", "b", "backspace")
        await pilot.pause(0.1)
        typed = isinstance(box, views.SearchInput) and box.value == "a" and app.focused is box
        await pilot.press("backspace", "backspace")
        await pilot.pause(0.3)
        check("search: Backspace deletes, then leaves the empty box (to the results, or the page names)",
              typed and app.focused is not box
              and (isinstance(app.focused, views.RowTable) or app.focused is app.nav_widget()), f"{app.focused}")
        await app.run_action("search")
        await pilot.pause(0.3)
        await pilot.press(*"bones", "enter")
        await pilot.pause(1.5)
        await app.run_action("search")
        await pilot.pause(0.3)
        app.focused.value = ""
        await pilot.press("backspace")
        await pilot.pause(0.3)
        check("search: with results, Backspace on the empty box goes to them",
              isinstance(app.focused, views.RowTable) and content.has_class("inside"), f"{app.focused}")
        await pilot.press("escape")
        await pilot.pause(0.3)

        # lyrics: the real lookup for whatever is playing, then a
        # made-up synced text to check the line timing, the nudge and the popup
        check("lyric_index: before, on and after lines",
              [ui.lyric_index([[1000, "a"], [2000, "b"]], p) for p in (0, 1000, 1999, 5000)] == [-1, 0, 0, 1])
        app.pending_track = app.skip_plan = None        # the n presses above were never sent
        t = app.now()
        if not t:
            print("SKIP  lyrics checks: nothing is playing")
        else:
            pane = app.query_one("#lyrics")
            if app.query_one("#top").has_class("compact"):
                await app.run_action("toggle_lyrics")
                await pilot.pause(0.3)
            for _ in range(120):
                if t["id"] in app.lyrics_cache:
                    break
                await pilot.pause(0.25)
            e = app.lyrics_cache.get(t["id"])
            check("lyrics arrive for the playing song", e is not None and e["status"] != "error",
                  f"{(e or {}).get('status')} from {(e or {}).get('source')}: {str(pane.render())[:60]!r}")
            real = dict(e or {})
            pos = app.now()["position"]
            app.lyrics_cache[t["id"]] = {"status": "found", "source": "test", "offset_ms": 0, "_at": 0,
                                         "synced": [[0, "line zero"], [pos + 1500, "line one"], [pos + 60000, "line two"]],
                                         "plain": ["line zero", "line one", "line two"]}
            app.lyrics_shown = None
            app.render_lyrics(app.now())
            await pilot.pause(0.1)
            shown = str(pane.render())
            check("pane highlights the line being sung", "line zero" in shown and "line one" in shown,
                  f"{shown[:60]!r} size {pane.content_size}")
            check("pane names the source", "lyrics: test, synced" in str(app.query_one("#top").border_subtitle))
            playing = not app.now().get("paused")
            await pilot.pause(1.8)
            idx = ui.lyric_index(app.lyrics_cache[t["id"]]["synced"], app.now()["position"])
            check("next line becomes current on time", not playing or (idx == 1 and app.lyrics_shown[2] == 1),
                  f"index {idx}, shown {app.lyrics_shown and app.lyrics_shown[2]}")
            posted.clear()
            before = len(sent)
            await app.run_action("lyrics_view")
            await pilot.pause(0.4)
            check("All lyrics (app menu) opens the lyrics view", isinstance(app.screen, ui.LyricsScreen))
            text = str(app.screen.query_one("#lyrics-text").render())
            check("the view shows every line", all(x in text for x in ("line zero", "line one", "line two")))
            await pilot.press("right")
            await pilot.press("d")
            await pilot.press("left")
            await pilot.pause(0.7)
            check("right, d, left in the view: timing +0.25 s net", app.lyrics_cache[t["id"]]["offset_ms"] == 250)
            check("...and saves it once, after the presses stop",
                  posted == [("/api/lyrics/offset", {"id": t["id"], "offset_ms": 250})], f"{posted}")
            app.pending_track = app.skip_plan = None
            await pilot.press("e")
            await pilot.pause(0.2)
            check("e still skips with the view open", ("next", None) in sent[before:], f"{sent[before:]}")
            await pilot.press("backspace")
            await pilot.pause(0.3)
            check("back closes the view", not isinstance(app.screen, ui.LyricsScreen))
            await app.run_action("lyrics_view")
            await pilot.pause(0.3)
            await pilot.press("escape")
            await pilot.pause(0.3)
            check("Esc closes it too", not isinstance(app.screen, ui.LyricsScreen))
            await pilot.press("l")
            await pilot.pause(0.3)
            lv = app.screen
            check("l opens the lyrics view", isinstance(lv, ui.LyricsScreen))
            if isinstance(lv, ui.LyricsScreen):
                await pilot.press("s")
                await pilot.pause(0.2)
                check("scrolling by hand stops the following and offers it back",
                      not lv.following and "follow the song again" in str(lv.query_one("#lyrics-foot").render()))
                await pilot.pause(0.5)
                check("...and the view stays where it was put", not lv.following)
                await pilot.press("enter")
                await pilot.pause(0.2)
                check("Enter follows the song again", lv.following)
            await pilot.press("l")
            await pilot.pause(0.3)
            check("l again closes it", not isinstance(app.screen, ui.LyricsScreen))
            await pilot.press("c")
            await pilot.pause(0.3)
            opened = isinstance(app.screen, ui.LyricsScreen)
            await pilot.press("c")
            await pilot.pause(0.3)
            check("c opens and closes it (left hand)", opened and not isinstance(app.screen, ui.LyricsScreen))
            app.lyrics_cache[t["id"]] = real

        # Home, History, Top from the daemon's play log (reads only)
        app.pending_track = app.skip_plan = None
        app.goto("home")
        home = app.current_page()
        check("Home loads", isinstance(home, views.HomePage) and await wait_loaded(pilot, home), f"{rows(home)} rows")
        titles = [x["title"] for k, x in home.rows if k == "section"]
        check("Home has its three sections, all closed", titles == [
            "Recently played", "Most played, last 30 days", "New from artists you follow"]
              and all(k == "section" and not x["open"] for k, x in home.rows), f"{titles}")
        await app.workers.wait_for_complete()       # the reload on being shown must not land on the fake rows
        home.loaded = False                         # ...nor its 30 s self-refresh
        app.playing_item = lambda t=None: None      # the shapes below are exact: no "now" row from the live song

        def fake_track(n):
            return {"id": f"fake{n}", "uri": f"spotify:track:fake{n}", "name": f"Song {n}",
                    "artists": [{"id": None, "name": "Someone"}], "album": {"id": None, "uri": None, "name": "Al"},
                    "duration": 1000, "played_at": time.time() - 120, "count": 3}

        fake_new = [{"id": "0fakealbum0", "uri": "spotify:album:0fakealbum0", "name": "New one",
                     "artists": [{"id": None, "name": "Someone"}], "release_date": "2026-11-01"}]
        home.populate({"recent": [fake_track(1), fake_track(2)], "most_played": [fake_track(3)],
                       "new_releases": fake_new})
        await pilot.pause(0.2)
        home.focus_main()
        table = home.query_one(views.RowTable)

        async def enter_on(row):
            table.move_cursor(row=row)
            await pilot.press("enter")
            await pilot.pause(0.2)

        await enter_on(0)
        check("Enter on a section opens it", [k for k, _ in home.rows] == ["section", "track", "track", "section",
                                                                          "section"], f"{[k for k, _ in home.rows]}")
        before = len(sent)
        await enter_on(1)
        check("Enter on a Home song plays only its own section", sent[before:] == [
            ("play_context", {"uris": ["spotify:track:fake1", "spotify:track:fake2"], "offset": 0})], f"{sent[before:]}")
        await enter_on(3)                           # open "Most played"
        check("Home notes say when and how often", "2 min ago" in str(table.get_row_at(1)[3])
              and "3 plays" in str(table.get_row_at(4)[3]), f"{table.get_row_at(1)[3]} / {table.get_row_at(4)[3]}")
        cleared = []
        orig_clear = table.clear
        table.clear = lambda *a, **k: (cleared.append(1), orig_clear(*a, **k))[1]
        moved = fake_track(1)
        moved["played_at"] = time.time() - 600
        home.populate({"recent": [moved, fake_track(2)], "most_played": [fake_track(3)], "new_releases": fake_new})
        await pilot.pause(0.2)
        table.clear = orig_clear
        check("a newer 'min ago' is written in place, no redraw", not cleared and "10 min ago" in str(table.get_row_at(1)[3]))
        check("sections stay open across a reload", home.open_sections == {"recent", "most"})
        await enter_on(0)                           # close "Recently played" again
        check("Enter on an open section closes it", [k for k, _ in home.rows] == ["section", "section", "track",
                                                                                 "section"])
        await enter_on(3)                           # open "New from artists you follow"
        await enter_on(4)
        check("Enter on a new release opens the album", isinstance(app.current_page(), views.AlbumPage))
        del app.playing_item
        app.pending_track = app.skip_plan = None
        app.goto("history")
        hist = app.current_page()
        check("History loads", isinstance(hist, views.HistoryPage) and await wait_loaded(pilot, hist),
              f"{len(hist.tracks)} plays")
        check("History says what it shows", "in the last 30 days" in str(hist.query_one(".header").render()))
        app.goto("top")
        top = app.current_page()
        check("Top loads", isinstance(top, views.TopPage) and await wait_loaded(pilot, top), f"{rows(top)} rows")
        titles = [x["title"] for k, x in top.rows if k == "section"]
        check("Top: your own songs and artists for 7 days, 30 days, all time, all closed",
              len(titles) == 6 and titles[0] == "Songs, last 7 days"
              and titles[3] == "Artists, last 7 days" and "all time (since" in titles[2]
              and all(k == "section" and not x["open"] for k, x in top.rows), f"{titles}")
        await app.workers.wait_for_complete()
        top.focus_main()
        table = top.query_one(views.RowTable)
        await enter_on(1)                           # open "Songs, last 30 days"
        counts = [x["count"] for k, x in top.rows if k == "track"]
        notes = {str(table.get_row_at(i)[3]) for i, (k, _) in enumerate(top.rows) if k == "track"}
        check("...opened: most played first, every row says its plays",
              counts == sorted(counts, reverse=True) and all(n.endswith(("play", "plays")) for n in notes),
              f"{counts[:8]}")

        # copy a link, open a pasted link, the first-run window
        song = next(x for k, x in top.rows if k == "track")
        row = next(i for i, (k, x) in enumerate(top.rows) if k == "track")
        table.move_cursor(row=row)
        top.focus_main()
        await pilot.pause(0.2)
        await pilot.press("r")
        await pilot.pause(0.3)
        await choose(pilot, app, "Copy link")
        check("Copy link (item menu) copies the selected song's link", copied[-1:] == [ui.links.share_link(song["uri"])], f"{copied[-1:]}")
        app.query_one("#sidebar").focus()
        await pilot.pause(0.2)
        now_uri = (app.now() or {}).get("uri")
        if now_uri:
            await pilot.press("m")
            await pilot.pause(0.3)
            title = str(app.screen.query_one("#menu-title").render())
            await choose(pilot, app, "Copy link")
            check("...outside a list the item menu is the playing song's", title.startswith("Playing:")
                  and copied[-1] == ui.links.share_link(now_uri), title[:40])
        app.goto("albums")
        albums = app.current_page()
        await wait_loaded(pilot, albums)
        album = albums.rows[0][1] if albums.rows and albums.rows[0][0] == "album" else None
        if album:
            app.post_message(ui.events.Paste(f"https://open.spotify.com/album/{album['id']}?si=test"))
            await pilot.pause(0.5)
            opened = app.current_page()
            check("a pasted album link opens the album", isinstance(opened, views.AlbumPage)
                  and await wait_loaded(pilot, opened) and opened.album.get("id") == album["id"], opened.page_title)
        app.post_message(ui.events.Paste(f"https://open.spotify.com/track/{song['id']}"))
        found = None
        for _ in range(40):
            await pilot.pause(0.25)
            sp = app.roots.get("search")
            if sp is not None and sp.rows[:1] == [("header", "From the link")]:      # not an earlier search
                found = sp.rows[1][1]
                break
        check("a pasted song link shows it in Search (Enter plays it)", found is not None and found["id"] == song["id"],
              found and found["name"])
        before = app.root_key
        app.post_message(ui.events.Paste("just some words"))
        await pilot.pause(0.3)
        check("pasting something else opens nothing", app.root_key == before and "not a Spotify link" in app.flash_text)
        real_check = ui.SetupScreen.check_done
        ui.SetupScreen.check_done = lambda self: None   # the real daemon is logged in: it would close at once
        app.push_screen(ui.SetupScreen())
        await pilot.pause(0.3)
        box = app.screen.query_one("#setup-id", ui.Input)
        box.value = "not-a-client-id"
        await pilot.press("enter")
        await pilot.pause(0.2)
        status = str(app.screen.query_one("#setup-status").render())
        check("setup: a malformed Client ID is refused", "32 letters" in status and not logins, status[:50])
        box.value = "0123456789abcdef0123456789abcdef"
        await pilot.press("enter")
        await pilot.pause(0.5)
        status = str(app.screen.query_one("#setup-status").render())
        check("setup: a Client ID starts the login", logins == [1] and "Allow access" in status, status[:50])
        app.cfg["client_id"] = ui.config.load()["client_id"]      # the stubbed save changed only the copy in memory
        await pilot.press("escape")
        await pilot.pause(0.2)
        check("setup: Esc closes it", not isinstance(app.screen, ui.SetupScreen))
        ui.SetupScreen.check_done = real_check
        app.push_screen(ui.SetupScreen())
        await pilot.pause(1.5)
        check("setup: it closes by itself once logged in", not isinstance(app.screen, ui.SetupScreen))

    check("no Spotify Web API call left the test", not live_calls, "; ".join(sorted(set(live_calls))))
    print(f"      {len(offline.calls)} Spotify-backed requests answered offline")
    print("ALL PASSED" if not failed else f"{failed} FAILED")


asyncio.run(main())
sys.exit(1 if failed else 0)
