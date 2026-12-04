"""End-to-end runs against a fake Spotify that holds real playlist state.

The real SpotifyClient talks to `FakeSpotify` through a fake HTTP session, so
these tests cover the whole path: fetch, filter, score, plan, safety checks,
write order, verify, report.
"""

import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest

from podcast_fit.config import parse_config
from podcast_fit.main import run
from podcast_fit.report import FAIL, RunReport
from podcast_fit.spotify_client import SpotifyClient
from podcast_fit.state import RotationMemory

NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 4)

# Every path the app may touch. Anything else (playlist details, cover
# images, other users...) fails the test.
ALLOWED = [
    ("GET", r"/v1/me/shows"),
    ("GET", r"/v1/me/episodes"),
    ("GET", r"/v1/shows/[^/]+"),
    ("GET", r"/v1/shows/[^/]+/episodes"),
    ("GET", r"/v1/episodes/[^/]+"),
    ("GET", r"/v1/playlists/[^/]+/items"),
    ("POST", r"/v1/playlists/[^/]+/items"),
    ("DELETE", r"/v1/playlists/[^/]+/items"),
]


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body, self.headers = status, body, {}
        self.content = b"x" if body is not None else b""
        self.text = str(body)

    def json(self):
        return self._body


def episode_json(eid, minutes, days_old, show_id, fully_played=False, resume_min=0):
    return {
        "id": eid, "uri": f"spotify:episode:{eid}", "name": f"SECRET TITLE {eid}",
        "duration_ms": int(minutes * 60_000),
        "release_date": (TODAY - timedelta(days=days_old)).isoformat(),
        "release_date_precision": "day", "language": "he", "is_playable": True,
        "resume_point": {"fully_played": fully_played,
                         "resume_position_ms": int(resume_min * 60_000)},
        "show": {"id": show_id, "name": f"SECRET SHOW {show_id}"},
    }


class FakeSpotify:
    def __init__(self):
        self.headers = {}
        self.calls = []
        self.shows = {
            "A": [episode_json(f"a{i}", 45, i * 4, "A") for i in range(6)],
            "B": [episode_json(f"b{i}", 25, i * 5 + 1, "B") for i in range(6)],
        }
        self.saved = []
        self.playlists = {"drive": [], "walk": []}  # list of (uri, added_at)
        self.fail_post = False

    def add_existing(self, playlist, eid, days_ago):
        self.playlists[playlist].append(
            (f"spotify:episode:{eid}", (NOW - timedelta(days=days_ago)).isoformat()))

    def episode(self, eid):
        for eps in self.shows.values():
            for e in eps:
                if e["id"] == eid:
                    return e
        return None

    def request(self, method, url, **kwargs):
        path = urlparse(url).path
        self.calls.append((method, path))
        page = lambda items: Resp(body={"items": items, "next": None})  # noqa: E731

        if path == "/v1/me/shows":
            return page([{"show": {"id": s, "name": f"SECRET SHOW {s}"}} for s in self.shows])
        if path == "/v1/me/episodes":
            return page(self.saved)
        if m := re.fullmatch(r"/v1/shows/([^/]+)/episodes", path):
            return page([{k: v for k, v in e.items() if k != "show"}
                         for e in self.shows[m[1]]])
        if m := re.fullmatch(r"/v1/episodes/([^/]+)", path):
            e = self.episode(m[1])
            return Resp(body=e) if e else Resp(404, {"error": {"message": "nope"}})
        if m := re.fullmatch(r"/v1/playlists/([^/]+)/items", path):
            pl = self.playlists[m[1]]
            if method == "GET":
                return page([{"added_at": t, "item": {"uri": u}} for u, t in pl])
            if method == "POST":
                if self.fail_post:
                    return Resp(500, {"error": {"message": "boom"}})
                pl.extend((u, NOW.isoformat()) for u in kwargs["json"]["uris"])
                return Resp(body={"snapshot_id": "x"})
            if method == "DELETE":
                gone = {i["uri"] for i in kwargs["json"]["items"]}
                pl[:] = [(u, t) for u, t in pl if u not in gone]
                return Resp(body={"snapshot_id": "y"})
        return Resp(404, {"error": {"message": f"unexpected {method} {path}"}})


CONFIG = parse_config({"profiles": [
    {"name": "Drive", "playlist_id": "drive", "min_minutes": 40, "max_minutes": 50,
     "min_count": 4, "max_count": 7},
    {"name": "Walk", "playlist_id": "walk", "min_minutes": 20, "max_minutes": 30,
     "min_count": 4, "max_count": 6},
]})


def do_run(fake, dry_run=False, memory=None, **kw):
    client = SpotifyClient("t", session=fake, sleep=lambda s: None)
    report = RunReport("test", NOW, dry_run)
    lines = []
    run(CONFIG, client, dry_run=dry_run, report=report, today=TODAY, now=NOW,
        memory=memory if memory is not None else RotationMemory(),
        log=lines.append, **kw)
    return report, lines


def uris(fake, playlist):
    return [u for u, _ in fake.playlists[playlist]]


def test_first_run_fills_both_playlists_to_min():
    fake = FakeSpotify()
    report, _ = do_run(fake)
    assert report.success
    assert len(uris(fake, "drive")) == 4 and len(uris(fake, "walk")) == 4


def test_only_allowed_endpoints_are_called():
    fake = FakeSpotify()
    fake.add_existing("drive", "a5", days_ago=20)   # forces rotation + get_episode
    do_run(fake)
    for method, path in fake.calls:
        assert any(method == m and re.fullmatch(p, path) for m, p in ALLOWED), \
            f"{method} {path} is not allowed"


def test_dry_run_changes_nothing():
    fake = FakeSpotify()
    report, lines = do_run(fake, dry_run=True)
    assert uris(fake, "drive") == [] and uris(fake, "walk") == []
    assert all(m == "GET" for m, _ in fake.calls)
    assert any("score" in line for line in lines)   # local detail shows scores


def test_report_never_contains_titles_or_show_names():
    fake = FakeSpotify()
    fake.add_existing("drive", "a0", days_ago=1)
    report, _ = do_run(fake, detail=False)
    text = report.to_markdown()
    assert "SECRET" not in text
    assert "Drive" in text and "eligible" in text


def test_finished_episodes_replaced_and_size_grows():
    fake = FakeSpotify()
    for i in range(4):
        fake.add_existing("drive", f"a{i}", days_ago=3)
    for e in fake.shows["A"][:2]:
        e["resume_point"]["fully_played"] = True     # heard 2 of 4
    report, _ = do_run(fake)
    drive = next(p for p in report.profiles if p.name == "Drive")
    assert drive.size_rule == "grow" and drive.target == 6
    assert "spotify:episode:a0" not in uris(fake, "drive")


def test_rotated_episode_is_remembered_and_goes_to_the_back():
    fake = FakeSpotify()
    fake.add_existing("drive", "a0", days_ago=20)
    memory = RotationMemory()
    do_run(fake, memory=memory)
    assert "spotify:episode:a0" in memory.rotated
    assert "spotify:episode:a0" not in uris(fake, "drive")
    do_run(fake, memory=memory)                       # next run: others go first
    assert "spotify:episode:a0" not in uris(fake, "drive")


def test_rotated_episode_returns_when_the_pool_is_thin():
    fake = FakeSpotify()
    fake.shows["A"] = fake.shows["A"][:4]             # only a0-a3 fit the drive
    for i in (1, 2, 3):
        fake.add_existing("drive", f"a{i}", days_ago=3)
    memory = RotationMemory({"spotify:episode:a0": TODAY - timedelta(days=3)})
    report, _ = do_run(fake, memory=memory, detail=False)
    assert "spotify:episode:a0" in uris(fake, "drive")
    drive = next(p for p in report.profiles if p.name == "Drive")
    assert drive.from_back_of_line == 1 and not drive.warnings
    assert "from the back of the line" in report.to_markdown()


def test_failed_add_leaves_playlist_untouched():
    # Add-then-remove: if adding fails, nothing was removed yet.
    fake = FakeSpotify()
    for i in range(4):
        fake.add_existing("drive", f"a{i}", days_ago=3)
        fake.shows["A"][i]["resume_point"]["fully_played"] = True
    before = uris(fake, "drive")
    fake.fail_post = True
    report, _ = do_run(fake)
    assert uris(fake, "drive") == before
    assert not report.success
    assert any(p.status == FAIL for p in report.profiles)


def test_zero_followed_shows_stops_before_writing():
    fake = FakeSpotify()
    for i in range(4):
        fake.add_existing("drive", f"a{i}", days_ago=3)
    fake.shows = {}
    report, _ = do_run(fake)
    assert len(uris(fake, "drive")) == 4
    drive = next(p for p in report.profiles if p.name == "Drive")
    assert drive.status == FAIL and "not touched" in drive.write


def test_one_profile_failing_does_not_stop_the_other():
    fake = FakeSpotify()
    del fake.playlists["drive"]          # drive playlist lookup will blow up
    fake.playlists["drive"] = None

    original = fake.request

    def flaky(method, url, **kwargs):
        if "/playlists/drive/" in url:
            return Resp(404, {"error": {"message": "not found"}})
        return original(method, url, **kwargs)

    fake.request = flaky
    report, _ = do_run(fake)
    statuses = {p.name: p.status for p in report.profiles}
    assert statuses["Drive"] == FAIL and statuses["Walk"] != FAIL
    assert len(uris(fake, "walk")) == 4
    assert any("ID" in h for h in report.hints)


def test_saved_old_episode_gets_in():
    fake = FakeSpotify()
    old = episode_json("saved1", 45, 300, "Z")
    fake.saved = [{"added_at": (NOW - timedelta(days=3)).isoformat(), "episode": old}]
    do_run(fake)
    assert "spotify:episode:saved1" in uris(fake, "drive")


def test_saved_long_ago_is_ignored():
    fake = FakeSpotify()
    old = episode_json("saved1", 45, 300, "Z")
    fake.saved = [{"added_at": (NOW - timedelta(days=200)).isoformat(), "episode": old}]
    do_run(fake)
    assert "spotify:episode:saved1" not in uris(fake, "drive")


@pytest.mark.parametrize("dry_run", [True, False])
def test_report_header(dry_run):
    report, _ = do_run(FakeSpotify(), dry_run=dry_run)
    text = report.to_markdown()
    assert ("dry run" in text) == dry_run
    assert "success" in text
