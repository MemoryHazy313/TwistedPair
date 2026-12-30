"""The name and icon in the volume mixer: on Linux the sound server takes them from the program itself."""

from .launch import ICON_FILE  # noqa: F401  (part of this module's face)


def label_sessions(_pids, _name: str, _icon=None) -> int:
    return 0


def label_tree(_root_pid: int, _name: str, _icon=None) -> int:
    return 0
