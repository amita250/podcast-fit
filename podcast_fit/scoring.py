"""Rank eligible episodes: fresh first, a mix of shows, a little surprise.

score = recency x affinity x jitter + saved bonus

* recency   1.0 for episodes up to 30 days old, then halves every 30 days
            (60 days -> 0.5, 90 days -> 0.25).
* affinity  0.8-1.2 per show: how often you finish the episodes you start
            in that show. No history -> 1.0.
* jitter    0.85-1.15, random but fixed for a given day and playlist, so a
            dry run and the real run on the same day agree.
* saved     +1.0 for episodes you saved yourself.

Then the order is a round-robin over shows: every show's best episode, then
every show's second best, and so on. Started-but-unfinished episodes follow
the `started_episodes` rule (by default they come after all untouched ones).

Pure functions: no network.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from .filters import FilterRules
from .models import Episode

FRESH_DAYS = 30
HALF_LIFE_DAYS = 30
SAVED_BONUS = 1.0
JITTER_RANGE = (0.85, 1.15)
AFFINITY_RANGE = (0.8, 1.2)
UNKNOWN_DATE_RECENCY = 0.25


def recency_weight(age_days: int | None) -> float:
    if age_days is None:
        return UNKNOWN_DATE_RECENCY
    if age_days <= FRESH_DAYS:
        return 1.0
    return 0.5 ** ((age_days - FRESH_DAYS) / HALF_LIFE_DAYS)


def show_affinity(episodes: Iterable[Episode]) -> float:
    """Multiplier from how often you finish what you start in this show.

    Smoothed so a single episode doesn't swing it: (finished + 1) / (started + 2).
    No history gives 0.5, which maps to exactly 1.0.
    """
    started = finished = 0
    for ep in episodes:
        if ep.fully_played:
            started += 1
            finished += 1
        elif ep.resume_position_ms > 0:
            started += 1
    ratio = (finished + 1) / (started + 2)
    low, high = AFFINITY_RANGE
    return low + (high - low) * ratio


def affinity_by_show(episodes: Iterable[Episode]) -> dict[str | None, float]:
    by_show: dict[str | None, list[Episode]] = defaultdict(list)
    for ep in episodes:
        by_show[ep.show_id].append(ep)
    return {show_id: show_affinity(eps) for show_id, eps in by_show.items()}


def run_seed(today: date, profile_name: str) -> str:
    return f"{today.isoformat()}|{profile_name}"


def jitter_for(seed: str, episode_id: str) -> float:
    """Same seed + same episode -> same value, whatever the input order."""
    return random.Random(f"{seed}|{episode_id}").uniform(*JITTER_RANGE)


@dataclass(frozen=True)
class ScoredEpisode:
    episode: Episode
    recency: float
    affinity: float
    jitter: float
    saved_bonus: float

    @property
    def total(self) -> float:
        return self.recency * self.affinity * self.jitter + self.saved_bonus

    def explain(self) -> str:
        parts = (f"score {self.total:.2f} = recency {self.recency:.2f}"
                 f" x affinity {self.affinity:.2f} x jitter {self.jitter:.2f}")
        if self.saved_bonus:
            parts += f" + saved {self.saved_bonus:.1f}"
        return parts


def score(episode: Episode, today: date, affinity: float, seed: str) -> ScoredEpisode:
    return ScoredEpisode(
        episode=episode,
        recency=recency_weight(episode.age_days(today)),
        affinity=affinity,
        jitter=jitter_for(seed, episode.id),
        saved_bonus=SAVED_BONUS if episode.is_saved else 0.0,
    )


def round_robin(scored: Sequence[ScoredEpisode],
                max_per_show: int | None = None) -> list[ScoredEpisode]:
    """Best of each show, then second best of each show, and so on.

    Within a round, shows are ordered by the score of that round's episode.
    """
    by_show: dict[str | None, list[ScoredEpisode]] = defaultdict(list)
    for item in scored:
        by_show[item.episode.show_id].append(item)
    for items in by_show.values():
        items.sort(key=lambda s: (-s.total, s.episode.id))
        if max_per_show is not None:
            del items[max_per_show:]

    ordered: list[ScoredEpisode] = []
    round_index = 0
    while True:
        this_round = [items[round_index] for items in by_show.values()
                      if len(items) > round_index]
        if not this_round:
            return ordered
        this_round.sort(key=lambda s: (-s.total, s.episode.id))
        ordered.extend(this_round)
        round_index += 1


def rank(
    eligible: Iterable[Episode],
    rules: FilterRules,
    today: date,
    affinities: dict[str | None, float],
    seed: str,
) -> list[ScoredEpisode]:
    """Eligible episodes, best first."""
    scored = [score(ep, today, affinities.get(ep.show_id, 1.0), seed) for ep in eligible]
    untouched = [s for s in scored if not s.episode.is_started]
    started = [s for s in scored if s.episode.is_started]

    first, second = (started, untouched) if rules.started_episodes == "first" \
        else (untouched, started)
    return round_robin(first, rules.max_per_show) + round_robin(second, rules.max_per_show)
