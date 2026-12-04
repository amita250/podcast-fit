"""Which episodes may go into a playlist.

Pure functions: no network, no tokens. `rejection_reason` says why an episode
is left out (or None if it may go in); ranking the ones that may go in is
scoring.py's job.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from .models import Episode, minutes_to_ms

STARTED_EPISODE_MODES = ("last", "first", "exclude")

# Reasons, as they appear in the run report.
NOT_PLAYABLE = "not playable"
FINISHED = "already finished"
STARTED_EXCLUDED = "started (excluded)"
WRONG_LENGTH = "wrong length"
WRONG_LANGUAGE = "wrong language"
TOO_OLD = "too old"
NO_DATE = "no release date"


@dataclass(frozen=True)
class FilterRules:
    min_minutes: float
    max_minutes: float
    # Judge a half-heard episode by the time left in it, not its full length.
    use_remaining_time: bool = True
    include_played: bool = False
    # Older episodes are left out. Saved episodes are exempt.
    max_age_days: int | None = None
    languages: tuple[str, ...] | None = None
    # Optional hard cap per show, on top of the round-robin mix.
    max_per_show: int | None = None
    # What to do with episodes you started but didn't finish:
    #   "last"    - keep them, but only as fillers after every untouched episode
    #   "first"   - put them on top (finish what you began)
    #   "exclude" - never pick them
    started_episodes: str = "last"

    def __post_init__(self) -> None:
        if self.started_episodes not in STARTED_EPISODE_MODES:
            raise ValueError(
                f"started_episodes must be one of {', '.join(STARTED_EPISODE_MODES)}"
            )
        if self.min_minutes < 0 or self.max_minutes <= 0:
            raise ValueError("Minutes must be positive")
        if self.min_minutes > self.max_minutes:
            raise ValueError(
                f"min_minutes ({self.min_minutes}) is greater than "
                f"max_minutes ({self.max_minutes})"
            )
        if self.max_age_days is not None and self.max_age_days < 1:
            raise ValueError("max_age_days must be at least 1")

    @property
    def min_ms(self) -> int:
        return minutes_to_ms(self.min_minutes)

    @property
    def max_ms(self) -> int:
        return minutes_to_ms(self.max_minutes)


def listening_time_ms(episode: Episode, use_remaining_time: bool) -> int:
    return episode.remaining_ms if use_remaining_time else episode.duration_ms


def rejection_reason(episode: Episode, rules: FilterRules, today: date) -> str | None:
    """Why this episode can't go in, or None if it can. Range edges are inclusive."""
    if not episode.is_playable:
        return NOT_PLAYABLE

    # Length first, so the report blames the reason that matters: a finished
    # 45-minute episode is "wrong length" for a 20-30 walk, not "finished".
    # A finished episode is measured by its full length (nothing remains).
    use_remaining = rules.use_remaining_time and not episode.fully_played
    length = listening_time_ms(episode, use_remaining)
    if not rules.min_ms <= length <= rules.max_ms:
        return WRONG_LENGTH

    if episode.fully_played and not rules.include_played:
        return FINISHED
    if episode.is_started and rules.started_episodes == "exclude":
        return STARTED_EXCLUDED

    if rules.languages and episode.language not in rules.languages:
        return WRONG_LANGUAGE

    if rules.max_age_days is not None and not episode.is_saved:
        age = episode.age_days(today)
        if age is None:
            return NO_DATE
        if age > rules.max_age_days:
            return TOO_OLD

    return None


def fits(episode: Episode, rules: FilterRules, today: date | None = None) -> bool:
    return rejection_reason(episode, rules, today or date.today()) is None


def split_candidates(
    episodes: Iterable[Episode], rules: FilterRules, today: date
) -> tuple[list[Episode], Counter]:
    """(eligible episodes, Counter of rejection reasons). Duplicate ids dropped;
    when the same episode appears twice, the saved copy wins."""
    unique: dict[str, Episode] = {}
    for ep in episodes:
        if ep.id not in unique or (ep.is_saved and not unique[ep.id].is_saved):
            unique[ep.id] = ep

    eligible: list[Episode] = []
    rejected: Counter = Counter()
    for ep in unique.values():
        reason = rejection_reason(ep, rules, today)
        if reason is None:
            eligible.append(ep)
        else:
            rejected[reason] += 1
    return eligible, rejected
