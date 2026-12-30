# TwistedPair

A desktop music player in the look of a terminal: plain words, one accent colour,
everything within reach of the keyboard and of the mouse. It plays through
Spotify's official Web Playback SDK, with your own Premium account.

![The window: Home, the cover and what plays next](docs/shelves.png)

> Unofficial. Not made, endorsed or supported by Spotify.
> Album covers and songs in the pictures belong to their artists and labels.

I made this app for myself in the first place, so it does what I want from a music
player. If you want to suggest something, or would like to see something in it, feel
free to tell me in the [issues](https://github.com/MemoryHazy313/TwistedPair/issues).

## Three looks

**Shelves** (above) has the list in the middle and the cover, a video or visuals
over the lyrics. **Stage** puts the picture large at the top. **Panes** is made of
boxes: drag their edges, swap them, take them away or add others.

| Stage | Panes |
|---|---|
| ![Stage](docs/stage.png) | ![Panes](docs/panes.png) |

## Visuals that follow the sound

Eight of them, drawn in characters, in the panel, over the whole screen or in the
mini-player. You can write your own as a small text file with formulas; the app
shows it while you edit.

![Bars, mirror, ridges, tunnel, field, rain and cover](docs/visuals.gif)

## A mini-player, with or without controls

It stays on top of other windows. `bare` leaves only the picture: drag it anywhere,
pull an edge, turn the wheel for the volume, double click to get the controls back.

![The mini-player, then only its picture](docs/mini.gif)

## Text as large as you like, and over 140 themes

Ctrl and the mouse wheel change the size of all text. The themes come from
MonkeyType, and you can add one of your own.

| Zoom | Themes |
|---|---|
| ![Zoom](docs/zoom.gif) | ![Nine of the themes](docs/themes.png) |

## What else it does

- **Finder:** type to open any song, playlist or page, or to run any command.
- **Library:** liked songs, playlists, albums, artists, podcasts and audiobooks.
  Drag songs between lists; changes show at once and can be undone.
- **Your own history:** what you played, your top songs, mixes and radio made from
  your own listening, all worked out on your PC.
- **Lyrics** that move with the song. A click on a line jumps there.
- **Video panel:** clips from a YouTube playlist or from the `videos` folder, with
  filters such as ASCII, VHS and pixel sort that move with the beat.
- **Credits:** who wrote, produced and played on a song, from MusicBrainz.
- **Picks up where you stopped.** It never starts music by itself.

## What you need

- Windows 10 or 11, or Linux on an x86_64 PC ([experimental](#install-on-linux-experimental))
- Spotify Premium
- Python 3.12, and Brave or Chrome (on Windows the setup offers to install both)
- A Spotify developer app of your own. It is free, and the first start walks you
  through it.

## Install on Windows

1. Get the code: `git clone` this repository, or download it as a ZIP and unpack it.
2. Run `setup.cmd`. It makes a virtual environment, installs the dependencies at
   fixed versions with checked hashes, and puts TwistedPair in the Start menu. It
   asks before it installs Python or Brave.
3. Open TwistedPair. It shows how to make your Spotify app:
   1. Open the [Spotify developer dashboard](https://developer.spotify.com/dashboard)
      and create an app.
   2. Give it this redirect address: `http://127.0.0.1:5173/callback`
   3. Copy its Client ID into TwistedPair.
4. Log in with Spotify in the browser window that opens.

To remove it, switch **Start with Windows** off in Settings, quit it in the tray, then
delete the folder, its Start menu entry, `%APPDATA%\TwistedPair` and
`%LOCALAPPDATA%\Microsoft\Windows Terminal\Fragments\TwistedPair`.

## Install on Linux (experimental)

Nobody has used it daily with a Spotify login yet. Its automatic tests are for Ubuntu
24.04, and other distributions have not been tried. If something does not work, please open an issue.

1. Install Python 3.11 to 3.14 and [Brave](https://brave.com/linux/) or
   [Google Chrome](https://www.google.com/chrome/) from a normal package. Chromium
   does not work, because it lacks Widevine. Flatpak and Snap versions are not found.
2. Get the code and run `./setup.sh`. It needs no root. It makes a virtual
   environment in the folder, adds TwistedPair to your applications menu, and names
   the system packages that are missing (such as `xvfb`) with the command for them.
3. Open TwistedPair from the menu or with `./twistedpair.sh`, then go on with steps 3
   and 4 above.

What is different from Windows:

- The hidden browser runs on an unseen screen made by Xvfb. Without Xvfb its window
  opens minimized.
- Your login is stored in a file that only your user can read. It is **not encrypted**.
- Media keys go through the desktop (MPRIS). The terminal version of the window is for
  Windows only.
- Visuals need PulseAudio, or PipeWire with its PulseAudio side, and `pactl`.
- On Wayland the desktop decides where windows go, so the mini-player may not stay on
  top or remember its place.

Settings and history are in `~/.local/share/twistedpair`. To remove the app, switch
**Start at login** off in Settings, quit it, then delete that folder, the app's folder and
`~/.local/share/applications/twistedpair.desktop`.

## Everyday keys

Each hand has a full set, and F1 lists all of them.

| | Left hand | Right hand |
|---|---|---|
| Up, down | W, S | arrows |
| Open | D | Enter or right arrow |
| Back | A or Esc | Backspace or left arrow |
| Previous, next song | Q, E | , and . |
| Play or pause | Space | Space |
| Menu of a song | R | M |
| App menu, twice for the finder | G | ; |
| Search | F | / |
| Like | X | ' |
| Lyrics | C | L |
| Mini-player | Tab | P |

The mouse can do all of it too.

## Your own videos

Put video files into [`videos`](videos) and choose **my videos** under `playlist` in
the video panel. Git ignores what you put there.

## How it works

Spotify's player only runs inside a browser. So a small background program keeps a
hidden Brave or Chrome with a profile of its own, which plays the music. The window
talks to that program and can be closed while the music goes on.

- Your login stays on your PC, encrypted for your Windows account.
- Settings and history are in `%APPDATA%\TwistedPair`.
- No telemetry and no keyboard hooks. The app talks to Spotify, to LRCLIB and
  YouTube Music for lyrics, to MusicBrainz when you open credits, and to YouTube when
  you turn the video on.

## Good to know

- Your Spotify app is yours: Spotify's
  [developer terms](https://developer.spotify.com/terms) and
  [policy](https://developer.spotify.com/policy) apply to how you use it. Parts of
  this player, such as the video panel and the lyrics, may not be in line with them.
  Podcasts, credits, mixes and the rest can be switched off in Settings.
- The hidden browser takes about 300 MB of memory. The player and the window take
  about 110 MB together.

## For developers

```
app/twistedpair/          the background player, the command line
app/twistedpair/gui/      the window (PySide6)
app/twistedpair/video/    the video panel, its filters, the beat tracker
app/twistedpair/linux/    what takes the place of the Windows parts on Linux
tools/                    setup and tests
```

Every test is a script of its own: `.venv\Scripts\python tools\layouts_test.py`. Most
run off screen on made-up data (`tools/pretend.py`). Those that need the real player
or the real Spotify say so at the top; do not run them in a loop, Spotify blocks apps
that ask too often.

## Licence

[MIT with the Commons Clause](LICENSE): use it, change it and share it as you like,
but do not sell it. The colour palettes in `app/twistedpair/palettes.json` come from
[MonkeyType](https://github.com/monkeytypegame/monkeytype) and stay under its licence,
the GPL-3.0.

Built with PySide6, Textual, yt-dlp, ytmusicapi and NumPy, and with Claude Code.
