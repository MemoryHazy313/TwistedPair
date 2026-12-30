"""What a screen reader is told when something changes on the screen without
the focus moving: a message, the song after a key press, a line of the lyrics
read ahead to. Nothing is done when no reader is running."""

from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent


def say(widget, text: str) -> None:
    if text and widget is not None and QAccessible.isActive():
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))
