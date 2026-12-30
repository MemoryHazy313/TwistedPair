These modules take the place of the ones with the same name one folder up when the
app runs on Linux: `twistedpair/__init__.py` puts this folder first where Python
looks for them. They offer the same functions, so the rest of the app does not know
which system it is on.
