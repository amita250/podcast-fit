"""Work out what to add to and remove from a playlist, safely.

The playlist is never wiped and refilled. Each run:
  1. decides the playlist's size from how much you listened since last run,
  2. removes episodes you finished, episodes untouched for too long
     (rotation), and episodes that no longer fit,
  3. fills the free slots from the top of the ranked list,
  4. never goes below the floor, even if that means removing less.

Only episodes are managed: songs or anything else you added by hand are
never touched. Pure functions: no network.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from .models import Episode

EPISODE_URI_PREFIX = "spotify:episode:"

# Removal reasons, as they appear in the run report.
FINISHED = "finished"
ROTATED = "untouched too long"
NO_LONGER_FITS = "no longer fits"
OVER_TARGET = "over target"

# Size rules, as they appear in the run report.
RULE_START = "start"
RULE_GROW = "grow"
RULE_SHRINK = "shrink"
RULE_KEEP = "keep"

MAX_REMOVAL_SHARE = 0.75


@dataclass(frozen=True)
class PlaylistItem:
    uri: str
    added_at: datetime | None = None


def decide_size(previous: int, finished: int, min_count: int,
                max_count: int) -> tuple[int, str]:
    """How many episodes the playlist should hold after this run.

    previous: episodes in the playlist now; finished: how many of them you
    finished since last run. Grows fast (+2) when you listened to half or
    more, shrinks slowly (-1) when you heard nothing.
    """
    if previous == 0:
        target, rule = min_count, RULE_START
    elif finished * 2 >= previous:
        target, rule = previous + 2, RULE_GROW
    elif finished == 0:
        target, rule = previous - 1, RULE_SHRINK
    else:
        target, rule = previous, RULE_KEEP
    return max(min_count, min(max_count, target)), rule


@dataclass
class SyncPlan:
    previous: int
    finished: int
    target: int
    size_rule: str
    keep: list[str] = field(default_factory=list)
    to_add: list[str] = field(default_factory=list)
    removals: dict[str, str] = field(default_factory=dict)  # uri -> reason
    warnings: list[str] = field(default_factory=list)
    # How many of to_add came from the back of the line (rotated recently).
    from_back_of_line: int = 0

    @property
    def to_remove(self) -> list[str]:
        return list(self.removals)

    @property
    def removal_counts(self) -> Counter:
        return Counter(self.removals.values())

    @property
    def result_count(self) -> int:
        return len(self.keep) + len(self.to_add)

    @property
    def has_changes(self) -> bool:
        return bool(self.to_add or self.removals)

    @property
    def rotated(self) -> list[str]:
        return [u for u, r in self.removals.items() if r == ROTATED]


def current_episodes(items: Sequence[PlaylistItem]) -> list[PlaylistItem]:
    """Episode items only, first occurrence of each URI."""
    seen: set[str] = set()
    result = []
    for item in items:
        if item.uri.startswith(EPISODE_URI_PREFIX) and item.uri not in seen:
            seen.add(item.uri)
            result.append(item)
    return result


def plan_sync(
    items: Sequence[PlaylistItem],
    ranked_uris: Sequence[str],
    states: Mapping[str, Episode | None],
    *,
    min_count: int,
    max_count: int,
    now: datetime,
    rotate_after_days: int = 14,
    recently_rotated: frozenset[str] | set[str] = frozenset(),
) -> SyncPlan:
    """
    items:            what's in the playlist now, in order, with added_at.
    ranked_uris:      every eligible episode, best first (output of scoring.rank).
    states:           what we know about each current episode (None = unknown;
                      unknown episodes are kept, never removed on a guess).
    recently_rotated: episodes rotated out recently. Not banned: they go to
                      the back of the line, after every other eligible
                      episode, and come back only when nothing else is left.
    """
    if min_count < 1 or max_count < min_count:
        raise ValueError("need 1 <= min_count <= max_count")

    current = current_episodes(items)
    finished_now = [i.uri for i in current
                    if (s := states.get(i.uri)) is not None and s.fully_played]
    target, rule = decide_size(len(current), len(finished_now), min_count, max_count)
    plan = SyncPlan(previous=len(current), finished=len(finished_now),
                    target=target, size_rule=rule)

    eligible = set(ranked_uris)
    rank_of = {uri: i for i, uri in enumerate(ranked_uris)}

    keep: list[str] = []
    for item in current:
        state = states.get(item.uri)
        if state is not None and state.fully_played:
            plan.removals[item.uri] = FINISHED
        elif _sat_untouched_too_long(item, state, now, rotate_after_days):
            plan.removals[item.uri] = ROTATED
        elif state is not None and item.uri not in eligible:
            plan.removals[item.uri] = NO_LONGER_FITS
        else:
            keep.append(item.uri)

    # Over target: drop the lowest-ranked keepers (unknown rank = lowest).
    if len(keep) > target:
        by_rank = sorted(keep, key=lambda u: rank_of.get(u, len(rank_of)))
        for uri in by_rank[target:]:
            plan.removals[uri] = OVER_TARGET
        keep = [u for u in keep if u not in plan.removals]

    in_playlist = {i.uri for i in current}
    free = max(target - len(keep), 0)
    candidates = [u for u in ranked_uris if u not in in_playlist]
    front = [u for u in candidates if u not in recently_rotated]
    back = [u for u in candidates if u in recently_rotated]
    plan.to_add = (front + back)[:free]
    plan.from_back_of_line = sum(1 for u in plan.to_add if u in recently_rotated)
    plan.keep = keep

    _apply_floor(plan, floor=min_count)
    if plan.result_count < target:
        plan.warnings.append(
            f"only {plan.result_count} of {target} slots filled: "
            f"not enough eligible episodes")
    return plan


def _sat_untouched_too_long(item: PlaylistItem, state: Episode | None,
                            now: datetime, rotate_after_days: int) -> bool:
    if item.added_at is None or state is None or not state.is_untouched:
        return False
    return (now - item.added_at).days > rotate_after_days


def _apply_floor(plan: SyncPlan, floor: int) -> None:
    """Never leave fewer than `floor` episodes. Undo removals if needed:
    first the optional ones, and finished ones only as a last resort."""
    if plan.result_count >= floor:
        return
    for reasons in ((OVER_TARGET, ROTATED, NO_LONGER_FITS), (FINISHED,)):
        for uri, reason in list(plan.removals.items()):
            if plan.result_count >= floor:
                return
            if reason in reasons:
                del plan.removals[uri]
                plan.keep.append(uri)
                plan.warnings.append(
                    f"kept an episode marked '{reason}' to stay at the floor of {floor}")


# --------------------------------------------------------------- guards


def guard_before_write(plan: SyncPlan, *, eligible_count: int,
                       followed_shows: int | None) -> list[str]:
    """Reasons NOT to write. Empty list = safe to go ahead.

    followed_shows: number of followed shows fetched, or None when the profile
    uses an explicit show list.
    """
    problems = []
    if followed_shows == 0 and plan.previous > 0:
        problems.append("Spotify returned 0 followed shows but the playlist has episodes")
    if eligible_count == 0:
        problems.append("0 eligible episodes found")
    if plan.previous:
        # Finished and rotated episodes are normal, time-based removals.
        # "No longer fits" depends on freshly fetched data, so a sudden mass
        # of those is what a bad fetch (or an API change) looks like.
        suspicious = sum(1 for r in plan.removals.values() if r == NO_LONGER_FITS)
        if suspicious / plan.previous > MAX_REMOVAL_SHARE:
            problems.append(
                f"{suspicious} of {plan.previous} episodes suddenly 'no longer fit' "
                f"(over {MAX_REMOVAL_SHARE:.0%}). If you just changed this profile's "
                f"length range, run once with --allow-big-change")
    return problems


def verify_after_write(after_uris: Sequence[str], plan: SyncPlan,
                       floor: int) -> list[str]:
    """Compare the playlist as re-read after writing with what was planned."""
    episodes = {u for u in after_uris if u.startswith(EPISODE_URI_PREFIX)}
    problems = []
    if len(episodes) < floor:
        problems.append(f"playlist has {len(episodes)} episodes, below the floor of {floor}")
    missing = [u for u in plan.keep + plan.to_add if u not in episodes]
    if missing:
        problems.append(f"{len(missing)} planned episodes are missing after the write")
    still_there = [u for u in plan.to_remove if u in episodes]
    if still_there:
        problems.append(f"{len(still_there)} episodes planned for removal are still there")
    return problems
