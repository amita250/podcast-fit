from datetime import date

import pytest

from podcast_fit import filters as f
from podcast_fit.filters import FilterRules, fits, rejection_reason, split_candidates

from .conftest import make_episode

WALK = FilterRules(min_minutes=20, max_minutes=30)
COMMUTE = FilterRules(min_minutes=40, max_minutes=50)
TODAY = date(2026, 11, 7)


class TestRules:
    def test_min_above_max_rejected(self):
        with pytest.raises(ValueError):
            FilterRules(min_minutes=50, max_minutes=40)

    def test_non_positive_max_rejected(self):
        with pytest.raises(ValueError):
            FilterRules(min_minutes=0, max_minutes=0)

    def test_unknown_started_mode_rejected(self):
        with pytest.raises(ValueError, match="started_episodes"):
            FilterRules(20, 30, started_episodes="sometimes")

    def test_max_age_must_be_positive(self):
        with pytest.raises(ValueError, match="max_age_days"):
            FilterRules(20, 30, max_age_days=0)


class TestDurationRange:
    @pytest.mark.parametrize("minutes, expected", [
        (19.99, False),
        (20, True),       # lower edge is inclusive
        (24.41, True),    # the real "שיר אחד" episode
        (30, True),       # upper edge is inclusive
        (30.01, False),
        (45, False),
    ])
    def test_walk_range(self, minutes, expected):
        assert fits(make_episode(minutes=minutes), WALK) is expected

    def test_same_episode_different_profile(self):
        ep = make_episode(minutes=45)
        assert not fits(ep, WALK)
        assert fits(ep, COMMUTE)


class TestListeningState:
    def test_fully_played_excluded_by_default(self):
        assert rejection_reason(make_episode(fully_played=True), WALK, TODAY) == f.FINISHED

    def test_fully_played_allowed_when_asked(self):
        rules = FilterRules(20, 30, include_played=True, use_remaining_time=False)
        assert fits(make_episode(fully_played=True), rules)

    def test_long_episode_with_commute_left_in_it(self):
        # 90 min episode, stopped at 45 -> 45 min left -> fits the commute
        assert fits(make_episode(minutes=90, resume_minutes=45), COMMUTE)

    def test_remaining_time_can_be_turned_off(self):
        ep = make_episode(minutes=90, resume_minutes=45)
        assert not fits(ep, FilterRules(40, 50, use_remaining_time=False))

    def test_started_episode_with_too_little_left(self):
        ep = make_episode(minutes=25, resume_minutes=15)  # 10 min left
        assert rejection_reason(ep, WALK, TODAY) == f.WRONG_LENGTH

    def test_unknown_played_state_counts_as_unplayed(self):
        assert fits(make_episode(fully_played=None), WALK)

    def test_unplayable_excluded(self):
        assert rejection_reason(make_episode(is_playable=False), WALK, TODAY) == f.NOT_PLAYABLE

    def test_started_excluded_mode(self):
        ep = make_episode(minutes=40, resume_minutes=15)
        rules = FilterRules(20, 30, started_episodes="exclude")
        assert rejection_reason(ep, rules, TODAY) == f.STARTED_EXCLUDED


class TestAge:
    rules = FilterRules(20, 30, max_age_days=120)

    def test_within_max_age(self):
        assert fits(make_episode(released=date(2026, 8, 1)), self.rules, TODAY)

    def test_too_old(self):
        ep = make_episode(released=date(2026, 6, 1))  # 159 days
        assert rejection_reason(ep, self.rules, TODAY) == f.TOO_OLD

    def test_saved_episodes_ignore_age(self):
        ep = make_episode(released=date(2025, 1, 1), saved_at=date(2026, 11, 1))
        assert fits(ep, self.rules, TODAY)

    def test_unknown_date_excluded_when_age_limited(self):
        assert rejection_reason(make_episode(released=None), self.rules, TODAY) == f.NO_DATE

    def test_no_age_limit(self):
        assert fits(make_episode(released=date(2020, 1, 1)), WALK, TODAY)


def test_language():
    rules = FilterRules(20, 30, languages=("en",))
    assert rejection_reason(make_episode(language="he"), rules, TODAY) == f.WRONG_LANGUAGE
    assert fits(make_episode(language="en"), rules)


class TestSplitCandidates:
    def test_counts_reasons(self):
        eps = [make_episode("ok"), make_episode("long", minutes=60),
               make_episode("heard", fully_played=True), make_episode("long2", minutes=5)]
        eligible, rejected = split_candidates(eps, WALK, TODAY)
        assert [e.id for e in eligible] == ["ok"]
        assert rejected == {f.WRONG_LENGTH: 2, f.FINISHED: 1}

    def test_length_is_blamed_before_finished(self):
        # A finished 45-min episode, seen by the 20-30 walk profile
        ep = make_episode("long_heard", minutes=45, fully_played=True)
        assert rejection_reason(ep, WALK, TODAY) == f.WRONG_LENGTH
        assert rejection_reason(ep, COMMUTE, TODAY) == f.FINISHED

    def test_duplicates_dropped_saved_copy_wins(self):
        plain = make_episode("same", released=date(2020, 1, 1))
        saved = make_episode("same", released=date(2020, 1, 1), saved_at=date(2026, 11, 1))
        rules = FilterRules(20, 30, max_age_days=120)
        eligible, rejected = split_candidates([plain, saved], rules, TODAY)
        assert len(eligible) == 1 and eligible[0].is_saved
        assert not rejected
