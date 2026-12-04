from datetime import date, timedelta

import pytest

from podcast_fit.filters import FilterRules
from podcast_fit.scoring import (
    SAVED_BONUS, affinity_by_show, jitter_for, rank, recency_weight, round_robin,
    run_seed, score, show_affinity,
)

from .conftest import make_episode

TODAY = date(2026, 12, 4)
WALK = FilterRules(20, 30)
NO_JITTER_SEED = "fixed"


def released(days_ago):
    return TODAY - timedelta(days=days_ago)


class TestRecency:
    @pytest.mark.parametrize("age, expected", [
        (0, 1.0), (30, 1.0), (60, 0.5), (90, 0.25), (120, 0.125),
    ])
    def test_curve(self, age, expected):
        assert recency_weight(age) == pytest.approx(expected)

    def test_just_past_a_month_starts_to_drop(self):
        assert 0.97 < recency_weight(31) < 1.0

    def test_unknown_date_is_low(self):
        assert recency_weight(None) == 0.25


class TestAffinity:
    def test_no_history_is_neutral(self):
        assert show_affinity([make_episode()]) == pytest.approx(1.0)

    def test_finishes_everything(self):
        eps = [make_episode(str(i), fully_played=True) for i in range(4)]
        assert show_affinity(eps) == pytest.approx(0.8 + 0.4 * 5 / 6)

    def test_never_finishes(self):
        eps = [make_episode(str(i), resume_minutes=3) for i in range(4)]
        assert show_affinity(eps) == pytest.approx(0.8 + 0.4 * 1 / 6)

    def test_stays_in_range(self):
        many = [make_episode(str(i), fully_played=True) for i in range(500)]
        assert 0.8 <= show_affinity(many) <= 1.2

    def test_by_show(self):
        eps = [make_episode("a", show_id="A", fully_played=True), make_episode("b", show_id="B")]
        result = affinity_by_show(eps)
        assert result["A"] > result["B"] == pytest.approx(1.0)


class TestJitter:
    def test_same_day_same_value(self):
        seed = run_seed(TODAY, "Commute")
        assert jitter_for(seed, "ep1") == jitter_for(seed, "ep1")

    def test_other_day_other_value(self):
        assert jitter_for(run_seed(TODAY, "C"), "ep1") != \
            jitter_for(run_seed(TODAY + timedelta(days=1), "C"), "ep1")

    def test_in_range(self):
        values = [jitter_for("s", str(i)) for i in range(200)]
        assert all(0.85 <= v <= 1.15 for v in values)


class TestScore:
    def test_saved_bonus_lets_an_old_episode_compete(self):
        old_saved = score(make_episode(released=released(200), saved_at=TODAY),
                          TODAY, 1.0, "s")
        fresh = score(make_episode(released=released(1)), TODAY, 1.0, "s")
        assert old_saved.saved_bonus == SAVED_BONUS
        assert old_saved.total > 1.0 and fresh.total < 1.2

    def test_explain_mentions_every_part(self):
        s = score(make_episode(saved_at=TODAY), TODAY, 1.1, "s")
        text = s.explain()
        for part in ("recency", "affinity", "jitter", "saved"):
            assert part in text


class TestRoundRobin:
    def items(self, show, *ages):
        return [score(make_episode(f"{show}{i}", show_id=show, released=released(a)),
                      TODAY, 1.0, "s") for i, a in enumerate(ages)]

    def test_takes_one_per_show_per_round(self):
        # show A has 3 fresh episodes, B and C one older each
        scored = self.items("A", 1, 2, 3) + self.items("B", 100) + self.items("C", 70)
        order = [s.episode.id for s in round_robin(scored)]
        assert order[:3] == ["A0", "C0", "B0"]       # round 1: best of each show
        assert order[3:] == ["A1", "A2"] or order[3:] == ["A2", "A1"]

    def test_max_per_show_cap(self):
        scored = self.items("A", 1, 2, 3) + self.items("B", 5)
        order = [s.episode.id for s in round_robin(scored, max_per_show=1)]
        assert sorted(order) == ["A0", "B0"] or sorted(order) == ["A1", "B0"] \
            or sorted(order) == ["A2", "B0"]
        assert len(order) == 2


class TestRank:
    untouched_old = make_episode("old", released=released(80))
    untouched_new = make_episode("new", show_id="s2", released=released(2))
    # Newest of all, but already started: "last" must beat date order
    started = make_episode("started", minutes=40, resume_minutes=15,
                           show_id="s3", released=released(0))

    def ids(self, rules):
        eps = [self.untouched_old, self.untouched_new, self.started]
        return [s.episode.id for s in rank(eps, rules, TODAY, {}, "seed")]

    def test_started_last_by_default(self):
        assert self.ids(WALK)[-1] == "started"

    def test_started_first(self):
        assert self.ids(FilterRules(20, 30, started_episodes="first"))[0] == "started"

    def test_fresh_beats_old(self):
        assert self.ids(WALK)[:2] == ["new", "old"]

    def test_same_inputs_same_order(self):
        eps = [make_episode(str(i), show_id=f"s{i % 3}", released=released(i * 3))
               for i in range(12)]
        first = [s.episode.id for s in rank(eps, WALK, TODAY, {}, "x")]
        again = [s.episode.id for s in rank(list(reversed(eps)), WALK, TODAY, {}, "x")]
        assert first == again
