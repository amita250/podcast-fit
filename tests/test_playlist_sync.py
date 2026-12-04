from datetime import datetime, timedelta, timezone

import pytest

from podcast_fit import playlist_sync as ps
from podcast_fit.playlist_sync import (
    PlaylistItem, decide_size, guard_before_write, plan_sync, verify_after_write,
)

from .conftest import make_episode

NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)
SONG = "spotify:track:abc"


def ep(n) -> str:
    return f"spotify:episode:{n}"


def item(n, days_ago=1):
    uri = n if str(n).startswith("spotify:") else ep(n)
    return PlaylistItem(uri, NOW - timedelta(days=days_ago))


def state(n, **kw):
    return make_episode(str(n), **kw)


def plan(items, ranked, states=None, min_count=2, max_count=6, **kw):
    if states is None:  # default: every current episode known and untouched
        states = {i.uri: state(i.uri.rsplit(":", 1)[-1]) for i in items}
    return plan_sync(items, ranked, states, min_count=min_count,
                     max_count=max_count, now=NOW, **kw)


class TestDecideSize:
    @pytest.mark.parametrize("previous, finished, expected", [
        (0, 0, (4, ps.RULE_START)),     # first run starts at min
        (4, 2, (6, ps.RULE_GROW)),      # half or more -> +2
        (4, 4, (6, ps.RULE_GROW)),
        (6, 4, (7, ps.RULE_GROW)),      # clamped to max
        (6, 2, (6, ps.RULE_KEEP)),
        (6, 0, (5, ps.RULE_SHRINK)),    # nothing heard -> -1
        (4, 0, (4, ps.RULE_SHRINK)),    # clamped to min
    ])
    def test_rules(self, previous, finished, expected):
        assert decide_size(previous, finished, 4, 7) == expected


class TestPlan:
    def test_empty_playlist_filled_to_min(self):
        p = plan([], [ep(1), ep(2), ep(3)], min_count=2)
        assert p.to_add == [ep(1), ep(2)] and not p.removals

    def test_finished_removed_and_replaced(self):
        items = [item(1), item(2)]
        states = {ep(1): state(1, fully_played=True), ep(2): state(2)}
        p = plan(items, [ep(2), ep(3), ep(4)], states, min_count=2, max_count=4)
        assert p.removals == {ep(1): ps.FINISHED}
        assert p.size_rule == ps.RULE_GROW and p.target == 4
        assert p.keep == [ep(2)] and p.to_add == [ep(3), ep(4)]

    def test_untouched_for_15_days_rotates(self):
        p = plan([item(1, days_ago=15), item(2)], [ep(1), ep(2), ep(3)])
        assert p.removals == {ep(1): ps.ROTATED}
        assert ep(1) not in p.to_add and p.rotated == [ep(1)]

    def test_untouched_for_13_days_stays(self):
        p = plan([item(1, days_ago=13), item(2)], [ep(1), ep(2)])
        assert not p.removals

    def test_started_episode_is_never_rotated(self):
        states = {ep(1): state(1, minutes=40, resume_minutes=10), ep(2): state(2)}
        p = plan([item(1, days_ago=30), item(2)], [ep(1), ep(2)], states)
        assert ep(1) not in p.removals

    def test_no_longer_fits(self):
        p = plan([item(1), item(2)], [ep(2), ep(3)])
        assert p.removals == {ep(1): ps.NO_LONGER_FITS}

    def test_unknown_episode_is_kept(self):
        p = plan([item(1), item(2)], [ep(2)], states={ep(1): None, ep(2): state(2)})
        assert ep(1) in p.keep

    def test_shrinking_trims_lowest_ranked(self):
        items = [item(1), item(2), item(3)]
        p = plan(items, [ep(3), ep(1), ep(2)], min_count=2)  # 0 finished -> 2
        assert p.target == 2 and p.removals == {ep(2): ps.OVER_TARGET}

    def test_recently_rotated_go_to_the_back_of_the_line(self):
        # Enough other episodes: the rotated one isn't needed
        p = plan([], [ep(1), ep(2), ep(3)], recently_rotated={ep(1)})
        assert p.to_add == [ep(2), ep(3)]
        assert p.from_back_of_line == 0

    def test_recently_rotated_come_back_when_nothing_else_is_left(self):
        # Not banned: with a thin pool, they fill the leftover slots
        p = plan([], [ep(1), ep(2), ep(3)], recently_rotated={ep(1), ep(2)},
                 min_count=3, max_count=3)
        assert p.to_add == [ep(3), ep(1), ep(2)]
        assert p.from_back_of_line == 2
        assert not p.warnings

    def test_songs_are_never_touched(self):
        p = plan([item(SONG), item(1, days_ago=30)], [ep(2), ep(3)])
        assert SONG not in p.removals and SONG not in p.keep

    def test_duplicate_in_playlist_counted_once(self):
        p = plan([item(1), item(1)], [ep(1), ep(2)])
        assert p.previous == 1 and ep(1) not in p.to_add

    def test_invalid_counts(self):
        with pytest.raises(ValueError):
            plan([], [], min_count=0)


class TestFloor:
    """Her definition of failure: an empty playlist."""

    def test_empty_ranking_never_wipes_the_playlist(self):
        # The v1 bug: nothing eligible -> every episode removed.
        p = plan([item(1), item(2), item(3)], [], min_count=2)
        assert p.result_count >= 2
        assert p.warnings

    def test_finished_kept_only_as_last_resort(self):
        items = [item(1), item(2)]
        states = {ep(1): state(1, fully_played=True), ep(2): state(2, fully_played=True)}
        p = plan(items, [], states, min_count=1)
        assert p.result_count == 1
        assert len(p.removals) == 1

    def test_floor_prefers_undoing_optional_removals(self):
        items = [item(1), item(2, days_ago=20)]
        states = {ep(1): state(1, fully_played=True), ep(2): state(2)}
        p = plan(items, [], states, min_count=1)
        assert p.removals == {ep(1): ps.FINISHED}  # rotated one was kept instead


class TestGuards:
    def test_zero_followed_shows_with_full_playlist(self):
        p = plan([item(1)], [ep(1)])
        assert guard_before_write(p, eligible_count=1, followed_shows=0)

    def test_explicit_show_list_skips_that_check(self):
        p = plan([item(1)], [ep(1)])
        assert not guard_before_write(p, eligible_count=1, followed_shows=None)

    def test_zero_eligible(self):
        p = plan([item(1)], [])
        assert any("0 eligible" in m for m in
                   guard_before_write(p, eligible_count=0, followed_shows=5))

    def test_mass_no_longer_fits_trips(self):
        items = [item(i) for i in range(4)]
        p = plan(items, [ep(10), ep(11), ep(12), ep(13)], min_count=4, max_count=4)
        assert any("no longer fit" in m for m in
                   guard_before_write(p, eligible_count=4, followed_shows=5))

    def test_finishing_most_episodes_is_normal(self):
        # 3 of 4 finished in a small playlist must not trip the guard
        items = [item(i) for i in range(4)]
        states = {ep(i): state(i, fully_played=i < 3) for i in range(4)}
        p = plan(items, [ep(3), ep(7), ep(8), ep(9)], states, min_count=4, max_count=7)
        assert not guard_before_write(p, eligible_count=4, followed_shows=5)

    def test_rotating_everything_after_a_break_is_normal(self):
        items = [item(i, days_ago=20) for i in range(4)]
        p = plan(items, [ep(i) for i in range(4, 10)], min_count=4, max_count=7)
        assert all(r == ps.ROTATED for r in p.removals.values())
        assert not guard_before_write(p, eligible_count=6, followed_shows=5)


class TestVerify:
    def test_all_good(self):
        p = plan([item(1)], [ep(1), ep(2)], min_count=2)
        assert verify_after_write([ep(1), ep(2), SONG], p, floor=2) == []

    def test_missing_and_below_floor(self):
        p = plan([item(1)], [ep(1), ep(2)], min_count=2)
        problems = verify_after_write([ep(1)], p, floor=2)
        assert any("floor" in m for m in problems)
        assert any("missing" in m for m in problems)

    def test_removed_still_there(self):
        states = {ep(1): state(1, fully_played=True), ep(2): state(2)}
        p = plan([item(1), item(2)], [ep(2), ep(3)], states, min_count=2)
        assert any("still there" in m for m in
                   verify_after_write([ep(1), ep(2), ep(3)], p, floor=2))
