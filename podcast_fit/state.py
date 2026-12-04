"""A small memory of rotated episodes, kept between runs.

Without it, an episode rotated out for sitting untouched 14 days could win a
slot again at the very next run (it's still fresh). The memory sends such
episodes to the back of the line for a while (60 days by default): they come
back only when there aren't enough other episodes. They're never banned,
because "untouched" doesn't always mean "not interesting".

It holds only episode URIs and dates, no titles. Locally it lives in
state/rotation.json (git-ignored); in GitHub Actions it's carried between runs
with actions/cache, which is not public. If it's missing or unreadable, the
run carries on with an empty memory.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path


class RotationMemory:
    def __init__(self, rotated: dict[str, date] | None = None,
                 warning: str | None = None):
        self.rotated: dict[str, date] = dict(rotated or {})
        self.warning = warning

    @classmethod
    def load(cls, path: Path) -> RotationMemory:
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            rotated = {uri: date.fromisoformat(day)
                       for uri, day in raw.get("rotated", {}).items()}
            return cls(rotated)
        except (ValueError, AttributeError, TypeError) as exc:
            return cls(warning=f"rotation memory unreadable, starting empty ({exc})")

    def recently_rotated(self, today: date, memory_days: int) -> frozenset[str]:
        cutoff = today - timedelta(days=memory_days)
        return frozenset(uri for uri, day in self.rotated.items() if day >= cutoff)

    def record(self, uris: list[str], today: date) -> None:
        for uri in uris:
            self.rotated[uri] = today

    def prune(self, today: date, memory_days: int) -> None:
        cutoff = today - timedelta(days=memory_days)
        self.rotated = {u: d for u, d in self.rotated.items() if d >= cutoff}

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"rotated": {u: d.isoformat() for u, d in sorted(self.rotated.items())}}
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
