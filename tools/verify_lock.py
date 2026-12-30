"""Check every pinned package in a lock file against PyPI's published hashes.

For each `name==version --hash=sha256:X ...` line, fetch PyPI's JSON for that
exact release and confirm that a distribution file with each sha256 is listed
there, and that it is not yanked. Exits non-zero if anything fails.

Usage:  python tools/verify_lock.py [app/requirements.lock]
"""

import json
import re
import sys
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
LINE = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)==(?P<version>\S+)(?P<hashes>(?:\s+--hash=sha256:[0-9a-f]{64})+)\s*$")


def homepage(info: dict) -> str:
    urls = info.get("project_urls") or {}
    return info.get("home_page") or urls.get("Homepage") or urls.get("Source") or urls.get("Repository") or "?"


def main(lock: Path) -> int:
    bad = 0
    for raw in lock.read_text(encoding="utf-8-sig").splitlines():
        m = LINE.match(raw.strip())
        if not m:
            if raw.strip() and not raw.startswith("#"):
                bad += 1
                print(f"FAIL not a pinned, hashed line: {raw[:80]}")
            continue
        name, version = m["name"], m["version"]
        with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=20) as r:
            data = json.load(r)
        files = {u["digests"]["sha256"]: u for u in data["urls"]}
        for digest in re.findall(r"sha256:([0-9a-f]{64})", m["hashes"]):
            f = files.get(digest)
            if f is None:
                bad += 1
                print(f"FAIL {name}=={version}: hash is not one of PyPI's files for this release")
            elif f.get("yanked"):
                bad += 1
                print(f"FAIL {name}=={version}: {f['filename']} is yanked on PyPI")
            else:
                print(f"OK   {name}=={version}  {f['filename']}  uploaded {f['upload_time_iso_8601'][:10]}  {homepage(data['info'])}")
    print("all hashes match PyPI" if not bad else f"{bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "app" / "requirements.lock"))
