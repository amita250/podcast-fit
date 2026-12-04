from datetime import date, datetime, timedelta, timezone

from podcast_fit.config import parse_config
from podcast_fit.insights import (
    length_histogram, render_html, show_stats, write_csv,
)

from .conftest import make_episode

TODAY = date(2026, 12, 4)
PROFILES = parse_config({"profiles": [
    {"name": "Drive", "playlist_id": "d", "min_minutes": 40, "max_minutes": 50},
    {"name": "Walk", "playlist_id": "w", "min_minutes": 20, "max_minutes": 30},
]}).profiles
SHOW = {"id": "S1", "name": "My <Show>", "description": "Talks & <b>things</b>"}


def ago(days):
    return TODAY - timedelta(days=days)


def test_rhythm_lengths_and_fit_share():
    eps = [make_episode(f"e{i}", minutes=45, released=ago(i * 10), show_id="S1")
           for i in range(6)]                               # 6 in 90 days, all 45 min
    s = show_stats(SHOW, eps, PROFILES, TODAY)
    assert s.recent == 6 and s.per_month == 2.0
    assert s.median_minutes == 45
    assert s.fit_share == {"Drive": 1.0, "Walk": 0.0}
    assert s.eligible_now["Drive"] == 6 and s.eligible_now["Walk"] == 0
    assert s.fresh_unplayed == 4                            # 0,10,20,30 days old
    assert not s.flags


def test_flags():
    eps = [make_episode(f"e{i}", minutes=75, released=ago(200 + i),
                        resume_minutes=5, show_id="S1") for i in range(4)]
    s = show_stats(SHOW, eps, PROFILES, TODAY)
    assert set(s.flags) == {"never fits a playlist (length)",
                            "quiet: nothing new in 90 days",
                            "often started, rarely finished"}


def test_completion_and_affinity():
    eps = [make_episode("a", fully_played=True), make_episode("b", resume_minutes=3),
           make_episode("c")]
    s = show_stats(SHOW, eps, PROFILES, TODAY)
    assert (s.started, s.finished, s.completion) == (2, 1, 0.5)
    assert s.affinity == 1.0


def test_histogram_bins_recent_only():
    eps = [make_episode("a", minutes=22, released=ago(1)),
           make_episode("b", minutes=47, released=ago(5)),
           make_episode("c", minutes=200, released=ago(5)),
           make_episode("old", minutes=22, released=ago(400))]
    bins = length_histogram(eps, TODAY)
    assert bins[4] == 1 and bins[9] == 1 and bins[-1] == 1 and sum(bins) == 3


def test_html_escapes_untrusted_text_and_is_self_contained():
    s = show_stats(SHOW, [make_episode(show_id="S1", released=ago(1))], PROFILES, TODAY)
    page = render_html([s], PROFILES, {"shows followed": "1"}, [1] * 25,
                       datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc))
    assert "My &lt;Show&gt;" in page and "<b>things</b>" not in page
    assert "http://" not in page.replace("http://www.w3.org", "")
    assert "<script src" not in page and "<link" not in page


def test_csv(tmp_path):
    s = show_stats(SHOW, [make_episode(show_id="S1", released=ago(1))], PROFILES, TODAY)
    path = tmp_path / "shows.csv"
    write_csv([s], PROFILES, path)
    header, row = path.read_text(encoding="utf-8").splitlines()
    assert "fit_Drive" in header and "My <Show>" in row
