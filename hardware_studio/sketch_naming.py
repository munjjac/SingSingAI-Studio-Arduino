"""Arduino-style local-date names, independent of the system's UI language."""
from datetime import datetime
import json
from pathlib import Path

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def next_sketch_name(home, now=None):
    today = now or datetime.now().astimezone()
    prefix = f"sketch_{MONTHS[today.month - 1]}{today.day}"
    home = Path(home)
    used = set()
    for path in [home / "project.json", *home.glob("projects/*/project.json")]:
        try:
            if path.is_symlink() or path.stat().st_size > 256_000: continue
            used.add(str(json.loads(path.read_text(encoding="utf-8")).get("name", "")).casefold())
        except (OSError, ValueError): continue
    number = 0
    while True:
        value, suffix = number + 1, ""
        while value:
            value, digit = divmod(value - 1, 26)
            suffix = chr(97 + digit) + suffix
        name = prefix + suffix
        if name.casefold() not in used: return name
        number += 1
