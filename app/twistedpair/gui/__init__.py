"""TwistedPair's desktop UI in Qt (PySide6).

The daemon stays the only owner of playback, the library, lyrics and the play
log; this package is a client of it, like the terminal UI before it: it reads
the state from GET /api/events (client.py), fetches pages through the
daemon's routes, and sends commands through POST /api/cmd. Nothing here
holds a Spotify token.

    main.py        the QApplication and the entry point (`twistedpair gui`)
    client.py      the daemon client: the event stream, fetches, the outbox
    window.py      the main window: sidebar, pages, the now-playing bar, keys
    nowplaying.py  the now-playing bar (cover, song, bar, controls, volume)
    pages.py       the pages: track lists and the simpler lists
    theme.py       the colour themes (themes.py) as a Qt palette and stylesheet
    keys.py        the keymap and Qt key events as the terminal UI's key names
"""
