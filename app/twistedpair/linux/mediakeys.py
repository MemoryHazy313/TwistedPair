"""Media keys on Linux: the desktop sends them to the players it knows through
MPRIS, and the browser that plays offers itself there with the song's name (the
player page sets it, and hands what is pressed to the daemon). Nothing to do."""


class MediaKeys:
    def __init__(self, act, enabled: bool = True):
        self.act, self.enabled = act, enabled

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
