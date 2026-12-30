import sys

if sys.platform != "win32":             # (see ../__init__.py)
    from pathlib import Path
    __path__.insert(0, str(Path(__file__).parents[1] / "linux" / "video"))
