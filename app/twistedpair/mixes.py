"""Mixes and radio out of the user's own listening (Spotify's
recommendations are closed to this app). Everything here works on lists handed
in: the play log, Liked Songs, the user's playlists. Nothing is asked of
Spotify, and nothing leaves this PC.

What goes with what is learnt from sittings (plays with no pause of half an
hour between them) and from playlists: songs that stood together. A song
that was skipped after a few seconds counts for nothing.
"""

import random
from collections import Counter, defaultdict

SITTING = 1800          # s without a play that end a sitting
HEARD = 30_000          # ms listened to that make a play count
NEAR = 6                # plays this close in a sitting belong together
SIZE, LEAST = 50, 12    # songs of a mix; with fewer it is not offered
ARTIST_MIXES = 4


def artist_of(t: dict) -> str:
    a = (t.get("artists") or [{}])[0]
    return (a.get("name") if isinstance(a, dict) else str(a)) or ""


def counted(plays: list) -> list:
    """The plays that were really listened to, the oldest first. heard None: not known (another device), it counts."""
    good = [t for t in plays if t.get("uri") and (t.get("heard") is None or t["heard"] >= HEARD)]
    return sorted(good, key=lambda t: t.get("played_at") or 0)


def spread(tracks: list, rng) -> list:
    """Shuffled, the same artist not twice in a row while another is left."""
    left = list(tracks)
    rng.shuffle(left)
    out = []
    while left:
        last = artist_of(out[-1]) if out else None
        by = Counter(map(artist_of, left))
        most, n = by.most_common(1)[0]
        # an artist who fills more than half of what is left has to go now, or they pile up at the end
        want = most if n * 2 > len(left) and most != last else None
        i = next((i for i, t in enumerate(left) if (artist_of(t) == want if want else artist_of(t) != last)), 0)
        out.append(left.pop(i))
    return out


def together(plays: list, lists: dict, liked: list = ()) -> dict:
    """{uri: Counter of the uris that stood near it}. lists: playlist id ->
    its songs. Songs liked one after the other often belong together, too."""
    out = defaultdict(Counter)
    window = []
    for t in plays:
        if window and (t.get("played_at") or 0) - (window[-1].get("played_at") or 0) > SITTING:
            window = []
        for o in window[-NEAR:]:
            if o["uri"] != t["uri"]:
                out[o["uri"]][t["uri"]] += 2
                out[t["uri"]][o["uri"]] += 2
        window.append(t)
    for songs in lists.values():
        uris = [t["uri"] for t in songs if t.get("uri")]
        if 1 < len(uris) <= 200:                # a huge list says little about what goes together
            for u in uris:
                out[u].update({o: 1 for o in uris if o != u})
    hearts = [t["uri"] for t in liked if t.get("uri")]
    for i, u in enumerate(hearts):
        for o in hearts[max(0, i - NEAR):i] + hearts[i + 1:i + 1 + NEAR]:
            if o != u:
                out[u][o] += 1
    return out


def plain_song(t: dict) -> dict:
    return {k: v for k, v in t.items() if k not in ("heard", "played_at", "device", "context_uri", "playlist", "pos", "count")}


def every_song(plays: list, liked: list, lists: dict) -> dict:
    """uri -> the song, the library's own entry first: it knows most."""
    out = {}
    for t in [*(t for songs in lists.values() for t in songs), *reversed(plays), *liked]:
        if t.get("uri") and t.get("id") and not t.get("is_local"):
            out[t["uri"]] = plain_song(t)
    return out


def around(seeds: list, near: dict, songs: dict, rng, size: int = SIZE) -> list:
    """Songs that go with these: near them in sittings and playlists, then by
    the same artists. A little chance decides between equals, and each artist
    gets a fifth of the places at most, the seeds' own a quarter."""
    score = Counter()
    own = {artist_of(songs[u]) for u in seeds if u in songs}
    for u in seeds:
        score.update(near.get(u) or {})
    for u, t in songs.items():
        if artist_of(t) in own:
            score[u] += 1.5
    for u in seeds:
        score.pop(u, None)
    out, by = [], Counter()
    for u in sorted((u for u in score if u in songs), key=lambda u: -(score[u] ** 0.7) * (0.6 + 0.8 * rng.random())):
        a = artist_of(songs[u])
        if by[a] < size // (4 if a in own else 5):
            by[a] += 1
            out.append(songs[u])
            if len(out) == size:
                break
    return out


def radio(uri: str, plays: list, liked: list, lists: dict, more: list = (), seed=None) -> list:
    """This song, then what goes with it. more: other songs by its artist (Spotify's search), mixed in."""
    rng = random.Random(seed)
    plays = counted(plays)
    songs = every_song(plays, liked, lists)
    known = set(songs)
    fresh = [t for t in more if t.get("uri") and t["uri"] not in known]
    songs.update({t["uri"]: plain_song(t) for t in more if t.get("uri") and t["uri"] not in known})
    if uri not in songs:
        return []
    near, mine = together(plays, lists, liked), {u: t for u, t in songs.items() if u in known or u == uri}
    rest = around([uri], near, mine, rng, SIZE - 1)
    if len(rest) < SIZE - 1:                    # a song heard once or twice: what goes with those goes with it
        have = {uri, *(t["uri"] for t in rest)}
        rest += [t for t in around(list(have), near, mine, rng, SIZE) if t["uri"] not in have][:SIZE - 1 - len(rest)]
    new = [songs[t["uri"]] for t in rng.sample(fresh, min(len(fresh), 12)) if t["uri"] != uri]
    rest = spread(rest[:max(0, SIZE - 1 - len(new))] + new, rng)
    return [songs[uri]] + rest


def mixes(plays: list, liked: list, lists: dict, now: float, day: str) -> list:
    """[{"id", "name", "about", "tracks"}]: the same all day, others tomorrow."""
    plays = counted(plays)
    songs = every_song(plays, liked, lists)
    count = Counter(t["uri"] for t in plays)
    last = {t["uri"]: t.get("played_at") or 0 for t in plays}
    out = []

    def offer(key: str, name: str, about: str, tracks: list) -> None:
        rng = random.Random(f"{day} {key}")
        if len(tracks) >= LEAST:
            out.append({"id": key, "name": name, "about": about,
                        "tracks": spread(rng.sample(tracks, min(SIZE, len(tracks))), rng)})
    recent = Counter()
    for t in plays:                             # who is on most in these weeks
        if now - (t.get("played_at") or 0) < 45 * 86400 and artist_of(t):
            recent[artist_of(t)] += 1
    near = together(plays, lists, liked)
    for i, (name, _n) in enumerate(recent.most_common(ARTIST_MIXES)):
        rng = random.Random(f"{day} artist {name}")
        seeds = [u for u, _c in count.most_common() if u in songs and artist_of(songs[u]) == name][:12]
        offer(f"artist-{i}", f"{name} mix", "them, and what you play around them",
              [songs[u] for u in seeds] + around(seeds, near, songs, rng, SIZE - len(seeds)))
    offer("unheard", "Unheard likes", "liked songs that have not played here yet",
          [songs[t["uri"]] for t in liked if t.get("uri") in songs and not count[t["uri"]]])
    old = [u for u, n in count.items() if n >= 2 and now - last[u] > 14 * 86400 and u in songs]
    offer("back", "A while ago", "played often, but not in the last two weeks",
          [songs[u] for u in sorted(old, key=lambda u: -count[u])[:120]])
    return out
